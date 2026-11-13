"""Redis backends for hmock: an embedded in-memory store and a tiny RESP client."""
import fnmatch
import re
import socket
import threading
from urllib.parse import urlparse, unquote


class RedisError(Exception):
    pass


def _wrongtype():
    return RedisError("WRONGTYPE Operation against a key holding the wrong kind of value")


def _argn(name):
    return RedisError("ERR wrong number of arguments for '%s' command" % name.lower())


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise RedisError("ERR value is not an integer or out of range")


def _glob_to_re(pat):
    # Redis glob: * ? [..] and backslash escapes
    out = []
    i = 0
    n = len(pat)
    while i < n:
        c = pat[i]
        if c == "\\" and i + 1 < n:
            out.append(re.escape(pat[i + 1]))
            i += 2
            continue
        if c == "*":
            out.append(".*")
        elif c == "?":
            out.append(".")
        elif c == "[":
            j = pat.find("]", i + 1)
            if j == -1:
                out.append(re.escape(c))
            else:
                body = pat[i + 1:j]
                if body.startswith("^"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    try:
        return re.compile("^" + "".join(out) + "$", re.S)
    except re.error:
        return re.compile("^" + re.escape(pat) + "$", re.S)


class MemoryRedis(object):
    """Subset of Redis semantics kept in process memory."""

    def __init__(self):
        self.data = {}
        self.lock = threading.Lock()

    def do(self, cmd, *args):
        name = str(cmd).upper()
        fn = getattr(self, "_cmd_" + name, None)
        if fn is None:
            raise RedisError("ERR unknown command '%s'" % cmd)
        args = [a if isinstance(a, str) else str(a) for a in args]
        with self.lock:
            return fn(name, args)

    def _typed(self, key, typ):
        v = self.data.get(key)
        if v is None:
            return None
        if not isinstance(v, typ):
            raise _wrongtype()
        return v

    def _cmd_PING(self, name, a):
        return "PONG" if not a else a[0]

    def _cmd_SET(self, name, a):
        if len(a) < 2:
            raise _argn(name)
        key, val = a[0], a[1]
        opts = [x.upper() for x in a[2:]]
        nx = "NX" in opts
        xx = "XX" in opts
        get = "GET" in opts
        old = self.data.get(key)
        if get and old is not None and not isinstance(old, str):
            raise _wrongtype()
        exists = key in self.data
        if (nx and exists) or (xx and not exists):
            return old if get else None
        self.data[key] = val
        if get:
            return old
        return "OK"

    def _cmd_GET(self, name, a):
        if len(a) != 1:
            raise _argn(name)
        return self._typed(a[0], str)

    def _push(self, name, a, left):
        if len(a) < 2:
            raise _argn(name)
        lst = self._typed(a[0], list)
        if lst is None:
            lst = []
            self.data[a[0]] = lst
        for v in a[1:]:
            if left:
                lst.insert(0, v)
            else:
                lst.append(v)
        return len(lst)

    def _cmd_RPUSH(self, name, a):
        return self._push(name, a, False)

    def _cmd_LPUSH(self, name, a):
        return self._push(name, a, True)

    def _cmd_LLEN(self, name, a):
        if len(a) != 1:
            raise _argn(name)
        lst = self._typed(a[0], list)
        return len(lst) if lst else 0

    def _cmd_LRANGE(self, name, a):
        if len(a) != 3:
            raise _argn(name)
        lst = self._typed(a[0], list) or []
        start, stop = _int(a[1]), _int(a[2])
        n = len(lst)
        if start < 0:
            start = max(0, n + start)
        if stop < 0:
            stop = n + stop
        if stop >= n:
            stop = n - 1
        if start > stop or start >= n:
            return []
        return list(lst[start:stop + 1])

    def _pop(self, name, a, left):
        if len(a) not in (1, 2):
            raise _argn(name)
        lst = self._typed(a[0], list)
        if len(a) == 2:
            cnt = _int(a[1])
            if cnt < 0:
                raise RedisError("ERR value is out of range, must be positive")
            if not lst:
                return None
            out = []
            for _ in range(min(cnt, len(lst))):
                out.append(lst.pop(0) if left else lst.pop())
            if not lst:
                del self.data[a[0]]
            return out
        if not lst:
            return None
        v = lst.pop(0) if left else lst.pop()
        if not lst:
            del self.data[a[0]]
        return v

    def _cmd_LPOP(self, name, a):
        return self._pop(name, a, True)

    def _cmd_RPOP(self, name, a):
        return self._pop(name, a, False)

    def _cmd_HSET(self, name, a):
        if len(a) < 3 or len(a) % 2 != 1:
            raise _argn(name)
        h = self._typed(a[0], dict)
        if h is None:
            h = {}
            self.data[a[0]] = h
        added = 0
        for i in range(1, len(a), 2):
            if a[i] not in h:
                added += 1
            h[a[i]] = a[i + 1]
        return added

    def _cmd_HGET(self, name, a):
        if len(a) != 2:
            raise _argn(name)
        h = self._typed(a[0], dict)
        if not h:
            return None
        return h.get(a[1])

    def _cmd_HGETALL(self, name, a):
        if len(a) != 1:
            raise _argn(name)
        h = self._typed(a[0], dict) or {}
        out = []
        for k in sorted(h):
            out.append(k)
            out.append(h[k])
        return out

    def _cmd_HDEL(self, name, a):
        if len(a) < 2:
            raise _argn(name)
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

    def _cmd_DEL(self, name, a):
        if len(a) < 1:
            raise _argn(name)
        n = 0
        for k in a:
            if k in self.data:
                del self.data[k]
                n += 1
        return n

    def _cmd_EXISTS(self, name, a):
        if len(a) < 1:
            raise _argn(name)
        return sum(1 for k in a if k in self.data)

    def _cmd_KEYS(self, name, a):
        if len(a) != 1:
            raise _argn(name)
        rx = _glob_to_re(a[0])
        return sorted(k for k in self.data if rx.match(k))

    def _cmd_FLUSHALL(self, name, a):
        self.data.clear()
        return "OK"

    _cmd_FLUSHDB = _cmd_FLUSHALL


class RespRedis(object):
    """Minimal synchronous RESP2 client."""

    def __init__(self, url):
        u = urlparse(url if "://" in url else "redis://" + url)
        self.host = u.hostname or "localhost"
        self.port = u.port or 6379
        self.password = unquote(u.password) if u.password else None
        self.username = unquote(u.username) if u.username else None
        db = (u.path or "").strip("/")
        self.db = int(db) if db.isdigit() else 0
        self.lock = threading.Lock()
        self.sock = None
        self.rf = None

    def _connect(self):
        s = socket.create_connection((self.host, self.port), timeout=5)
        self.sock = s
        self.rf = s.makefile("rb")
        if self.password is not None:
            if self.username:
                self._raw("AUTH", self.username, self.password)
            else:
                self._raw("AUTH", self.password)
        if self.db:
            self._raw("SELECT", str(self.db))

    def _close(self):
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass
        self.sock = None
        self.rf = None

    def _raw(self, *args):
        parts = [b"*%d\r\n" % len(args)]
        for a in args:
            b = a.encode("utf-8") if isinstance(a, str) else bytes(a)
            parts.append(b"$%d\r\n%s\r\n" % (len(b), b))
        self.sock.sendall(b"".join(parts))
        return self._read()

    def _read(self):
        line = self.rf.readline()
        if not line:
            raise ConnectionError("connection closed")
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
        args = [a if isinstance(a, str) else str(a) for a in args]
        with self.lock:
            for attempt in (0, 1):
                try:
                    if self.sock is None:
                        self._connect()
                    return self._raw(str(cmd), *args)
                except RedisError:
                    raise
                except Exception:
                    self._close()
                    if attempt:
                        raise


def make_backend(kind, url):
    kind = (kind or "memory").strip().lower()
    if kind == "redis":
        return RespRedis(url or "redis://redis:6379")
    return MemoryRedis()


def format_reply(v):
    if v is None:
        return ""
    if isinstance(v, list):
        return ";;".join(format_reply(x) for x in v)
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)
