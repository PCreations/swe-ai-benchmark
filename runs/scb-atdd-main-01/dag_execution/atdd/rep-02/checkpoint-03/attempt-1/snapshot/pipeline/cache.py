"""Task result caching."""
import glob
import hashlib
import json
import os
import shutil
import time

from .errors import InvalidPipe, CacheError

STRATEGIES = ("content", "stale", "always")
TTL_UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
CACHE_KEYS = ("enabled", "strategy", "location", "version", "ttl", "key")
DEFAULT_LOCATION = ".pipe-cache"


def normalize_cache(task):
    """Validate a task's raw cache block; return a normalized dict."""
    raw = task.cache
    if raw is None:
        return None
    name = task.name
    for k in raw:
        if k not in CACHE_KEYS:
            raise InvalidPipe(f"unknown cache option {k!r} in task {name!r}")
    cfg = {}
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise InvalidPipe(f"cache.enabled of task {name!r} must be a bool")
    cfg["enabled"] = enabled
    strategy = raw.get("strategy", "content")
    if strategy not in STRATEGIES:
        raise InvalidPipe(f"invalid cache strategy {strategy!r} in task {name!r}")
    cfg["strategy"] = strategy
    location = raw.get("location", DEFAULT_LOCATION)
    if not isinstance(location, str) or not location:
        raise InvalidPipe(f"cache.location of task {name!r} must be a string")
    cfg["location"] = location
    version = raw.get("version")
    if version is not None:
        if isinstance(version, bool) or not isinstance(version, (str, int, float)):
            raise InvalidPipe(f"cache.version of task {name!r} must be a string")
        version = str(version)
    cfg["version"] = version
    ttl = raw.get("ttl")
    if ttl is not None:
        if not isinstance(ttl, dict):
            raise InvalidPipe(f"cache.ttl of task {name!r} must be a block")
        for k, v in ttl.items():
            if k not in TTL_UNITS:
                raise InvalidPipe(f"unknown ttl unit {k!r} in task {name!r}")
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise InvalidPipe(f"ttl {k!r} of task {name!r} must be a non-negative int")
    cfg["ttl"] = ttl
    key = raw.get("key")
    if key is not None:
        if not isinstance(key, dict):
            raise InvalidPipe(f"cache.key of task {name!r} must be a block")
        pnames = set(task.param_names())
        for k, v in key.items():
            if k not in ("include", "exclude"):
                raise InvalidPipe(f"unknown cache.key option {k!r} in task {name!r}")
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise InvalidPipe(f"cache.key.{k} of task {name!r} must be a list of strings")
            for x in v:
                if x not in pnames:
                    raise InvalidPipe(
                        f"cache.key.{k} of task {name!r} references unknown parameter {x!r}")
    cfg["key"] = key
    return cfg


def ttl_seconds(ttl):
    if not ttl:
        return None
    vals = [(k, v) for k, v in ttl.items() if v is not None]
    if not vals:
        return None
    return sum(TTL_UNITS[k] * v for k, v in vals)


def key_params(params, key_cfg):
    if not key_cfg:
        return dict(params)
    out = dict(params)
    if "include" in key_cfg:
        inc = set(key_cfg["include"])
        out = {k: v for k, v in out.items() if k in inc}
    if "exclude" in key_cfg:
        exc = set(key_cfg["exclude"])
        out = {k: v for k, v in out.items() if k not in exc}
    return out


def expand_inputs(patterns, workspace, skip_dirs=()):
    """Resolve input patterns (globs allowed) to a sorted list of files."""
    files = set()
    skip = [os.path.realpath(d) for d in skip_dirs]

    def skipped(p):
        rp = os.path.realpath(p)
        return any(rp == d or rp.startswith(d + os.sep) for d in skip)

    for pat in patterns:
        full = pat if os.path.isabs(pat) else os.path.join(workspace, pat)
        matches = glob.glob(full, recursive=True) if glob.has_magic(full) else (
            [full] if os.path.exists(full) else [])
        for m in matches:
            if skipped(m):
                continue
            if os.path.isdir(m):
                for root, dirs, fnames in os.walk(m):
                    dirs[:] = sorted(d for d in dirs
                                     if not skipped(os.path.join(root, d)))
                    for f in fnames:
                        files.add(os.path.normpath(os.path.join(root, f)))
            else:
                files.add(os.path.normpath(m))
    return sorted(files)


def hash_inputs(patterns, workspace, skip_dirs=()):
    h = hashlib.sha256()
    for pat in patterns:
        h.update(b"P" + pat.encode() + b"\0")
    for f in expand_inputs(patterns, workspace, skip_dirs):
        h.update(b"F" + os.path.relpath(f, workspace).encode() + b"\0")
        try:
            with open(f, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
        except OSError:
            h.update(b"<unreadable>")
        h.update(b"\0")
    return h.hexdigest()


def task_signature(task):
    return {"run": task.run, "output": task.output, "inputs": task.inputs,
            "success": [s[0] for s in task.success]}


def compute_key(task, cfg, params, inputs, workspace, skip_dirs=()):
    data = {"task": task.name, "params": key_params(params, cfg.get("key")),
            "version": cfg.get("version"), "strategy": cfg["strategy"],
            "def": task_signature(task)}
    if cfg["strategy"] == "content" and inputs:
        data["inputs"] = hash_inputs(inputs, workspace, skip_dirs)
    blob = json.dumps(data, sort_keys=True, default=str).encode()
    return hashlib.sha256(blob).hexdigest()


class CacheStore:
    def __init__(self, location):
        self.location = location
        self.ready = False

    def ensure(self):
        if self.ready:
            return
        try:
            os.makedirs(self.location, exist_ok=True)
        except OSError as e:
            raise CacheError(f"cannot create cache directory {self.location!r}: {e}")
        if not os.path.isdir(self.location) or not os.access(self.location, os.W_OK):
            raise CacheError(f"cache directory {self.location!r} is not writable")
        self.ready = True

    def entry_dir(self, key):
        return os.path.join(self.location, key[:2], key)

    def lookup(self, key, cfg):
        """Return the cached entry dict or None."""
        self.ensure()
        meta_path = os.path.join(self.entry_dir(key), "meta.json")
        if not os.path.isfile(meta_path):
            return None
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            return None
        if cfg["strategy"] == "stale":
            ttl = ttl_seconds(cfg.get("ttl"))
            if ttl is not None and time.time() - meta.get("created", 0) > ttl:
                return None
        return meta

    def store(self, key, meta, out_abs, skip_dirs=()):
        self.ensure()
        edir = self.entry_dir(key)
        tmp = edir + f".tmp{os.getpid()}"
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(tmp, exist_ok=True)
            meta = dict(meta, created=time.time(), has_output=False)
            if out_abs and os.path.isdir(out_abs):
                skip = [os.path.realpath(d) for d in skip_dirs]

                def ignore(d, names):
                    return [n for n in names
                            if any(os.path.realpath(os.path.join(d, n)) == s for s in skip)]
                shutil.copytree(out_abs, os.path.join(tmp, "output"), symlinks=True,
                                ignore=ignore)
                meta["has_output"] = True
            with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f)
            shutil.rmtree(edir, ignore_errors=True)
            os.makedirs(os.path.dirname(edir), exist_ok=True)
            os.replace(tmp, edir)
        except OSError as e:
            shutil.rmtree(tmp, ignore_errors=True)
            raise CacheError(f"cannot write cache entry: {e}")

    def restore(self, key, meta, out_abs):
        if not out_abs or not meta.get("has_output"):
            return
        src = os.path.join(self.entry_dir(key), "output")
        if not os.path.isdir(src):
            return
        try:
            os.makedirs(out_abs, exist_ok=True)
            shutil.copytree(src, out_abs, symlinks=True, dirs_exist_ok=True)
        except (OSError, shutil.Error) as e:
            raise CacheError(f"cannot restore cached output: {e}")


def _override_value(node, env):
    from .validate import is_literal, eval_static
    if node[0] == "dict":
        out = {}
        for k, v in node[1]:
            if k in out:
                raise CacheError(f"duplicate key {k!r} in CachedTask block")
            out[k] = _override_value(v, env)
        return out
    if not is_literal(node):
        raise CacheError("CachedTask arguments must be literal values")
    try:
        return eval_static(node, env)
    except InvalidPipe as e:
        raise CacheError(f"invalid CachedTask argument: {e}")


def build_variant(base, vname, overrides, env):
    """Return a copy of task `base` whose raw cache block has the overrides applied.

    `ttl.hours=1` merges into the base's ttl block; `ttl={...}` replaces it.
    The variant's cache_cfg is normalized (CacheError when invalid)."""
    import copy
    raw = copy.deepcopy(base.cache) if base.cache is not None else {}
    for path, node in overrides:
        val = _override_value(node, env)
        cur = raw
        for part in path[:-1]:
            nxt = cur.get(part)
            if nxt is None:
                nxt = cur[part] = {}
            elif not isinstance(nxt, dict):
                raise CacheError(
                    f"CachedTask {vname!r}: {'.'.join(path)} does not refer to a block")
            cur = nxt
        cur[path[-1]] = val
    task = copy.copy(base)
    task.cache = raw
    try:
        task.cache_cfg = normalize_cache(task)
    except InvalidPipe as e:
        raise CacheError(f"invalid CachedTask {vname!r} for task {base.name!r}: {e}")
    return task
