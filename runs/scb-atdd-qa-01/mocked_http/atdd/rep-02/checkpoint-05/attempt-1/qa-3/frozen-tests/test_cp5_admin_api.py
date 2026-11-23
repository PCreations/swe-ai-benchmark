"""Acceptance tests for checkpoint 5: admin HTTP API (health, templates,
template sets) and the reserved `__hmock_internal:*` Redis keyspace.

The admin server listens on HM_ADMIN_HTTP_PORT (the conftest assigns a free
port per server). Mock definitions are submitted as a JSON array (JSON is also
valid YAML). Changes must become visible to the mock port within a bounded
reload window, so visibility checks poll with a generous deadline.
"""
import http.client
import json
import socket
import time

import pytest

MEM_ENV = {"HM_REDIS_TYPE": "memory"}
ADMIN_READY_TIMEOUT = 15.0
RELOAD_TIMEOUT = 20.0
JSON_HDRS = {"Content-Type": "application/json"}


class Admin:
    def __init__(self, port):
        self.port = port

    def request(self, method, path, body=None, headers=None):
        if body is not None and not isinstance(body, (bytes, str)):
            body = json.dumps(body)
            headers = dict(JSON_HDRS, **(headers or {}))
        if isinstance(body, str):
            body = body.encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()


def _wait_port(port, timeout=ADMIN_READY_TIMEOUT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _start(start_server, yaml="[]\n", env=None):
    srv = start_server({"mocks.yaml": yaml}, env=dict(MEM_ENV, **(env or {})))
    assert _wait_port(srv.admin_port), "admin server is not listening:\n" + srv.log_text()
    return srv, Admin(srv.admin_port)


def _behavior(key, path, body, method="GET"):
    return {
        "key": key,
        "kind": "Behavior",
        "expect": {"http": {"method": method, "path": path}},
        "actions": [{"reply_http": {"status_code": 200,
                                    "headers": {"Content-Type": "text/plain"},
                                    "body": body}}],
    }


def _eventually(fn, timeout=RELOAD_TIMEOUT):
    """Poll fn() until it returns truthy; return its last value."""
    deadline = time.monotonic() + timeout
    while True:
        val = fn()
        if val or time.monotonic() > deadline:
            return val
        time.sleep(0.2)


def _serves(srv, path, body):
    def check():
        r = srv.get(path)
        return r.status == 200 and r.text == body
    return _eventually(check)


def _gone(srv, path):
    return _eventually(lambda: srv.get(path).status == 404)


def _listed_keys(admin):
    status, data = admin.request("GET", "/api/v1/templates")
    assert status == 200, data
    arr = json.loads(data)
    assert isinstance(arr, list)
    return [m.get("key") for m in arr]


FS_YAML = """
- key: fs-mock
  kind: Behavior
  expect:
    http:
      method: GET
      path: /fs
  actions:
    - reply_http:
        status_code: 200
        headers:
          Content-Type: text/plain
        body: from-fs
"""


# ------------------------------------------------------------------ health


def test_health(start_server):
    _, admin = _start(start_server)
    status, data = admin.request("GET", "/api/v1/health")
    assert status == 200
    assert json.loads(data) == {"status": "OK"}


def test_admin_disabled(start_server):
    srv = start_server({"mocks.yaml": FS_YAML},
                       env=dict(MEM_ENV, HM_ADMIN_HTTP_ENABLED="false"))
    assert srv.get("/fs").text == "from-fs"
    with pytest.raises(OSError):
        with socket.create_connection(("127.0.0.1", srv.admin_port), timeout=2):
            pass


# --------------------------------------------------------------- templates


def test_get_templates_lists_filesystem_mocks(start_server):
    _, admin = _start(start_server, FS_YAML)
    assert "fs-mock" in _listed_keys(admin)


def test_post_template_is_served_and_listed(start_server):
    srv, admin = _start(start_server, FS_YAML)
    mock = _behavior("api-mock", "/api", "from-api")
    status, data = admin.request("POST", "/api/v1/templates", [mock])
    assert status == 200, data
    assert [m["key"] for m in json.loads(data)] == ["api-mock"]
    assert _serves(srv, "/api", "from-api")
    keys = _listed_keys(admin)
    assert "api-mock" in keys and "fs-mock" in keys
    # filesystem mock still active
    assert srv.get("/fs").text == "from-fs"


def test_post_template_updates_existing_api_mock(start_server):
    srv, admin = _start(start_server)
    assert admin.request("POST", "/api/v1/templates",
                         [_behavior("m", "/m", "v1")])[0] == 200
    assert _serves(srv, "/m", "v1")
    assert admin.request("POST", "/api/v1/templates",
                         [_behavior("m", "/m", "v2")])[0] == 200
    assert _serves(srv, "/m", "v2")
    assert _listed_keys(admin).count("m") == 1


def test_post_yaml_body(start_server):
    srv, admin = _start(start_server)
    yaml = """
- key: yaml-mock
  kind: Behavior
  expect:
    http:
      method: GET
      path: /y
  actions:
    - reply_http:
        status_code: 200
        body: yaml-ok
"""
    status, data = admin.request("POST", "/api/v1/templates", yaml,
                                 headers={"Content-Type": "application/yaml"})
    assert status == 200, data
    assert _serves(srv, "/y", "yaml-ok")


def test_api_mock_overrides_filesystem_mock_with_same_key(start_server):
    srv, admin = _start(start_server, FS_YAML)
    assert admin.request("POST", "/api/v1/templates",
                         [_behavior("fs-mock", "/fs", "from-api")])[0] == 200
    assert _serves(srv, "/fs", "from-api")
    assert _listed_keys(admin).count("fs-mock") == 1
    # deleting the API copy leaves the filesystem mock in place
    status, _ = admin.request("DELETE", "/api/v1/templates/fs-mock")
    assert status == 204
    assert _serves(srv, "/fs", "from-fs")


@pytest.mark.parametrize("payload", [
    [{"kind": "Behavior", "expect": {"http": {"method": "GET", "path": "/x"}}}],
    [{"key": "bad", "kind": "NoSuchKind"}],
    "this: is: not: valid: [",
])
def test_post_template_validation_error(start_server, payload):
    srv, admin = _start(start_server, FS_YAML)
    headers = {"Content-Type": "application/yaml"} if isinstance(payload, str) else None
    status, data = admin.request("POST", "/api/v1/templates", payload, headers=headers)
    assert status == 400, data
    assert data.strip()
    assert _listed_keys(admin) == ["fs-mock"]
    assert srv.get("/fs").text == "from-fs"


def test_delete_single_template(start_server):
    srv, admin = _start(start_server)
    assert admin.request("POST", "/api/v1/templates",
                         [_behavior("a", "/a", "A"), _behavior("b", "/b", "B")])[0] == 200
    assert _serves(srv, "/a", "A") and _serves(srv, "/b", "B")
    status, _ = admin.request("DELETE", "/api/v1/templates/a")
    assert status == 204
    assert _gone(srv, "/a")
    assert srv.get("/b").text == "B"
    keys = _listed_keys(admin)
    assert "a" not in keys and "b" in keys


def test_delete_unknown_template_is_404(start_server):
    _, admin = _start(start_server)
    status, _ = admin.request("DELETE", "/api/v1/templates/nope")
    assert status == 404


def test_delete_filesystem_only_key_is_404_and_keeps_mock(start_server):
    srv, admin = _start(start_server, FS_YAML)
    status, _ = admin.request("DELETE", "/api/v1/templates/fs-mock")
    assert status == 404
    assert srv.get("/fs").text == "from-fs"
    assert "fs-mock" in _listed_keys(admin)


def test_delete_all_templates_keeps_fs_and_sets(start_server):
    srv, admin = _start(start_server, FS_YAML)
    assert admin.request("POST", "/api/v1/templates",
                         [_behavior("a", "/a", "A")])[0] == 200
    assert admin.request("POST", "/api/v1/template_sets/s1",
                         [_behavior("s1-m", "/s1", "S1")])[0] == 200
    assert _serves(srv, "/a", "A") and _serves(srv, "/s1", "S1")
    status, _ = admin.request("DELETE", "/api/v1/templates")
    assert status == 204
    assert _gone(srv, "/a")
    assert srv.get("/fs").text == "from-fs"
    assert srv.get("/s1").text == "S1"
    keys = _listed_keys(admin)
    assert "a" not in keys and "fs-mock" in keys and "s1-m" in keys


# ----------------------------------------------------------- template sets


def test_template_set_create_replace_delete(start_server):
    srv, admin = _start(start_server, FS_YAML)
    status, data = admin.request("POST", "/api/v1/template_sets/set1",
                                 [_behavior("one", "/one", "1")])
    assert status == 200, data
    assert [m["key"] for m in json.loads(data)] == ["one"]
    assert _serves(srv, "/one", "1")
    assert "one" in _listed_keys(admin)

    # replacing the set drops mocks not in the new submission
    assert admin.request("POST", "/api/v1/template_sets/set1",
                         [_behavior("two", "/two", "2")])[0] == 200
    assert _serves(srv, "/two", "2")
    assert _gone(srv, "/one")

    status, _ = admin.request("DELETE", "/api/v1/template_sets/set1")
    assert status == 204
    assert _gone(srv, "/two")
    assert srv.get("/fs").text == "from-fs"


def test_template_sets_are_isolated(start_server):
    srv, admin = _start(start_server)
    assert admin.request("POST", "/api/v1/template_sets/s1",
                         [_behavior("m1", "/m1", "one")])[0] == 200
    assert admin.request("POST", "/api/v1/template_sets/s2",
                         [_behavior("m2", "/m2", "two")])[0] == 200
    assert admin.request("POST", "/api/v1/templates",
                         [_behavior("base", "/base", "b")])[0] == 200
    assert _serves(srv, "/m1", "one") and _serves(srv, "/m2", "two")
    assert _serves(srv, "/base", "b")
    assert admin.request("DELETE", "/api/v1/template_sets/s1")[0] == 204
    assert _gone(srv, "/m1")
    assert srv.get("/m2").text == "two"
    assert srv.get("/base").text == "b"


# ------------------------------------------------------- reserved keyspace


def _reserved_mock(key, path, tpl):
    return {
        "key": key, "kind": "Behavior",
        "expect": {"http": {"method": "GET", "path": path}},
        "actions": [{"reply_http": {"status_code": 200, "body": tpl}}],
    }


def test_redisdo_reserved_keyspace_is_render_error(start_server):
    yaml = """
- key: touch-internal
  expect:
    http:
      method: GET
      path: /touch
  actions:
    - reply_http:
        status_code: 200
        body: 'x{{ redisDo "SET" "__hmock_internal:foo" "bar" }}'
- key: ok
  expect:
    http:
      method: GET
      path: /ok
  actions:
    - reply_http:
        status_code: 200
        body: 'y{{ redisDo "SET" "public:foo" "bar" }}{{ redisDo "GET" "public:foo" }}'
"""
    srv, _ = _start(start_server, yaml)
    r = srv.get("/touch")
    assert r.status == 500, r.text
    r = srv.get("/ok")
    assert r.status == 200 and r.text == "yOKbar", r.text


def test_redisdo_cannot_delete_persisted_templates(start_server):
    yaml = """
- key: wipe
  expect:
    http:
      method: GET
      path: /wipe
  actions:
    - reply_http:
        status_code: 200
        body: '{{ redisDo "DEL" "__hmock_internal:templates" }}'
"""
    srv, admin = _start(start_server, yaml)
    assert admin.request("POST", "/api/v1/templates",
                         [_behavior("keep", "/keep", "kept")])[0] == 200
    assert _serves(srv, "/keep", "kept")
    assert srv.get("/wipe").status == 500
    # the blocked DEL did not run: the persisted mock is still listed/served
    assert "keep" in _listed_keys(admin)
    assert srv.get("/keep").text == "kept"


def test_redisdo_reserved_set_key_is_blocked(start_server):
    srv, admin = _start(start_server)
    assert admin.request("POST", "/api/v1/template_sets/myset",
                         [_behavior("in-set", "/in-set", "set-ok")])[0] == 200
    assert _serves(srv, "/in-set", "set-ok")
    assert admin.request("POST", "/api/v1/templates", [_reserved_mock(
        "probe", "/probe",
        '{{ redisDo "SET" "__hmock_internal:template_sets:myset" "junk" }}')])[0] == 200
    assert _eventually(lambda: srv.get("/probe").status == 500)
    assert srv.get("/in-set").text == "set-ok"
    assert "in-set" in _listed_keys(admin)
