"""Task result cache: configuration normalisation, key computation and storage."""
import glob
import hashlib
import json
import os
import shutil
import time
import uuid


class CacheError(Exception):
    pass


STRATEGIES = ("content", "stale", "always")
TTL_UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
KNOWN_KEYS = {"enabled", "strategy", "location", "version", "ttl", "key"}
DEFAULT_LOCATION = ".pipe-cache"


def normalize_config(task_name, raw):
    """Validate a task's cache block and fill in defaults. Raises CacheError."""
    what = f"task '{task_name}' cache"
    if not isinstance(raw, dict):
        raise CacheError(f"{what}: must be a block")
    for k in raw:
        if k not in KNOWN_KEYS:
            raise CacheError(f"{what}: unknown setting '{k}'")
    cfg = dict(raw)
    enabled = cfg.get("enabled", False)
    if not isinstance(enabled, bool):
        raise CacheError(f"{what}: 'enabled' must be a bool")
    cfg["enabled"] = enabled
    strategy = cfg.get("strategy", "content")
    if strategy not in STRATEGIES:
        raise CacheError(f"{what}: unknown strategy {strategy!r}")
    cfg["strategy"] = strategy
    if "location" in cfg and (not isinstance(cfg["location"], str) or not cfg["location"]):
        raise CacheError(f"{what}: 'location' must be a non-empty string")
    if "version" in cfg:
        v = cfg["version"]
        if isinstance(v, bool) or not isinstance(v, (str, int, float)):
            raise CacheError(f"{what}: 'version' must be a string")
        cfg["version"] = str(v)
    if "ttl" in cfg:
        ttl = cfg["ttl"]
        if not isinstance(ttl, dict):
            raise CacheError(f"{what}: 'ttl' must be a block")
        for k, v in ttl.items():
            if k not in TTL_UNITS:
                raise CacheError(f"{what}: unknown ttl unit '{k}'")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                raise CacheError(f"{what}: ttl '{k}' must be a non-negative number")
    if "key" in cfg:
        key = cfg["key"]
        if not isinstance(key, dict):
            raise CacheError(f"{what}: 'key' must be a block")
        for k, v in key.items():
            if k not in ("include", "exclude"):
                raise CacheError(f"{what}: unknown key setting '{k}'")
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise CacheError(f"{what}: key '{k}' must be a list of parameter names")
    return cfg


def apply_overrides(raw, overrides):
    """Return a copy of the raw cache block with CachedTask(...) overrides applied.

    `a.b=v` sets a nested key (merging with the base block); `a={...}` replaces `a`.
    """
    cfg = json.loads(json.dumps(raw or {}))
    for path, value in overrides:
        cur = cfg
        for i, part in enumerate(path[:-1]):
            nxt = cur.get(part)
            if not isinstance(nxt, dict):
                if nxt is not None:
                    raise CacheError(f"cannot set '{'.'.join(path)}': '{'.'.join(path[:i + 1])}' is not a block")
                nxt = cur[part] = {}
            cur = nxt
        cur[path[-1]] = json.loads(json.dumps(value))
    return cfg


def ttl_seconds(cfg):
    ttl = cfg.get("ttl")
    if not ttl:
        return None
    return sum(v * TTL_UNITS[k] for k, v in ttl.items())


def key_params(cfg, params):
    key = cfg.get("key") or {}
    include = key.get("include")
    exclude = set(key.get("exclude") or [])
    out = {}
    for name, v in params.items():
        if include is not None and name not in include:
            continue
        if name in exclude:
            continue
        out[name] = v
    return out


def _hash_file(h, path):
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)


def hash_inputs(patterns):
    """Hash the contents of all files matched by the (absolute) glob patterns."""
    h = hashlib.sha256()
    for pat in patterns:
        h.update(b"\0pattern\0" + pat.encode())
        matches = sorted(glob.glob(pat, recursive=True))
        if not matches:
            h.update(b"\0missing\0")
        for m in matches:
            try:
                if os.path.isdir(m):
                    for root, dirs, files in os.walk(m):
                        dirs.sort()
                        for fn in sorted(files):
                            p = os.path.join(root, fn)
                            h.update(b"\0file\0" + os.path.relpath(p, m).encode() + b"\0")
                            _hash_file(h, p)
                else:
                    h.update(b"\0file\0" + m.encode() + b"\0")
                    _hash_file(h, m)
            except OSError as e:
                h.update(b"\0unreadable\0" + str(e).encode())
    return h.hexdigest()


def compute_key(task, cfg, params, input_paths, script):
    material = {
        "task": task.name,
        "params": key_params(cfg, params),
        "version": cfg.get("version"),
        "script": script,
        "inputs": input_paths,
    }
    if cfg["strategy"] == "content":
        material["content"] = hash_inputs(input_paths or [])
    blob = json.dumps(material, sort_keys=True, default=str).encode()
    return hashlib.sha256(blob).hexdigest()


class CacheStore:
    """On-disk cache store rooted at a directory."""

    def __init__(self, location):
        self.location = location
        self._ready = False

    def _ensure(self):
        if self._ready:
            return
        try:
            os.makedirs(self.location, exist_ok=True)
        except OSError as e:
            raise CacheError(f"cannot create cache location '{self.location}': {e}")
        if not os.path.isdir(self.location) or not os.access(self.location, os.W_OK | os.X_OK):
            raise CacheError(f"cache location '{self.location}' is not a writable directory")
        self._ready = True

    def _entry(self, key):
        return os.path.join(self.location, key)

    def lookup(self, key, ttl=None):
        """Return the stored metadata for key, or None if missing / expired."""
        self._ensure()
        meta_path = os.path.join(self._entry(key), "meta.json")
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return None
        if ttl is not None and time.time() - meta.get("created", 0) > ttl:
            return None
        return meta

    def store(self, key, meta, output_dir):
        self._ensure()
        final = self._entry(key)
        tmp = os.path.join(self.location, f".tmp-{key}-{uuid.uuid4().hex}")
        try:
            os.makedirs(tmp)
            if output_dir is not None and os.path.isdir(output_dir):
                shutil.copytree(output_dir, os.path.join(tmp, "output"), symlinks=True)
                meta = dict(meta, has_output=True)
            meta = dict(meta, created=time.time())
            with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f)
            if os.path.exists(final):
                shutil.rmtree(final, ignore_errors=True)
            os.replace(tmp, final)
        except OSError as e:
            shutil.rmtree(tmp, ignore_errors=True)
            raise CacheError(f"cannot write cache entry: {e}")

    def restore_output(self, key, output_dir):
        src = os.path.join(self._entry(key), "output")
        if output_dir is None or not os.path.isdir(src):
            return
        try:
            os.makedirs(output_dir, exist_ok=True)
            shutil.copytree(src, output_dir, symlinks=True, dirs_exist_ok=True)
        except OSError as e:
            raise CacheError(f"cannot restore cached output: {e}")
