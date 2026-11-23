"""Redis backends for hmock: an embedded in-memory store and a minimal RESP
client for external Redis servers."""

import fnmatch
import re
import socket
import threading
import urllib.parse


class RedisError(Exception):
    pass


_WRONGTYPE = 'WRONGTYPE Operation against a key holding the wrong kind of value'


def _glob_to_re(pattern):
    """Redis-style glob (supports *, ?, [...], and backslash escapes)."""
    out = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == '\\' and i + 1 < n:
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if c == '*':
            out.append('.*')
        elif c == '?':
            out.append('.')
        elif c == '[':
            j = pattern.find(']', i + 1)
            if j == -1:
                out.append(re.escape(c))
            else:
                body = pattern[i + 1:j]
                if body.startswith('^'):
                    body = '!' + body[1:]
                out.append(fnmatch.translate('[' + body + ']')[4:-3])
                i = j + 1
                continue
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile('^' + ''.join(out) + '$', re.S)


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise RedisError('ERR value is not an integer or out of range')


def _range(length, start, stop):
    start, stop = _int(start), _int(stop)
    if start < 0:
        start = max(length + start, 0)
    if stop < 0:
        stop = length + stop
    stop = min(stop, length - 1)
    if start > stop or start >= length:
        return None
    return start, stop


class MemoryRedis(object):
    def __init__(self):
        self.data = {}
        self.lock = threading.RLock()

    def _get(self, key, typ):
        v = self.data.get(key)
        if v is not None and not isinstance(v, typ):
            raise RedisError(_WRONGTYPE)
        return v

    def _argc(self, args, n, name, exact=True):
        if (exact and len(args) != n) or (not exact and len(args) < n):
            raise RedisError("ERR wrong number of arguments for '%s' command" % name.lower())

    def do(self, cmd, *args):
        name = str(cmd).upper()
        args = [a if isinstance(a, str) else str(a) for a in args]
        fn = getattr(self, 'cmd_' + name.lower(), None)
        if fn is None:
            raise RedisError("ERR unknown command '%s'" % cmd)
        with self.lock:
            return fn(name, args)

    # strings
    def cmd_set(self, name, a):
        self._argc(a, 2, name, exact=False)
        self.data[a[0]] = a[1]
        return 'OK'

    def cmd_get(self, name, a):
        self._argc(a, 1, name)
        return self._get(a[0], str)

    def cmd_incr(self, name, a):
        self._argc(a, 1, name)
        v = _int(self._get(a[0], str) or 0) + 1
        self.data[a[0]] = str(v)
        return v

    def cmd_decr(self, name, a):
        self._argc(a, 1, name)
        v = _int(self._get(a[0], str) or 0) - 1
        self.data[a[0]] = str(v)
        return v

    # lists
    def _push(self, name, a, left):
        self._argc(a, 2, name, exact=False)
        lst = self._get(a[0], list)
        if lst is None:
            lst = self.data[a[0]] = []
        for v in a[1:]:
            if left:
                lst.insert(0, v)
            else:
                lst.append(v)
        return len(lst)

    def cmd_rpush(self, name, a):
        return self._push(name, a, False)

    def cmd_lpush(self, name, a):
        return self._push(name, a, True)

    def cmd_lrange(self, name, a):
        self._argc(a, 3, name)
        lst = self._get(a[0], list) or []
        r = _range(len(lst), a[1], a[2])
        return [] if r is None else lst[r[0]:r[1] + 1]

    def cmd_llen(self, name, a):
        self._argc(a, 1, name)
        return len(self._get(a[0], list) or [])

    def _pop(self, name, a, left):
        self._argc(a, 1, name, exact=False)
        lst = self._get(a[0], list)
        count = None
        if len(a) > 1:
            count = _int(a[1])
        if not lst:
            return None
        if count is None:
            v = lst.pop(0) if left else lst.pop()
            res = v
        else:
            res = []
            for _ in range(min(count, len(lst))):
                res.append(lst.pop(0) if left else lst.pop())
        if not lst:
            del self.data[a[0]]
        return res

    def cmd_lpop(self, name, a):
        return self._pop(name, a, True)

    def cmd_rpop(self, name, a):
        return self._pop(name, a, False)

    # hashes
    def cmd_hset(self, name, a):
        if len(a) < 3 or len(a) % 2 != 1:
            raise RedisError("ERR wrong number of arguments for '%s' command" % name.lower())
        h = self._get(a[0], dict)
        if h is None:
            h = self.data[a[0]] = {}
        added = 0
        for i in range(1, len(a), 2):
            if a[i] not in h:
                added += 1
            h[a[i]] = a[i + 1]
        return added

    cmd_hmset = cmd_hset

    def cmd_hget(self, name, a):
        self._argc(a, 2, name)
        h = self._get(a[0], dict) or {}
        return h.get(a[1])

    def cmd_hgetall(self, name, a):
        self._argc(a, 1, name)
        h = self._get(a[0], dict) or {}
        out = []
        for k, v in h.items():
            out.extend([k, v])
        return out

    def cmd_hdel(self, name, a):
        self._argc(a, 2, name, exact=False)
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

    def cmd_hkeys(self, name, a):
        self._argc(a, 1, name)
        return list((self._get(a[0], dict) or {}).keys())

    def cmd_hvals(self, name, a):
        self._argc(a, 1, name)
        return list((self._get(a[0], dict) or {}).values())

    def cmd_hexists(self, name, a):
        self._argc(a, 2, name)
        return 1 if a[1] in (self._get(a[0], dict) or {}) else 0

    def cmd_hlen(self, name, a):
        self._argc(a, 1, name)
        return len(self._get(a[0], dict) or {})

    # keys
    def cmd_del(self, name, a):
        self._argc(a, 1, name, exact=False)
        n = 0
        for k in a:
            if k in self.data:
                del self.data[k]
                n += 1
        return n

    def cmd_exists(self, name, a):
        self._argc(a, 1, name, exact=False)
        return sum(1 for k in a if k in self.data)

    def cmd_keys(self, name, a):
        self._argc(a, 1, name)
        rx = _glob_to_re(a[0])
        return sorted(k for k in self.data if rx.match(k))

    def cmd_flushall(self, name, a):
        self.data.clear()
        return 'OK'

    cmd_flushdb = cmd_flushall

    def cmd_ping(self, name, a):
        return a[0] if a else 'PONG'


class RemoteRedis(object):
    """Minimal RESP2 client with a single, lock-protected connection."""

    def __init__(self, url, timeout=5.0):
        u = urllib.parse.urlsplit(url if '://' in url else 'redis://' + url)
        self.host = u.hostname or 'localhost'
        self.port = u.port or 6379
        self.password = urllib.parse.unquote(u.password) if u.password else None
        self.username = urllib.parse.unquote(u.username) if u.username else None
        path = (u.path or '').strip('/')
        self.db = int(path) if path.isdigit() else 0
        self.timeout = timeout
        self.sock = None
        self.rfile = None
        self.lock = threading.Lock()

    def _connect(self):
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self.sock = s
        self.rfile = s.makefile('rb')
        if self.password is not None:
            if self.username:
                self._call('AUTH', self.username, self.password)
            else:
                self._call('AUTH', self.password)
        if self.db:
            self._call('SELECT', str(self.db))

    def _close(self):
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass
        self.sock = self.rfile = None

    def _read(self):
        line = self.rfile.readline()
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
            data = self.rfile.read(n + 2)
            return data[:n].decode('utf-8', 'replace')
        if t == b'*':
            n = int(rest)
            if n < 0:
                return None
            return [self._read() for _ in range(n)]
        raise RedisError('protocol error')

    def _call(self, *args):
        parts = [b'*%d\r\n' % len(args)]
        for a in args:
            b = a.encode('utf-8') if isinstance(a, str) else str(a).encode('utf-8')
            parts.append(b'$%d\r\n%s\r\n' % (len(b), b))
        self.sock.sendall(b''.join(parts))
        r = self._read()
        if isinstance(r, RedisError):
            raise r
        return r

    def do(self, cmd, *args):
        args = [a if isinstance(a, str) else str(a) for a in args]
        with self.lock:
            for attempt in range(2):
                try:
                    if self.sock is None:
                        self._connect()
                    return self._call(str(cmd), *args)
                except RedisError:
                    raise
                except (OSError, ConnectionError, ValueError) as e:
                    self._close()
                    if attempt:
                        raise RedisError(str(e))


INTERNAL_PREFIX = '__hmock_internal:'


def filter_internal(cmd, r):
    """Hide reserved internal keys from key listing replies."""
    name = str(cmd).upper()
    if name == 'KEYS' and isinstance(r, list):
        return [k for k in r if not (isinstance(k, str) and k.startswith(INTERNAL_PREFIX))]
    if name == 'SCAN' and isinstance(r, list) and len(r) == 2 and isinstance(r[1], list):
        return [r[0], [k for k in r[1]
                       if not (isinstance(k, str) and k.startswith(INTERNAL_PREFIX))]]
    return r


def format_reply(r):
    if r is None:
        return ''
    if isinstance(r, list):
        return ';;'.join(format_reply(x) for x in r)
    if isinstance(r, bool):
        return '1' if r else '0'
    return str(r)


_client = None
_client_lock = threading.Lock()


def get_client():
    global _client
    with _client_lock:
        if _client is None:
            _client = new_client()
        return _client


def new_client():
    import os
    typ = (os.environ.get('HM_REDIS_TYPE') or 'memory').strip().lower()
    if typ == 'redis':
        return RemoteRedis(os.environ.get('HM_REDIS_URL') or 'redis://redis:6379')
    return MemoryRedis()
