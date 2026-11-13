"""Redis backends for hmock: embedded in-memory store and a minimal RESP client."""

import fnmatch
import socket
import threading
import urllib.parse


class RedisError(Exception):
    pass


WRONGTYPE = "WRONGTYPE Operation against a key holding the wrong kind of value"


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise RedisError("ERR value is not an integer or out of range")


def _range(lst, start, stop):
    n = len(lst)
    start, stop = _int(start), _int(stop)
    if start < 0:
        start = max(n + start, 0)
    if stop < 0:
        stop = n + stop
    if start > stop or start >= n:
        return []
    return lst[start:min(stop, n - 1) + 1]


class MemoryRedis:
    """Thread-safe in-memory implementation of a subset of Redis commands."""

    def __init__(self):
        self.data = {}
        self.lock = threading.Lock()

    def _get(self, key, typ):
        v = self.data.get(key)
        if v is not None and not isinstance(v, typ):
            raise RedisError(WRONGTYPE)
        return v

    def _nargs(self, args, n, name, exact=False, step=None):
        if len(args) < n or (exact and len(args) != n) or (step and (len(args) - n) % step):
            raise RedisError(f"ERR wrong number of arguments for '{name.lower()}' command")

    def do(self, cmd, *args):
        name = str(cmd).upper()
        args = [str(a) for a in args]
        fn = getattr(self, "_cmd_" + name, None)
        if fn is None:
            raise RedisError(f"ERR unknown command '{cmd}'")
        with self.lock:
            return fn(name, args)

    def _cmd_SET(self, name, a):  # noqa: N802
        self._nargs(a, 2, name)
        self.data[a[0]] = a[1]
        return "OK"

    def _cmd_GET(self, name, a):  # noqa: N802
        self._nargs(a, 1, name, exact=True)
        return self._get(a[0], str)

    def _push(self, name, a, left):
        self._nargs(a, 2, name)
        lst = self._get(a[0], list)
        if lst is None:
            lst = self.data[a[0]] = []
        for v in a[1:]:
            if left:
                lst.insert(0, v)
            else:
                lst.append(v)
        return len(lst)

    def _cmd_RPUSH(self, name, a):  # noqa: N802
        return self._push(name, a, False)

    def _cmd_LPUSH(self, name, a):  # noqa: N802
        return self._push(name, a, True)

    def _cmd_LRANGE(self, name, a):  # noqa: N802
        self._nargs(a, 3, name, exact=True)
        lst = self._get(a[0], list) or []
        return list(_range(lst, a[1], a[2]))

    def _pop(self, name, a, left):
        self._nargs(a, 1, name, exact=True)
        lst = self._get(a[0], list)
        if not lst:
            return None
        v = lst.pop(0) if left else lst.pop()
        if not lst:
            del self.data[a[0]]
        return v

    def _cmd_LPOP(self, name, a):  # noqa: N802
        return self._pop(name, a, True)

    def _cmd_RPOP(self, name, a):  # noqa: N802
        return self._pop(name, a, False)

    def _cmd_HSET(self, name, a):  # noqa: N802
        self._nargs(a, 3, name, step=2)
        h = self._get(a[0], dict)
        if h is None:
            h = self.data[a[0]] = {}
        added = 0
        for i in range(1, len(a), 2):
            if a[i] not in h:
                added += 1
            h[a[i]] = a[i + 1]
        return added

    def _cmd_HGET(self, name, a):  # noqa: N802
        self._nargs(a, 2, name, exact=True)
        h = self._get(a[0], dict) or {}
        return h.get(a[1])

    def _cmd_HGETALL(self, name, a):  # noqa: N802
        self._nargs(a, 1, name, exact=True)
        h = self._get(a[0], dict) or {}
        out = []
        for k, v in h.items():
            out.extend([k, v])
        return out

    def _cmd_HDEL(self, name, a):  # noqa: N802
        self._nargs(a, 2, name)
        h = self._get(a[0], dict)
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

    def _cmd_DEL(self, name, a):  # noqa: N802
        self._nargs(a, 1, name)
        n = 0
        for k in a:
            if k in self.data:
                del self.data[k]
                n += 1
        return n

    def _cmd_EXISTS(self, name, a):  # noqa: N802
        self._nargs(a, 1, name)
        return sum(1 for k in a if k in self.data)

    def _cmd_KEYS(self, name, a):  # noqa: N802
        self._nargs(a, 1, name, exact=True)
        return sorted(k for k in self.data if fnmatch.fnmatchcase(k, a[0]))


class RESPClient:
    """Minimal synchronous Redis client speaking RESP2 over TCP."""

    def __init__(self, url, timeout=5.0):
        u = urllib.parse.urlsplit(url if "://" in url else "redis://" + url)
        self.host = u.hostname or "localhost"
        self.port = u.port or 6379
        self.password = urllib.parse.unquote(u.password) if u.password else None
        self.username = urllib.parse.unquote(u.username) if u.username else None
        path = (u.path or "").strip("/")
        self.db = int(path) if path.isdigit() else 0
        self.timeout = timeout
        self.lock = threading.Lock()
        self.sock = None
        self.rf = None

    def _connect(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self.rf = self.sock.makefile("rb")
        if self.password:
            if self.username:
                self._roundtrip(["AUTH", self.username, self.password])
            else:
                self._roundtrip(["AUTH", self.password])
        if self.db:
            self._roundtrip(["SELECT", str(self.db)])

    def _close(self):
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass
        self.sock = self.rf = None

    def _roundtrip(self, parts):
        out = [b"*%d\r\n" % len(parts)]
        for p in parts:
            b = str(p).encode("utf-8")
            out.append(b"$%d\r\n%s\r\n" % (len(b), b))
        self.sock.sendall(b"".join(out))
        return self._read()

    def _read(self):
        line = self.rf.readline()
        if not line:
            raise ConnectionError("connection closed by redis")
        t, rest = line[:1], line[1:].rstrip(b"\r\n")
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
            data = self.rf.read(n + 2)[:n]
            return data.decode("utf-8", "replace")
        if t == b"*":
            n = int(rest)
            if n < 0:
                return None
            return [self._read() for _ in range(n)]
        raise RedisError("protocol error")

    def do(self, cmd, *args):
        with self.lock:
            for attempt in range(2):
                try:
                    if self.sock is None:
                        self._connect()
                    return self._roundtrip([cmd] + [str(a) for a in args])
                except RedisError:
                    raise
                except (OSError, ConnectionError, ValueError) as e:
                    self._close()
                    if attempt == 1:
                        raise RedisError(f"redis connection error: {e}")


def format_result(v):
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return ";;".join(format_result(x) for x in v)
    return str(v)


def make_store(kind, url):
    kind = (kind or "memory").strip().lower()
    if kind == "redis":
        return RESPClient(url or "redis://redis:6379")
    return MemoryRedis()
