"""Acceptance tests for problems reported by QA (checkpoint 8, round 3).

The same earlier-checkpoint regressions came back ("http log required fields",
"normalizes whitespace in body template", "send http no body", "values in
expect condition", "restart preserves fs and sets after delete all", "kafka
config overrides", "kafka payload from file").  None of these scenarios loads
a gRPC behavior.  They may run in the environment this checkpoint adds: gRPC
enabled, with ``HM_GRPC_DESCRIPTOR_SET_PATHS`` set to a value that does not
resolve in that scenario's templates directory (missing file, garbage bytes,
or a directory).  The specification only allows a startup failure when a
loaded behavior needs descriptors.  In every other case the HTTP and
messaging mocks of earlier checkpoints must keep working.
"""
import time

import pytest

from test_admin_api import _file, _mock, _start
from test_qa_cp7_round1 import FakeKafka, _kafka_env

WAIT = 30.0


def _grpc_env(tmp_path_factory, kind, extra=None):
    d = tmp_path_factory.mktemp("desc")
    if kind == "missing":
        path = str(d / "missing.pb")
    elif kind == "garbage":
        p = d / "garbage.pb"
        p.write_bytes(b"\xff\xff\xff not a descriptor set")
        path = str(p)
    elif kind == "relative-missing":
        path = "protos/missing.pb"
    else:
        path = str(d)
    env = {"HM_GRPC_ENABLED": "true", "HM_GRPC_HOST": "127.0.0.1",
           "HM_GRPC_PORT": "0", "HM_GRPC_DESCRIPTOR_SET_PATHS": path,
           "HM_KAFKA_ENABLED": "false", "HM_AMQP_ENABLED": "false"}
    if extra:
        env.update(extra)
    return env


KINDS = ["missing", "garbage", "directory", "relative-missing"]


@pytest.mark.parametrize("kind", KINDS)
def test_http_log_required_fields_with_unusable_descriptor_config(hmock, tmp_path_factory, kind):
    m = {"key": "hello", "expect": {"http": {"method": "GET", "path": "/hello"}},
         "actions": [{"reply_http": {"status_code": 200, "body": "hi"}}]}
    srv = _start(hmock, {"m.yaml": _file(m)}, _grpc_env(tmp_path_factory, kind))
    r = srv.request("GET", "/hello")
    assert (r.status, r.text) == (200, "hi"), srv.logs()
    deadline = time.monotonic() + 10
    entry = None
    while time.monotonic() < deadline and entry is None:
        entry = next((e for e in srv.json_logs() if e.get("http_path") == "/hello"), None)
        time.sleep(0.1)
    assert entry is not None, srv.logs()


@pytest.mark.parametrize("kind", KINDS)
def test_values_condition_with_unusable_descriptor_config(hmock, tmp_path_factory, kind):
    content = """\
    - key: v
      expect:
        http:
          method: GET
          path: /v
        condition: '{{ eq (.HTTPHeader.Get "X-Env") "prod" }}'
      actions:
        - reply_http:
            status_code: 200
            body: ok
    """
    srv = _start(hmock, {"m.yaml": content}, _grpc_env(tmp_path_factory, kind))
    r = srv.request("GET", "/v", headers={"X-Env": "prod"})
    assert (r.status, r.text) == (200, "ok"), srv.logs()


@pytest.mark.parametrize("kind", ["missing", "garbage"])
def test_kafka_payload_from_file_with_unusable_descriptor_config(hmock, tmp_path_factory, kind):
    broker = FakeKafka()
    try:
        m = {"key": "p", "expect": {"http": {"method": "POST", "path": "/p"}},
             "actions": [{"publish_kafka": {"topic": "source-events-out",
                                            "payload_from_file": "payload.tmpl"}},
                         {"reply_http": {"status_code": 200, "body": "ok"}}]}
        tmpl = '{{ dict "payload" .HTTPBody "topic" "source-events" | toJson }}'
        env = _grpc_env(tmp_path_factory, kind, _kafka_env(broker))
        srv = _start(hmock, {"m.yaml": _file(m), "payload.tmpl": tmpl}, env)
        assert srv.request("POST", "/p", body='{"id":"9"}').status == 200, srv.logs()
        expected = b'{"payload":"{\\"id\\":\\"9\\"}","topic":"source-events"}'
        assert broker.wait_for(expected), (broker.data()[-500:], srv.logs()[-3000:])
    finally:
        broker.close() if hasattr(broker, "close") else None
