"""Redis backends for hmock and the `redisDo` template function.

Two backends are available (selected with HM_REDIS_TYPE):

* ``memory`` (default): an embedded, thread-safe, in-memory store that
  implements the subset of Redis commands supported by hmock.
* ``redis``: a minimal RESP client talking to an external server at
  HM_REDIS_URL (default ``redis://redis:6379``).
"""
import fnmatch
import os
import socket
import threading
import urllib.parse

import gotemplate
from gotemplate import _strval


class RedisError(Exception):
    pass


WRONGTYPE = "WRONGTYPE Operation against a key holding the wrong kind of value"


def _int_arg(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise RedisError("ERR value is not an integer or out of range")


def _arity(args, n, name, exact=False):
    if len(args) < n or (exact and len(args) != n):
        raise RedisError("ERR wrong number of arguments for '%s' command" % name.lower())


class MemoryRedis:
    """In-memory Redis-compatible store (strings, lists and hashes)."""

    def __init__(self):
        self._data = {}
        self._lock = threading.Lock()

    def do(self, *args):
        if not args:
            raise RedisError("ERR empty command")
        cmd = str(args[0]).upper()
        rest = [str(a) for a in args[1:]]
        fn = getattr(self, "_cmd_" + cmd, None)
        if fn is None:
            raise RedisError("ERR unknown command '%s'" % args[0])
        with self._lock:
            return fn(rest)

    # helpers
    def _get_typed(self, key, typ):
        v = self._data.get(key)
        if v is not None and not isinstance(v, typ):
            raise RedisError(WRONGTYPE)
        return v

    def _cleanup(self, key):
        v = self._data.get(key)
        if isinstance(v, (list, dict)) and not v:
            del self._data[key]

    # strings
    def _cmd_SET(self, a):
        _arity(a, 2, "SET")
        self._data[a[0]] = a[1]
        return "OK"

    def _cmd_GET(self, a):
        _arity(a, 1, "GET", exact=True)
        return self._get_typed(a[0], str)

    # lists
    def _push(self, a, name, left):
        _arity(a, 2, name)
        lst = self._get_typed(a[0], list)
        if lst is None:
            lst = self._data[a[0]] = []
        for v in a[1:]:
            if left:
                lst.insert(0, v)
            else:
                lst.append(v)
        return len(lst)

    def _cmd_RPUSH(self, a):
        return self._push(a, "RPUSH", False)

    def _cmd_LPUSH(self, a):
        return self._push(a, "LPUSH", True)

    def _cmd_LRANGE(self, a):
        _arity(a, 3, "LRANGE", exact=True)
        lst = self._get_typed(a[0], list) or []
        start, stop = _int_arg(a[1]), _int_arg(a[2])
        n = len(lst)
        if start < 0:
            start = max(n + start, 0)
        if stop < 0:
            stop = n + stop
        if start > stop or start >= n:
            return []
        return list(lst[start:min(stop, n - 1) + 1])

    def _pop(self, a, name, left):
        if len(a) not in (1, 2):
            _arity(a, 99, name)
        lst = self._get_typed(a[0], list)
        if len(a) == 2:
            count = _int_arg(a[1])
            if count < 0:
                raise RedisError("ERR value is out of range, must be positive")
            if not lst:
                return None
            out = []
            for _ in range(min(count, len(lst))):
                out.append(lst.pop(0) if left else lst.pop())
            self._cleanup(a[0])
            return out
        if not lst:
            return None
        v = lst.pop(0) if left else lst.pop()
        self._cleanup(a[0])
        return v

    def _cmd_LPOP(self, a):
        return self._pop(a, "LPOP", True)

    def _cmd_RPOP(self, a):
        return self._pop(a, "RPOP", False)

    # hashes
    def _cmd_HSET(self, a):
        if len(a) < 3 or (len(a) - 1) % 2:
            raise RedisError("ERR wrong number of arguments for 'hset' command")
        h = self._get_typed(a[0], dict)
        if h is None:
            h = self._data[a[0]] = {}
        added = 0
        for i in range(1, len(a), 2):
            if a[i] not in h:
                added += 1
            h[a[i]] = a[i + 1]
        return added

    def _cmd_HGET(self, a):
        _arity(a, 2, "HGET", exact=True)
        h = self._get_typed(a[0], dict) or {}
        return h.get(a[1])

    def _cmd_HGETALL(self, a):
        _arity(a, 1, "HGETALL", exact=True)
        h = self._get_typed(a[0], dict) or {}
        out = []
        for k, v in h.items():
            out.extend((k, v))
        return out

    def _cmd_HDEL(self, a):
        _arity(a, 2, "HDEL")
        h = self._get_typed(a[0], dict)
        if not h:
            return 0
        n = 0
        for f in a[1:]:
            if f in h:
                del h[f]
                n += 1
        self._cleanup(a[0])
        return n

    # keys
    def _cmd_DEL(self, a):
        _arity(a, 1, "DEL")
        n = 0
        for k in a:
            if k in self._data:
                del self._data[k]
                n += 1
        return n

    def _cmd_EXISTS(self, a):
        _arity(a, 1, "EXISTS")
        return sum(1 for k in a if k in self._data)

    def _cmd_KEYS(self, a):
        _arity(a, 1, "KEYS", exact=True)
        return sorted(k for k in self._data if fnmatch.fnmatchcase(k, a[0]))


class RespRedis:
    """Tiny RESP2 client for an external Redis server."""

    def __init__(self, url, timeout=5.0):
        u = urllib.parse.urlsplit(url if "://" in url else "redis://" + url)
        self.host = u.hostname or "localhost"
        self.port = u.port or 6379
        self.password = urllib.parse.unquote(u.password) if u.password else None
        self.username = urllib.parse.unquote(u.username) if u.username else None
        path = (u.path or "").strip("/")
        self.db = int(path) if path.isdigit() else 0
        self.timeout = timeout
        self._sock = None
        self._file = None
        self._lock = threading.Lock()

    def _connect(self):
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self._sock = s
        self._file = s.makefile("rb")
        if self.password:
            if self.username:
                self._roundtrip(["AUTH", self.username, self.password])
            else:
                self._roundtrip(["AUTH", self.password])
        if self.db:
            self._roundtrip(["SELECT", str(self.db)])

    def _close(self):
        for o in (self._file, self._sock):
            try:
                if o is not None:
                    o.close()
            except OSError:
                pass
        self._sock = self._file = None

    def _roundtrip(self, args):
        parts = [b"*%d\r\n" % len(args)]
        for a in args:
            b = a.encode("utf-8") if isinstance(a, str) else bytes(a)
            parts.append(b"$%d\r\n%s\r\n" % (len(b), b))
        self._sock.sendall(b"".join(parts))
        return self._read()

    def _read(self):
        line = self._file.readline()
        if not line:
            raise ConnectionError("connection closed by redis server")
        kind, rest = line[:1], line[1:].rstrip(b"\r\n")
        if kind == b"+":
            return rest.decode("utf-8", "replace")
        if kind == b"-":
            raise RedisError(rest.decode("utf-8", "replace"))
        if kind == b":":
            return int(rest)
        if kind == b"$":
            n = int(rest)
            if n < 0:
                return None
            data = self._file.read(n + 2)
            return data[:n].decode("utf-8", "replace")
        if kind == b"*":
            n = int(rest)
            if n < 0:
                return None
            return [self._read() for _ in range(n)]
        raise RedisError("protocol error: unexpected reply %r" % line)

    def do(self, *args):
        args = [str(a) for a in args]
        with self._lock:
            for attempt in (0, 1):
                try:
                    if self._sock is None:
                        self._connect()
                    return self._roundtrip(args)
                except RedisError:
                    raise
                except (OSError, ConnectionError, ValueError):
                    self._close()
                    if attempt:
                        raise


_backend = None
_backend_lock = threading.Lock()


def configure(kind=None, url=None):
    """(Re)create the backend from explicit values or the environment."""
    global _backend
    kind = (kind if kind is not None else os.environ.get("HM_REDIS_TYPE", "")).strip().lower()
    url = url if url is not None else os.environ.get("HM_REDIS_URL", "")
    if not url or not url.strip():
        url = "redis://redis:6379"
    if kind == "redis":
        _backend = RespRedis(url.strip())
    else:
        _backend = MemoryRedis()
    return _backend


def backend():
    global _backend
    if _backend is None:
        with _backend_lock:
            if _backend is None:
                configure()
    return _backend


def _fmt(v):
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if isinstance(v, (list, tuple)):
        return ";;".join(_fmt(x) for x in v)
    return str(v)


_logger = None


def set_logger(fn):
    global _logger
    _logger = fn


INTERNAL_PREFIX = "__hmock_internal:"


def redis_do(*args):
    """Template function: run a Redis command; arrays are joined with ';;'."""
    if not args:
        return ""
    sargs = [_strval(a) for a in args]
    for a in sargs[1:]:
        if a.startswith(INTERNAL_PREFIX):
            if _logger is not None:
                _logger("error", "redisDo blocked: reserved keyspace",
                        command=" ".join(sargs))
            raise gotemplate.TemplateError(
                "redisDo: key %r is in the reserved keyspace %s*" % (a, INTERNAL_PREFIX))
    try:
        return _fmt(backend().do(*sargs))
    except Exception as e:  # errors never break rendering
        if _logger is not None:
            _logger("error", "redisDo failed", command=" ".join(sargs), error=str(e))
        return ""


gotemplate.BUILTINS["redisDo"] = redis_do
