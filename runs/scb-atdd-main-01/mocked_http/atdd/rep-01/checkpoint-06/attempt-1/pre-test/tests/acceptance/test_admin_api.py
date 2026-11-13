"""Acceptance tests: admin API, template sets, persistent storage, reserved keyspace."""
import fnmatch
import json
import socket
import socketserver
import threading
import time

import pytest

from conftest import free_port

RELOAD_WINDOW = 20  # seconds; generous upper bound for the eventual-reload window


# ---------------------------------------------------------------------------
# Fake Redis server (RESP) used to observe persistence across restarts
# ---------------------------------------------------------------------------

class FakeRedis:
    def __init__(self):
        self.data = {}
        self.commands = []
        self.lock = threading.Lock()
        outer = self

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                queue = None
                while True:
                    try:
                        args = outer._read_cmd(self.rfile)
                    except Exception:
                        return
                    if args is None:
                        return
                    cmd = args[0].upper()
                    if cmd == "MULTI":
                        queue = []
                        self.wfile.write(b"+OK\r\n")
                        continue
                    if cmd == "DISCARD":
                        queue = None
                        self.wfile.write(b"+OK\r\n")
                        continue
                    if cmd == "EXEC":
                        q, queue = queue or [], None
                        res = [outer.execute(a) for a in q]
                        self.wfile.write(outer.encode(res))
                        continue
                    if queue is not None:
                        queue.append(args)
                        self.wfile.write(b"+QUEUED\r\n")
                        continue
                    self.wfile.write(outer.encode(outer.execute(args)))

        class S(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.srv = S(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return "redis://127.0.0.1:%d" % self.port

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()

    @staticmethod
    def _read_cmd(rf):
        line = rf.readline()
        if not line:
            return None
        if not line.startswith(b"*"):
            return [x.decode() for x in line.split()]
        n = int(line[1:].strip())
        out = []
        for _ in range(n):
            hl = rf.readline()
            ln = int(hl[1:].strip())
            out.append(rf.read(ln + 2)[:ln].decode("utf-8", "replace"))
        return out

    class Err(str):
        pass

    class Status(str):
        pass

    def encode(self, v):
        if v is None:
            return b"$-1\r\n"
        if isinstance(v, FakeRedis.Err):
            return b"-" + v.encode() + b"\r\n"
        if isinstance(v, FakeRedis.Status):
            return b"+" + v.encode() + b"\r\n"
        if isinstance(v, bool):
            return b":%d\r\n" % int(v)
        if isinstance(v, int):
            return b":%d\r\n" % v
        if isinstance(v, (list, tuple)):
            return b"*%d\r\n" % len(v) + b"".join(self.encode(x) for x in v)
        b = str(v).encode("utf-8")
        return b"$%d\r\n%s\r\n" % (len(b), b)

    def execute(self, args):
        with self.lock:
            self.commands.append(list(args))
            try:
                return self._execute(args)
            except Exception as e:  # pragma: no cover
                return FakeRedis.Err("ERR %s" % e)

    def _typed(self, key, typ):
        v = self.data.get(key)
        if v is None:
            return None
        if not isinstance(v, typ):
            raise ValueError("WRONGTYPE")
        return v

    def _execute(self, args):
        c = args[0].upper()
        a = args[1:]
        OK = FakeRedis.Status("OK")
        d = self.data
        if c == "PING":
            return FakeRedis.Status("PONG") if not a else a[0]
        if c in ("SELECT", "AUTH", "CLIENT", "EXPIRE", "PEXPIRE", "WATCH", "UNWATCH"):
            return OK if c not in ("EXPIRE", "PEXPIRE") else 1
        if c == "HELLO":
            return FakeRedis.Err("ERR unknown command 'HELLO'")
        if c == "INFO":
            return "# Server\r\nredis_version:7.0.0\r\n"
        if c == "SET":
            d[a[0]] = a[1]
            return OK
        if c == "GET":
            return self._typed(a[0], str)
        if c == "MGET":
            return [d.get(k) if isinstance(d.get(k), str) else None for k in a]
        if c == "DEL" or c == "UNLINK":
            n = 0
            for k in a:
                if k in d:
                    del d[k]
                    n += 1
            return n
        if c == "EXISTS":
            return sum(1 for k in a if k in d)
        if c == "TYPE":
            v = d.get(a[0])
            t = {str: "string", list: "list", dict: "hash", set: "set"}.get(type(v), "none")
            return FakeRedis.Status(t)
        if c == "TTL" or c == "PTTL":
            return -1 if a[0] in d else -2
        if c == "KEYS":
            return [k for k in d if fnmatch.fnmatchcase(k, a[0])]
        if c == "SCAN":
            pat = "*"
            for i in range(1, len(a) - 1):
                if a[i].upper() == "MATCH":
                    pat = a[i + 1]
            return ["0", [k for k in d if fnmatch.fnmatchcase(k, pat)]]
        if c == "FLUSHDB" or c == "FLUSHALL":
            d.clear()
            return OK
        # hashes
        if c in ("HSET", "HMSET"):
            h = self._typed(a[0], dict)
            if h is None:
                h = d[a[0]] = {}
            n = 0
            for i in range(1, len(a) - 1, 2):
                if a[i] not in h:
                    n += 1
                h[a[i]] = a[i + 1]
            return OK if c == "HMSET" else n
        if c == "HSETNX":
            h = self._typed(a[0], dict)
            if h is None:
                h = d[a[0]] = {}
            if a[1] in h:
                return 0
            h[a[1]] = a[2]
            return 1
        if c == "HGET":
            h = self._typed(a[0], dict) or {}
            return h.get(a[1])
        if c == "HMGET":
            h = self._typed(a[0], dict) or {}
            return [h.get(f) for f in a[1:]]
        if c == "HGETALL":
            h = self._typed(a[0], dict) or {}
            out = []
            for k, v in h.items():
                out += [k, v]
            return out
        if c == "HKEYS":
            return list((self._typed(a[0], dict) or {}).keys())
        if c == "HVALS":
            return list((self._typed(a[0], dict) or {}).values())
        if c == "HLEN":
            return len(self._typed(a[0], dict) or {})
        if c == "HEXISTS":
            return int(a[1] in (self._typed(a[0], dict) or {}))
        if c == "HDEL":
            h = self._typed(a[0], dict)
            if h is None:
                return 0
            n = 0
            for f in a[1:]:
                if f in h:
                    del h[f]
                    n += 1
            if not h:
                del d[a[0]]
            return n
        if c == "HSCAN":
            h = self._typed(a[1 - 1], dict) or {}
            out = []
            for k, v in h.items():
                out += [k, v]
            return ["0", out]
        # sets
        if c == "SADD":
            s = self._typed(a[0], set)
            if s is None:
                s = d[a[0]] = set()
            n = len(s)
            s.update(a[1:])
            return len(s) - n
        if c == "SREM":
            s = self._typed(a[0], set)
            if s is None:
                return 0
            n = len(s)
            s.difference_update(a[1:])
            if not s:
                del d[a[0]]
            return n - len(s)
        if c == "SMEMBERS":
            return sorted(self._typed(a[0], set) or set())
        if c == "SISMEMBER":
            return int(a[1] in (self._typed(a[0], set) or set()))
        if c == "SCARD":
            return len(self._typed(a[0], set) or set())
        # lists
        if c in ("RPUSH", "LPUSH"):
            lst = self._typed(a[0], list)
            if lst is None:
                lst = d[a[0]] = []
            for v in a[1:]:
                if c == "RPUSH":
                    lst.append(v)
                else:
                    lst.insert(0, v)
            return len(lst)
        if c == "LRANGE":
            lst = self._typed(a[0], list) or []
            start, stop = int(a[1]), int(a[2])
            n = len(lst)
            if start < 0:
                start = max(0, n + start)
            if stop < 0:
                stop = n + stop
            return lst[start:stop + 1]
        if c == "LLEN":
            return len(self._typed(a[0], list) or [])
        return FakeRedis.Err("ERR unknown command '%s'" % args[0])


@pytest.fixture
def fake_redis():
    r = FakeRedis()
    yield r
    r.close()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _mock(key, path, body, method="GET", condition=None, status=200):
    expect = {"http": {"method": method, "path": path}}
    if condition is not None:
        expect["condition"] = condition
    return {
        "key": key,
        "expect": expect,
        "actions": [{"reply_http": {"status_code": status, "body": body,
                                    "headers": {"Content-Type": "text/plain"}}}],
    }


def _files(*mocks):
    return {"mocks.yaml": json.dumps(list(mocks))}


def _start(hmock, files, env=None):
    s = hmock(files, env_extra=env)
    assert s.wait_admin(), "admin server did not start"
    return s


def _redis_env(fake):
    return {"HM_REDIS_TYPE": "redis", "HM_REDIS_URL": fake.url}


def _eventually(fn, expected, timeout=RELOAD_WINDOW):
    deadline = time.monotonic() + timeout
    last = None
    while True:
        last = fn()
        if last == expected:
            return last
        if time.monotonic() > deadline:
            assert last == expected
            return last
        time.sleep(0.1)


def _get(s, path, method="GET", body=None):
    status, _, b = s.request(method, path, body=body)
    return (status, b)


def _template_keys(s):
    status, _, body = s.admin("GET", "/api/v1/templates")
    assert status == 200
    data = json.loads(body)
    assert isinstance(data, list)
    return sorted(m["key"] for m in data)


# ---------------------------------------------------------------------------
# Admin server basics
# ---------------------------------------------------------------------------

def test_health(hmock):
    s = _start(hmock, _files())
    status, headers, body = s.admin("GET", "/api/v1/health")
    assert status == 200
    assert json.loads(body) == {"status": "OK"}


def test_admin_runs_on_separate_port_from_mock_server(hmock):
    s = _start(hmock, _files(_mock("a", "/a", "A")))
    assert s.admin_port != s.port
    assert _get(s, "/a") == (200, "A")
    # admin endpoints are not served on the mock port
    assert s.request("GET", "/api/v1/health")[0] == 404


def test_admin_disabled(hmock, tmp_path):
    admin_port = free_port()
    s = hmock(_files(_mock("a", "/a", "A")),
              env_extra={"HM_ADMIN_HTTP_ENABLED": "false",
                         "HM_ADMIN_HTTP_PORT": str(admin_port)})
    assert _get(s, "/a") == (200, "A")
    time.sleep(0.5)
    with pytest.raises(OSError):
        with socket.create_connection(("127.0.0.1", admin_port), timeout=1):
            pass
    assert _get(s, "/a") == (200, "A")


def test_get_templates_lists_filesystem_mocks(hmock):
    s = _start(hmock, _files(_mock("fs1", "/fs1", "one"), _mock("fs2", "/fs2", "two")))
    status, headers, body = s.admin("GET", "/api/v1/templates")
    assert status == 200
    data = json.loads(body)
    assert isinstance(data, list)
    by_key = {m["key"]: m for m in data}
    assert sorted(by_key) == ["fs1", "fs2"]
    assert by_key["fs1"]["expect"]["http"]["path"] == "/fs1"


def test_get_templates_empty(hmock):
    s = _start(hmock, _files())
    status, _, body = s.admin("GET", "/api/v1/templates")
    assert status == 200
    assert json.loads(body) == []


# ---------------------------------------------------------------------------
# POST /api/v1/templates
# ---------------------------------------------------------------------------

def test_post_templates_adds_mock_and_serves_it(hmock):
    s = _start(hmock, _files(_mock("fs", "/fs", "fs-body")))
    new = [_mock("api1", "/api1", "api-one"), _mock("api2", "/api2", "api-two", method="POST")]
    status, _, body = s.admin("POST", "/api/v1/templates", new)
    assert status == 200
    returned = json.loads(body)
    assert isinstance(returned, list)
    assert sorted(m["key"] for m in returned) == ["api1", "api2"]
    _eventually(lambda: _get(s, "/api1"), (200, "api-one"))
    _eventually(lambda: _get(s, "/api2", method="POST", body=""), (200, "api-two"))
    assert _get(s, "/fs") == (200, "fs-body")
    assert _template_keys(s) == ["api1", "api2", "fs"]


def test_post_templates_updates_existing_api_mock(hmock):
    s = _start(hmock, _files())
    assert s.admin("POST", "/api/v1/templates", [_mock("m", "/m", "v1")])[0] == 200
    _eventually(lambda: _get(s, "/m"), (200, "v1"))
    assert s.admin("POST", "/api/v1/templates", [_mock("m", "/m", "v2")])[0] == 200
    _eventually(lambda: _get(s, "/m"), (200, "v2"))
    assert _template_keys(s) == ["m"]


def test_post_templates_overrides_filesystem_mock_with_same_key(hmock):
    s = _start(hmock, _files(_mock("dup", "/dup", "from-fs")))
    assert _get(s, "/dup") == (200, "from-fs")
    assert s.admin("POST", "/api/v1/templates", [_mock("dup", "/dup", "from-api")])[0] == 200
    _eventually(lambda: _get(s, "/dup"), (200, "from-api"))
    assert _template_keys(s) == ["dup"]


def test_post_templates_accumulates_across_posts(hmock):
    s = _start(hmock, _files())
    assert s.admin("POST", "/api/v1/templates", [_mock("a", "/a", "A")])[0] == 200
    assert s.admin("POST", "/api/v1/templates", [_mock("b", "/b", "B")])[0] == 200
    _eventually(lambda: (_get(s, "/a"), _get(s, "/b")), ((200, "A"), (200, "B")))
    assert _template_keys(s) == ["a", "b"]


@pytest.mark.parametrize("payload", [
    "this is {not json",
    [{"expect": {"http": {"method": "GET", "path": "/nokey"}}}],
    [{"key": "", "expect": {"http": {"method": "GET", "path": "/emptykey"}}}],
    [{"key": "badkind", "kind": "Nonsense"}],
    [{"key": "tworeplies", "expect": {"http": {"method": "GET", "path": "/x"}},
      "actions": [{"reply_http": {"status_code": 200, "body": "a"}},
                  {"reply_http": {"status_code": 200, "body": "b"}}]}],
])
def test_post_templates_validation_failure(hmock, payload):
    s = _start(hmock, _files(_mock("fs", "/fs", "fs-body")))
    status, _, body = s.admin("POST", "/api/v1/templates", payload)
    assert status == 400
    assert body.strip() != ""
    assert _template_keys(s) == ["fs"]
    assert _get(s, "/fs") == (200, "fs-body")


def test_post_templates_invalid_batch_adds_nothing(hmock):
    s = _start(hmock, _files())
    payload = [_mock("good", "/good", "G"), {"expect": {"http": {"path": "/nokey"}}}]
    assert s.admin("POST", "/api/v1/templates", payload)[0] == 400
    assert _template_keys(s) == []
    assert _get(s, "/good")[0] == 404


# ---------------------------------------------------------------------------
# DELETE /api/v1/templates and /api/v1/templates/{key}
# ---------------------------------------------------------------------------

def test_delete_template_by_key(hmock):
    s = _start(hmock, _files(_mock("fs", "/fs", "fs-body")))
    s.admin("POST", "/api/v1/templates", [_mock("x", "/x", "X"), _mock("y", "/y", "Y")])
    _eventually(lambda: (_get(s, "/x"), _get(s, "/y")), ((200, "X"), (200, "Y")))
    status, _, _ = s.admin("DELETE", "/api/v1/templates/x")
    assert status == 204
    _eventually(lambda: _get(s, "/x")[0], 404)
    assert _get(s, "/y") == (200, "Y")
    assert _get(s, "/fs") == (200, "fs-body")
    assert _template_keys(s) == ["fs", "y"]


def test_delete_template_by_key_not_found(hmock):
    s = _start(hmock, _files(_mock("fs", "/fs", "fs-body")))
    assert s.admin("DELETE", "/api/v1/templates/never-added")[0] == 404
    # a filesystem-only key is not in the persistent store either
    assert s.admin("DELETE", "/api/v1/templates/fs")[0] == 404
    assert _get(s, "/fs") == (200, "fs-body")
    assert _template_keys(s) == ["fs"]


def test_delete_template_by_key_twice(hmock):
    s = _start(hmock, _files())
    s.admin("POST", "/api/v1/templates", [_mock("x", "/x", "X")])
    assert s.admin("DELETE", "/api/v1/templates/x")[0] == 204
    assert s.admin("DELETE", "/api/v1/templates/x")[0] == 404


def test_delete_api_mock_reveals_filesystem_mock_with_same_key(hmock):
    s = _start(hmock, _files(_mock("dup", "/dup", "from-fs")))
    s.admin("POST", "/api/v1/templates", [_mock("dup", "/dup", "from-api")])
    _eventually(lambda: _get(s, "/dup"), (200, "from-api"))
    assert s.admin("DELETE", "/api/v1/templates/dup")[0] == 204
    _eventually(lambda: _get(s, "/dup"), (200, "from-fs"))
    assert _template_keys(s) == ["dup"]


def test_delete_all_templates_keeps_filesystem_and_sets(hmock):
    s = _start(hmock, _files(_mock("fs", "/fs", "fs-body")))
    s.admin("POST", "/api/v1/templates", [_mock("a", "/a", "A"), _mock("b", "/b", "B")])
    assert s.admin("POST", "/api/v1/template_sets/s1", [_mock("s1m", "/s1m", "S1")])[0] == 200
    _eventually(lambda: (_get(s, "/a"), _get(s, "/s1m")), ((200, "A"), (200, "S1")))
    status, _, body = s.admin("DELETE", "/api/v1/templates")
    assert status == 204
    assert body == ""
    _eventually(lambda: (_get(s, "/a")[0], _get(s, "/b")[0]), (404, 404))
    assert _get(s, "/fs") == (200, "fs-body")
    assert _get(s, "/s1m") == (200, "S1")
    assert _template_keys(s) == ["fs", "s1m"]


def test_delete_all_templates_when_empty(hmock):
    s = _start(hmock, _files(_mock("fs", "/fs", "fs-body")))
    assert s.admin("DELETE", "/api/v1/templates")[0] == 204
    assert _template_keys(s) == ["fs"]


# ---------------------------------------------------------------------------
# Template sets
# ---------------------------------------------------------------------------

def test_template_set_create_and_serve(hmock):
    s = _start(hmock, _files(_mock("fs", "/fs", "fs-body")))
    payload = [_mock("t1", "/t1", "T1"), _mock("t2", "/t2", "T2")]
    status, _, body = s.admin("POST", "/api/v1/template_sets/alpha", payload)
    assert status == 200
    assert sorted(m["key"] for m in json.loads(body)) == ["t1", "t2"]
    _eventually(lambda: (_get(s, "/t1"), _get(s, "/t2")), ((200, "T1"), (200, "T2")))
    assert _template_keys(s) == ["fs", "t1", "t2"]


def test_template_set_post_replaces_whole_set(hmock):
    s = _start(hmock, _files())
    s.admin("POST", "/api/v1/template_sets/alpha", [_mock("t1", "/t1", "T1"), _mock("t2", "/t2", "T2")])
    _eventually(lambda: (_get(s, "/t1"), _get(s, "/t2")), ((200, "T1"), (200, "T2")))
    assert s.admin("POST", "/api/v1/template_sets/alpha", [_mock("t3", "/t3", "T3")])[0] == 200
    _eventually(lambda: (_get(s, "/t1")[0], _get(s, "/t2")[0], _get(s, "/t3")),
                (404, 404, (200, "T3")))
    assert _template_keys(s) == ["t3"]


def test_template_set_delete_leaves_other_sets_and_base(hmock):
    s = _start(hmock, _files(_mock("fs", "/fs", "fs-body")))
    s.admin("POST", "/api/v1/templates", [_mock("base", "/base", "BASE")])
    s.admin("POST", "/api/v1/template_sets/one", [_mock("o", "/o", "O")])
    s.admin("POST", "/api/v1/template_sets/two", [_mock("t", "/t", "T")])
    _eventually(lambda: (_get(s, "/base"), _get(s, "/o"), _get(s, "/t")),
                ((200, "BASE"), (200, "O"), (200, "T")))
    status, _, body = s.admin("DELETE", "/api/v1/template_sets/one")
    assert status == 204
    _eventually(lambda: _get(s, "/o")[0], 404)
    assert _get(s, "/t") == (200, "T")
    assert _get(s, "/base") == (200, "BASE")
    assert _get(s, "/fs") == (200, "fs-body")
    assert _template_keys(s) == ["base", "fs", "t"]


def test_template_set_not_affected_by_base_delete_by_key(hmock):
    s = _start(hmock, _files())
    s.admin("POST", "/api/v1/template_sets/one", [_mock("o", "/o", "O")])
    _eventually(lambda: _get(s, "/o"), (200, "O"))
    # key "o" exists only in a set, not in the base store
    assert s.admin("DELETE", "/api/v1/templates/o")[0] == 404
    assert _get(s, "/o") == (200, "O")


def test_template_set_validation_failure(hmock):
    s = _start(hmock, _files())
    status, _, body = s.admin("POST", "/api/v1/template_sets/bad",
                              [{"expect": {"http": {"method": "GET", "path": "/nokey"}}}])
    assert status == 400
    assert _template_keys(s) == []


# ---------------------------------------------------------------------------
# Persistence across restarts (external Redis backend)
# ---------------------------------------------------------------------------

def test_api_mocks_and_sets_persist_across_restart(hmock, fake_redis):
    files = _files(_mock("fs", "/fs", "fs-body"))
    env = _redis_env(fake_redis)
    s1 = _start(hmock, files, env)
    assert s1.admin("POST", "/api/v1/templates", [_mock("p", "/p", "persisted")])[0] == 200
    assert s1.admin("POST", "/api/v1/template_sets/keep",
                    [_mock("k", "/k", "kept")])[0] == 200
    _eventually(lambda: (_get(s1, "/p"), _get(s1, "/k")), ((200, "persisted"), (200, "kept")))
    s1.stop()

    s2 = _start(hmock, files, env)
    _eventually(lambda: (_get(s2, "/p"), _get(s2, "/k"), _get(s2, "/fs")),
                ((200, "persisted"), (200, "kept"), (200, "fs-body")))
    assert _template_keys(s2) == ["fs", "k", "p"]


def test_deletes_persist_across_restart(hmock, fake_redis):
    files = _files(_mock("fs", "/fs", "fs-body"))
    env = _redis_env(fake_redis)
    s1 = _start(hmock, files, env)
    s1.admin("POST", "/api/v1/templates", [_mock("a", "/a", "A"), _mock("b", "/b", "B")])
    s1.admin("POST", "/api/v1/template_sets/one", [_mock("o", "/o", "O")])
    s1.admin("POST", "/api/v1/template_sets/two", [_mock("t", "/t", "T")])
    assert s1.admin("DELETE", "/api/v1/templates/a")[0] == 204
    assert s1.admin("DELETE", "/api/v1/template_sets/one")[0] == 204
    s1.stop()

    s2 = _start(hmock, files, env)
    _eventually(lambda: (_get(s2, "/a")[0], _get(s2, "/b"), _get(s2, "/o")[0], _get(s2, "/t")),
                (404, (200, "B"), 404, (200, "T")))
    assert _template_keys(s2) == ["b", "fs", "t"]
    assert s2.admin("DELETE", "/api/v1/templates/b")[0] == 204
    assert s2.admin("DELETE", "/api/v1/templates/a")[0] == 404


def test_persisted_mock_overrides_filesystem_mock_after_restart(hmock, fake_redis):
    files = _files(_mock("dup", "/dup", "from-fs"))
    env = _redis_env(fake_redis)
    s1 = _start(hmock, files, env)
    s1.admin("POST", "/api/v1/templates", [_mock("dup", "/dup", "from-api")])
    _eventually(lambda: _get(s1, "/dup"), (200, "from-api"))
    s1.stop()
    s2 = _start(hmock, files, env)
    _eventually(lambda: _get(s2, "/dup"), (200, "from-api"))
    assert _template_keys(s2) == ["dup"]


def test_persistent_storage_uses_internal_keyspace(hmock, fake_redis):
    s = _start(hmock, _files(), _redis_env(fake_redis))
    s.admin("POST", "/api/v1/templates", [_mock("p", "/p", "P")])
    s.admin("POST", "/api/v1/template_sets/myset", [_mock("q", "/q", "Q")])
    _eventually(lambda: (_get(s, "/p"), _get(s, "/q")), ((200, "P"), (200, "Q")))
    with fake_redis.lock:
        keys = list(fake_redis.data)
    assert "__hmock_internal:templates" in keys
    assert keys, keys
    assert all(k.startswith("__hmock_internal:") for k in keys), keys
    assert len(keys) >= 2  # template set stored separately from base templates


# ---------------------------------------------------------------------------
# Reserved Redis keyspace
# ---------------------------------------------------------------------------

def _reserved_files(key):
    return _files(
        _mock("probe", "/probe", "executed", method="POST",
              condition='{{ $x := redisDo "SET" "%s" "SENTINEL-VALUE" }}true' % key),
        _mock("fallback", "/probe", "blocked", method="POST"),
        _mock("read", "/read", '[{{ redisDo "GET" "%s" }}]' % key),
        _mock("plain", "/plain", '[{{ redisDo "SET" "normal:key" "fine" }}]'),
    )


@pytest.mark.parametrize("key", [
    "__hmock_internal:templates",
    "__hmock_internal:template_sets:myset",
    "__hmock_internal:anything",
])
def test_redis_do_blocks_internal_keyspace(hmock, key):
    s = _start(hmock, _reserved_files(key))
    # render error in condition => behavior skipped
    assert _get(s, "/probe", method="POST", body="") == (200, "blocked")
    # render error in body => empty body
    assert _get(s, "/read") == (200, "")
    # normal keys still work
    assert _get(s, "/plain") == (200, "[OK]")


def test_redis_do_blocked_command_not_executed(hmock, fake_redis):
    s = _start(hmock, _files(
        _mock("w", "/w", '{{ redisDo "SET" "__hmock_internal:templates" "SENTINEL-VALUE" }}done'),
        _mock("w2", "/w2", '{{ redisDo "DEL" "__hmock_internal:templates" }}done'),
        _mock("ok", "/ok", '[{{ redisDo "SET" "visible:key" "SENTINEL-OK" }}]'),
    ), _redis_env(fake_redis))
    s.admin("POST", "/api/v1/templates", [_mock("p", "/p", "P")])
    _eventually(lambda: _get(s, "/p"), (200, "P"))
    assert _get(s, "/w") == (200, "")
    assert _get(s, "/w2") == (200, "")
    assert _get(s, "/ok") == (200, "[OK]")
    with fake_redis.lock:
        cmds = [list(c) for c in fake_redis.commands]
    assert not any("SENTINEL-VALUE" in c for c in cmds), cmds
    assert any("SENTINEL-OK" in c for c in cmds)
    assert not any(c[0].upper() in ("DEL", "UNLINK") and "__hmock_internal:templates" in c
                   for c in cmds), cmds
    # stored templates untouched
    assert _get(s, "/p") == (200, "P")
    assert "p" in _template_keys(s)


def test_redis_do_blocks_internal_keyspace_in_memory_store_after_api_post(hmock):
    s = _start(hmock, _files(
        _mock("del", "/del", '{{ redisDo "DEL" "__hmock_internal:templates" }}x'),
    ))
    s.admin("POST", "/api/v1/templates", [_mock("p", "/p", "P")])
    _eventually(lambda: _get(s, "/p"), (200, "P"))
    assert _get(s, "/del") == (200, "")
    time.sleep(0.2)
    assert _get(s, "/p") == (200, "P")
    assert sorted(_template_keys(s)) == ["del", "p"]
