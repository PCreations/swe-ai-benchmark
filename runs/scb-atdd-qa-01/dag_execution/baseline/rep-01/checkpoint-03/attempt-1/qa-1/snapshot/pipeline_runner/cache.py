"""Task result caching."""
import copy
import glob
import hashlib
import json
import os
import shutil
import time

from .errors import CacheError

STRATEGIES = ("content", "stale", "always")
CACHE_KEYS = ("enabled", "strategy", "location", "version", "ttl", "key")
TTL_UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
DEFAULT_LOCATION = ".pipe-cache"
FORMAT_VERSION = 1


def load_global_config(data):
    """Validate the ``[cache]`` section of the TOML config."""
    sec = data.get("cache")
    if sec is None:
        return {"enabled": True, "location": None, "force_refresh": []}
    if not isinstance(sec, dict):
        raise CacheError("config [cache] must be a table")
    enabled = sec.get("enabled", True)
    if not isinstance(enabled, bool):
        raise CacheError("config cache.enabled must be a bool")
    location = sec.get("location")
    if location is not None and (not isinstance(location, str) or not location):
        raise CacheError("config cache.location must be a non-empty string")
    fr = sec.get("force_refresh", [])
    if isinstance(fr, str):
        fr = [fr]
    if not isinstance(fr, list) or not all(isinstance(x, str) for x in fr):
        raise CacheError("config cache.force_refresh must be a list of task names")
    return {"enabled": enabled, "location": location, "force_refresh": list(fr)}


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def normalize_task_cache(task, raw=None):
    """Validate the task's cache block; return the normalized dict."""
    if raw is None:
        raw = task.cache
    name = task.name
    if not isinstance(raw, dict):
        raise CacheError("task %r: cache must be a block" % name)
    for k in raw:
        if k not in CACHE_KEYS:
            raise CacheError("task %r: unknown cache option %r" % (name, k))
    cfg = {"enabled": False, "strategy": "content", "location": DEFAULT_LOCATION,
           "version": None, "ttl": None, "key": None}
    enabled = raw.get("enabled", False)
    if isinstance(enabled, str) and enabled.lower() in ("true", "false"):
        enabled = enabled.lower() == "true"
    if not isinstance(enabled, bool):
        raise CacheError("task %r: cache.enabled must be a bool" % name)
    cfg["enabled"] = enabled
    strategy = raw.get("strategy", "content")
    if not isinstance(strategy, str) or strategy not in STRATEGIES:
        raise CacheError("task %r: invalid cache strategy %r" % (name, strategy))
    cfg["strategy"] = strategy
    if "location" in raw:
        loc = raw["location"]
        if not isinstance(loc, str) or not loc:
            raise CacheError("task %r: cache.location must be a non-empty string" % name)
        cfg["location"] = loc
    cfg["_location_set"] = "location" in raw
    if raw.get("version") is not None:
        v = raw["version"]
        if isinstance(v, (dict, list)):
            raise CacheError("task %r: cache.version must be a string" % name)
        cfg["version"] = str(v)
    ttl_seconds = None
    if raw.get("ttl") is not None:
        ttl = raw["ttl"]
        if not isinstance(ttl, dict):
            raise CacheError("task %r: cache.ttl must be a block" % name)
        total = 0
        seen = False
        for k, v in ttl.items():
            if k not in TTL_UNITS:
                raise CacheError("task %r: unknown ttl unit %r" % (name, k))
            if v is None:
                continue
            if not _is_int(v) or v < 0:
                raise CacheError("task %r: ttl.%s must be a non-negative int" % (name, k))
            total += v * TTL_UNITS[k]
            seen = True
        cfg["ttl"] = dict(ttl)
        if seen:
            ttl_seconds = total
    if strategy == "stale" and ttl_seconds is None:
        raise CacheError("task %r: stale cache strategy requires a ttl" % name)
    cfg["_ttl_seconds"] = ttl_seconds
    if raw.get("key") is not None:
        key = raw["key"]
        if not isinstance(key, dict):
            raise CacheError("task %r: cache.key must be a block" % name)
        out = {}
        for k, v in key.items():
            if k not in ("include", "exclude"):
                raise CacheError("task %r: unknown cache.key option %r" % (name, k))
            if v is None:
                continue
            if isinstance(v, str):
                v = [v]
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise CacheError("task %r: cache.key.%s must be a list of parameter names"
                                 % (name, k))
            for p in v:
                if task.param(p) is None:
                    raise CacheError("task %r: cache.key.%s references unknown parameter %r"
                                     % (name, k, p))
            out[k] = list(v)
        cfg["key"] = out
    return cfg


def merge_overrides(task, overrides, positional=0):
    """Apply CachedTask(...) overrides to a copy of the task's raw cache block.

    ``overrides`` is a list of (path, value) where path is a list of keys.
    """
    name = task.name
    if positional:
        raise CacheError("task %r: CachedTask() only accepts keyword arguments" % name)
    base = task.cache if task.cache is not None else {}
    if not isinstance(base, dict):
        raise CacheError("task %r: cache must be a block" % name)
    raw = copy.deepcopy(base)
    seen = set()
    for path, value in overrides:
        dotted = ".".join(path)
        if dotted in seen:
            raise CacheError("task %r: duplicate cache override %r" % (name, dotted))
        seen.add(dotted)
        if path[0] not in CACHE_KEYS:
            raise CacheError("task %r: unknown cache option %r" % (name, path[0]))
        cur = raw
        for k in path[:-1]:
            nxt = cur.get(k)
            if nxt is None:
                nxt = {}
                cur[k] = nxt
            elif not isinstance(nxt, dict):
                raise CacheError("task %r: cache option %r is not a block" % (name, k))
            cur = nxt
        cur[path[-1]] = copy.deepcopy(value)
    return raw


def public_config(cfg):
    return {k: v for k, v in cfg.items() if not k.startswith("_")}


def _hash_file(path, h):
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)


def expand_inputs(patterns, cwd):
    """Return sorted list of files matched by the input patterns."""
    files = set()
    for pat in patterns:
        full = pat if os.path.isabs(pat) else os.path.join(cwd, pat)
        for m in glob.glob(full, recursive=True):
            if os.path.isdir(m):
                for root, _dirs, names in os.walk(m):
                    for n in names:
                        files.add(os.path.normpath(os.path.join(root, n)))
            else:
                files.add(os.path.normpath(m))
    return sorted(files)


def compute_key(task, cfg, params, patterns, cwd, workspace):
    keys = compute_keys(task, cfg, params, patterns, cwd, workspace)
    return keys[1] if cfg["strategy"] == "content" else keys[0]


def compute_keys(task, cfg, params, patterns, cwd, workspace):
    """Return (input-independent key, input-content key).

    Results are stored under both keys so that a CachedTask() whose strategy
    differs from the base task's still shares cached results with it."""
    keyp = cfg.get("key") or {}
    names = [p.name for p in task.params]
    if "include" in keyp:
        names = [n for n in names if n in keyp["include"]]
    if "exclude" in keyp:
        names = [n for n in names if n not in keyp["exclude"]]
    material = {
        "format": FORMAT_VERSION,
        "task": task.name,
        "version": cfg.get("version"),
        "params": {n: params.get(n) for n in names},
        "run": task.run,
    }
    h = hashlib.sha256(json.dumps(material, sort_keys=True).encode("utf-8"))
    base_key = h.hexdigest()
    if True:
        h.update(b"\0inputs\0")
        for pat in patterns or []:
            h.update(pat.encode("utf-8") + b"\0")
        for f in expand_inputs(patterns or [], cwd):
            rel = os.path.relpath(f, cwd)
            h.update(b"file\0" + rel.encode("utf-8") + b"\0")
            try:
                fh = hashlib.sha256()
                _hash_file(f, fh)
                h.update(fh.digest())
            except OSError:
                h.update(b"unreadable")
    return base_key, h.hexdigest()


def snapshot(root, exclude):
    """Map relpath -> (mtime_ns, size) for files below ``root``."""
    out = {}
    if not os.path.isdir(root):
        return out
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs
                   if os.path.normpath(os.path.join(dirpath, d)) not in exclude]
        for n in names:
            p = os.path.join(dirpath, n)
            try:
                st = os.stat(p)
            except OSError:
                continue
            out[os.path.relpath(p, root)] = (st.st_mtime_ns, st.st_size)
    return out


class CacheStore:
    def __init__(self, location):
        self.location = location
        self.memory = {}

    def entry_dir(self, key):
        return os.path.join(self.location, key[:2], key)

    def lookup(self, key, cfg):
        entry = self.memory.get(key)
        if entry is None:
            meta = os.path.join(self.entry_dir(key), "meta.json")
            try:
                with open(meta, "r", encoding="utf-8") as fh:
                    entry = json.load(fh)
            except (OSError, ValueError):
                return None
            self.memory[key] = entry
        if cfg["strategy"] == "stale":
            ttl = cfg.get("_ttl_seconds")
            if ttl is not None and time.time() - entry.get("created", 0) > ttl:
                return None
        files_dir = os.path.join(self.entry_dir(key), "files")
        for rel in entry.get("files", []):
            if not os.path.isfile(os.path.join(files_dir, rel)):
                return None
        return entry

    def store(self, key, entry, cwd, files):
        d = self.entry_dir(key)
        tmp = d + ".tmp%d" % os.getpid()
        try:
            if os.path.isdir(tmp):
                shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(os.path.join(tmp, "files"), exist_ok=True)
            stored = []
            for rel in files:
                src = os.path.join(cwd, rel)
                dst = os.path.join(tmp, "files", rel)
                try:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src, dst)
                    stored.append(rel)
                except OSError:
                    continue
            entry = dict(entry, files=stored, created=time.time())
            with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as fh:
                json.dump(entry, fh)
            if os.path.isdir(d):
                shutil.rmtree(d, ignore_errors=True)
            os.replace(tmp, d)
        except OSError as e:
            shutil.rmtree(tmp, ignore_errors=True)
            raise CacheError("cannot write cache entry in %r: %s"
                             % (self.location, e.strerror or e))
        self.memory[key] = entry
        return entry

    def restore(self, key, entry, cwd, overwrite=True):
        files_dir = os.path.join(self.entry_dir(key), "files")
        for rel in entry.get("files", []):
            src = os.path.join(files_dir, rel)
            dst = os.path.join(cwd, rel)
            if not overwrite and os.path.exists(dst):
                continue
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
            except OSError as e:
                raise CacheError("cannot restore cached file %r: %s"
                                 % (rel, e.strerror or e))
