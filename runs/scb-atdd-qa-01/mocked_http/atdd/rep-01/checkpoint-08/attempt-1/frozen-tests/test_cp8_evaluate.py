"""Acceptance tests for checkpoint 8: POST /api/v1/evaluate (admin server).

The endpoint dry-runs one mock definition against simulated channel
contexts, returning whether the matcher/condition passed and the rendered
reply_http / publish_kafka actions, without performing side effects.
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import _free_port

OFF = {"HM_KAFKA_ENABLED": "false", "HM_AMQP_ENABLED": "false"}
EVAL = "/api/v1/evaluate"


@pytest.fixture
def srv(hmock):
    s = hmock({}, env=OFF)
    s.wait_admin()
    return s


def _eval(srv, payload):
    r = srv.admin("POST", EVAL, payload)
    return r


def _ok(srv, payload):
    r = _eval(srv, payload)
    assert r.status == 200, (r.status, r.text)
    return json.loads(r.text)


def _hget(headers, name):
    """Case-insensitive header lookup accepting str or list values."""
    if isinstance(headers, list):
        found = [h for h in headers if str(h.get("key", h.get("name", ""))).lower() == name.lower()]
        v = found[0].get("value") if found else None
    else:
        v = None
        for k, val in (headers or {}).items():
            if k.lower() == name.lower():
                v = val
                break
    if isinstance(v, list):
        v = v[0] if v else None
    return v


def _http_mock(actions, condition=None, method="POST", path="/orders/:id", key="m1"):
    expect = {"http": {"method": method, "path": path}}
    if condition is not None:
        expect["condition"] = condition
    return {"key": key, "expect": expect, "actions": actions}


def _http_ctx(method="POST", path="/orders/42", body='{"a":1}', headers=None, qs=""):
    return {"method": method, "path": path, "body": body,
            "headers": headers or {}, "query_string": qs}


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

def test_evaluate_http_match_renders_reply(srv):
    mock = _http_mock([{"reply_http": {
        "status_code": 201,
        "headers": {"Content-Type": "text/plain", "X-Id": "{{ .HTTPHeader.Get \"X-Req\" }}"},
        "body": "path={{ .HTTPPath }} body={{ .HTTPBody }}"}}])
    out = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx(headers={"X-Req": "abc"})}})
    assert out["expect_passed"] is True
    assert out["condition_passed"] is True
    acts = out["actions_performed"]
    assert len(acts) == 1
    a = acts[0]["reply_http_action_performed"]
    assert a["status_code"] == "201"
    assert a["content_type"] == "text/plain"
    assert a["body"] == 'path=/orders/42 body={"a":1}'
    assert _hget(a["headers"], "X-Id") == "abc"
    assert _hget(a["headers"], "Content-Type") == "text/plain"
    assert str(_hget(a["headers"], "Content-Length")) == str(len(a["body"].encode()))


def test_evaluate_http_default_content_type(srv):
    mock = _http_mock([{"reply_http": {"status_code": 200, "body": '{"ok":true}'}}])
    out = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx()}})
    a = out["actions_performed"][0]["reply_http_action_performed"]
    assert a["status_code"] == "200"
    assert a["content_type"] == "application/json"
    assert a["body"] == '{"ok":true}'
    assert _hget(a["headers"], "Content-Type") == "application/json"
    assert str(_hget(a["headers"], "Content-Length")) == "11"


def test_evaluate_http_path_params_and_query(srv):
    mock = _http_mock([{"reply_http": {
        "status_code": 200, "headers": {"Content-Type": "text/plain"},
        "body": "{{ .HTTPPathParams.id }}|{{ .HTTPQueryString }}"}}])
    out = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx(qs="x=1&y=2")}})
    a = out["actions_performed"][0]["reply_http_action_performed"]
    assert a["body"] == "42|x=1&y=2"


def test_evaluate_http_no_match_path(srv):
    mock = _http_mock([{"reply_http": {"status_code": 200, "body": "x"}}])
    out = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx(path="/other")}})
    assert out["expect_passed"] is False
    assert not out.get("actions_performed")


def test_evaluate_http_no_match_method(srv):
    mock = _http_mock([{"reply_http": {"status_code": 200, "body": "x"}}])
    out = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx(method="GET")}})
    assert out["expect_passed"] is False
    assert not out.get("actions_performed")


def test_evaluate_condition_false(srv):
    mock = _http_mock([{"reply_http": {"status_code": 200, "body": "x"}}],
                      condition='{{ eq (.HTTPHeader.Get "X-Mode") "on" }}')
    out = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx(headers={"X-Mode": "off"})}})
    assert out["expect_passed"] is True
    assert out["condition_passed"] is False
    assert out["condition_rendered"] == "false"
    assert out["actions_performed"] == []


def test_evaluate_condition_true(srv):
    mock = _http_mock([{"reply_http": {"status_code": 200, "body": "x"}}],
                      condition='{{ eq (.HTTPHeader.Get "X-Mode") "on" }}')
    out = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx(headers={"X-Mode": "on"})}})
    assert out["expect_passed"] is True
    assert out["condition_passed"] is True
    assert out["condition_rendered"] == "true"
    assert len(out["actions_performed"]) == 1


def test_evaluate_condition_non_boolean_output_fails(srv):
    mock = _http_mock([{"reply_http": {"status_code": 200, "body": "x"}}],
                      condition='{{ .HTTPHeader.Get "X-Mode" }}')
    out = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx(headers={"X-Mode": "maybe"})}})
    assert out["expect_passed"] is True
    assert out["condition_passed"] is False
    assert out["condition_rendered"] == "maybe"
    assert out["actions_performed"] == []


def test_evaluate_empty_condition_passes(srv):
    mock = _http_mock([{"reply_http": {"status_code": 200, "body": "x"}}], condition="")
    out = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx()}})
    assert out["expect_passed"] is True
    assert out["condition_passed"] is True
    assert len(out["actions_performed"]) == 1


def test_evaluate_actions_sorted_by_order(srv):
    mock = _http_mock([
        {"order": 2, "publish_kafka": {"topic": "t2", "payload": "second"}},
        {"order": 1, "reply_http": {"status_code": 200, "body": "first"}},
        {"order": 3, "publish_kafka": {"topic": "t3", "payload": "third"}},
    ])
    out = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx()}})
    acts = out["actions_performed"]
    assert len(acts) == 3
    assert acts[0]["reply_http_action_performed"]["body"] == "first"
    assert acts[1]["publish_kafka_action_performed"] == {"topic": "t2", "payload": "second"}
    assert acts[2]["publish_kafka_action_performed"] == {"topic": "t3", "payload": "third"}


def test_evaluate_omits_other_actions_and_has_no_side_effects(srv):
    hits = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    sink = ThreadingHTTPServer(("127.0.0.1", _free_port()), H)
    t = threading.Thread(target=sink.serve_forever, daemon=True)
    t.start()
    try:
        url = "http://127.0.0.1:%d/hook" % sink.server_address[1]
        mock = _http_mock([
            {"order": 1, "send_http": {"url": url, "method": "POST", "body": "x"}},
            {"order": 2, "redis": ['{{ redisDo "SET" "evalkey" "set" }}']},
            {"order": 3, "publish_amqp": {"exchange": "ex", "routing_key": "rk", "payload": "p"}},
            {"order": 4, "reply_http": {"status_code": 202, "body": "done"}},
        ])
        out = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx()}})
        acts = out["actions_performed"]
        assert len(acts) == 1
        assert list(acts[0]) == ["reply_http_action_performed"]
        assert acts[0]["reply_http_action_performed"]["status_code"] == "202"
        time.sleep(0.5)
        assert hits == []
    finally:
        sink.shutdown()
        sink.server_close()
    # The evaluated mock is not installed on the mock server.
    assert srv.request("POST", "/orders/42").status == 404


def test_evaluate_merged_contexts(srv):
    mock = _http_mock([{"reply_http": {
        "status_code": 200, "headers": {"Content-Type": "text/plain"},
        "body": "{{ .HTTPPath }}|{{ .KafkaTopic }}|{{ .KafkaPayload }}"}}])
    ctx = {"http_context": _http_ctx(),
           "kafka_context": {"topic": "orders", "payload": "kp"}}
    out = _ok(srv, {"mock": mock, "context": ctx})
    assert out["actions_performed"][0]["reply_http_action_performed"]["body"] == "/orders/42|orders|kp"


# --------------------------------------------------------------------------
# Kafka / AMQP / gRPC
# --------------------------------------------------------------------------

def test_evaluate_kafka_match_publish(srv):
    mock = {"key": "k1", "expect": {"kafka": {"topic": "orders"}},
            "actions": [{"publish_kafka": {"topic": "orders_out",
                                           "payload": "got {{ .KafkaPayload }} on {{ .KafkaTopic }}"}}]}
    out = _ok(srv, {"mock": mock, "context": {"kafka_context": {"topic": "orders", "payload": "hello"}}})
    assert out["expect_passed"] is True
    assert out["condition_passed"] is True
    assert out["actions_performed"] == [{"publish_kafka_action_performed": {
        "topic": "orders_out", "payload": "got hello on orders"}}]


def test_evaluate_kafka_topic_mismatch(srv):
    mock = {"key": "k1", "expect": {"kafka": {"topic": "orders"}},
            "actions": [{"publish_kafka": {"topic": "o", "payload": "p"}}]}
    out = _ok(srv, {"mock": mock, "context": {"kafka_context": {"topic": "other", "payload": "x"}}})
    assert out["expect_passed"] is False
    assert not out.get("actions_performed")


def test_evaluate_kafka_condition_on_payload(srv):
    mock = {"key": "k1", "expect": {"kafka": {"topic": "orders"},
                                    "condition": '{{ eq (gJsonPath .KafkaPayload "kind") "big" }}'},
            "actions": [{"publish_kafka": {"topic": "o", "payload": "p"}}]}
    out = _ok(srv, {"mock": mock, "context": {"kafka_context": {"topic": "orders", "payload": '{"kind":"small"}'}}})
    assert out["expect_passed"] is True
    assert out["condition_passed"] is False
    assert out["condition_rendered"] == "false"
    assert out["actions_performed"] == []


def _amqp_mock(queue=None):
    amqp = {"exchange": "ex", "routing_key": "rk"}
    if queue is not None:
        amqp["queue"] = queue
    return {"key": "a1", "expect": {"amqp": amqp},
            "actions": [{"publish_kafka": {"topic": "bridge",
                                           "payload": "{{ .AMQPExchange }}|{{ .AMQPRoutingKey }}|{{ .AMQPQueue }}|{{ .AMQPPayload }}"}}]}


def test_evaluate_amqp_queue_defaults_to_routing_key(srv):
    ctx = {"amqp_context": {"exchange": "ex", "routing_key": "rk", "queue": "rk", "payload": "m"}}
    out = _ok(srv, {"mock": _amqp_mock(), "context": ctx})
    assert out["expect_passed"] is True
    assert out["actions_performed"] == [{"publish_kafka_action_performed": {
        "topic": "bridge", "payload": "ex|rk|rk|m"}}]
    out = _ok(srv, {"mock": _amqp_mock(queue=""), "context": ctx})
    assert out["expect_passed"] is True


def test_evaluate_amqp_queue_mismatch(srv):
    ctx = {"amqp_context": {"exchange": "ex", "routing_key": "rk", "queue": "other", "payload": "m"}}
    out = _ok(srv, {"mock": _amqp_mock(), "context": ctx})
    assert out["expect_passed"] is False
    assert not out.get("actions_performed")


def test_evaluate_amqp_explicit_queue(srv):
    ctx = {"amqp_context": {"exchange": "ex", "routing_key": "rk", "queue": "q1", "payload": "m"}}
    out = _ok(srv, {"mock": _amqp_mock(queue="q1"), "context": ctx})
    assert out["expect_passed"] is True


def test_evaluate_amqp_exchange_mismatch(srv):
    ctx = {"amqp_context": {"exchange": "other", "routing_key": "rk", "queue": "rk", "payload": "m"}}
    out = _ok(srv, {"mock": _amqp_mock(), "context": ctx})
    assert out["expect_passed"] is False


def _grpc_eval_mock(condition=None):
    expect = {"grpc": {"service": "test.v1.Greeter", "method": "SayHello"}}
    if condition is not None:
        expect["condition"] = condition
    return {"key": "g1", "expect": expect, "actions": [
        {"reply_grpc": {"payload": '{"message":"x"}'}},
        {"publish_kafka": {"topic": "audit",
                           "payload": '{{ .GRPCService }}/{{ .GRPCMethod }}/{{ gJsonPath .GRPCPayload "name" }}/{{ .GRPCHeader.Get "x-user" }}'}},
    ]}


def test_evaluate_grpc_match(srv):
    ctx = {"grpc_context": {"service": "test.v1.Greeter", "method": "SayHello",
                            "payload": '{"name":"bob"}', "headers": {"x-user": "carol"}}}
    out = _ok(srv, {"mock": _grpc_eval_mock(), "context": ctx})
    assert out["expect_passed"] is True
    assert out["condition_passed"] is True
    # reply_grpc is dry-run and omitted
    assert out["actions_performed"] == [{"publish_kafka_action_performed": {
        "topic": "audit", "payload": "test.v1.Greeter/SayHello/bob/carol"}}]


def test_evaluate_grpc_method_mismatch(srv):
    ctx = {"grpc_context": {"service": "test.v1.Greeter", "method": "SayBye",
                            "payload": "{}", "headers": {}}}
    out = _ok(srv, {"mock": _grpc_eval_mock(), "context": ctx})
    assert out["expect_passed"] is False
    assert not out.get("actions_performed")


def test_evaluate_grpc_condition(srv):
    ctx = {"grpc_context": {"service": "test.v1.Greeter", "method": "SayHello",
                            "payload": '{"name":"bob"}', "headers": {}}}
    out = _ok(srv, {"mock": _grpc_eval_mock(condition='{{ eq (gJsonPath .GRPCPayload "name") "alice" }}'),
                    "context": ctx})
    assert out["expect_passed"] is True
    assert out["condition_passed"] is False
    assert out["actions_performed"] == []


def test_evaluate_does_not_require_grpc_enabled(srv):
    # The admin server here runs with gRPC disabled and no descriptor sets.
    ctx = {"grpc_context": {"service": "test.v1.Greeter", "method": "SayHello",
                            "payload": '{"name":"z"}', "headers": {"x-user": "u"}}}
    out = _ok(srv, {"mock": _grpc_eval_mock(), "context": ctx})
    assert out["expect_passed"] is True


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

HTTP_CTX = {"http_context": _http_ctx()}
REPLY = [{"reply_http": {"status_code": 200, "body": "x"}}]


@pytest.mark.parametrize("payload", [
    pytest.param({"mock": {"key": "", "expect": {"http": {"method": "POST", "path": "/orders/:id"}},
                           "actions": REPLY}, "context": HTTP_CTX}, id="empty-key"),
    pytest.param({"mock": {"expect": {"http": {"method": "POST", "path": "/orders/:id"}},
                           "actions": REPLY}, "context": HTTP_CTX}, id="missing-key"),
    pytest.param({"mock": {"key": "m", "expect": {}, "actions": REPLY}, "context": HTTP_CTX},
                 id="no-matcher"),
    pytest.param({"mock": {"key": "m", "actions": REPLY}, "context": HTTP_CTX}, id="no-expect"),
    pytest.param({"mock": {"key": "m", "expect": {"http": {"method": "POST"}}, "actions": REPLY},
                  "context": HTTP_CTX}, id="http-missing-path"),
    pytest.param({"mock": {"key": "m", "expect": {"kafka": {}}, "actions": []},
                  "context": {"kafka_context": {"topic": "t", "payload": "p"}}}, id="kafka-missing-topic"),
    pytest.param({"mock": {"key": "m", "expect": {"amqp": {"routing_key": "rk"}}, "actions": []},
                  "context": {"amqp_context": {"exchange": "ex", "routing_key": "rk", "queue": "rk"}}},
                 id="amqp-missing-exchange"),
    pytest.param({"mock": {"key": "m", "expect": {"amqp": {"exchange": "ex"}}, "actions": []},
                  "context": {"amqp_context": {"exchange": "ex", "routing_key": "rk", "queue": "rk"}}},
                 id="amqp-missing-routing-key"),
    pytest.param({"mock": {"key": "m", "expect": {"grpc": {"service": "test.v1.Greeter"}}, "actions": []},
                  "context": {"grpc_context": {"service": "test.v1.Greeter", "method": "SayHello"}}},
                 id="grpc-missing-method"),
    pytest.param({"mock": {"key": "m", "expect": {"grpc": {"method": "SayHello"}}, "actions": []},
                  "context": {"grpc_context": {"service": "test.v1.Greeter", "method": "SayHello"}}},
                 id="grpc-missing-service"),
    pytest.param({"mock": {"key": "m", "expect": {"http": {"method": "POST", "path": "/orders/:id"}},
                           "actions": REPLY},
                  "context": {"kafka_context": {"topic": "t", "payload": "p"}}}, id="missing-http-context"),
    pytest.param({"mock": {"key": "m", "expect": {"kafka": {"topic": "t"}}, "actions": []},
                  "context": HTTP_CTX}, id="missing-kafka-context"),
    pytest.param({"mock": {"key": "m", "expect": {"amqp": {"exchange": "ex", "routing_key": "rk"}},
                           "actions": []}, "context": HTTP_CTX}, id="missing-amqp-context"),
    pytest.param({"mock": {"key": "m", "expect": {"grpc": {"service": "s", "method": "m"}},
                           "actions": []}, "context": HTTP_CTX}, id="missing-grpc-context"),
    pytest.param({"mock": {"key": "m", "expect": {"http": {"method": "POST", "path": "/orders/:id"}},
                           "actions": REPLY}, "context": [HTTP_CTX]}, id="context-array"),
    pytest.param({"mock": {"key": "m", "expect": {"http": {"method": "POST", "path": "/orders/:id"}},
                           "actions": REPLY}}, id="missing-context"),
    pytest.param({"context": HTTP_CTX}, id="missing-mock"),
])
def test_evaluate_validation_errors(srv, payload):
    r = _eval(srv, payload)
    assert r.status == 400, (r.status, r.text)


def test_evaluate_malformed_json_is_400(srv):
    r = srv.admin("POST", EVAL, "{not json", headers={"Content-Type": "application/json"})
    assert r.status == 400, (r.status, r.text)
