"""Redis backends: embedded in-memory store and a minimal RESP client."""

import fnmatch
import os
import socket
import threading
import urllib.parse


class RedisError(Exception):
    pass


WRONGTYPE = "WRONGTYPE Operation against a key holding the wrong kind of value"


class MemoryRedis:
    """Embedded Redis-compatible store supporting a subset of commands."""

    def __init__(self):
        self.data = {}
        self.lock = threading.Lock()

    def do(self, *args):
        if not args:
            raise RedisError("ERR empty command")
        cmd = str(args[0]).upper()
        a = [str(x) for x in args[1:]]
        fn = getattr(self, "_c_" + cmd.lower(), None)
        if fn is None:
            raise RedisError("ERR unknown command '%s'" % args[0])
        with self.lock:
            return fn(a)

    # helpers -------------------------------------------------------------
    def _get_typed(self, key, typ):
        v = self.data.get(key)
        if v is None:
            return None
        if not isinstance(v, typ):
            raise RedisError(WRONGTYPE)
        return v

    @staticmethod
    def _need(a, n, cmd, exact=False):
        if len(a) < n or (exact and len(a) != n):
            raise RedisError("ERR wrong number of arguments for '%s' command" % cmd)

    @staticmethod
    def _int(s):
        try:
            return int(s)
        except ValueError:
            raise RedisError("ERR value is not an integer or out of range")

    # strings -------------------------------------------------------------
    def _c_set(self, a):
        self._need(a, 2, "set")
        self.data[a[0]] = a[1]
        return "OK"

    def _c_get(self, a):
        self._need(a, 1, "get", True)
        return self._get_typed(a[0], str)

    # lists ---------------------------------------------------------------
    def _push(self, a, cmd, left):
        self._need(a, 2, cmd)
        lst = self._get_typed(a[0], list)
        if lst is None:
            lst = []
            self.data[a[0]] = lst
        for v in a[1:]:
            if left:
                lst.insert(0, v)
            else:
                lst.append(v)
        return len(lst)

    def _c_rpush(self, a):
        return self._push(a, "rpush", False)

    def _c_lpush(self, a):
        return self._push(a, "lpush", True)

    def _c_lrange(self, a):
        self._need(a, 3, "lrange", True)
        lst = self._get_typed(a[0], list) or []
        start, stop = self._int(a[1]), self._int(a[2])
        n = len(lst)
        if start < 0:
            start = max(n + start, 0)
        if stop < 0:
            stop = n + stop
        if stop >= n:
            stop = n - 1
        if start > stop:
            return []
        return lst[start:stop + 1]

    def _pop(self, a, cmd, left):
        self._need(a, 1, cmd)
        lst = self._get_typed(a[0], list)
        if not lst:
            return None
        if len(a) > 1:
            cnt = self._int(a[1])
            out = []
            for _ in range(min(cnt, len(lst))):
                out.append(lst.pop(0) if left else lst.pop())
            res = out
        else:
            res = lst.pop(0) if left else lst.pop()
        if not lst:
            del self.data[a[0]]
        return res

    def _c_lpop(self, a):
        return self._pop(a, "lpop", True)

    def _c_rpop(self, a):
        return self._pop(a, "rpop", False)

    # hashes --------------------------------------------------------------
    def _c_hset(self, a):
        if len(a) < 3 or len(a) % 2 == 0:
            raise RedisError("ERR wrong number of arguments for 'hset' command")
        h = self._get_typed(a[0], dict)
        if h is None:
            h = {}
            self.data[a[0]] = h
        added = 0
        for i in range(1, len(a), 2):
            if a[i] not in h:
                added += 1
            h[a[i]] = a[i + 1]
        return added

    def _c_hget(self, a):
        self._need(a, 2, "hget", True)
        h = self._get_typed(a[0], dict) or {}
        return h.get(a[1])

    def _c_hgetall(self, a):
        self._need(a, 1, "hgetall", True)
        h = self._get_typed(a[0], dict) or {}
        out = []
        for k, v in h.items():
            out.extend((k, v))
        return out

    def _c_hdel(self, a):
        self._need(a, 2, "hdel")
        h = self._get_typed(a[0], dict)
        if h is None:
            return 0
        n = 0
        for f in a[1:]:
            if f in h:
                del h[f]
                n += 1
        if not h:
            del self.data[a[0]]
        return n

    # keys ----------------------------------------------------------------
    def _c_del(self, a):
        self._need(a, 1, "del")
        n = 0
        for k in a:
            if k in self.data:
                del self.data[k]
                n += 1
        return n

    def _c_exists(self, a):
        self._need(a, 1, "exists")
        return sum(1 for k in a if k in self.data)

    def _c_keys(self, a):
        self._need(a, 1, "keys", True)
        return [k for k in self.data if fnmatch.fnmatchcase(k, a[0])]


class RespRedis:
    """Minimal RESP client for an external Redis server."""

    def __init__(self, url):
        u = urllib.parse.urlsplit(url)
        self.host = u.hostname or "localhost"
        self.port = u.port or 6379
        self.password = urllib.parse.unquote(u.password) if u.password else None
        self.username = urllib.parse.unquote(u.username) if u.username else None
        db = (u.path or "").strip("/")
        self.db = db if db.isdigit() else None
        self.lock = threading.Lock()
        self.sock = None
        self.rf = None

    def _connect(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=5)
        self.rf = self.sock.makefile("rb")
        if self.password is not None:
            if self.username:
                self._call(["AUTH", self.username, self.password])
            else:
                self._call(["AUTH", self.password])
        if self.db:
            self._call(["SELECT", self.db])

    def _close(self):
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass
        self.sock = None
        self.rf = None

    def _call(self, args):
        parts = [b"*%d\r\n" % len(args)]
        for x in args:
            b = str(x).encode("utf-8")
            parts.append(b"$%d\r\n%s\r\n" % (len(b), b))
        self.sock.sendall(b"".join(parts))
        return self._read()

    def _read(self):
        line = self.rf.readline()
        if not line:
            raise ConnectionError("redis connection closed")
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

    def do(self, *args):
        with self.lock:
            for attempt in range(2):
                try:
                    if self.sock is None:
                        self._connect()
                    return self._call(list(args))
                except RedisError:
                    raise
                except (OSError, ConnectionError) as e:
                    self._close()
                    if attempt == 1:
                        raise RedisError("redis connection error: %s" % e)


def format_result(v):
    if v is None:
        return ""
    if isinstance(v, list):
        return ";;".join(format_result(x) for x in v)
    return str(v)


INTERNAL_PREFIX = "__hmock_internal:"

_client = None
_client_lock = threading.Lock()


def get_client():
    global _client
    with _client_lock:
        if _client is None:
            typ = os.environ.get("HM_REDIS_TYPE", "memory").strip().lower()
            if typ == "redis":
                _client = RespRedis(os.environ.get("HM_REDIS_URL", "redis://redis:6379"))
            else:
                _client = MemoryRedis()
        return _client


def redis_do(*args):
    from gotemplate import to_str
    args = [to_str(a) for a in args]
    for a in args[1:]:
        if a.startswith(INTERNAL_PREFIX):
            from helpers import HelperError
            raise HelperError("redisDo: access to reserved keyspace %s* is forbidden"
                              % INTERNAL_PREFIX)
    try:
        return format_result(get_client().do(*args))
    except RedisError as e:
        from helpers import HelperError
        raise HelperError("redisDo: %s" % e)
