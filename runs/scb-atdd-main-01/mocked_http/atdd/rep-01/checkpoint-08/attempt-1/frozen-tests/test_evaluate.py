"""Acceptance tests: POST /api/v1/evaluate dry-run endpoint (admin API)."""
import json
import os
import socket
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(__file__))


def _files(*mocks):
    return {"mocks.yaml": json.dumps(list(mocks))}


READ_KEY = {"key": "read", "expect": {"http": {"method": "GET", "path": "/read"}},
            "actions": [{"reply_http": {"status_code": 200,
                                        "headers": {"Content-Type": "text/plain"},
                                        "body": '[{{ redisDo "GET" "evalkey" }}]'}}]}


@pytest.fixture
def srv(hmock):
    s = hmock(_files(READ_KEY))
    assert s.wait_admin(), "admin server did not start"
    return s


def _eval(s, payload):
    status, headers, body = s.admin("POST", "/api/v1/evaluate", payload)
    return status, body


def _ok(s, payload):
    status, body = _eval(s, payload)
    assert status == 200, body
    return json.loads(body)


def _http_ctx(method="GET", path="/hello", body="", headers=None, query=""):
    return {"method": method, "path": path, "body": body,
            "headers": headers or {}, "query_string": query}


def _hdr(h, name):
    for k, v in (h or {}).items():
        if k.lower() == name.lower():
            return v
    return None


def _empty(v):
    return v is None or v == []


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def test_evaluate_http_reply_rendered(srv):
    mock = {"key": "m1", "expect": {"http": {"method": "POST", "path": "/users/:id"}},
            "actions": [{"reply_http": {
                "status_code": 201,
                "headers": {"Content-Type": "text/plain", "X-Id": "{{ .HTTPPathParams.id }}"},
                "body": 'id={{ .HTTPPathParams.id }} b={{ .HTTPBody }} h={{ .HTTPHeader.Get "X-Tok" }} q={{ .HTTPQueryString }}'}}]}
    ctx = {"http_context": _http_ctx("POST", "/users/42", "payload", {"X-Tok": "t1"}, "a=1")}
    r = _ok(srv, {"mock": mock, "context": ctx})
    assert r["expect_passed"] is True
    assert r["condition_passed"] is True
    acts = r["actions_performed"]
    assert len(acts) == 1
    a = acts[0]["reply_http_action_performed"]
    assert a["status_code"] == "201"
    assert a["content_type"] == "text/plain"
    assert a["body"] == "id=42 b=payload h=t1 q=a=1"
    assert _hdr(a["headers"], "X-Id") == "42"
    assert _hdr(a["headers"], "Content-Type") == "text/plain"
    assert _hdr(a["headers"], "Content-Length") == str(len(a["body"].encode()))


def test_evaluate_http_default_content_type(srv):
    mock = {"key": "m1", "expect": {"http": {"method": "GET", "path": "/hello"}},
            "actions": [{"reply_http": {"status_code": 200, "body": '{"ok": true}'}}]}
    r = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx()}})
    a = r["actions_performed"][0]["reply_http_action_performed"]
    assert a["status_code"] == "200"
    assert a["content_type"] == "application/json"
    assert a["body"] == '{"ok": true}'
    assert _hdr(a["headers"], "Content-Type") == "application/json"
    assert _hdr(a["headers"], "Content-Length") == str(len('{"ok": true}'))


def test_evaluate_http_expect_mismatch(srv):
    mock = {"key": "m1", "expect": {"http": {"method": "GET", "path": "/other"}},
            "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}
    r = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx()}})
    assert r["expect_passed"] is False
    assert _empty(r.get("actions_performed"))


def test_evaluate_http_method_mismatch(srv):
    mock = {"key": "m1", "expect": {"http": {"method": "POST", "path": "/hello"}},
            "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}
    r = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx("GET")}})
    assert r["expect_passed"] is False
    assert _empty(r.get("actions_performed"))


def test_evaluate_condition_false(srv):
    mock = {"key": "m1", "expect": {"http": {"method": "GET", "path": "/hello"},
                                    "condition": '{{ eq (.HTTPHeader.Get "X-A") "yes" }}'},
            "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}
    r = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx(headers={"X-A": "no"})}})
    assert r["expect_passed"] is True
    assert r["condition_passed"] is False
    assert r["condition_rendered"] == "false"
    assert _empty(r.get("actions_performed"))


def test_evaluate_condition_true_rendered(srv):
    mock = {"key": "m1", "expect": {"http": {"method": "GET", "path": "/hello"},
                                    "condition": '{{ eq (.HTTPHeader.Get "X-A") "yes" }}'},
            "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}
    r = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx(headers={"X-A": "yes"})}})
    assert r["expect_passed"] is True
    assert r["condition_passed"] is True
    assert r["condition_rendered"] == "true"
    assert len(r["actions_performed"]) == 1


def test_evaluate_condition_raw_output(srv):
    mock = {"key": "m1", "expect": {"http": {"method": "GET", "path": "/hello"},
                                    "condition": "cond-{{ .HTTPBody }}"},
            "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}
    r = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx(body="abc")}})
    assert r["expect_passed"] is True
    assert r["condition_passed"] is False
    assert r["condition_rendered"] == "cond-abc"
    assert _empty(r.get("actions_performed"))


def test_evaluate_empty_condition_passes(srv):
    mock = {"key": "m1", "expect": {"http": {"method": "GET", "path": "/hello"}},
            "actions": [{"reply_http": {"status_code": 204, "body": ""}}]}
    r = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx()}})
    assert r["expect_passed"] is True
    assert r["condition_passed"] is True
    assert r["actions_performed"][0]["reply_http_action_performed"]["status_code"] == "204"


# ---------------------------------------------------------------------------
# Actions ordering / filtering / side effects
# ---------------------------------------------------------------------------

def test_evaluate_actions_sorted_by_order_and_filtered(srv):
    mock = {"key": "m1", "expect": {"kafka": {"topic": "in"}},
            "actions": [
                {"order": 3, "publish_kafka": {"topic": "third", "payload": "p3-{{ .KafkaPayload }}"}},
                {"order": 1, "publish_kafka": {"topic": "first", "payload": "p1-{{ .KafkaTopic }}"}},
                {"order": 2, "reply_http": {"status_code": 200, "body": "second"}},
                {"order": 0, "sleep": {"duration": "1ms"}},
                {"order": 4, "publish_amqp": {"exchange": "ex", "routing_key": "rk", "payload": "z"}},
                {"order": 5, "redis": ['{{ redisDo "SET" "evalkey" "x" }}']},
            ]}
    r = _ok(srv, {"mock": mock, "context": {"kafka_context": {"topic": "in", "payload": "hi"}}})
    assert r["expect_passed"] is True
    assert r["condition_passed"] is True
    acts = r["actions_performed"]
    assert len(acts) == 3
    assert acts[0] == {"publish_kafka_action_performed": {"topic": "first", "payload": "p1-in"}}
    assert acts[1]["reply_http_action_performed"]["body"] == "second"
    assert acts[2] == {"publish_kafka_action_performed": {"topic": "third", "payload": "p3-hi"}}


def test_evaluate_kafka_topic_mismatch(srv):
    mock = {"key": "m1", "expect": {"kafka": {"topic": "in"}},
            "actions": [{"publish_kafka": {"topic": "out", "payload": "x"}}]}
    r = _ok(srv, {"mock": mock, "context": {"kafka_context": {"topic": "nope", "payload": "hi"}}})
    assert r["expect_passed"] is False
    assert _empty(r.get("actions_performed"))


def test_evaluate_does_not_run_redis_side_effects(srv):
    mock = {"key": "m1", "expect": {"http": {"method": "GET", "path": "/hello"}},
            "actions": [{"redis": ['{{ redisDo "SET" "evalkey" "written" }}']},
                        {"reply_http": {"status_code": 200, "body": "ok"}}]}
    r = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx()}})
    assert r["expect_passed"] is True
    assert len(r["actions_performed"]) == 1
    status, _, body = srv.request("GET", "/read")
    assert (status, body) == (200, "[]")


def test_evaluate_does_not_send_http(srv):
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(5)
    lsock.settimeout(1.5)
    port = lsock.getsockname()[1]
    got = []

    def accept():
        try:
            c, _ = lsock.accept()
            got.append(c)
        except OSError:
            pass

    t = threading.Thread(target=accept, daemon=True)
    t.start()
    try:
        mock = {"key": "m1", "expect": {"http": {"method": "GET", "path": "/hello"}},
                "actions": [{"send_http": {"url": "http://127.0.0.1:%d/cb" % port, "method": "POST",
                                           "body": "x"}},
                            {"reply_http": {"status_code": 200, "body": "ok"}}]}
        r = _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx()}})
        assert len(r["actions_performed"]) == 1
        assert "reply_http_action_performed" in r["actions_performed"][0]
        t.join(timeout=5)
        assert got == []
    finally:
        for c in got:
            c.close()
        lsock.close()


def test_evaluate_does_not_register_mock(srv):
    mock = {"key": "m-eval", "expect": {"http": {"method": "GET", "path": "/evalonly"}},
            "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}
    _ok(srv, {"mock": mock, "context": {"http_context": _http_ctx(path="/evalonly")}})
    status, _, _ = srv.request("GET", "/evalonly")
    assert status == 404


# ---------------------------------------------------------------------------
# Other channels / merged context
# ---------------------------------------------------------------------------

def test_evaluate_amqp_queue_defaults_to_routing_key(srv):
    mock = {"key": "m1", "expect": {"amqp": {"exchange": "ex", "routing_key": "rk"}},
            "actions": [{"reply_http": {"status_code": 200,
                                        "body": "{{ .AMQPExchange }}|{{ .AMQPRoutingKey }}|{{ .AMQPQueue }}|{{ .AMQPPayload }}"}}]}
    ctx = {"amqp_context": {"exchange": "ex", "routing_key": "rk", "queue": "rk", "payload": "msg"}}
    r = _ok(srv, {"mock": mock, "context": ctx})
    assert r["expect_passed"] is True
    assert r["actions_performed"][0]["reply_http_action_performed"]["body"] == "ex|rk|rk|msg"


def test_evaluate_amqp_queue_mismatch(srv):
    mock = {"key": "m1", "expect": {"amqp": {"exchange": "ex", "routing_key": "rk"}},
            "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}
    ctx = {"amqp_context": {"exchange": "ex", "routing_key": "rk", "queue": "other", "payload": "msg"}}
    r = _ok(srv, {"mock": mock, "context": ctx})
    assert r["expect_passed"] is False


def test_evaluate_amqp_exchange_mismatch(srv):
    mock = {"key": "m1", "expect": {"amqp": {"exchange": "ex", "routing_key": "rk", "queue": "q"}},
            "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}
    ctx = {"amqp_context": {"exchange": "other", "routing_key": "rk", "queue": "q", "payload": "m"}}
    r = _ok(srv, {"mock": mock, "context": ctx})
    assert r["expect_passed"] is False
    assert _empty(r.get("actions_performed"))


def test_evaluate_grpc_context(srv):
    mock = {"key": "m1", "expect": {"grpc": {"service": "demo.v1.Greeter", "method": "SayHello"},
                                    "condition": '{{ eq (.GRPCHeader.Get "x-tenant") "acme" }}'},
            "actions": [
                {"reply_grpc": {"payload": '{"message": "hi"}'}},
                {"publish_kafka": {"topic": "audit",
                                   "payload": '{{ .GRPCService }}/{{ .GRPCMethod }}/{{ gJsonPath "name" .GRPCPayload }}'}},
            ]}
    ctx = {"grpc_context": {"service": "demo.v1.Greeter", "method": "SayHello",
                            "payload": '{"name": "bob"}', "headers": {"x-tenant": "acme"}}}
    r = _ok(srv, {"mock": mock, "context": ctx})
    assert r["expect_passed"] is True
    assert r["condition_passed"] is True
    assert r["actions_performed"] == [
        {"publish_kafka_action_performed": {"topic": "audit", "payload": "demo.v1.Greeter/SayHello/bob"}}]


def test_evaluate_grpc_method_mismatch(srv):
    mock = {"key": "m1", "expect": {"grpc": {"service": "demo.v1.Greeter", "method": "SayHello"}},
            "actions": [{"publish_kafka": {"topic": "t", "payload": "x"}}]}
    ctx = {"grpc_context": {"service": "demo.v1.Greeter", "method": "Echo", "payload": "{}"}}
    r = _ok(srv, {"mock": mock, "context": ctx})
    assert r["expect_passed"] is False
    assert _empty(r.get("actions_performed"))


def test_evaluate_merges_multiple_contexts(srv):
    mock = {"key": "m1", "expect": {"http": {"method": "POST", "path": "/merge"}},
            "actions": [{"reply_http": {"status_code": 200,
                                        "body": "{{ .HTTPBody }}+{{ .KafkaTopic }}+{{ .KafkaPayload }}"}}]}
    ctx = {"http_context": _http_ctx("POST", "/merge", "hb"),
           "kafka_context": {"topic": "kt", "payload": "kp"}}
    r = _ok(srv, {"mock": mock, "context": ctx})
    assert r["expect_passed"] is True
    assert r["actions_performed"][0]["reply_http_action_performed"]["body"] == "hb+kt+kp"


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

HTTP_MOCK = {"key": "m1", "expect": {"http": {"method": "GET", "path": "/hello"}},
             "actions": [{"reply_http": {"status_code": 200, "body": "x"}}]}


@pytest.mark.parametrize("payload", [
    pytest.param({"mock": dict(HTTP_MOCK, key=""), "context": {"http_context": _http_ctx()}}, id="empty-key"),
    pytest.param({"mock": {k: v for k, v in HTTP_MOCK.items() if k != "key"},
                  "context": {"http_context": _http_ctx()}}, id="missing-key"),
    pytest.param({"mock": dict(HTTP_MOCK, expect={}), "context": {"http_context": _http_ctx()}}, id="no-matcher"),
    pytest.param({"mock": dict(HTTP_MOCK, expect={"condition": "true"}),
                  "context": {"http_context": _http_ctx()}}, id="condition-only"),
    pytest.param({"mock": dict(HTTP_MOCK, expect={"http": {"method": "GET"}}),
                  "context": {"http_context": _http_ctx()}}, id="http-missing-path"),
    pytest.param({"mock": dict(HTTP_MOCK, expect={"kafka": {}}),
                  "context": {"kafka_context": {"topic": "t", "payload": ""}}}, id="kafka-missing-topic"),
    pytest.param({"mock": dict(HTTP_MOCK, expect={"amqp": {"exchange": "ex"}}),
                  "context": {"amqp_context": {"exchange": "ex", "routing_key": "rk", "queue": "rk"}}},
                 id="amqp-missing-routing-key"),
    pytest.param({"mock": dict(HTTP_MOCK, expect={"amqp": {"routing_key": "rk"}}),
                  "context": {"amqp_context": {"exchange": "ex", "routing_key": "rk", "queue": "rk"}}},
                 id="amqp-missing-exchange"),
    pytest.param({"mock": dict(HTTP_MOCK, expect={"grpc": {"service": "demo.v1.Greeter"}}),
                  "context": {"grpc_context": {"service": "demo.v1.Greeter", "method": "SayHello"}}},
                 id="grpc-missing-method"),
    pytest.param({"mock": dict(HTTP_MOCK, expect={"grpc": {"method": "SayHello"}}),
                  "context": {"grpc_context": {"service": "demo.v1.Greeter", "method": "SayHello"}}},
                 id="grpc-missing-service"),
    pytest.param({"mock": HTTP_MOCK, "context": {}}, id="missing-http-context"),
    pytest.param({"mock": HTTP_MOCK, "context": {"kafka_context": {"topic": "t"}}}, id="wrong-context"),
    pytest.param({"mock": HTTP_MOCK}, id="no-context"),
    pytest.param({"mock": HTTP_MOCK, "context": [{"http_context": _http_ctx()}]}, id="context-array"),
    pytest.param({"context": {"http_context": _http_ctx()}}, id="no-mock"),
])
def test_evaluate_validation_errors(srv, payload):
    status, body = _eval(srv, payload)
    assert status == 400, body


def test_evaluate_invalid_json_body(srv):
    status, _, body = srv.admin("POST", "/api/v1/evaluate", "{not json",
                                headers={"Content-Type": "application/json"})
    assert status == 400, body
