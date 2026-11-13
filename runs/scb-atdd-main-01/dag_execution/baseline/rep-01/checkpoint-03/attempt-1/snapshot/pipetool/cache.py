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
DEFAULT_LOCATION = ".pipe-cache"
TTL_UNITS = (("seconds", 1), ("minutes", 60), ("hours", 3600), ("days", 86400))
CACHE_KEYS = ("enabled", "strategy", "location", "version", "ttl", "key")


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _str_list(v, what):
    if v is None:
        return None
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise CacheError("%s must be a list of parameter names" % what)
    return v


def merge_cache_override(base_raw, overrides, where):
    """Apply CachedTask(...) keyword overrides onto a raw cache block.

    `overrides` is a list of (dotted_key, value).  A plain key replaces the
    whole setting; a dotted key updates only the nested setting.
    """
    if base_raw is not None and not isinstance(base_raw, dict):
        raise CacheError("%s: cache must be a block" % where)
    raw = copy.deepcopy(base_raw) if base_raw is not None else {}
    for key, value in overrides:
        parts = key.split(".")
        if parts[0] not in CACHE_KEYS:
            raise CacheError("%s: unknown cache setting %r" % (where, key))
        node = raw
        for i, part in enumerate(parts[:-1]):
            nxt = node.get(part)
            if nxt is None:
                nxt = {}
                node[part] = nxt
            elif not isinstance(nxt, dict):
                raise CacheError("%s: cache setting %r is not a block"
                                 % (where, ".".join(parts[:i + 1])))
            node = nxt
        node[parts[-1]] = copy.deepcopy(value)
    return raw


def normalize_task_cache(task, global_location=None, raw=None, where=None):
    """Validate a task's cache block and return its normalized form."""
    if raw is None:
        raw = task.cache_raw
    if raw is None:
        return None
    if where is None:
        where = "task %r" % task.name
    if not isinstance(raw, dict):
        raise CacheError("%s: cache must be a block" % where)
    for k in raw:
        if k not in CACHE_KEYS:
            raise CacheError("%s: unknown cache setting %r" % (where, k))
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise CacheError("%s: cache.enabled must be a bool" % where)
    strategy = raw.get("strategy", "content")
    if not isinstance(strategy, str) or strategy not in STRATEGIES:
        raise CacheError("%s: invalid cache strategy %r" % (where, strategy))
    location = raw.get("location")
    if location is None:
        location = global_location if global_location is not None else DEFAULT_LOCATION
    if not isinstance(location, str) or not location:
        raise CacheError("%s: cache.location must be a non-empty string" % where)
    version = raw.get("version")
    if version is not None:
        if isinstance(version, bool) or not isinstance(version, (str, int, float)):
            raise CacheError("%s: cache.version must be a string" % where)
        version = str(version)

    ttl = raw.get("ttl")
    if ttl is not None:
        if not isinstance(ttl, dict):
            raise CacheError("%s: cache.ttl must be a block" % where)
        units = dict(TTL_UNITS)
        for k, v in ttl.items():
            if k not in units:
                raise CacheError("%s: unknown ttl unit %r" % (where, k))
            if v is None:
                continue
            if not _is_int(v) or v < 0:
                raise CacheError("%s: ttl.%s must be a non-negative int" % (where, k))
        ttl = {k: ttl.get(k) for k, _ in TTL_UNITS}
        if all(v is None for v in ttl.values()):
            ttl = None
    if strategy == "stale" and ttl is None:
        raise CacheError("%s: stale cache strategy requires a ttl" % where)

    key = raw.get("key")
    include = exclude = None
    if key is not None:
        if not isinstance(key, dict):
            raise CacheError("%s: cache.key must be a block" % where)
        for k in key:
            if k not in ("include", "exclude"):
                raise CacheError("%s: unknown cache.key setting %r" % (where, k))
        include = _str_list(key.get("include"), "%s: cache.key.include" % where)
        exclude = _str_list(key.get("exclude"), "%s: cache.key.exclude" % where)
        pnames = {p.name for p in task.params}
        for n in (include or []) + (exclude or []):
            if n not in pnames:
                raise CacheError("%s: cache key references unknown parameter %r" % (where, n))

    return {
        "enabled": enabled,
        "strategy": strategy,
        "location": location,
        "version": version,
        "ttl": ttl,
        "key": {"include": include, "exclude": exclude},
    }


def ttl_seconds(ttl):
    if not ttl:
        return None
    return sum((ttl.get(k) or 0) * m for k, m in TTL_UNITS)


def _hash_file(path, h):
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
    except OSError:
        h.update(b"\0unreadable")


def expand_inputs(patterns):
    """Expand glob patterns (absolute) into a sorted list of files."""
    files = set()
    for pat in patterns:
        if glob.has_magic(pat):
            matches = glob.glob(pat, recursive=True)
        else:
            matches = [pat] if os.path.exists(pat) else []
        for m in matches:
            if os.path.isdir(m):
                for root, dirs, fnames in os.walk(m):
                    dirs.sort()
                    for fn in fnames:
                        files.add(os.path.join(root, fn))
            else:
                files.add(m)
    return sorted(files)


def compute_key(task, params, cfg, inputs):
    inc = cfg["key"]["include"]
    exc = cfg["key"]["exclude"] or []
    kp = {k: v for k, v in params.items()
          if (inc is None or k in inc) and k not in exc}
    data = {
        "task": task.name,
        "params": kp,
        "run": task.run,
        "version": cfg["version"],
        "inputs": list(inputs or []),
    }
    h = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode("utf-8"))
    if cfg["strategy"] == "content" and inputs:
        for pat in inputs:
            h.update(b"\0pattern:" + pat.encode("utf-8"))
        for fp in expand_inputs(inputs):
            h.update(b"\0file:" + fp.encode("utf-8") + b"\0")
            _hash_file(fp, h)
    return h.hexdigest()


class CacheStore:
    def __init__(self, root):
        self.root = root

    def _entry(self, key):
        return os.path.join(self.root, key[:2], key)

    def lookup(self, key, cfg):
        d = self._entry(key)
        meta_path = os.path.join(d, "meta.json")
        if not os.path.isfile(meta_path):
            return None
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            return None
        if cfg["strategy"] != "always":
            ttl = ttl_seconds(cfg["ttl"])
            if ttl is not None and time.time() - meta.get("created", 0) > ttl:
                return None
        return meta

    def restore(self, key, dest):
        src = os.path.join(self._entry(key), "files")
        if dest is None or not os.path.isdir(src):
            return
        try:
            os.makedirs(dest, exist_ok=True)
            _copy_tree(src, dest, ())
        except OSError as e:
            raise CacheError("cannot restore cached files: %s" % e)

    def store(self, key, meta, outdir, skip):
        d = self._entry(key)
        tmp = d + ".tmp%d" % os.getpid()
        try:
            if os.path.isdir(tmp):
                shutil.rmtree(tmp)
            os.makedirs(tmp)
            if outdir is not None and os.path.isdir(outdir):
                files = os.path.join(tmp, "files")
                os.makedirs(files)
                _copy_tree(outdir, files, skip)
            meta = dict(meta, created=time.time())
            with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f)
            if os.path.isdir(d):
                shutil.rmtree(d)
            os.replace(tmp, d)
        except OSError as e:
            shutil.rmtree(tmp, ignore_errors=True)
            raise CacheError("cannot write cache entry: %s" % e)


def _copy_tree(src, dst, skip):
    skip = {os.path.realpath(s) for s in skip}
    for name in os.listdir(src):
        s = os.path.join(src, name)
        rs = os.path.realpath(s)
        if rs in skip:
            continue
        t = os.path.join(dst, name)
        if os.path.islink(s):
            continue
        if os.path.isdir(s):
            os.makedirs(t, exist_ok=True)
            _copy_tree(s, t, skip)
        else:
            shutil.copy2(s, t)
