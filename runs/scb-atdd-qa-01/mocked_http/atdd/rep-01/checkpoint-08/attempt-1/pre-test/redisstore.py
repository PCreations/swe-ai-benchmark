"""Redis backends for hmock: an embedded in-memory store and a minimal
RESP client for an external Redis server."""
import fnmatch
import json
import os
import socket
import threading
from urllib.parse import urlsplit, unquote

SUPPORTED = {"SET", "GET", "RPUSH", "LPUSH", "LRANGE", "LPOP", "RPOP", "HSET", "HGET",
             "HGETALL", "HDEL", "DEL", "EXISTS", "KEYS"}

DELIM = ";;"


class RedisError(Exception):
    pass


def _s(v):
    from gotemplate import to_str
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return to_str(v)


def _int(v):
    try:
        return int(_s(v).strip())
    except ValueError:
        raise RedisError("value is not an integer or out of range")


WRONGTYPE = "WRONGTYPE Operation against a key holding the wrong kind of value"


MUTATING = {"SET", "RPUSH", "LPUSH", "LPOP", "RPOP", "HSET", "HDEL", "DEL"}


class MemoryRedis:
    """Embedded store.  Keys of the internal keyspace (persisted mocks) are
    saved to ``persist_path`` (when set) so they survive process restarts."""

    def __init__(self, persist_path=None):
        self.data = {}
        self.lock = threading.Lock()
        self.persist_path = persist_path
        self._load()

    def _paths(self):
        p = self.persist_path
        if not p:
            return []
        return [p] if isinstance(p, str) else [x for x in p if x]

    def _load(self):
        # Every copy is written together; prefer the most recent one.
        def mtime(path):
            try:
                return os.stat(path).st_mtime_ns
            except OSError:
                return -1
        for path in sorted(self._paths(), key=mtime, reverse=True):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(saved, dict):
                continue
            for k, v in saved.items():
                if is_internal(k) and isinstance(v, (str, list, dict)):
                    self.data[k] = v
            return

    def _save(self):
        paths = self._paths()
        if not paths:
            return
        snap = {k: v for k, v in self.data.items() if is_internal(k)}
        for path in paths:
            tmp = "%s.%d.tmp" % (path, os.getpid())
            try:
                parent = os.path.dirname(path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(snap, f)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
            except OSError:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def rebind(self, persist_path, carry=False):
        """Switch the persisted keyspace to another file.

        With carry=False the internal keys are replaced by the content of the
        new file; with carry=True the current internal keys are kept and
        written to the new file."""
        with self.lock:
            if persist_path == self.persist_path:
                return
            self.persist_path = persist_path
            if carry:
                self._save()
                return
            for k in [k for k in self.data if is_internal(k)]:
                del self.data[k]
            self._load()

    def _typed(self, key, typ):
        v = self.data.get(key)
        if v is not None and not isinstance(v, typ):
            raise RedisError(WRONGTYPE)
        return v

    def do(self, cmd, *args):
        cmd = cmd.upper()
        with self.lock:
            res = getattr(self, "_" + cmd.lower())(*args)
            if cmd in MUTATING and any(is_internal(a) for a in args):
                self._save()
            return res

    def _need(self, args, n, name, exact=True):
        if (exact and len(args) != n) or (not exact and len(args) < n):
            raise RedisError("wrong number of arguments for '%s' command" % name.lower())

    def _set(self, *a):
        self._need(a, 2, "SET", exact=False)
        self.data[a[0]] = a[1]
        return "OK"

    def _get(self, *a):
        self._need(a, 1, "GET")
        return self._typed(a[0], str)

    def _push(self, a, name, left):
        self._need(a, 2, name, exact=False)
        lst = self._typed(a[0], list)
        if lst is None:
            lst = self.data[a[0]] = []
        for v in a[1:]:
            if left:
                lst.insert(0, v)
            else:
                lst.append(v)
        return len(lst)

    def _rpush(self, *a):
        return self._push(a, "RPUSH", False)

    def _lpush(self, *a):
        return self._push(a, "LPUSH", True)

    def _lrange(self, *a):
        self._need(a, 3, "LRANGE")
        lst = self._typed(a[0], list) or []
        n = len(lst)
        start, stop = _int(a[1]), _int(a[2])
        if start < 0:
            start = max(0, n + start)
        if stop < 0:
            stop = n + stop
        if start > stop or start >= n:
            return []
        return list(lst[start:stop + 1])

    def _pop(self, a, name, left):
        self._need(a, 1, name)
        lst = self._typed(a[0], list)
        if not lst:
            return None
        v = lst.pop(0 if left else -1)
        if not lst:
            del self.data[a[0]]
        return v

    def _lpop(self, *a):
        return self._pop(a, "LPOP", True)

    def _rpop(self, *a):
        return self._pop(a, "RPOP", False)

    def _hset(self, *a):
        if len(a) < 3 or (len(a) - 1) % 2:
            raise RedisError("wrong number of arguments for 'hset' command")
        h = self._typed(a[0], dict)
        if h is None:
            h = self.data[a[0]] = {}
        added = 0
        for i in range(1, len(a), 2):
            if a[i] not in h:
                added += 1
            h[a[i]] = a[i + 1]
        return added

    def _hget(self, *a):
        self._need(a, 2, "HGET")
        h = self._typed(a[0], dict) or {}
        return h.get(a[1])

    def _hgetall(self, *a):
        self._need(a, 1, "HGETALL")
        h = self._typed(a[0], dict) or {}
        out = []
        for k, v in h.items():
            out += [k, v]
        return out

    def _hdel(self, *a):
        self._need(a, 2, "HDEL", exact=False)
        h = self._typed(a[0], dict)
        if not h:
            return 0
        n = 0
        for f in a[1:]:
            if f in h:
                del h[f]
                n += 1
        if not h:
            del self.data[a[0]]
        return n

    def _del(self, *a):
        self._need(a, 1, "DEL", exact=False)
        n = 0
        for k in a:
            if k in self.data:
                del self.data[k]
                n += 1
        return n

    def _exists(self, *a):
        self._need(a, 1, "EXISTS", exact=False)
        return sum(1 for k in a if k in self.data)

    def _keys(self, *a):
        self._need(a, 1, "KEYS")
        return sorted(k for k in self.data if fnmatch.fnmatchcase(k, a[0]))


class ExternalRedis:
    """Minimal RESP2 client (one connection, serialized by a lock)."""

    def __init__(self, url):
        parts = urlsplit(url)
        self.host = parts.hostname or "localhost"
        self.port = parts.port or 6379
        self.password = unquote(parts.password) if parts.password else None
        self.username = unquote(parts.username) if parts.username else None
        path = (parts.path or "").strip("/")
        self.db = int(path) if path.isdigit() else 0
        self.lock = threading.Lock()
        self.sock = None
        self.buf = b""

    def _connect(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=5)
        self.buf = b""
        if self.password is not None:
            if self.username:
                self._roundtrip(["AUTH", self.username, self.password])
            else:
                self._roundtrip(["AUTH", self.password])
        if self.db:
            self._roundtrip(["SELECT", str(self.db)])

    def _readline(self):
        while b"\r\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("redis connection closed")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\r\n", 1)
        return line

    def _readn(self, n):
        while len(self.buf) < n + 2:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("redis connection closed")
            self.buf += chunk
        data, self.buf = self.buf[:n], self.buf[n + 2:]
        return data

    def _read(self):
        line = self._readline()
        t, rest = line[:1], line[1:]
        if t == b"+":
            return rest.decode("utf-8", "replace")
        if t == b"-":
            raise RedisError(rest.decode("utf-8", "replace"))
        if t == b":":
            return int(rest)
        if t == b"$":
            n = int(rest)
            if n < 0:
                return None
            return self._readn(n).decode("utf-8", "replace")
        if t == b"*":
            n = int(rest)
            if n < 0:
                return None
            return [self._read() for _ in range(n)]
        raise RedisError("protocol error")

    def _roundtrip(self, parts):
        out = b"*%d\r\n" % len(parts)
        for p in parts:
            b = p.encode("utf-8")
            out += b"$%d\r\n%s\r\n" % (len(b), b)
        self.sock.sendall(out)
        return self._read()

    def do(self, cmd, *args):
        parts = [cmd.upper()] + list(args)
        with self.lock:
            for attempt in (0, 1):
                try:
                    if self.sock is None:
                        self._connect()
                    return self._roundtrip(parts)
                except RedisError:
                    raise
                except (OSError, ConnectionError, ValueError) as e:
                    try:
                        if self.sock:
                            self.sock.close()
                    except OSError:
                        pass
                    self.sock = None
                    if attempt:
                        raise RedisError("redis connection error: %s" % e)


def format_result(v):
    if v is None:
        return ""
    if isinstance(v, list):
        return DELIM.join(format_result(x) for x in v)
    return _s(v)


def make_backend(kind, url, persist_path=None):
    kind = (kind or "memory").strip().lower()
    if kind == "redis":
        return ExternalRedis(url)
    return MemoryRedis(persist_path)


INTERNAL_PREFIX = "__hmock_internal:"


def is_internal(key):
    return isinstance(key, str) and key.startswith(INTERNAL_PREFIX)


def make_redis_do(backend):
    def redisDo(cmd, *args):
        name = _s(cmd).strip().upper()
        if name not in SUPPORTED:
            raise RedisError("unsupported redis command %s" % name)
        sargs = [_s(a) for a in args]
        for a in sargs:
            if is_internal(a):
                raise RedisError("access to reserved redis keyspace %s* is not allowed"
                                 % INTERNAL_PREFIX)
        res = backend.do(name, *sargs)
        if name == "KEYS" and isinstance(res, list):
            res = [k for k in res if not is_internal(_s(k))]
        return format_result(res)
    return redisDo
