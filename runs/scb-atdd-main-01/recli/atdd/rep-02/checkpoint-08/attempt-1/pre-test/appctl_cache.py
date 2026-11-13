"""Filesystem cache for appctl."""

import hashlib
import os
import re
import time

from appctl_output import OUT

DEFAULT_TTL = 15552000          # 180 days
DEFAULT_MAX_SIZE = 314572800    # 300 MB

_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def cache_dir():
    d = os.environ.get("APPCTL_CACHE_DIR")
    if d:
        return d
    import appctl_config
    return os.path.join(appctl_config.root_dir(), ".cache")


class FileCache:
    def __init__(self, root=None, ttl=DEFAULT_TTL, max_size=DEFAULT_MAX_SIZE):
        self.root = root or cache_dir()
        self.ttl = ttl
        self.max_size = max_size
        self.enabled = self._ensure_dir()

    def _ensure_dir(self):
        if os.path.isdir(self.root):
            return os.access(self.root, os.W_OK)
        try:
            os.makedirs(self.root)
        except OSError as e:
            OUT.warning("Failed to create directory '%s': %s."
                        % (self.root, e.strerror or e))
            return False
        return True

    @staticmethod
    def sanitize(key):
        key = str(key)
        parts = []
        for seg in re.split(r"[\\/]+", key):
            seg = _SAFE_RE.sub("-", seg).strip("-")
            if seg in ("", ".", ".."):
                continue
            parts.append(seg[:100])
        safe = "-".join(parts) or "key"
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
        return "%s-%s" % (safe[:120], digest)

    def filename(self, key):
        return os.path.join(self.root, self.sanitize(key))

    def has(self, key, ttl=None):
        if not self.enabled:
            return False
        path = self.filename(key)
        if not os.path.isfile(path):
            return False
        ttl = self.ttl if ttl is None else ttl
        if ttl > 0 and os.path.getmtime(path) + ttl < time.time():
            try:
                os.remove(path)
            except OSError:
                pass
            return False
        return path

    def read(self, key, ttl=None):
        path = self.has(key, ttl)
        if not path:
            return False
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except OSError:
            return False

    def write(self, key, contents):
        if not self.enabled:
            return False
        path = self.filename(key)
        if isinstance(contents, str):
            contents = contents.encode("utf-8")
        try:
            with open(path, "wb") as fh:
                fh.write(contents)
            now = time.time()
            os.utime(path, (now, now))
        except OSError:
            return False
        return path

    def remove(self, key):
        if not self.enabled:
            return False
        try:
            os.remove(self.filename(key))
            return True
        except OSError:
            return False

    def _entries(self):
        out = []
        for dirpath, _, files in os.walk(self.root):
            for name in files:
                p = os.path.join(dirpath, name)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                out.append((st.st_mtime, p, st.st_size))
        return out

    def clean(self):
        """Remove expired entries, then evict oldest until under max size."""
        if not self.enabled:
            return 0
        removed = 0
        now = time.time()
        kept = []
        for mtime, path, size in self._entries():
            if self.ttl > 0 and mtime + self.ttl < now:
                try:
                    os.remove(path)
                    removed += 1
                except OSError:
                    pass
            else:
                kept.append((mtime, path, size))
        total = sum(s for _, _, s in kept)
        if total > self.max_size:
            # LRU-oriented: oldest mtime first, ties broken by path.
            for mtime, path, size in sorted(kept):
                if total <= self.max_size:
                    break
                try:
                    os.remove(path)
                    removed += 1
                    total -= size
                except OSError:
                    pass
        return removed
