"""Redis backends for hmock: an embedded in-memory store and a tiny RESP client."""
import re
import socket
import threading
import time
from urllib.parse import urlparse, unquote


class RedisError(Exception):
    pass


WRONGTYPE = 'WRONGTYPE Operation against a key holding the wrong kind of value'


def _glob_to_regex(pat):
    out = []
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        if c == '\\' and i + 1 < n:
            out.append(re.escape(pat[i + 1]))
            i += 2
            continue
        if c == '*':
            out.append('.*')
        elif c == '?':
            out.append('.')
        elif c == '[':
            j = i + 1
            cls = []
            if j < n and pat[j] == '^':
                cls.append('^')
                j += 1
            while j < n and pat[j] != ']':
                if pat[j] == '\\' and j + 1 < n:
                    cls.append(re.escape(pat[j + 1]))
                    j += 2
                    continue
                if pat[j] == '-' and cls and j + 1 < n and pat[j + 1] != ']':
                    cls.append('-')
                else:
                    cls.append(re.escape(pat[j]))
                j += 1
            if j >= n:
                out.append(re.escape(pat[i:]))
                break
            out.append('[' + ''.join(cls) + ']')
            i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile(''.join(out), re.S)


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise RedisError('ERR value is not an integer or out of range')


class MemoryRedis(object):
    """A small thread-safe Redis-compatible in-memory store."""

    def __init__(self):
        self.lock = threading.RLock()
        self.data = {}
        self.expiry = {}

    # -- helpers ---------------------------------------------------------
    def _alive(self, key):
        exp = self.expiry.get(key)
        if exp is not None and time.time() >= exp:
            self.data.pop(key, None)
            self.expiry.pop(key, None)
        return key in self.data

    def _get(self, key, typ):
        if not self._alive(key):
            return None
        v = self.data[key]
        if not isinstance(v, typ):
            raise RedisError(WRONGTYPE)
        return v

    def _argc(self, args, n, name, exact=False):
        if (exact and len(args) != n) or len(args) < n:
            raise RedisError("ERR wrong number of arguments for '%s' command" % name.lower())

    def do(self, cmd, *args):
        name = str(cmd).upper()
        args = [a if isinstance(a, str) else str(a) for a in args]
        fn = getattr(self, 'cmd_' + name, None)
        if fn is None:
            raise RedisError("ERR unknown command '%s'" % cmd)
        with self.lock:
            return fn(name, args)

    # -- strings ---------------------------------------------------------
    def cmd_SET(self, name, a):
        self._argc(a, 2, name)
        key, val = a[0], a[1]
        nx = xx = get = keepttl = False
        exp = None
        i = 2
        while i < len(a):
            o = a[i].upper()
            if o == 'NX':
                nx = True
            elif o == 'XX':
                xx = True
            elif o == 'GET':
                get = True
            elif o == 'KEEPTTL':
                keepttl = True
            elif o in ('EX', 'PX', 'EXAT', 'PXAT') and i + 1 < len(a):
                n = _int(a[i + 1])
                if n <= 0:
                    raise RedisError("ERR invalid expire time in 'set' command")
                exp = {'EX': time.time() + n, 'PX': time.time() + n / 1000.0,
                       'EXAT': float(n), 'PXAT': n / 1000.0}[o]
                i += 1
            else:
                raise RedisError('ERR syntax error')
            i += 1
        if nx and xx:
            raise RedisError('ERR syntax error')
        exists = self._alive(key)
        old = None
        if get and exists:
            old = self.data[key]
            if not isinstance(old, str):
                raise RedisError(WRONGTYPE)
        if (nx and exists) or (xx and not exists):
            return old if get else None
        self.data[key] = val
        if exp is not None:
            self.expiry[key] = exp
        elif not keepttl:
            self.expiry.pop(key, None)
        return old if get else 'OK'

    def cmd_GET(self, name, a):
        self._argc(a, 1, name, True)
        return self._get(a[0], str)

    def cmd_SETNX(self, name, a):
        self._argc(a, 2, name, True)
        return 0 if self.cmd_SET('SET', [a[0], a[1], 'NX']) is None else 1

    def cmd_MGET(self, name, a):
        self._argc(a, 1, name)
        out = []
        for k in a:
            v = self._alive(k) and self.data[k]
            out.append(v if isinstance(v, str) else None)
        return out

    def cmd_INCRBY(self, name, a):
        self._argc(a, 2, name, True)
        cur = self._get(a[0], str)
        n = _int(cur if cur is not None else '0') + _int(a[1])
        self.data[a[0]] = str(n)
        return n

    def cmd_INCR(self, name, a):
        self._argc(a, 1, name, True)
        return self.cmd_INCRBY(name, [a[0], '1'])

    def cmd_DECR(self, name, a):
        self._argc(a, 1, name, True)
        return self.cmd_INCRBY(name, [a[0], '-1'])

    def cmd_DECRBY(self, name, a):
        self._argc(a, 2, name, True)
        return self.cmd_INCRBY(name, [a[0], str(-_int(a[1]))])

    def cmd_APPEND(self, name, a):
        self._argc(a, 2, name, True)
        cur = self._get(a[0], str) or ''
        self.data[a[0]] = cur + a[1]
        return len(self.data[a[0]])

    # -- lists -----------------------------------------------------------
    def _push(self, name, a, left):
        self._argc(a, 2, name)
        lst = self._get(a[0], list)
        if lst is None:
            lst = []
            self.data[a[0]] = lst
        for v in a[1:]:
            if left:
                lst.insert(0, v)
            else:
                lst.append(v)
        return len(lst)

    def cmd_RPUSH(self, name, a):
        return self._push(name, a, False)

    def cmd_LPUSH(self, name, a):
        return self._push(name, a, True)

    def cmd_LLEN(self, name, a):
        self._argc(a, 1, name, True)
        lst = self._get(a[0], list)
        return len(lst) if lst else 0

    def cmd_LRANGE(self, name, a):
        self._argc(a, 3, name, True)
        lst = self._get(a[0], list) or []
        start, stop = _int(a[1]), _int(a[2])
        n = len(lst)
        if start < 0:
            start = max(n + start, 0)
        if stop < 0:
            stop = n + stop
        if start > stop or start >= n:
            return []
        return list(lst[start:min(stop, n - 1) + 1])

    def cmd_LINDEX(self, name, a):
        self._argc(a, 2, name, True)
        lst = self._get(a[0], list) or []
        i = _int(a[1])
        if -len(lst) <= i < len(lst):
            return lst[i]
        return None

    def _pop(self, name, a, left):
        self._argc(a, 1, name)
        if len(a) > 2:
            raise RedisError('ERR syntax error')
        lst = self._get(a[0], list)
        count = None
        if len(a) == 2:
            count = _int(a[1])
            if count < 0:
                raise RedisError('ERR value is out of range, must be positive')
        if not lst:
            return None
        if count is None:
            v = lst.pop(0) if left else lst.pop()
            out = v
        else:
            out = []
            for _ in range(min(count, len(lst))):
                out.append(lst.pop(0) if left else lst.pop())
        if not lst:
            self.data.pop(a[0], None)
            self.expiry.pop(a[0], None)
        return out

    def cmd_LPOP(self, name, a):
        return self._pop(name, a, True)

    def cmd_RPOP(self, name, a):
        return self._pop(name, a, False)

    # -- hashes ----------------------------------------------------------
    def cmd_HSET(self, name, a):
        if len(a) < 3 or len(a) % 2 == 0:
            raise RedisError("ERR wrong number of arguments for '%s' command" % name.lower())
        h = self._get(a[0], dict)
        if h is None:
            h = {}
            self.data[a[0]] = h
        added = 0
        for i in range(1, len(a), 2):
            if a[i] not in h:
                added += 1
            h[a[i]] = a[i + 1]
        return added

    def cmd_HMSET(self, name, a):
        self.cmd_HSET(name, a)
        return 'OK'

    def cmd_HGET(self, name, a):
        self._argc(a, 2, name, True)
        h = self._get(a[0], dict) or {}
        return h.get(a[1])

    def cmd_HGETALL(self, name, a):
        self._argc(a, 1, name, True)
        h = self._get(a[0], dict) or {}
        out = []
        for k in sorted(h):
            out.extend([k, h[k]])
        return out

    def cmd_HKEYS(self, name, a):
        self._argc(a, 1, name, True)
        return sorted(self._get(a[0], dict) or {})

    def cmd_HVALS(self, name, a):
        self._argc(a, 1, name, True)
        h = self._get(a[0], dict) or {}
        return [h[k] for k in sorted(h)]

    def cmd_HLEN(self, name, a):
        self._argc(a, 1, name, True)
        return len(self._get(a[0], dict) or {})

    def cmd_HEXISTS(self, name, a):
        self._argc(a, 2, name, True)
        return 1 if a[1] in (self._get(a[0], dict) or {}) else 0

    def cmd_HDEL(self, name, a):
        self._argc(a, 2, name)
        h = self._get(a[0], dict)
        if not h:
            return 0
        n = 0
        for f in a[1:]:
            if f in h:
                del h[f]
                n += 1
        if not h:
            self.data.pop(a[0], None)
            self.expiry.pop(a[0], None)
        return n

    # -- keys ------------------------------------------------------------
    def cmd_DEL(self, name, a):
        self._argc(a, 1, name)
        n = 0
        for k in a:
            if self._alive(k):
                del self.data[k]
                self.expiry.pop(k, None)
                n += 1
        return n

    cmd_UNLINK = cmd_DEL

    def cmd_EXISTS(self, name, a):
        self._argc(a, 1, name)
        return sum(1 for k in a if self._alive(k))

    def cmd_KEYS(self, name, a):
        self._argc(a, 1, name, True)
        rx = _glob_to_regex(a[0])
        return sorted(k for k in list(self.data) if self._alive(k) and rx.fullmatch(k))

    def cmd_EXPIRE(self, name, a):
        self._argc(a, 2, name)
        if not self._alive(a[0]):
            return 0
        self.expiry[a[0]] = time.time() + _int(a[1])
        return 1

    def cmd_TTL(self, name, a):
        self._argc(a, 1, name, True)
        if not self._alive(a[0]):
            return -2
        exp = self.expiry.get(a[0])
        return -1 if exp is None else max(int(round(exp - time.time())), 0)

    def cmd_TYPE(self, name, a):
        self._argc(a, 1, name, True)
        if not self._alive(a[0]):
            return 'none'
        v = self.data[a[0]]
        return 'string' if isinstance(v, str) else 'list' if isinstance(v, list) else 'hash'

    def cmd_FLUSHALL(self, name, a):
        self.data.clear()
        self.expiry.clear()
        return 'OK'

    cmd_FLUSHDB = cmd_FLUSHALL

    def cmd_PING(self, name, a):
        return a[0] if a else 'PONG'


class RespRedis(object):
    """Minimal RESP2 client for an external Redis server."""

    def __init__(self, url, timeout=5.0):
        u = urlparse(url if '://' in url else 'redis://' + url)
        self.host = u.hostname or 'localhost'
        self.port = u.port or 6379
        self.password = unquote(u.password) if u.password else None
        self.username = unquote(u.username) if u.username else None
        db = (u.path or '').strip('/')
        self.db = int(db) if db.isdigit() else 0
        self.tls = u.scheme == 'rediss'
        self.timeout = timeout
        self.lock = threading.Lock()
        self.sock = None
        self.rf = None

    def _connect(self):
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        if self.tls:
            import ssl
            s = ssl.create_default_context().wrap_socket(s, server_hostname=self.host)
        self.sock = s
        self.rf = s.makefile('rb')
        if self.password:
            if self.username:
                self._call(['AUTH', self.username, self.password])
            else:
                self._call(['AUTH', self.password])
        if self.db:
            self._call(['SELECT', str(self.db)])

    def _close(self):
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass
        self.sock = None
        self.rf = None

    def _read(self):
        line = self.rf.readline()
        if not line:
            raise ConnectionError('connection closed')
        t, rest = line[:1], line[1:].rstrip(b'\r\n')
        if t == b'+':
            return rest.decode('utf-8', 'replace')
        if t == b'-':
            return RedisError(rest.decode('utf-8', 'replace'))
        if t == b':':
            return int(rest)
        if t == b'$':
            n = int(rest)
            if n < 0:
                return None
            data = self.rf.read(n + 2)
            return data[:-2].decode('utf-8', 'replace')
        if t == b'*':
            n = int(rest)
            if n < 0:
                return None
            return [self._read() for _ in range(n)]
        raise ConnectionError('protocol error')

    def _call(self, parts):
        buf = [b'*%d\r\n' % len(parts)]
        for p in parts:
            b = p.encode('utf-8')
            buf.append(b'$%d\r\n' % len(b))
            buf.append(b + b'\r\n')
        self.sock.sendall(b''.join(buf))
        r = self._read()
        if isinstance(r, RedisError):
            raise r
        return r

    def do(self, cmd, *args):
        parts = [str(cmd)] + [a if isinstance(a, str) else str(a) for a in args]
        with self.lock:
            for attempt in (0, 1):
                try:
                    if self.sock is None:
                        self._connect()
                    return self._call(parts)
                except RedisError:
                    raise
                except Exception as e:
                    self._close()
                    if attempt == 1:
                        raise RedisError('connection error: %s' % e)


def result_string(v):
    if v is None:
        return ''
    if isinstance(v, list):
        return ';;'.join(result_string(x) for x in v)
    if isinstance(v, bytes):
        return v.decode('utf-8', 'replace')
    return str(v)


def make_backend(kind, url):
    kind = (kind or 'memory').strip().lower()
    if kind == 'redis':
        return RespRedis(url or 'redis://redis:6379')
    return MemoryRedis()
