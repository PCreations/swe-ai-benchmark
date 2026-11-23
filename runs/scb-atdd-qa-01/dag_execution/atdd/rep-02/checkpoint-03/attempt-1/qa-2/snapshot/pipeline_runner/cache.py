"""Task result caching."""
import glob
import hashlib
import json
import os
import re
import shutil
import time

from .errors import CacheError, PipeSyntaxError

STRATEGIES = ("content", "stale", "always")
TTL_UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
CACHE_KEYS = {"enabled", "strategy", "location", "version", "ttl", "key"}
DEFAULT_LOCATION = ".pipe-cache"


# ---------------------------------------------------------------- mini value parser

_TOKEN = re.compile(r"""
    (?P<ws>\s+|//[^\n]*|\#[^\n]*)
  | (?P<str>"(?:[^"\\]|\\.)*"|'[^']*')
  | (?P<bare>(?:\$\{[^}\n]*\}|\$[A-Za-z_][A-Za-z0-9_]*|[A-Za-z0-9_\-./~+@%])+)
  | (?P<punct>[{}\[\]:,;=])
""", re.VERBOSE)


_NUM = re.compile(r"-?\d+(?:\.\d+)?")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_\-]*")


def _dyn(v):
    """True if v is a string still containing an interpolation."""
    return isinstance(v, str) and "$" in v


def _coerce(v):
    """Turn a (resolved) scalar string into bool/int/float when it looks like one."""
    if not isinstance(v, str):
        return v
    t = v.strip()
    if _NUM.fullmatch(t):
        return float(t) if "." in t else int(t)
    if t.lower() in ("true", "false"):
        return t.lower() == "true"
    return v


def _tokenize(text):
    toks = []
    i = 0
    while i < len(text):
        m = _TOKEN.match(text, i)
        if not m:
            raise PipeSyntaxError(f"unexpected character {text[i]!r} in value")
        i = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        val = m.group(kind)
        if kind == "bare":
            if _NUM.fullmatch(val):
                toks.append(("num", float(val) if "." in val else int(val)))
            elif _IDENT.fullmatch(val):
                toks.append(("ident", val))
            else:
                toks.append(("str", val))
            continue
        if kind == "str":
            body = val[1:-1]
            if val[0] == '"':
                body = re.sub(r"\\(.)", r"\1", body)
            toks.append(("str", body))
        elif kind == "num":
            toks.append(("num", float(val) if "." in val else int(val)))
        else:
            toks.append((kind, val))
    return toks


class _Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        if t[0] is None:
            raise PipeSyntaxError("unexpected end of value")
        self.i += 1
        return t

    def skip_seps(self):
        while self.peek() in (("punct", ","), ("punct", ";")):
            self.i += 1

    def obj_body(self, closing):
        out = {}
        while True:
            self.skip_seps()
            t = self.peek()
            if t == ("punct", closing) or (closing is None and t[0] is None):
                if closing:
                    self.i += 1
                return out
            kind, name = self.take()
            if kind not in ("ident", "str"):
                raise PipeSyntaxError(f"expected key, got {name!r}")
            k2, v2 = self.take()
            if (k2, v2) not in (("punct", ":"), ("punct", "=")):
                raise PipeSyntaxError(f"expected ':' after {name!r}")
            if name in out:
                raise PipeSyntaxError(f"duplicate key {name!r}")
            out[name] = self.value()

    def value(self):
        kind, v = self.take()
        if kind in ("str", "num"):
            return v
        if kind == "ident":
            low = v.lower()
            if low == "true":
                return True
            if low == "false":
                return False
            if low in ("null", "none"):
                return None
            return v
        if v == "{":
            return self.obj_body("}")
        if v == "[":
            items = []
            while True:
                self.skip_seps()
                if self.peek() == ("punct", "]"):
                    self.i += 1
                    return items
                items.append(self.value())
        raise PipeSyntaxError(f"unexpected {v!r} in value")


def parse_object(text):
    p = _Parser(_tokenize(text))
    return p.obj_body(None)


def parse_list(text):
    p = _Parser(_tokenize(text))
    v = p.value()
    if p.peek()[0] is not None or not isinstance(v, list):
        raise PipeSyntaxError("expected a list")
    return v


# ---------------------------------------------------------------- config

def normalize_config(raw, task_name):
    """Validate a task's cache block and fill defaults."""
    where = f"cache config of task {task_name!r}"
    unknown = set(raw) - CACHE_KEYS
    if unknown:
        raise CacheError(f"{where}: unknown option(s) {sorted(unknown)}")
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool) and not _dyn(enabled):
        raise CacheError(f"{where}: enabled must be a bool")
    strategy = raw.get("strategy", "content")
    if strategy not in STRATEGIES and not _dyn(strategy):
        raise CacheError(f"{where}: invalid strategy {strategy!r}")
    location = raw.get("location", None)
    if location is not None and (not isinstance(location, str) or not location):
        raise CacheError(f"{where}: location must be a non-empty string")
    version = raw.get("version", None)
    if version is not None:
        if isinstance(version, bool) or not isinstance(version, (str, int, float)):
            raise CacheError(f"{where}: version must be a string")
        version = str(version)
    ttl = raw.get("ttl", None)
    if ttl is not None:
        if not isinstance(ttl, dict):
            raise CacheError(f"{where}: ttl must be a table")
        bad = set(ttl) - set(TTL_UNITS)
        if bad:
            raise CacheError(f"{where}: unknown ttl unit(s) {sorted(bad)}")
        for u, v in ttl.items():
            if _dyn(v) and not re.search(r"\$\{|\$[A-Za-z_]", v):
                raise CacheError(f"{where}: ttl.{u} must be a non-negative int")
            if v is not None and not _dyn(v) and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
                raise CacheError(f"{where}: ttl.{u} must be a non-negative int")
    if strategy == "stale" and enabled is True and not any(v is not None for v in (ttl or {}).values()):
        raise CacheError(f"{where}: stale strategy requires a ttl")
    key = raw.get("key", None)
    if key is not None:
        if not isinstance(key, dict) or set(key) - {"include", "exclude"}:
            raise CacheError(f"{where}: key must have only include/exclude")
        for k in ("include", "exclude"):
            v = key.get(k)
            if v is not None and (not isinstance(v, list) or not all(isinstance(x, str) for x in v)):
                raise CacheError(f"{where}: key.{k} must be a list of strings")
    return {"enabled": enabled, "strategy": strategy, "location": location,
            "version": version, "ttl": ttl, "key": key}


def _copy(v):
    if isinstance(v, dict):
        return {k: _copy(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_copy(x) for x in v]
    return v


def apply_overrides(raw, overrides, task_name):
    """Merge `CachedTask(...)` overrides into a task's raw cache block and
    validate the result. `a.b=v` sets one nested value; `a=v` replaces `a`."""
    where = f"CachedTask override of task {task_name!r}"
    merged = _copy(raw or {})
    for path, value in overrides:
        node = merged
        for i, part in enumerate(path[:-1]):
            cur = node.get(part)
            if cur is None:
                cur = node[part] = {}
            elif not isinstance(cur, dict):
                raise CacheError(f"{where}: {'.'.join(path[:i + 1])} is not a table")
            node = cur
        node[path[-1]] = _copy(value)
    return normalize_config(merged, task_name)


def resolve_config(cfg, task_name, subst):
    """Interpolate `${...}` references in a normalized cache config for one call
    (subst maps a string to its interpolated form), then re-validate it."""
    def walk(v, coerce):
        if isinstance(v, dict):
            return {k: walk(x, coerce) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x, False) for x in v]
        if _dyn(v):
            v = subst(v)
            return _coerce(v) if coerce else v
        return v

    if not any(_dyn(x) for x in _flatten(cfg)):
        return cfg
    raw = {}
    for k, v in cfg.items():
        if v is None:
            continue
        raw[k] = walk(v, k in ("enabled", "ttl"))
    for k in ("enabled", "strategy"):
        if _dyn(raw.get(k)):
            raise CacheError(f"cache config of task {task_name!r}: unresolved value for {k}")
    return normalize_config(raw, task_name)


def _flatten(v):
    if isinstance(v, dict):
        for x in v.values():
            yield from _flatten(x)
    elif isinstance(v, list):
        for x in v:
            yield from _flatten(x)
    else:
        yield v


def ttl_seconds(ttl):
    return sum(TTL_UNITS[u] * v for u, v in (ttl or {}).items() if v is not None)


# ---------------------------------------------------------------- store

def _hash_path(h, path, rel):
    if os.path.isdir(path):
        h.update(f"D:{rel}\0".encode())
        for root, dirs, files in os.walk(path):
            dirs.sort()
            for f in sorted(files):
                full = os.path.join(root, f)
                _hash_path(h, full, os.path.relpath(full, path) + "@" + rel)
    elif os.path.isfile(path):
        h.update(f"F:{rel}\0".encode())
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                h.update(chunk)
        h.update(b"\0")
    else:
        h.update(f"M:{rel}\0".encode())


def hash_inputs(patterns):
    h = hashlib.sha256()
    for pat in patterns:
        h.update(f"P:{pat}\0".encode())
        if glob.has_magic(pat):
            for m in sorted(glob.glob(pat, recursive=True)):
                _hash_path(h, m, m)
        else:
            _hash_path(h, pat, pat)
    return h.hexdigest()


def compute_key(task, cfg, params, input_paths, include_inputs=None):
    """Cache key of one call. With include_inputs=False the key ignores the
    input contents: that strategy-independent entry is shared by every
    `CachedTask` variant of the task (its meta records the input hash)."""
    if include_inputs is None:
        include_inputs = cfg["strategy"] == "content"
    key_cfg = cfg.get("key") or {}
    include = key_cfg.get("include")
    exclude = set(key_cfg.get("exclude") or [])
    kparams = {k: v for k, v in params.items()
               if (include is None or k in include) and k not in exclude}
    data = {
        "task": task.name,
        "run": task.run,
        "output": task.output,
        "params": kparams,
        "version": cfg.get("version"),
    }
    if include_inputs:
        data["inputs"] = hash_inputs(input_paths)
    blob = json.dumps(data, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


class CacheStore:
    def __init__(self, root):
        self.root = root

    def _ensure(self):
        try:
            os.makedirs(self.root, exist_ok=True)
        except OSError as e:
            raise CacheError(f"cannot create cache directory {self.root!r}: {e}")
        if not os.path.isdir(self.root) or not os.access(self.root, os.W_OK):
            raise CacheError(f"cache directory {self.root!r} is not writable")

    def lookup(self, key, cfg):
        self._ensure()
        meta_path = os.path.join(self.root, key, "meta.json")
        if not os.path.isfile(meta_path):
            return None
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            return None
        if cfg["strategy"] == "stale":
            if time.time() - meta.get("created", 0) > ttl_seconds(cfg["ttl"]):
                return None
        return meta

    def restore(self, key, meta, out_path):
        if out_path is None or not meta.get("has_files"):
            return
        src = os.path.join(self.root, key, "files")
        try:
            os.makedirs(out_path, exist_ok=True)
            shutil.copytree(src, out_path, dirs_exist_ok=True, symlinks=True)
        except OSError as e:
            raise CacheError(f"cannot restore cached files: {e}")

    def save(self, key, meta, out_path):
        self._ensure()
        entry = os.path.join(self.root, key)
        tmp = entry + ".tmp"
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(tmp)
            meta = dict(meta, created=time.time(), has_files=False)
            if out_path is not None and os.path.isdir(out_path):
                root_real = os.path.realpath(self.root)
                ignore = None
                if root_real.startswith(os.path.realpath(out_path).rstrip(os.sep) + os.sep):
                    def ignore(d, names):
                        return [n for n in names
                                if os.path.realpath(os.path.join(d, n)) == root_real]
                shutil.copytree(out_path, os.path.join(tmp, "files"), symlinks=True,
                                ignore=ignore)
                meta["has_files"] = True
            with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f)
            shutil.rmtree(entry, ignore_errors=True)
            os.replace(tmp, entry)
        except OSError as e:
            raise CacheError(f"cannot write cache entry: {e}")
