"""Task result caching."""
import glob
import hashlib
import json
import os
import shutil
import time

from .errors import CacheError, SyntaxErr

STRATEGIES = ("content", "stale", "always")
TTL_UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
DEFAULT_LOCATION = ".pipe-cache"


# --------------------------------------------------------------------------- literal values

def scan_value(s):
    """Parse a literal value (list / object / string / number / bool) from a FileScanner."""
    s.skip_ws()
    t = s.text
    if s.eof():
        raise SyntaxErr("unexpected end of file, expected a value")
    c = t[s.i]
    if c == "[":
        s.i += 1
        items = []
        while True:
            s.skip_ws()
            if s.eof():
                raise SyntaxErr("unterminated list")
            if s.accept("]"):
                return items
            items.append(scan_value(s))
            s.skip_ws()
            if not (s.accept(",") or s.accept(";")):
                s.skip_ws()
                if s.eof():
                    raise SyntaxErr("unterminated list")
                # items may also be separated by plain whitespace / newlines
                if t[s.i] in ")}":
                    raise SyntaxErr(f"expected ',' or ']' at offset {s.i}")
    if c == "{":
        s.i += 1
        obj = {}
        while True:
            s.skip_ws()
            if s.eof():
                raise SyntaxErr("unterminated object")
            if s.accept("}"):
                return obj
            if t[s.i] in "\"'":
                key = scan_value(s)
            else:
                key = s.ident()
            s.skip_ws()
            if not (s.accept(":") or s.accept("=")):
                raise SyntaxErr(f"expected ':' after key {key!r}")
            if key in obj:
                raise SyntaxErr(f"duplicate key {key!r}")
            obj[key] = scan_value(s)
            s.skip_ws()
            s.accept(",") or s.accept(";")
    if c in "\"'":
        end = s.i + 1
        out = []
        while end < len(t) and t[end] != c:
            if t[end] == "\\" and end + 1 < len(t):
                nxt = t[end + 1]
                out.append({"n": "\n", "t": "\t"}.get(nxt, nxt))
                end += 2
                continue
            out.append(t[end])
            end += 1
        if end >= len(t):
            raise SyntaxErr("unterminated string")
        s.i = end + 1
        return "".join(out)
    start = s.i
    depth = 0
    while s.i < len(t):
        ch = t[s.i]
        if depth == 0 and (ch.isspace() or ch in ",;]}"):
            break
        if t.startswith("${", s.i):
            depth += 1
            s.i += 2
            continue
        if ch in "\"'" and depth == 0 and s.i > start:
            # embedded quoted segment inside a bare word
            end = t.find(ch, s.i + 1)
            if end < 0:
                raise SyntaxErr("unterminated string")
            s.i = end + 1
            continue
        if ch == "}" and depth > 0:
            depth -= 1
        s.i += 1
    word = t[start:s.i]
    if not word:
        raise SyntaxErr(f"expected a value at offset {start}")
    if word in ("true", "TRUE", "True"):
        return True
    if word in ("false", "FALSE", "False"):
        return False
    if word in ("null", "none", "None", "NULL"):
        return None
    try:
        return int(word)
    except ValueError:
        pass
    try:
        return float(word)
    except ValueError:
        return word


# --------------------------------------------------------------------------- task config

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def normalize_task_cache(raw, task_name):
    if not isinstance(raw, dict):
        raise CacheError(f"cache of task {task_name!r} must be an object")
    known = ("enabled", "strategy", "location", "version", "ttl", "key")
    for k in raw:
        if k not in known:
            raise CacheError(f"unknown cache option {k!r} in task {task_name!r}")
    cfg = {"enabled": raw.get("enabled", False),
           "strategy": raw.get("strategy", "content"),
           "location": raw.get("location", DEFAULT_LOCATION)}
    if not isinstance(cfg["enabled"], bool):
        raise CacheError(f"cache.enabled must be a bool in task {task_name!r}")
    if cfg["strategy"] not in STRATEGIES:
        raise CacheError(f"invalid cache strategy {cfg['strategy']!r} in task {task_name!r}")
    if not isinstance(cfg["location"], str) or not cfg["location"]:
        raise CacheError(f"cache.location must be a non-empty string in task {task_name!r}")
    if "version" in raw:
        v = raw["version"]
        if isinstance(v, bool) or not isinstance(v, (str, int, float)):
            raise CacheError(f"cache.version must be a string in task {task_name!r}")
        cfg["version"] = str(v)
    if "ttl" in raw:
        ttl = raw["ttl"]
        if not isinstance(ttl, dict):
            raise CacheError(f"cache.ttl must be an object in task {task_name!r}")
        ttl = {k: v for k, v in ttl.items() if v is not None}
        for k, v in ttl.items():
            if k not in TTL_UNITS:
                raise CacheError(f"unknown ttl unit {k!r} in task {task_name!r}")
            if not _is_int(v) or v < 0:
                raise CacheError(f"ttl.{k} must be a non-negative int in task {task_name!r}")
        cfg["ttl"] = dict(ttl)
    if "key" in raw:
        key = raw["key"]
        if not isinstance(key, dict):
            raise CacheError(f"cache.key must be an object in task {task_name!r}")
        out = {}
        for k, v in key.items():
            if k not in ("include", "exclude"):
                raise CacheError(f"unknown cache.key option {k!r} in task {task_name!r}")
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise CacheError(f"cache.key.{k} must be a list of strings in task {task_name!r}")
            out[k] = list(v)
        cfg["key"] = out
    return cfg


def ttl_seconds(cfg):
    ttl = cfg.get("ttl")
    if not ttl:
        return None
    return sum(TTL_UNITS[k] * v for k, v in ttl.items())


def validate_task_cache(task, tasks_params):
    key = (task.cache or {}).get("key") or {}
    for k in ("include", "exclude"):
        for p in key.get(k, []):
            if p not in tasks_params:
                raise CacheError(f"cache.key.{k} references unknown parameter {p!r} in task {task.name!r}")


# --------------------------------------------------------------------------- global config

def load_global(cfg):
    sect = cfg.get("cache", {})
    if not isinstance(sect, dict):
        raise SyntaxErr("[cache] must be a table")
    enabled = sect.get("enabled", True)
    if not isinstance(enabled, bool):
        raise SyntaxErr("cache.enabled must be a boolean")
    location = sect.get("location")
    if location is not None and (not isinstance(location, str) or not location):
        raise SyntaxErr("cache.location must be a non-empty string")
    fr = sect.get("force_refresh", [])
    if not isinstance(fr, list) or not all(isinstance(x, str) for x in fr):
        raise SyntaxErr("cache.force_refresh must be a list of strings")
    return {"enabled": enabled, "location": location, "force_refresh": list(fr)}


# --------------------------------------------------------------------------- hashing / storage

def resolve_inputs(patterns, cwd):
    return [p if os.path.isabs(p) else os.path.normpath(os.path.join(cwd, p)) for p in patterns]


def _hash_file(path, h):
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)


def hash_inputs(resolved):
    h = hashlib.sha256()
    for pat in resolved:
        h.update(b"P:" + pat.encode() + b"\0")
        matches = sorted(glob.glob(pat, recursive=True)) if glob.has_magic(pat) else [pat]
        for m in matches:
            files = []
            if os.path.isdir(m):
                for root, dirs, names in os.walk(m):
                    dirs.sort()
                    for n in sorted(names):
                        files.append(os.path.join(root, n))
            else:
                files.append(m)
            for f in files:
                h.update(b"F:" + f.encode() + b"\0")
                try:
                    _hash_file(f, h)
                except OSError:
                    h.update(b"<missing>")
                h.update(b"\0")
    return h.hexdigest()


def key_params(params, cfg):
    key = cfg.get("key") or {}
    sel = dict(params)
    if "include" in key:
        sel = {k: v for k, v in sel.items() if k in key["include"]}
    for k in key.get("exclude", []):
        sel.pop(k, None)
    return sel


def compute_key(task, params, cfg, resolved_inputs, output_field):
    """Return (base_key, entry_key).

    base_key identifies the task invocation (task, params, run block, output,
    version); it does NOT depend on the cache strategy, so a CachedTask variant
    that only changes strategy/ttl shares cache entries with the base task.
    entry_key additionally covers the content of the inputs."""
    data = {"task": task.name, "params": key_params(params, cfg), "run": task.run,
            "output": output_field, "version": cfg.get("version")}
    base = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
    inputs = hash_inputs(resolved_inputs or [])
    entry = hashlib.sha256((base + ":" + inputs).encode()).hexdigest()
    return base, entry


class Store:
    def __init__(self, root):
        self.root = root

    def _ensure(self):
        try:
            os.makedirs(self.root, exist_ok=True)
        except OSError as exc:
            raise CacheError(f"cannot create cache directory {self.root!r}: {exc}")
        if not os.path.isdir(self.root):
            raise CacheError(f"cache location {self.root!r} is not a directory")

    def _pointer(self, base):
        return os.path.join(self.root, "latest-" + base)

    def lookup(self, base, key, cfg):
        """Return (meta, entry_key) or (None, None)."""
        self._ensure()
        if cfg["strategy"] != "content":
            try:
                with open(self._pointer(base)) as fh:
                    key = fh.read().strip()
            except OSError:
                return None, None
            if not key:
                return None, None
        entry = os.path.join(self.root, key)
        meta_path = os.path.join(entry, "meta.json")
        if not os.path.isfile(meta_path):
            return None, None
        try:
            with open(meta_path) as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            return None, None
        if cfg["strategy"] == "stale":
            ttl = ttl_seconds(cfg)
            if ttl is not None and time.time() - meta.get("created", 0) > ttl:
                return None, None
        return meta, key

    def restore_files(self, key, dest):
        src = os.path.join(self.root, key, "files")
        if not os.path.isdir(src):
            return
        try:
            shutil.copytree(src, dest, dirs_exist_ok=True)
        except OSError as exc:
            raise CacheError(f"cannot restore cached files: {exc}")

    def save(self, base, key, meta, out_dir):
        self._ensure()
        entry = os.path.join(self.root, key)
        tmp = entry + ".tmp"
        try:
            if os.path.exists(tmp):
                shutil.rmtree(tmp)
            os.makedirs(tmp)
            if out_dir is not None and os.path.isdir(out_dir):
                root_real = os.path.realpath(self.root)

                def ignore(d, names):
                    return [n for n in names
                            if os.path.realpath(os.path.join(d, n)) == root_real]
                shutil.copytree(out_dir, os.path.join(tmp, "files"), ignore=ignore, symlinks=True)
            meta = dict(meta, created=time.time())
            with open(os.path.join(tmp, "meta.json"), "w") as fh:
                json.dump(meta, fh)
            if os.path.exists(entry):
                shutil.rmtree(entry)
            os.replace(tmp, entry)
            ptmp = self._pointer(base) + ".tmp"
            with open(ptmp, "w") as fh:
                fh.write(key)
            os.replace(ptmp, self._pointer(base))
        except OSError as exc:
            raise CacheError(f"cannot write cache entry: {exc}")


def apply_overrides(raw, overrides, task_name):
    """Merge CachedTask(...) overrides into a copy of a task's raw cache block.

    `overrides` is a list of (path tuple, value).  A dotted path sets a nested
    value; a non-dotted path replaces the whole option."""
    import copy
    cfg = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    for path, value in overrides:
        node = cfg
        for part in path[:-1]:
            nxt = node.get(part)
            if nxt is None:
                nxt = {}
                node[part] = nxt
            elif not isinstance(nxt, dict):
                raise CacheError(f"cache.{part} is not an object in CachedTask of {task_name!r}")
            node = nxt
        node[path[-1]] = copy.deepcopy(value)
    return normalize_task_cache(cfg, task_name)
