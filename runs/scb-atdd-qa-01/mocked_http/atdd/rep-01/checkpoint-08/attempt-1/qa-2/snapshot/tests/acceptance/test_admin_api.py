"""Acceptance tests for checkpoint 5: admin API, template sets, persistent
storage of API-added mocks and the reserved ``__hmock_internal:*`` Redis
keyspace.

Every server gets its own admin port (see conftest).  Changes made through
the admin API only have to become visible "within the reload window", so
the tests poll the mock server until the expected state is observed (with a
generous bound) instead of relying on timing.

Persistence across process restarts is exercised with an external Redis
backend (``HM_REDIS_TYPE=redis``) served by a small in-process fake RESP
server, whose data outlives the hmock process.
"""
import fnmatch
import json
import socket
import threading
import time

import pytest

RELOAD_WAIT = 20.0


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _mock(key, path, body, method="GET", status=200):
    return {
        "key": key,
        "expect": {"http": {"method": method, "path": path}},
        "actions": [
            {
                "reply_http": {
                    "status_code": status,
                    "headers": {"Content-Type": "text/plain"},
                    "body": body,
                }
            }
        ],
    }


def _file(*mocks):
    return json.dumps(list(mocks), indent=2) + "\n"


def _start(hmock, files=None, env=None):
    srv = hmock(files or {}, env=env)
    srv.wait_admin()
    return srv


def _wait_for(srv, path, pred, method="GET"):
    """Poll the mock server until pred(response) holds; return the last response."""
    deadline = time.monotonic() + RELOAD_WAIT
    while True:
        r = srv.request(method, path)
        if pred(r):
            return r
        if time.monotonic() > deadline:
            return r
        time.sleep(0.1)


def _wait_body(srv, path, text, method="GET"):
    r = _wait_for(srv, path, lambda r: r.status == 200 and r.text == text, method)
    assert (r.status, r.text) == (200, text), srv.logs()
    return r


def _wait_404(srv, path, method="GET"):
    r = _wait_for(srv, path, lambda r: r.status == 404, method)
    assert r.status == 404, (r.status, r.text)
    return r


def _keys(resp):
    data = json.loads(resp.text)
    assert isinstance(data, list)
    return [m.get("key") for m in data]


def _wait_keys(srv, pred):
    deadline = time.monotonic() + RELOAD_WAIT
    while True:
        r = srv.admin("GET", "/api/v1/templates")
        assert r.status == 200
        keys = _keys(r)
        if pred(keys) or time.monotonic() > deadline:
            return keys
        time.sleep(0.1)


# --------------------------------------------------------------------------
# Fake Redis server (RESP2), data kept in the test process
# --------------------------------------------------------------------------

class FakeRedis:
    def __init__(self):
        self.data = {}
        self.commands = []
        self.lock = threading.Lock()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        self.url = "redis://127.0.0.1:%d" % self.port
        self.closed = False
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass

    def _accept(self):
        while not self.closed:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    # -- RESP parsing ------------------------------------------------------
    @staticmethod
    def _readline(f):
        line = f.readline()
        if not line:
            raise EOFError
        return line.rstrip(b"\r\n")

    def _read_cmd(self, f):
        line = self._readline(f)
        if line.startswith(b"*"):
            n = int(line[1:])
            parts = []
            for _ in range(n):
                hdr = self._readline(f)
                ln = int(hdr[1:])
                data = f.read(ln + 2)
                if len(data) < ln + 2:
                    raise EOFError
                parts.append(data[:ln].decode("utf-8"))
            return parts
        return line.decode("utf-8").split()

    @staticmethod
    def _enc(v):
        if v is None:
            return b"$-1\r\n"
        if isinstance(v, Exception):
            return ("-ERR %s\r\n" % v).encode()
        if isinstance(v, bool):
            return b":%d\r\n" % int(v)
        if isinstance(v, int):
            return b":%d\r\n" % v
        if isinstance(v, tuple) and len(v) == 2 and v[0] == "+":
            return ("+%s\r\n" % v[1]).encode()
        if isinstance(v, list):
            return b"*%d\r\n" % len(v) + b"".join(FakeRedis._enc(x) for x in v)
        b = str(v).encode("utf-8")
        return b"$%d\r\n%s\r\n" % (len(b), b)

    def _serve(self, conn):
        f = conn.makefile("rb")
        try:
            while True:
                try:
                    parts = self._read_cmd(f)
                except (EOFError, ValueError, OSError):
                    return
                if not parts:
                    continue
                with self.lock:
                    self.commands.append(list(parts))
                    try:
                        res = self._exec(parts[0].upper(), parts[1:])
                    except Exception as e:  # noqa: BLE001
                        res = e
                conn.sendall(self._enc(res))
        finally:
            try:
                f.close()
                conn.close()
            except OSError:
                pass

    def _t(self, key, typ, create=False):
        v = self.data.get(key)
        if v is None:
            if create:
                v = self.data[key] = typ()
            return v
        if not isinstance(v, typ):
            raise ValueError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return v

    def _exec(self, cmd, a):
        d = self.data
        if cmd in ("PING",):
            return ("+", "PONG")
        if cmd in ("SELECT", "AUTH", "CLIENT", "READONLY"):
            return ("+", "OK")
        if cmd == "SET":
            d[a[0]] = a[1]
            return ("+", "OK")
        if cmd == "GET":
            return self._t(a[0], str)
        if cmd == "MGET":
            return [d.get(k) if isinstance(d.get(k), str) else None for k in a]
        if cmd == "DEL":
            n = 0
            for k in a:
                if k in d:
                    del d[k]
                    n += 1
            return n
        if cmd == "EXISTS":
            return sum(1 for k in a if k in d)
        if cmd == "TYPE":
            v = d.get(a[0])
            return ("+", {str: "string", list: "list", dict: "hash", set: "set"}.get(type(v), "none"))
        if cmd == "KEYS":
            return sorted(k for k in d if fnmatch.fnmatchcase(k, a[0]))
        if cmd == "SCAN":
            pat = "*"
            for i in range(1, len(a) - 1):
                if a[i].upper() == "MATCH":
                    pat = a[i + 1]
            return ["0", sorted(k for k in d if fnmatch.fnmatchcase(k, pat))]
        if cmd in ("EXPIRE", "PERSIST"):
            return 1 if a[0] in d else 0
        if cmd in ("FLUSHDB", "FLUSHALL"):
            d.clear()
            return ("+", "OK")
        if cmd in ("RPUSH", "LPUSH"):
            lst = self._t(a[0], list, create=True)
            for v in a[1:]:
                if cmd == "RPUSH":
                    lst.append(v)
                else:
                    lst.insert(0, v)
            return len(lst)
        if cmd == "LRANGE":
            lst = self._t(a[0], list) or []
            s, e = int(a[1]), int(a[2])
            n = len(lst)
            if s < 0:
                s = max(n + s, 0)
            if e < 0:
                e = n + e
            return lst[s:e + 1]
        if cmd == "LLEN":
            return len(self._t(a[0], list) or [])
        if cmd in ("LPOP", "RPOP"):
            lst = self._t(a[0], list)
            if not lst:
                return None
            v = lst.pop(0 if cmd == "LPOP" else -1)
            if not lst:
                del d[a[0]]
            return v
        if cmd in ("HSET", "HMSET"):
            h = self._t(a[0], dict, create=True)
            n = 0
            for i in range(1, len(a) - 1, 2):
                if a[i] not in h:
                    n += 1
                h[a[i]] = a[i + 1]
            return ("+", "OK") if cmd == "HMSET" else n
        if cmd == "HGET":
            return (self._t(a[0], dict) or {}).get(a[1])
        if cmd == "HMGET":
            h = self._t(a[0], dict) or {}
            return [h.get(k) for k in a[1:]]
        if cmd == "HGETALL":
            out = []
            for k, v in (self._t(a[0], dict) or {}).items():
                out += [k, v]
            return out
        if cmd in ("HKEYS", "HVALS", "HLEN"):
            h = self._t(a[0], dict) or {}
            return {"HKEYS": list(h.keys()), "HVALS": list(h.values()), "HLEN": len(h)}[cmd]
        if cmd == "HEXISTS":
            return int(a[1] in (self._t(a[0], dict) or {}))
        if cmd == "HDEL":
            h = self._t(a[0], dict) or {}
            n = 0
            for k in a[1:]:
                if k in h:
                    del h[k]
                    n += 1
            if a[0] in d and not h:
                del d[a[0]]
            return n
        if cmd == "SADD":
            s = self._t(a[0], set, create=True)
            n = len([x for x in a[1:] if x not in s])
            s.update(a[1:])
            return n
        if cmd == "SREM":
            s = self._t(a[0], set) or set()
            n = len([x for x in a[1:] if x in s])
            s.difference_update(a[1:])
            if a[0] in d and not s:
                del d[a[0]]
            return n
        if cmd == "SMEMBERS":
            return sorted(self._t(a[0], set) or set())
        raise ValueError("unknown command '%s'" % cmd)


@pytest.fixture
def fake_redis():
    r = FakeRedis()
    yield r
    r.close()


def _redis_env(fake):
    return {"HM_REDIS_TYPE": "redis", "HM_REDIS_URL": fake.url}


# --------------------------------------------------------------------------
# Admin server basics
# --------------------------------------------------------------------------

def test_health(hmock):
    srv = _start(hmock)
    r = srv.admin("GET", "/api/v1/health")
    assert r.status == 200
    assert json.loads(r.text) == {"status": "OK"}


def test_admin_server_can_be_disabled(hmock):
    srv = hmock({"m.yaml": _file(_mock("a", "/a", "A"))},
                env={"HM_ADMIN_HTTP_ENABLED": "false"})
    assert srv.request("GET", "/a").text == "A"
    with pytest.raises(OSError):
        with socket.create_connection(("127.0.0.1", srv.admin_port), timeout=2):
            pass


def test_admin_api_is_not_served_on_mock_port(hmock):
    srv = _start(hmock)
    assert srv.request("GET", "/api/v1/health").status == 404


def test_get_templates_lists_filesystem_mocks(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs1", "/fs1", "one"), _mock("fs2", "/fs2", "two"))})
    r = srv.admin("GET", "/api/v1/templates")
    assert r.status == 200
    assert sorted(_keys(r)) == ["fs1", "fs2"]


# --------------------------------------------------------------------------
# POST /api/v1/templates
# --------------------------------------------------------------------------

def test_post_templates_adds_mock_served_and_listed(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs", "/fs", "fs"))})
    assert srv.request("GET", "/api1").status == 404
    r = srv.admin("POST", "/api/v1/templates", [_mock("api1", "/api1", "from api")])
    assert r.status == 200, r.text
    assert [m["key"] for m in json.loads(r.text)] == ["api1"]
    _wait_body(srv, "/api1", "from api")
    assert srv.request("GET", "/fs").text == "fs"
    assert sorted(_keys(srv.admin("GET", "/api/v1/templates"))) == ["api1", "fs"]


def test_post_templates_accepts_yaml_body(hmock):
    srv = _start(hmock)
    yaml_body = (
        "- key: y1\n"
        "  expect:\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /y1\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 201\n"
        "        body: yaml ok\n"
    )
    r = srv.admin("POST", "/api/v1/templates", yaml_body, headers={"Content-Type": "application/yaml"})
    assert r.status == 200, r.text
    r = _wait_for(srv, "/y1", lambda r: r.status == 201)
    assert (r.status, r.text) == (201, "yaml ok")


def test_post_templates_updates_existing_api_mock(hmock):
    srv = _start(hmock)
    assert srv.admin("POST", "/api/v1/templates", [_mock("u", "/u", "v1")]).status == 200
    _wait_body(srv, "/u", "v1")
    assert srv.admin("POST", "/api/v1/templates", [_mock("u", "/u", "v2")]).status == 200
    _wait_body(srv, "/u", "v2")
    assert _keys(srv.admin("GET", "/api/v1/templates")).count("u") == 1


def test_post_templates_overrides_filesystem_mock_with_same_key(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("same", "/same", "fs"))})
    assert srv.request("GET", "/same").text == "fs"
    assert srv.admin("POST", "/api/v1/templates", [_mock("same", "/same", "api")]).status == 200
    _wait_body(srv, "/same", "api")
    assert _keys(srv.admin("GET", "/api/v1/templates")).count("same") == 1


def test_post_templates_multiple_posts_accumulate(hmock):
    srv = _start(hmock)
    assert srv.admin("POST", "/api/v1/templates", [_mock("p1", "/p1", "1")]).status == 200
    assert srv.admin("POST", "/api/v1/templates",
                     [_mock("p2", "/p2", "2"), _mock("p3", "/p3", "3")]).status == 200
    _wait_body(srv, "/p3", "3")
    _wait_body(srv, "/p2", "2")
    _wait_body(srv, "/p1", "1")


def test_post_templates_supports_abstract_and_extend(hmock):
    srv = _start(hmock)
    parent = {
        "key": "base",
        "kind": "AbstractBehavior",
        "expect": {"http": {"method": "GET"}},
        "actions": [{"reply_http": {"status_code": 200, "body": "inherited"}}],
    }
    child = {"key": "child", "extend": "base", "expect": {"http": {"path": "/child"}}}
    assert srv.admin("POST", "/api/v1/templates", [parent, child]).status == 200
    _wait_body(srv, "/child", "inherited")


def test_post_templates_missing_key_is_400_and_not_applied(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs", "/fs", "fs"))})
    bad = _mock("x", "/bad", "bad")
    del bad["key"]
    r = srv.admin("POST", "/api/v1/templates", [_mock("good", "/good", "good"), bad])
    assert r.status == 400
    assert r.text.strip() != ""
    # a later valid change becomes visible; the rejected batch never does
    assert srv.admin("POST", "/api/v1/templates", [_mock("later", "/later", "later")]).status == 200
    _wait_body(srv, "/later", "later")
    assert srv.request("GET", "/good").status == 404
    assert srv.request("GET", "/bad").status == 404
    assert sorted(_keys(srv.admin("GET", "/api/v1/templates"))) == ["fs", "later"]


def test_post_templates_malformed_body_is_400(hmock):
    srv = _start(hmock)
    r = srv.admin("POST", "/api/v1/templates", "[{this is: not valid",
                  headers={"Content-Type": "application/json"})
    assert r.status == 400
    assert r.text.strip() != ""


def test_post_templates_invalid_action_is_400(hmock):
    srv = _start(hmock)
    bad = {"key": "k", "expect": {"http": {"method": "GET", "path": "/k"}},
           "actions": [{"reply_http": {"status_code": "abc"}}]}
    assert srv.admin("POST", "/api/v1/templates", [bad]).status == 400
    bad2 = {"key": "k", "expect": {"http": {"method": "GET", "path": "/k"}},
            "actions": [{"no_such_action": {}}]}
    assert srv.admin("POST", "/api/v1/templates", [bad2]).status == 400
    assert srv.request("GET", "/k").status == 404


# --------------------------------------------------------------------------
# DELETE /api/v1/templates[/{key}]
# --------------------------------------------------------------------------

def test_delete_single_api_template(hmock):
    srv = _start(hmock)
    assert srv.admin("POST", "/api/v1/templates",
                     [_mock("d1", "/d1", "1"), _mock("d2", "/d2", "2")]).status == 200
    _wait_body(srv, "/d1", "1")
    r = srv.admin("DELETE", "/api/v1/templates/d1")
    assert r.status == 204
    assert r.body == b""
    _wait_404(srv, "/d1")
    assert srv.request("GET", "/d2").text == "2"
    assert _keys(srv.admin("GET", "/api/v1/templates")) == ["d2"]


def test_delete_unknown_template_is_404(hmock):
    srv = _start(hmock)
    assert srv.admin("DELETE", "/api/v1/templates/nope").status == 404


def test_delete_filesystem_only_key_is_404_and_mock_kept(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fsonly", "/fsonly", "kept"))})
    assert srv.admin("DELETE", "/api/v1/templates/fsonly").status == 404
    assert srv.request("GET", "/fsonly").text == "kept"
    assert _keys(srv.admin("GET", "/api/v1/templates")) == ["fsonly"]


def test_delete_api_override_restores_filesystem_mock(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("same", "/same", "fs"))})
    assert srv.admin("POST", "/api/v1/templates", [_mock("same", "/same", "api")]).status == 200
    _wait_body(srv, "/same", "api")
    assert srv.admin("DELETE", "/api/v1/templates/same").status == 204
    _wait_body(srv, "/same", "fs")
    # the persisted copy is gone now
    assert srv.admin("DELETE", "/api/v1/templates/same").status == 404


def test_delete_all_api_templates_keeps_filesystem_and_sets(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs", "/fs", "fs"))})
    assert srv.admin("POST", "/api/v1/templates",
                     [_mock("a1", "/a1", "1"), _mock("a2", "/a2", "2")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/s1", [_mock("s1m", "/s1m", "set")]).status == 200
    _wait_body(srv, "/a2", "2")
    _wait_body(srv, "/s1m", "set")
    r = srv.admin("DELETE", "/api/v1/templates")
    assert r.status == 204
    _wait_404(srv, "/a1")
    _wait_404(srv, "/a2")
    assert srv.request("GET", "/fs").text == "fs"
    assert srv.request("GET", "/s1m").text == "set"
    assert srv.admin("DELETE", "/api/v1/templates/a1").status == 404


# --------------------------------------------------------------------------
# Template sets
# --------------------------------------------------------------------------

def test_template_set_post_serves_mocks(hmock):
    srv = _start(hmock)
    r = srv.admin("POST", "/api/v1/template_sets/alpha",
                  [_mock("al1", "/al1", "alpha one"), _mock("al2", "/al2", "alpha two")])
    assert r.status == 200, r.text
    assert sorted(m["key"] for m in json.loads(r.text)) == ["al1", "al2"]
    _wait_body(srv, "/al1", "alpha one")
    _wait_body(srv, "/al2", "alpha two")
    keys = _wait_keys(srv, lambda k: "al1" in k and "al2" in k)
    assert "al1" in keys and "al2" in keys


def test_template_set_post_replaces_whole_set(hmock):
    srv = _start(hmock)
    assert srv.admin("POST", "/api/v1/template_sets/s",
                     [_mock("old1", "/old1", "o1"), _mock("keep", "/keep", "k1")]).status == 200
    _wait_body(srv, "/old1", "o1")
    assert srv.admin("POST", "/api/v1/template_sets/s",
                     [_mock("keep", "/keep", "k2"), _mock("new", "/new", "n")]).status == 200
    _wait_body(srv, "/new", "n")
    _wait_body(srv, "/keep", "k2")
    _wait_404(srv, "/old1")


def test_template_sets_are_isolated(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs", "/fs", "fs"))})
    assert srv.admin("POST", "/api/v1/templates", [_mock("base", "/base", "base")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/one", [_mock("one", "/one", "1")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/two", [_mock("two", "/two", "2")]).status == 200
    _wait_body(srv, "/one", "1")
    _wait_body(srv, "/two", "2")
    _wait_body(srv, "/base", "base")
    # replacing set "one" does not touch set "two"
    assert srv.admin("POST", "/api/v1/template_sets/one", [_mock("one_b", "/one_b", "1b")]).status == 200
    _wait_body(srv, "/one_b", "1b")
    _wait_404(srv, "/one")
    assert srv.request("GET", "/two").text == "2"
    # deleting set "one" leaves set "two", base API and filesystem mocks
    r = srv.admin("DELETE", "/api/v1/template_sets/one")
    assert r.status == 204
    _wait_404(srv, "/one_b")
    assert srv.request("GET", "/two").text == "2"
    assert srv.request("GET", "/base").text == "base"
    assert srv.request("GET", "/fs").text == "fs"



# --------------------------------------------------------------------------
# Reserved Redis keyspace
# --------------------------------------------------------------------------

def test_redis_do_on_internal_templates_key_is_render_error(hmock):
    srv = _start(hmock, {"m.yaml": _file(
        _mock("get", "/get", '{{ redisDo "GET" "__hmock_internal:templates" }}'),
        _mock("hget", "/hget", '{{ redisDo "HGETALL" "__hmock_internal:templates" }}'),
        _mock("keys", "/ok", '{{ redisDo "SET" "normal" "v" }}{{ redisDo "GET" "normal" }}'),
    )})
    assert srv.request("GET", "/get").status == 500
    assert srv.request("GET", "/hget").status == 500
    r = srv.request("GET", "/ok")
    assert (r.status, r.text) == (200, "OKv")  # SET prints its reply "OK"


def test_redis_do_cannot_delete_persisted_templates(hmock):
    srv = _start(hmock, {"m.yaml": _file(
        {
            "key": "wipe",
            "expect": {"http": {"method": "POST", "path": "/wipe"}},
            "actions": [
                {"redis": [
                    '{{ redisDo "DEL" "__hmock_internal:templates" }}',
                    '{{ redisDo "DEL" "__hmock_internal:template_sets:s" }}',
                ]},
                {"reply_http": {"status_code": 200, "body": "done"}},
            ],
        },
    )})
    assert srv.admin("POST", "/api/v1/templates", [_mock("api", "/api", "still here")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/s", [_mock("setm", "/setm", "set here")]).status == 200
    _wait_body(srv, "/api", "still here")
    _wait_body(srv, "/setm", "set here")
    srv.request("POST", "/wipe")
    assert srv.admin("DELETE", "/api/v1/templates/api").status == 204
    assert srv.admin("POST", "/api/v1/templates", [_mock("api2", "/api2", "again")]).status == 200
    _wait_body(srv, "/api2", "again")
    _wait_404(srv, "/api")
    assert srv.request("GET", "/setm").text == "set here"


def test_redis_do_blocked_command_not_executed(hmock, fake_redis):
    srv = _start(hmock, {"m.yaml": _file(
        _mock("set", "/set", '{{ redisDo "SET" "__hmock_internal:probe_x" "evil" }}'),
        _mock("del", "/del", '{{ redisDo "DEL" "harmless" "__hmock_internal:probe_y" }}'),
        _mock("ok", "/ok", '{{ redisDo "SET" "plain_probe" "v" }}ok'),
    )}, env=_redis_env(fake_redis))
    assert srv.request("GET", "/set").status == 500
    assert srv.request("GET", "/del").status == 500
    r = srv.request("GET", "/ok")
    assert (r.status, r.text) == (200, "OKok")  # SET prints its reply "OK"
    with fake_redis.lock:
        cmds = [list(c) for c in fake_redis.commands]
        data = dict(fake_redis.data)
    assert not any("__hmock_internal:probe" in p for c in cmds for p in c), cmds
    assert "__hmock_internal:probe_x" not in data
    assert data.get("plain_probe") == "v"


# --------------------------------------------------------------------------
# Persistence across restarts (external Redis backend)
# --------------------------------------------------------------------------

def test_api_mocks_survive_restart(hmock, fake_redis):
    files = {"m.yaml": _file(_mock("fs", "/fs", "fs"), _mock("over", "/over", "fs-over"))}
    env = _redis_env(fake_redis)
    srv = _start(hmock, files, env)
    assert srv.admin("POST", "/api/v1/templates",
                     [_mock("persist", "/persist", "persisted"),
                      _mock("over", "/over", "api-over")]).status == 200
    _wait_body(srv, "/persist", "persisted")
    _wait_body(srv, "/over", "api-over")
    srv.stop()

    srv2 = _start(hmock, files, env)
    _wait_body(srv2, "/persist", "persisted")
    _wait_body(srv2, "/over", "api-over")
    assert srv2.request("GET", "/fs").text == "fs"
    keys = _keys(srv2.admin("GET", "/api/v1/templates"))
    assert sorted(keys) == ["fs", "over", "persist"]


def test_template_sets_survive_restart_and_delete_is_persisted(hmock, fake_redis):
    env = _redis_env(fake_redis)
    srv = _start(hmock, {}, env)
    assert srv.admin("POST", "/api/v1/template_sets/a", [_mock("am", "/am", "A")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/b", [_mock("bm", "/bm", "B")]).status == 200
    assert srv.admin("POST", "/api/v1/templates", [_mock("x", "/x", "X"), _mock("y", "/y", "Y")]).status == 200
    _wait_body(srv, "/am", "A")
    _wait_body(srv, "/bm", "B")
    _wait_body(srv, "/y", "Y")
    assert srv.admin("DELETE", "/api/v1/template_sets/a").status == 204
    assert srv.admin("DELETE", "/api/v1/templates/x").status == 204
    _wait_404(srv, "/am")
    _wait_404(srv, "/x")
    srv.stop()

    srv2 = _start(hmock, {}, env)
    _wait_body(srv2, "/bm", "B")
    _wait_body(srv2, "/y", "Y")
    assert srv2.request("GET", "/am").status == 404
    assert srv2.request("GET", "/x").status == 404
    assert srv2.admin("DELETE", "/api/v1/templates/x").status == 404


def test_delete_all_is_persisted_across_restart(hmock, fake_redis):
    env = _redis_env(fake_redis)
    srv = _start(hmock, {}, env)
    assert srv.admin("POST", "/api/v1/templates", [_mock("gone", "/gone", "g")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/s", [_mock("sm", "/sm", "S")]).status == 200
    _wait_body(srv, "/gone", "g")
    assert srv.admin("DELETE", "/api/v1/templates").status == 204
    _wait_404(srv, "/gone")
    srv.stop()

    srv2 = _start(hmock, {}, env)
    _wait_body(srv2, "/sm", "S")
    assert srv2.request("GET", "/gone").status == 404


def test_user_redis_data_does_not_leak_into_templates(hmock, fake_redis):
    env = _redis_env(fake_redis)
    srv = _start(hmock, {"m.yaml": _file(
        _mock("w", "/w", '{{ redisDo "SET" "templates" "junk" }}{{ redisDo "HSET" "hmock" "k" "v" }}ok'),
    )}, env)
    assert srv.request("GET", "/w").text == "OK1ok"  # SET prints "OK", HSET prints 1
    assert srv.admin("POST", "/api/v1/templates", [_mock("a", "/a", "A")]).status == 200
    _wait_body(srv, "/a", "A")
    assert sorted(_keys(srv.admin("GET", "/api/v1/templates"))) == ["a", "w"]
