"""Acceptance tests for problems reported by QA (checkpoint 5, round 1).

- "restart preserves fs and sets after delete all" (404 after restart): with
  the default configuration (no ``HM_REDIS_TYPE``, i.e. the embedded
  in-memory Redis) API-added mocks live only in process memory, so a
  template set is lost when the process restarts.  The specification asks
  for API-added mocks to survive process restarts without conditioning it on
  the Redis backend.  The test restarts the *same* instance (same working
  directory, templates directory, ports and environment).

- Checkpoint 1-4 regressions ("http log required fields", "normalizes
  whitespace in body template", "send http no body", "values in expect
  condition"): scenarios of earlier checkpoints know nothing about the admin
  server, so they run with whatever admin port is configured (default
  ``9998``).  When that port is not available, the program logs "failed to
  start admin http server" and exits, taking the mock server down with it:
  requests are then served by nobody (or by another process on that port:
  404, no log entry, no webhook).  The admin server is an add-on; its
  failure to bind must not prevent the mock server of earlier checkpoints
  from working.  Each scenario is reproduced with the admin port held by
  another listener.
"""
import json
import socket

import pytest

from test_admin_api import _file, _mock, _start, _wait_404, _wait_body
from test_redis_and_send_http import Capture, _beh, _mocks, _reply  # noqa: F401


# --------------------------------------------------------------------------
# Persistence with the default backend
# --------------------------------------------------------------------------

def _restart(srv):
    srv.stop()
    srv.start()
    srv.wait_admin()
    return srv


def test_restart_preserves_fs_and_sets_after_delete_all_default_backend(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs", "/fs", "fs"))})
    assert srv.admin("POST", "/api/v1/templates", [_mock("base", "/base", "B")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/s1",
                     [_mock("s1m", "/s1m", "set")]).status == 200
    _wait_body(srv, "/base", "B")
    _wait_body(srv, "/s1m", "set")
    assert srv.admin("DELETE", "/api/v1/templates").status == 204
    _wait_404(srv, "/base")

    _restart(srv)
    _wait_body(srv, "/fs", "fs")
    _wait_body(srv, "/s1m", "set")
    assert srv.request("GET", "/base").status == 404


def test_api_templates_survive_restart_default_backend(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs", "/fs", "fs"))})
    assert srv.admin("POST", "/api/v1/templates", [_mock("keep", "/keep", "K")]).status == 200
    _wait_body(srv, "/keep", "K")

    _restart(srv)
    _wait_body(srv, "/keep", "K")
    assert srv.request("GET", "/fs").text == "fs"
    r = srv.admin("GET", "/api/v1/templates")
    assert r.status == 200
    assert sorted(m.get("key") for m in json.loads(r.text)) == ["fs", "keep"]
    # the persisted mock is still deletable after the restart
    assert srv.admin("DELETE", "/api/v1/templates/keep").status == 204


# --------------------------------------------------------------------------
# Earlier-checkpoint behaviour with the admin port unavailable
# --------------------------------------------------------------------------

@pytest.fixture
def busy_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    s.listen(8)
    yield s.getsockname()[1]
    s.close()


@pytest.fixture
def capture():
    c = Capture()
    yield c
    c.close()


def _busy_env(port):
    return {"HM_ADMIN_HTTP_PORT": str(port), "HM_ADMIN_HTTP_HOST": "127.0.0.1"}


def _entries(srv):
    out = []
    for line in srv.logs().splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
    return out


def test_http_log_required_fields_with_admin_port_busy(hmock, busy_port):
    srv = hmock({"m.yaml": _mocks(_beh("echo", "/echo", [_reply("got {{ .HTTPBody }}")]))},
                env=_busy_env(busy_port))
    r = srv.request("POST", "/echo", body=b"ping")
    assert (r.status, r.text) == (200, "got ping"), srv.logs()
    entry = next((e for e in _entries(srv) if e.get("http_path") == "/echo"), None)
    assert entry is not None, srv.logs()
    assert entry["http_method"] == "POST"
    assert entry["http_req"] == "ping"
    assert entry["http_res"] == "got ping"
    assert entry.get("key") == "echo"


def test_normalizes_whitespace_in_body_template_with_admin_port_busy(hmock, busy_port):
    srv = hmock({"m.yaml": (
        "- key: ws\n"
        "  expect:\n"
        "    http:\n"
        "      method: POST\n"
        "      path: /wsbody\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        body: \"{{ if\\n\\teq .HTTPBody \\\"hi\\\" }}\\n\\thello\\tworld\\n{{ end }}\"\n"
    )}, env=_busy_env(busy_port))
    r = srv.request("POST", "/wsbody", body=b"hi")
    assert r.status == 200, srv.logs()
    assert r.text == "  hello world "


def test_send_http_no_body_with_admin_port_busy(hmock, busy_port, capture):
    srv = hmock({"m.yaml": _mocks(
        _beh("nobody", "/trigger", [
            {"send_http": {"url": capture.base + "/webhook", "method": "POST"}},
            _reply("sent"),
        ]),
    )}, env=_busy_env(busy_port))
    r = srv.request("POST", "/trigger")
    assert (r.status, r.text) == (200, "sent"), srv.logs()
    reqs = capture.wait_for(1)
    assert len(reqs) >= 1, srv.logs()
    assert reqs[0]["path"] == "/webhook"
    assert reqs[0]["body"] == b""


VALUES_CONDITION = """\
- key: configurable-check
  kind: AbstractBehavior
  values:
    expected_token: default-token
  expect:
    condition: '{{ .HTTPHeader.Get "X-Token" | eq .Values.expected_token }}'
    http:
      method: GET
      path: /secured
  actions:
    - reply_http:
        status_code: 200
        body: 'authorized'

- key: prod-check
  kind: Behavior
  extend: configurable-check
  values:
    expected_token: prod-secret-123
"""


def test_values_in_expect_condition_with_admin_port_busy(hmock, busy_port):
    srv = hmock({"m.yaml": VALUES_CONDITION}, env=_busy_env(busy_port))
    r = srv.request("GET", "/secured", headers={"X-Token": "prod-secret-123"})
    assert (r.status, r.text) == (200, "authorized"), srv.logs()
    assert srv.request("GET", "/secured", headers={"X-Token": "nope"}).status == 404
