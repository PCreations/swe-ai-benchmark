"""Task result caching."""
import glob
import hashlib
import json
import os
import shutil
import time

from .errors import CacheError, SyntaxErr
from .lexer import tokenize

STRATEGIES = ("content", "stale", "always")
TTL_UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
CACHE_KEYS = ("enabled", "strategy", "location", "version", "ttl", "key")
DEFAULT_LOCATION = ".pipe-cache"


# ---------------------------------------------------------------- parsing
class _ValParser:
    """Parses a `key: value` config block (values: scalars, lists, blocks)."""

    def __init__(self, text, line):
        self.toks = tokenize(text, line)
        self.i = 0

    @property
    def cur(self):
        return self.toks[self.i]

    def adv(self):
        t = self.toks[self.i]
        if t.kind != "EOF":
            self.i += 1
        return t

    def is_op(self, op):
        return self.cur.kind == "OP" and self.cur.value == op

    def err(self, msg):
        t = self.cur
        got = "end of block" if t.kind == "EOF" else repr(t.value)
        raise SyntaxErr("%s at line %d, got %s" % (msg, t.line, got))

    def skip_seps(self):
        while self.is_op(",") or self.is_op(";"):
            self.adv()

    def parse_mapping(self, closer=None):
        out = {}
        while True:
            self.skip_seps()
            if closer is None and self.cur.kind == "EOF":
                return out
            if closer is not None and self.is_op(closer):
                self.adv()
                return out
            t = self.cur
            if t.kind not in ("IDENT", "STR"):
                self.err("expected key")
            self.adv()
            if t.value in out:
                raise SyntaxErr("duplicate key '%s' at line %d" % (t.value, t.line))
            if not (self.is_op(":") or self.is_op("=")):
                self.err("expected ':'")
            self.adv()
            out[t.value] = self.parse_value()

    def parse_value(self):
        t = self.cur
        if self.is_op("{"):
            self.adv()
            return self.parse_mapping("}")
        if self.is_op("["):
            self.adv()
            items = []
            while True:
                self.skip_seps()
                if self.is_op("]"):
                    self.adv()
                    return items
                items.append(self.parse_value())
        if self.is_op("-"):
            self.adv()
            if self.cur.kind != "NUM":
                self.err("expected number")
            return -self.adv().value
        if t.kind in ("NUM", "STR"):
            self.adv()
            return t.value
        if t.kind == "IDENT":
            self.adv()
            if t.value in ("TRUE", "true", "True"):
                return True
            if t.value in ("FALSE", "false", "False"):
                return False
            if t.value in ("null", "none", "None", "NULL"):
                return None
            return t.value
        if t.kind in ("REF", "ENV"):
            self.adv()
            return ("$" + "{%s}" % t.value) if t.kind == "REF" else "$" + t.value
        self.err("expected value")


def parse_cache_block(text, line):
    return _ValParser(text, line).parse_mapping()


def parse_inputs(text, line):
    """text is the content between [ and ]."""
    try:
        return _parse_inputs_strict(text, line)
    except SyntaxErr:
        return _parse_inputs_bare(text, line)


def _parse_inputs_bare(text, line):
    """Lenient parsing: items are separated by ',' / ';' / newlines and may be
    unquoted paths such as ${params.module}.o"""
    items = []
    buf = []
    i, n = 0, len(text)
    quoted = False

    def flush():
        item = "".join(buf).strip()
        buf.clear()
        if item or quoted:
            items.append(item)

    while i < n:
        c = text[i]
        if c in "\"'":
            j = i + 1
            sub = []
            while j < n and text[j] != c:
                if text[j] == "\\" and j + 1 < n:
                    sub.append(text[j + 1])
                    j += 2
                    continue
                sub.append(text[j])
                j += 1
            if j >= n:
                raise SyntaxErr("unterminated string in inputs at line %d" % line)
            buf.append("".join(sub))
            quoted = True
            i = j + 1
            continue
        if text.startswith("//", i) or (c == "#" and (i == 0 or text[i - 1].isspace())):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("${", i):
            j = text.find("}", i)
            if j < 0:
                raise SyntaxErr("unterminated ${ in inputs at line %d" % line)
            buf.append(text[i:j + 1])
            i = j + 1
            continue
        if c in ",;\n":
            flush()
            quoted = False
            i += 1
            continue
        buf.append(c)
        i += 1
    flush()
    return items


def _parse_inputs_strict(text, line):
    p = _ValParser("[" + text + "]", line)
    val = p.parse_value()
    if not p.cur.kind == "EOF":
        p.err("unexpected trailing input")
    out = []
    for v in val:
        if not isinstance(v, str):
            raise SyntaxErr("inputs must be a list of strings (line %d)" % line)
        out.append(v)
    return out


# ---------------------------------------------------------------- validation
def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def normalize_cache(task, raw, location_override=None):
    """Validate a task's raw cache block; return normalized config dict."""
    name = task.name
    if not isinstance(raw, dict):
        raise CacheError("cache config of task '%s' must be a block" % name)
    for k in raw:
        if k not in CACHE_KEYS:
            raise CacheError("unknown cache option '%s' in task '%s'" % (k, name))
    cfg = {}
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise CacheError("cache.enabled of task '%s' must be a boolean" % name)
    cfg["enabled"] = enabled
    strategy = raw.get("strategy", "content")
    if not isinstance(strategy, str) or strategy not in STRATEGIES:
        raise CacheError("invalid cache strategy %r in task '%s'" % (strategy, name))
    cfg["strategy"] = strategy
    location = raw.get("location", DEFAULT_LOCATION)
    if not isinstance(location, str) or not location.strip():
        raise CacheError("cache.location of task '%s' must be a non-empty string" % name)
    if location_override is not None:
        location = location_override
    cfg["location"] = location
    if "version" in raw:
        v = raw["version"]
        if v is not None and not isinstance(v, (str, int, float)) or isinstance(v, bool):
            raise CacheError("cache.version of task '%s' must be a string" % name)
        cfg["version"] = None if v is None else str(v)
    if "ttl" in raw:
        ttl = raw["ttl"]
        if not isinstance(ttl, dict):
            raise CacheError("cache.ttl of task '%s' must be a block" % name)
        for k, v in ttl.items():
            if k not in TTL_UNITS:
                raise CacheError("unknown ttl unit '%s' in task '%s'" % (k, name))
            if v is not None and (not _is_int(v) or v < 0):
                raise CacheError("ttl.%s of task '%s' must be a non-negative integer" % (k, name))
        cfg["ttl"] = dict(ttl)
    if strategy == "stale":
        ttl = cfg.get("ttl") or {}
        if not any(v is not None for v in ttl.values()):
            raise CacheError("stale cache strategy of task '%s' requires a ttl" % name)
    if "key" in raw:
        key = raw["key"]
        if not isinstance(key, dict):
            raise CacheError("cache.key of task '%s' must be a block" % name)
        pnames = [p[0] for p in task.params]
        out = {}
        for k, v in key.items():
            if k not in ("include", "exclude"):
                raise CacheError("unknown cache.key option '%s' in task '%s'" % (k, name))
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise CacheError("cache.key.%s of task '%s' must be a list of parameter names" % (k, name))
            for x in v:
                if x not in pnames:
                    raise CacheError("cache.key.%s of task '%s' references unknown parameter '%s'" % (k, name, x))
            out[k] = list(v)
        cfg["key"] = out
    return cfg


def merge_overrides(task, overrides, where=None):
    """Apply CachedTask(...) overrides [(path, value)] on top of the task's
    raw cache block. Returns a new raw dict."""
    import copy
    name = task.name
    raw = copy.deepcopy(task.cache) if isinstance(task.cache, dict) else {}
    for path, value in overrides:
        dotted = ".".join(path)
        if path[0] not in CACHE_KEYS:
            raise CacheError("unknown cache option '%s' in CachedTask for task '%s'" % (dotted, name))
        cur = raw
        for p in path[:-1]:
            nxt = cur.get(p)
            if nxt is None:
                nxt = {}
                cur[p] = nxt
            elif not isinstance(nxt, dict):
                raise CacheError("cannot set '%s' in CachedTask for task '%s': '%s' is not a block"
                                 % (dotted, name, p))
            cur = nxt
        cur[path[-1]] = copy.deepcopy(value)
    return raw


def ttl_seconds(cfg):
    ttl = cfg.get("ttl") or {}
    total = 0
    for k, v in ttl.items():
        if v is not None:
            total += v * TTL_UNITS[k]
    return total


# ---------------------------------------------------------------- hashing
def _hash_path(h, path):
    if os.path.isdir(path):
        for root, dirs, files in os.walk(path):
            dirs.sort()
            for f in sorted(files):
                fp = os.path.join(root, f)
                h.update(("F:" + os.path.relpath(fp, path) + "\0").encode())
                _hash_file(h, fp)
    elif os.path.isfile(path):
        _hash_file(h, path)
    else:
        h.update(b"<missing>")


def _hash_file(h, path):
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
    except OSError:
        h.update(b"<unreadable>")


def expand_inputs(patterns):
    """Return sorted list of (pattern, [matched paths])."""
    out = []
    for pat in patterns:
        if glob.has_magic(pat):
            matches = sorted(glob.glob(pat, recursive=True))
        else:
            matches = [pat]
        out.append((pat, matches))
    return out


def compute_key(task, cfg, params, inputs):
    params_used = dict(params)
    key = cfg.get("key") or {}
    if "include" in key:
        params_used = {k: v for k, v in params_used.items() if k in key["include"]}
    if "exclude" in key:
        params_used = {k: v for k, v in params_used.items() if k not in key["exclude"]}
    h = hashlib.sha256()
    h.update(json.dumps({
        "task": task.name,
        "run": task.run,
        "output": task.output,
        "params": params_used,
        "version": cfg.get("version"),
        "inputs": inputs or [],
    }, sort_keys=True, default=str).encode())
    if cfg["strategy"] == "content" and inputs:
        for pat, matches in expand_inputs(inputs):
            h.update(("P:" + pat + "\0").encode())
            for m in matches:
                h.update(("M:" + m + "\0").encode())
                _hash_path(h, m)
    return h.hexdigest()


# ---------------------------------------------------------------- store
class CacheStore:
    def __init__(self, root):
        self.root = root

    def entry_dir(self, task_name, key):
        return os.path.join(self.root, task_name, key)

    def lookup(self, task_name, key, cfg):
        d = self.entry_dir(task_name, key)
        meta_path = os.path.join(d, "meta.json")
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(meta, dict):
            return None
        if cfg["strategy"] == "stale":
            created = meta.get("created", 0)
            if time.time() - created > ttl_seconds(cfg):
                return None
        return meta

    def restore_files(self, task_name, key, dest):
        src = os.path.join(self.entry_dir(task_name, key), "files")
        if not os.path.isdir(src) or dest is None:
            return
        try:
            os.makedirs(dest, exist_ok=True)
            shutil.copytree(src, dest, symlinks=True, dirs_exist_ok=True)
        except (OSError, shutil.Error) as e:
            raise CacheError("cannot restore cached files for task '%s': %s" % (task_name, e))

    def store(self, task_name, key, meta, files_dir):
        d = self.entry_dir(task_name, key)
        tmp = d + ".tmp%d" % os.getpid()
        try:
            if os.path.exists(tmp):
                shutil.rmtree(tmp)
            os.makedirs(tmp)
            if files_dir is not None and os.path.isdir(files_dir):
                root_real = os.path.realpath(self.root)

                def ignore(path, names):
                    return [n for n in names
                            if os.path.realpath(os.path.join(path, n)) == root_real]
                shutil.copytree(files_dir, os.path.join(tmp, "files"), symlinks=True, ignore=ignore)
            meta = dict(meta)
            meta["created"] = time.time()
            with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f)
            if os.path.exists(d):
                shutil.rmtree(d)
            os.rename(tmp, d)
        except (OSError, shutil.Error) as e:
            shutil.rmtree(tmp, ignore_errors=True)
            raise CacheError("cannot write cache for task '%s': %s" % (task_name, e))
