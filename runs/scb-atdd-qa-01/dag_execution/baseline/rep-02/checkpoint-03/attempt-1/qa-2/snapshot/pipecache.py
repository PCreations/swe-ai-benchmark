"""Task result caching."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import time
import uuid

from pipelang import PipeError

DEFAULT_LOCATION = ".pipe-cache"
STRATEGIES = ("content", "stale", "always")
TTL_UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
CACHE_KEYS = ("enabled", "strategy", "location", "version", "ttl", "key")


def cache_error(msg):
    return PipeError("CACHE_ERROR", msg)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def normalize_task_cache(task, default_location, raw=None, use_task=True):
    """Validates task.cache and returns a normalized dict (or None if absent)."""
    if use_task:
        raw = task.cache
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise cache_error("cache of task %r must be a block" % task.name)
    for k in raw:
        if k not in CACHE_KEYS:
            raise cache_error("unknown cache option %r in task %r" % (k, task.name))
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise cache_error("cache.enabled of task %r must be a boolean" % task.name)
    strategy = raw.get("strategy", "content")
    if not isinstance(strategy, str) or strategy not in STRATEGIES:
        raise cache_error("invalid cache strategy %r in task %r" % (strategy, task.name))
    location = raw.get("location")
    explicit_location = location is not None
    if location is None:
        location = default_location
    if not isinstance(location, str) or not location.strip():
        raise cache_error("cache.location of task %r must be a non-empty string" % task.name)
    version = raw.get("version")
    if version is not None:
        if isinstance(version, bool) or not isinstance(version, (str, int, float)):
            raise cache_error("cache.version of task %r must be a string" % task.name)
        version = str(version)
    ttl = raw.get("ttl")
    ttl_seconds = None
    if ttl is not None:
        if not isinstance(ttl, dict):
            raise cache_error("cache.ttl of task %r must be a block" % task.name)
        total = 0
        any_set = False
        for k, v in ttl.items():
            if k not in TTL_UNITS:
                raise cache_error("unknown ttl unit %r in task %r" % (k, task.name))
            if v is None:
                continue
            if not _is_int(v) or v < 0:
                raise cache_error("ttl.%s of task %r must be a non-negative integer" % (k, task.name))
            any_set = True
            total += v * TTL_UNITS[k]
        if any_set:
            ttl_seconds = total
    if strategy == "stale" and ttl_seconds is None:
        raise cache_error("stale cache strategy of task %r requires a ttl" % task.name)
    key = raw.get("key")
    include = exclude = None
    if key is not None:
        if not isinstance(key, dict):
            raise cache_error("cache.key of task %r must be a block" % task.name)
        pnames = {p[0] for p in task.params}
        for k, v in key.items():
            if k not in ("include", "exclude"):
                raise cache_error("unknown cache.key option %r in task %r" % (k, task.name))
            if v is None:
                continue
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise cache_error("cache.key.%s of task %r must be a list of names" % (k, task.name))
            for x in v:
                if x not in pnames:
                    raise cache_error("cache.key.%s of task %r references unknown parameter %r"
                                      % (k, task.name, x))
        include = key.get("include")
        exclude = key.get("exclude")
    return {
        "enabled": enabled,
        "strategy": strategy,
        "location": location,
        "explicit_location": explicit_location,
        "version": version,
        "ttl": dict(ttl) if isinstance(ttl, dict) else None,
        "ttl_seconds": ttl_seconds,
        "key": {"include": include, "exclude": exclude} if key is not None else None,
    }


def apply_overrides(base, overrides, task_name):
    """Merges CachedTask(...) overrides (list of (path, value)) into a copy of base."""
    raw = copy.deepcopy(base) if isinstance(base, dict) else {}
    seen = set()
    for path, value in overrides:
        if path in seen:
            raise cache_error("duplicate CachedTask option %r for task %r"
                              % (".".join(path), task_name))
        seen.add(path)
        cur = raw
        for part in path[:-1]:
            nxt = cur.get(part)
            if nxt is None:
                nxt = cur[part] = {}
            elif not isinstance(nxt, dict):
                raise cache_error("cache option %r of task %r is not a block" % (part, task_name))
            cur = nxt
        cur[path[-1]] = copy.deepcopy(value)
    return raw


def public_config(cfg):
    return {k: cfg[k] for k in ("enabled", "strategy", "location", "version", "ttl", "key")}


def _hash_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _hash_path(path):
    if os.path.isfile(path):
        return "f:" + _hash_file(path)
    if os.path.isdir(path):
        h = hashlib.sha256()
        for root, dirs, files in os.walk(path):
            dirs.sort()
            for name in sorted(files):
                full = os.path.join(root, name)
                h.update(os.path.relpath(full, path).encode())
                h.update(_hash_file(full).encode())
        return "d:" + h.hexdigest()
    return "missing"


def compute_key(task, cfg, params, inputs, child_keys, strategy=None):
    if strategy is None:
        strategy = cfg["strategy"]
    sel = dict(params)
    key = cfg.get("key") or {}
    if key.get("include") is not None:
        sel = {k: v for k, v in sel.items() if k in key["include"]}
    if key.get("exclude") is not None:
        sel = {k: v for k, v in sel.items() if k not in key["exclude"]}
    material = {
        "task": task.name,
        "params": sel,
        "version": cfg.get("version"),
    }
    if strategy == "content":
        material["run"] = task.run
        material["output"] = task.output
        material["inputs"] = [[p, _hash_path(p)] for p in (inputs or [])]
        material["children"] = child_keys
    blob = json.dumps(material, sort_keys=True, default=str).encode()
    return hashlib.sha256(blob).hexdigest()


def storage_keys(task, cfg, params, inputs, child_keys):
    """Keys under which a fresh result is stored, so that the same task invoked
    with a different (e.g. CachedTask-overridden) strategy can reuse it."""
    keys = [compute_key(task, cfg, params, inputs, child_keys)]
    for strat in ("content", "stale"):
        k = compute_key(task, cfg, params, inputs, child_keys, strategy=strat)
        if k not in keys:
            keys.append(k)
    return keys


class CacheStore:
    def __init__(self, root):
        self.root = root

    def _dir(self, key):
        return os.path.join(self.root, key)

    def lookup(self, key, cfg):
        """Returns (entry or None, reason)."""
        d = self._dir(key)
        meta_path = os.path.join(d, "meta.json")
        if not os.path.isfile(meta_path):
            return None, "not_found"
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            return None, "corrupt"
        if not isinstance(meta, dict) or meta.get("key") != key:
            return None, "corrupt"
        if cfg["strategy"] == "stale":
            age = time.time() - float(meta.get("created", 0))
            if age >= cfg["ttl_seconds"]:
                return None, "stale"
        meta["_dir"] = d
        return meta, "hit"

    def store(self, key, meta, out_dir, exclude_dirs):
        try:
            os.makedirs(self.root, exist_ok=True)
            tmp = os.path.join(self.root, ".tmp-%s-%s" % (key, uuid.uuid4().hex))
            os.makedirs(tmp)
            files_dir = os.path.join(tmp, "files")
            os.makedirs(files_dir)
            files = []
            if out_dir is not None and os.path.isdir(out_dir):
                files = _copy_tree(out_dir, files_dir, exclude_dirs)
            meta = dict(meta)
            meta["key"] = key
            meta["created"] = time.time()
            meta["files"] = files
            with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f)
            final = self._dir(key)
            if os.path.isdir(final):
                shutil.rmtree(final, ignore_errors=True)
            os.replace(tmp, final)
        except OSError as e:
            raise cache_error("cannot write cache entry in %s: %s" % (self.root, e))

    def restore(self, entry, out_dir):
        if out_dir is None:
            return
        src = os.path.join(entry["_dir"], "files")
        if not os.path.isdir(src):
            return
        try:
            os.makedirs(out_dir, exist_ok=True)
            _copy_tree(src, out_dir, [])
        except OSError as e:
            raise cache_error("cannot restore cached outputs: %s" % e)


def _copy_tree(src, dst, exclude_dirs):
    excl = {os.path.realpath(x) for x in exclude_dirs}
    copied = []
    for root, dirs, files in os.walk(src):
        dirs[:] = sorted(d for d in dirs if os.path.realpath(os.path.join(root, d)) not in excl)
        rel = os.path.relpath(root, src)
        target_root = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(target_root, exist_ok=True)
        for name in sorted(files):
            s = os.path.join(root, name)
            t = os.path.join(target_root, name)
            if os.path.realpath(s) == os.path.realpath(t):
                continue
            shutil.copy2(s, t)
            copied.append(os.path.normpath(os.path.join(rel, name)))
    return copied
