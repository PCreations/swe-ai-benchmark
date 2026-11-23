"""Acceptance tests for problems reported by QA (checkpoint 8, round 1).

- "evaluate expect mismatch no actions" and "evaluate short circuits before
  condition render error": when the channel-specific matcher fails, the
  specification says to return ``{"expect_passed": false}`` with an empty
  ``actions_performed`` -- nothing else.  Matching runs before the condition,
  so no ``condition_passed`` / ``condition_rendered`` is reported (the
  condition is never rendered, even when it would fail to render).

- Checkpoint 1-7 regressions ("http log required fields", "normalizes
  whitespace in body template", "send http no body", "values in expect
  condition", "restart preserves fs and sets after delete all", "kafka config
  overrides", "kafka payload from file"): these scenarios know nothing about
  gRPC, but run under this checkpoint's configuration with ``HM_GRPC_ENABLED``
  on and the gRPC port left at whatever is configured.  When that port is not
  available the program logs "failed to start grpc server" and exits, taking
  the HTTP mock server (and the Kafka consumer/producer) down with it:
  requests are then served by nobody or by another process on the port (404,
  no log entry, no webhook, no Kafka traffic).  Like the admin server (see
  checkpoint 5, round 1), the gRPC server is an add-on: failing to bind its
  port must not prevent the mock server of earlier checkpoints from working.
  Each scenario is reproduced with the gRPC port held by another listener.
"""
import json
import socket
import time

import pytest

from test_admin_api import _file, _mock, _start, _wait_404, _wait_body
from test_redis_and_send_http import Capture, _beh, _mocks, _reply
from test_qa_cp7_round1 import FakeKafka, KAFKA_MOCK, _kafka_env

EVAL = "/api/v1/evaluate"
OFF = {"HM_KAFKA_ENABLED": "false", "HM_AMQP_ENABLED": "false"}


# --------------------------------------------------------------------------
# Evaluate: expect mismatch response shape
# --------------------------------------------------------------------------

@pytest.fixture
def esrv(hmock):
    s = hmock({}, env=OFF)
    s.wait_admin()
    return s


def _eval(srv, payload):
    r = srv.admin("POST", EVAL, payload)
    assert r.status == 200, (r.status, r.text)
    return json.loads(r.text)


def _http_ctx(method="POST", path="/other"):
    return {"method": method, "path": path, "body": "{}",
            "headers": {"Content-Type": "application/json"}, "query_string": ""}


def test_evaluate_expect_mismatch_returns_only_expect_passed_and_actions(esrv):
    mock = {"key": "m", "expect": {"http": {"method": "POST", "path": "/orders/:id"}},
            "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}
    out = _eval(esrv, {"mock": mock, "context": {"http_context": _http_ctx()}})
    assert out == {"expect_passed": False, "actions_performed": []}


def test_evaluate_expect_mismatch_with_condition_returns_only_expect_passed(esrv):
    mock = {"key": "m",
            "expect": {"http": {"method": "POST", "path": "/orders/:id"},
                       "condition": "{{ true }}"},
            "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}
    out = _eval(esrv, {"mock": mock, "context": {"http_context": _http_ctx()}})
    assert out == {"expect_passed": False, "actions_performed": []}


def test_evaluate_kafka_mismatch_short_circuits_before_condition_render_error(esrv):
    mock = {"key": "m",
            "expect": {"kafka": {"topic": "orders"},
                       "condition": '{{ fail "must not be rendered" }}'},
            "actions": [{"publish_kafka": {"topic": "out", "payload": "x"}}]}
    out = _eval(esrv, {"mock": mock,
                       "context": {"kafka_context": {"topic": "other", "payload": "{}"}}})
    assert out == {"expect_passed": False, "actions_performed": []}


def test_evaluate_http_mismatch_short_circuits_before_condition_render_error(esrv):
    mock = {"key": "m",
            "expect": {"http": {"method": "POST", "path": "/orders/:id"},
                       "condition": "{{ .Nope.Missing.Deeper | undefinedFunc }}"},
            "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}
    out = _eval(esrv, {"mock": mock, "context": {"http_context": _http_ctx()}})
    assert out == {"expect_passed": False, "actions_performed": []}


# --------------------------------------------------------------------------
# Earlier-checkpoint scenarios with gRPC enabled and its port unavailable
# --------------------------------------------------------------------------

@pytest.fixture
def busy_grpc_port():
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


@pytest.fixture
def fake_kafka():
    b = FakeKafka()
    yield b
    b.close()


def _grpc_busy(port, base=None):
    env = dict(OFF) if base is None else dict(base)
    env.update({"HM_GRPC_ENABLED": "true", "HM_GRPC_HOST": "127.0.0.1",
                "HM_GRPC_PORT": str(port)})
    env.setdefault("HM_GRPC_DESCRIPTOR_SET_PATHS", "")
    return env


def test_http_log_required_fields_with_grpc_port_busy(hmock, busy_grpc_port):
    srv = hmock({"m.yaml": _mocks(_beh("echo", "/echo", [_reply("got {{ .HTTPBody }}")]))},
                env=_grpc_busy(busy_grpc_port))
    r = srv.request("POST", "/echo", body=b"ping")
    assert (r.status, r.text) == (200, "got ping"), srv.logs()
    deadline = time.monotonic() + 10
    entry = None
    while time.monotonic() < deadline and entry is None:
        entry = next((e for e in srv.json_logs() if e.get("http_path") == "/echo"), None)
        if entry is None:
            time.sleep(0.1)
    assert entry is not None, srv.logs()
    assert entry["http_method"] == "POST"
    assert entry["http_req"] == "ping"


def test_normalizes_whitespace_in_body_template_with_grpc_port_busy(hmock, busy_grpc_port):
    content = """\
    - key: ws
      expect:
        http:
          method: GET
          path: /ws
      actions:
        - reply_http:
            status_code: 200
            body: >
              {
                "a": "{{ .HTTPPath }}"
              }
    """
    srv = hmock({"m.yaml": content}, env=_grpc_busy(busy_grpc_port))
    r = srv.request("GET", "/ws")
    assert r.status == 200, (r.text, srv.logs())
    assert json.loads(r.text) == {"a": "/ws"}


def test_send_http_no_body_with_grpc_port_busy(hmock, busy_grpc_port, capture):
    srv = hmock({"m.yaml": _mocks(
        _beh("ping", "/ping", [
            {"send_http": {"url": capture.base + "/pinged", "method": "GET"}},
            _reply("pong"),
        ], method="GET"),
    )}, env=_grpc_busy(busy_grpc_port))
    r = srv.request("GET", "/ping")
    assert (r.status, r.text) == (200, "pong"), srv.logs()
    reqs = capture.wait_for(1, timeout=15)
    assert len(reqs) == 1, srv.logs()
    assert reqs[0]["method"] == "GET"
    assert reqs[0]["body"] == b""


def test_values_in_expect_condition_with_grpc_port_busy(hmock, busy_grpc_port):
    m = {"key": "v", "values": {"want": "yes"},
         "expect": {"condition": '{{ eq .Values.want "yes" }}',
                    "http": {"method": "GET", "path": "/v"}},
         "actions": [{"reply_http": {"status_code": 200, "body": "ok"}}]}
    srv = hmock({"m.yaml": _file(m)}, env=_grpc_busy(busy_grpc_port))
    r = srv.request("GET", "/v")
    assert r.status == 200, (r.text, srv.logs())


def test_restart_preserves_fs_and_sets_after_delete_all_with_grpc_port_busy(
        hmock, busy_grpc_port):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs", "/fs", "fs"))},
                 env=_grpc_busy(busy_grpc_port))
    assert srv.admin("POST", "/api/v1/templates", [_mock("base", "/base", "B")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/s1",
                     [_mock("s1m", "/s1m", "set")]).status == 200
    _wait_body(srv, "/base", "B")
    _wait_body(srv, "/s1m", "set")
    assert srv.admin("DELETE", "/api/v1/templates").status == 204
    _wait_404(srv, "/base")

    srv.stop()
    srv.start()
    srv.wait_admin()
    _wait_body(srv, "/fs", "fs")
    _wait_body(srv, "/s1m", "set")
    assert srv.request("GET", "/base").status == 404


def test_kafka_config_overrides_with_grpc_port_busy(hmock, busy_grpc_port, fake_kafka):
    env = _kafka_env(fake_kafka,
                     HM_KAFKA_SASL_USERNAME="shared-user",
                     HM_KAFKA_SASL_PASSWORD="shared-pass",
                     HM_KAFKA_SASL_CONSUMER_USERNAME="consumer-user")
    srv = hmock({"m.yaml": _file(KAFKA_MOCK)}, env=_grpc_busy(busy_grpc_port, env))
    assert fake_kafka.wait_for(b"\x00consumer-user\x00shared-pass", timeout=20), \
        (fake_kafka.data()[-300:], srv.logs()[-3000:])


def test_kafka_payload_from_file_with_grpc_port_busy(hmock, busy_grpc_port, fake_kafka):
    m = {"key": "p", "expect": {"http": {"method": "POST", "path": "/p"}},
         "actions": [{"publish_kafka": {"topic": "source-events-out",
                                        "payload_from_file": "payload.tmpl"}},
                     {"reply_http": {"status_code": 200, "body": "ok"}}]}
    tmpl = '{{ dict "payload" .HTTPBody "topic" "source-events" | toJson }}'
    srv = hmock({"m.yaml": _file(m), "payload.tmpl": tmpl},
                env=_grpc_busy(busy_grpc_port, _kafka_env(fake_kafka)))
    assert srv.request("POST", "/p", body='{"id":"9"}').status == 200
    expected = b'{"payload":"{\\"id\\":\\"9\\"}","topic":"source-events"}'
    assert fake_kafka.wait_for(expected, timeout=20), \
        (fake_kafka.data()[-500:], srv.logs()[-3000:])
