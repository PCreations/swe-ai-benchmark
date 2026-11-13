"""Acceptance tests: POST /api/v1/evaluate dry-run evaluation endpoint (admin API)."""
import json

import pytest

EVAL = "/api/v1/evaluate"


@pytest.fixture
def srv(start_server):
    return start_server({}, wait_admin=True)


def evaluate(s, payload=None, raw=None):
    return s.admin("POST", EVAL, payload=payload, raw=raw)


def ok_json(r):
    assert r.status == 200, (r.status, r.text)
    data = json.loads(r.body)
    assert isinstance(data, dict), data
    return data


def action_of(item, name):
    """Accept either {"<name>": {...}} or {"type": "<name>", ...} representations."""
    if isinstance(item, dict):
        if isinstance(item.get(name), dict):
            return item[name]
        if item.get("type") == name:
            return item
    return None


def lower_headers(h):
    return {str(k).lower(): v for k, v in (h or {}).items()}


HTTP_CTX = {
    "method": "POST",
    "path": "/orders",
    "body": '{"id": "o-1", "qty": 3}',
    "headers": {"X-Token": "secret", "Content-Type": "application/json"},
    "query_string": "debug=1&lang=fr",
}


def http_mock(key="eval-http", condition=None, actions=None, method="POST", path="/orders"):
    expect = {"http": {"method": method, "path": path}}
    if condition is not None:
        expect["condition"] = condition
    return {
        "key": key,
        "expect": expect,
        "actions": actions if actions is not None else [
            {"reply_http": {"status_code": 201,
                            "headers": {"X-Order": '{{ gJsonPath "id" .HTTPBody }}'},
                            "body": 'created {{ gJsonPath "id" .HTTPBody }} '
                                    'token={{ .HTTPHeader.Get "X-Token" }} '
                                    'q={{ .HTTPQueryString }}'}},
        ],
    }


# ---------------------------------------------------------------------------
# HTTP evaluation
# ---------------------------------------------------------------------------


def test_evaluate_http_match_renders_reply(srv):
    data = ok_json(evaluate(srv, {"mock": http_mock(), "context": {"http_context": HTTP_CTX}}))
    assert data["expect_passed"] is True
    assert data["condition_passed"] is True
    acts = data["actions_performed"]
    assert isinstance(acts, list) and len(acts) == 1, acts
    a = action_of(acts[0], "reply_http_action_performed")
    assert a is not None, acts
    body = "created o-1 token=secret q=debug=1&lang=fr"
    assert a["status_code"] == "201"
    assert a["body"] == body
    assert a["content_type"] == "application/json"
    hdrs = lower_headers(a["headers"])
    assert hdrs.get("x-order") == "o-1", hdrs
    assert "content-type" in hdrs, hdrs
    assert str(hdrs.get("content-length")) == str(len(body.encode("utf-8"))), hdrs


def test_evaluate_http_explicit_content_type(srv):
    mock = http_mock(actions=[{"reply_http": {"status_code": 200,
                                              "headers": {"Content-Type": "text/plain"},
                                              "body": "plain"}}])
    data = ok_json(evaluate(srv, {"mock": mock, "context": {"http_context": HTTP_CTX}}))
    a = action_of(data["actions_performed"][0], "reply_http_action_performed")
    assert a["content_type"] == "text/plain"
    assert a["status_code"] == "200"
    assert a["body"] == "plain"
    hdrs = lower_headers(a["headers"])
    assert hdrs.get("content-type") == "text/plain"
    assert str(hdrs.get("content-length")) == "5"


def test_evaluate_http_expect_mismatch(srv):
    for mock in (http_mock(path="/other"), http_mock(method="GET")):
        data = ok_json(evaluate(srv, {"mock": mock, "context": {"http_context": HTTP_CTX}}))
        assert data["expect_passed"] is False, data
        assert data.get("actions_performed", []) == []


def test_evaluate_condition_false(srv):
    mock = http_mock(condition='{{ eq (.HTTPHeader.Get "X-Token") "other" }}')
    data = ok_json(evaluate(srv, {"mock": mock, "context": {"http_context": HTTP_CTX}}))
    assert data["expect_passed"] is True
    assert data["condition_passed"] is False
    assert data["condition_rendered"] == "false"
    assert data["actions_performed"] == []


def test_evaluate_condition_true_rendered(srv):
    mock = http_mock(condition='{{ eq (.HTTPHeader.Get "X-Token") "secret" }}')
    data = ok_json(evaluate(srv, {"mock": mock, "context": {"http_context": HTTP_CTX}}))
    assert data["expect_passed"] is True
    assert data["condition_passed"] is True
    assert data["condition_rendered"] == "true"
    assert len(data["actions_performed"]) == 1


def test_evaluate_condition_non_true_output_fails(srv):
    mock = http_mock(condition='{{ .HTTPQueryString }}')
    data = ok_json(evaluate(srv, {"mock": mock, "context": {"http_context": HTTP_CTX}}))
    assert data["expect_passed"] is True
    assert data["condition_passed"] is False
    assert data["condition_rendered"] == "debug=1&lang=fr"
    assert data["actions_performed"] == []


def test_evaluate_empty_condition_passes(srv):
    data = ok_json(evaluate(srv, {"mock": http_mock(condition=""),
                                  "context": {"http_context": HTTP_CTX}}))
    assert data["expect_passed"] is True
    assert data["condition_passed"] is True
    assert len(data["actions_performed"]) == 1


# ---------------------------------------------------------------------------
# Kafka / AMQP / gRPC evaluation, ordering, omitted action types
# ---------------------------------------------------------------------------


def test_evaluate_kafka_actions_sorted_and_other_types_omitted(srv):
    mock = {
        "key": "eval-kafka",
        "expect": {"kafka": {"topic": "orders-in"},
                   "condition": '{{ contains "ok" .KafkaPayload }}'},
        "actions": [
            {"order": 3, "publish_kafka": {"topic": "third", "payload": "3:{{ .KafkaTopic }}"}},
            {"order": 1, "publish_kafka": {"topic": "first",
                                           "payload": "1:{{ .KafkaPayload }}"}},
            {"order": 2, "publish_amqp": {"exchange": "ex", "routing_key": "rk",
                                          "payload": "amqp"}},
            {"order": 0, "sleep": {"duration": "1ms"}},
        ],
    }
    ctx = {"kafka_context": {"topic": "orders-in", "payload": "status ok"}}
    data = ok_json(evaluate(srv, {"mock": mock, "context": ctx}))
    assert data["expect_passed"] is True
    assert data["condition_passed"] is True
    acts = [action_of(a, "publish_kafka_action_performed") for a in data["actions_performed"]]
    assert len(acts) == 2 and all(a is not None for a in acts), data["actions_performed"]
    assert [(a["topic"], a["payload"]) for a in acts] == [
        ("first", "1:status ok"), ("third", "3:orders-in")]


def test_evaluate_kafka_topic_mismatch(srv):
    mock = {"key": "k", "expect": {"kafka": {"topic": "orders-in"}},
            "actions": [{"publish_kafka": {"topic": "t", "payload": "p"}}]}
    data = ok_json(evaluate(srv, {"mock": mock,
                                  "context": {"kafka_context": {"topic": "x", "payload": "p"}}}))
    assert data["expect_passed"] is False
    assert data.get("actions_performed", []) == []


def amqp_mock(queue=None):
    amqp = {"exchange": "ex-in", "routing_key": "rk-in"}
    if queue is not None:
        amqp["queue"] = queue
    return {
        "key": "eval-amqp",
        "expect": {"amqp": amqp},
        "actions": [{"publish_kafka": {
            "topic": "out",
            "payload": "{{ .AMQPExchange }}/{{ .AMQPRoutingKey }}/{{ .AMQPQueue }}/"
                       "{{ .AMQPPayload }}"}}],
    }


def amqp_ctx(queue, exchange="ex-in", rk="rk-in"):
    return {"amqp_context": {"exchange": exchange, "routing_key": rk, "queue": queue,
                             "payload": "msg"}}


def test_evaluate_amqp_match(srv):
    data = ok_json(evaluate(srv, {"mock": amqp_mock("q-in"), "context": amqp_ctx("q-in")}))
    assert data["expect_passed"] is True
    a = action_of(data["actions_performed"][0], "publish_kafka_action_performed")
    assert a == {"topic": "out", "payload": "ex-in/rk-in/q-in/msg"} or (
        a["topic"] == "out" and a["payload"] == "ex-in/rk-in/q-in/msg")


@pytest.mark.parametrize("queue", [None, ""])
def test_evaluate_amqp_queue_defaults_to_routing_key(srv, queue):
    data = ok_json(evaluate(srv, {"mock": amqp_mock(queue), "context": amqp_ctx("rk-in")}))
    assert data["expect_passed"] is True, data
    data = ok_json(evaluate(srv, {"mock": amqp_mock(queue), "context": amqp_ctx("other-q")}))
    assert data["expect_passed"] is False, data


def test_evaluate_amqp_mismatch(srv):
    for ctx in (amqp_ctx("q-in", exchange="ex-x"), amqp_ctx("q-in", rk="rk-x"),
                amqp_ctx("q-x")):
        data = ok_json(evaluate(srv, {"mock": amqp_mock("q-in"), "context": ctx}))
        assert data["expect_passed"] is False, (ctx, data)
        assert data.get("actions_performed", []) == []


def grpc_eval_mock():
    return {
        "key": "eval-grpc",
        "expect": {"grpc": {"service": "test.v1.Greeter", "method": "SayHello"},
                   "condition": '{{ eq (gJsonPath "name" .GRPCPayload) "alice" }}'},
        "actions": [
            {"order": 1, "reply_grpc": {"payload": '{"message": "hi"}'}},
            {"order": 2, "publish_kafka": {
                "topic": "grpc-audit",
                "payload": '{{ .GRPCService }}/{{ .GRPCMethod }}/'
                           '{{ gJsonPath "name" .GRPCPayload }}/{{ .GRPCHeader.Get "x-user" }}'}},
        ],
    }


def test_evaluate_grpc_context(srv):
    ctx = {"grpc_context": {"service": "test.v1.Greeter", "method": "SayHello",
                            "payload": '{"name": "alice"}', "headers": {"x-user": "u1"}}}
    data = ok_json(evaluate(srv, {"mock": grpc_eval_mock(), "context": ctx}))
    assert data["expect_passed"] is True
    assert data["condition_passed"] is True
    acts = data["actions_performed"]
    assert len(acts) == 1, acts  # reply_grpc is omitted
    a = action_of(acts[0], "publish_kafka_action_performed")
    assert a["topic"] == "grpc-audit"
    assert a["payload"] == "test.v1.Greeter/SayHello/alice/u1"


def test_evaluate_grpc_mismatch(srv):
    ctx = {"grpc_context": {"service": "test.v1.Greeter", "method": "SayBye",
                            "payload": '{"name": "alice"}', "headers": {}}}
    data = ok_json(evaluate(srv, {"mock": grpc_eval_mock(), "context": ctx}))
    assert data["expect_passed"] is False
    assert data.get("actions_performed", []) == []


def test_evaluate_merges_multiple_contexts(srv):
    mock = http_mock(
        condition='{{ eq .KafkaTopic "side" }}',
        actions=[{"reply_http": {"status_code": 200, "body":
                                 "{{ .HTTPPath }}+{{ .KafkaPayload }}+{{ .AMQPQueue }}"}}])
    ctx = {"http_context": HTTP_CTX,
           "kafka_context": {"topic": "side", "payload": "kp"},
           "amqp_context": {"exchange": "e", "routing_key": "r", "queue": "aq",
                            "payload": "ap"}}
    data = ok_json(evaluate(srv, {"mock": mock, "context": ctx}))
    assert data["expect_passed"] is True
    assert data["condition_passed"] is True
    a = action_of(data["actions_performed"][0], "reply_http_action_performed")
    assert a["body"] == "/orders+kp+aq"


# ---------------------------------------------------------------------------
# no side effects
# ---------------------------------------------------------------------------


def test_evaluate_has_no_side_effects(srv):
    mock = http_mock(key="dry-run-only", method="GET", path="/dry")
    ctx = {"http_context": {"method": "GET", "path": "/dry", "body": "", "headers": {},
                            "query_string": ""}}
    data = ok_json(evaluate(srv, {"mock": mock, "context": ctx}))
    assert data["expect_passed"] is True
    # the evaluated mock is not registered
    r = srv.admin("GET", "/api/v1/templates")
    assert r.status == 200
    keys = [m.get("key") for m in json.loads(r.body) if isinstance(m, dict)]
    assert "dry-run-only" not in keys
    assert srv.get("/dry").status != 201


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


def _ctx_http():
    return {"http_context": HTTP_CTX}


@pytest.mark.parametrize("payload", [
    pytest.param({"mock": dict(http_mock(), key=""), "context": _ctx_http()}, id="empty-key"),
    pytest.param({"mock": {k: v for k, v in http_mock().items() if k != "key"},
                  "context": _ctx_http()}, id="missing-key"),
    pytest.param({"mock": {"key": "k", "expect": {}, "actions": []}, "context": _ctx_http()},
                 id="no-matcher"),
    pytest.param({"mock": {"key": "k", "expect": {"condition": "true"}, "actions": []},
                  "context": _ctx_http()}, id="condition-only"),
    pytest.param({"mock": {"key": "k", "expect": {"http": {}}, "actions": []},
                  "context": _ctx_http()}, id="http-missing-fields"),
    pytest.param({"mock": {"key": "k", "expect": {"kafka": {}}, "actions": []},
                  "context": {"kafka_context": {"topic": "t", "payload": "p"}}},
                 id="kafka-missing-topic"),
    pytest.param({"mock": {"key": "k", "expect": {"amqp": {"exchange": "e"}}, "actions": []},
                  "context": amqp_ctx("q", exchange="e")}, id="amqp-missing-routing-key"),
    pytest.param({"mock": {"key": "k", "expect": {"amqp": {"routing_key": "rk-in"}},
                           "actions": []},
                  "context": amqp_ctx("rk-in")}, id="amqp-missing-exchange"),
    pytest.param({"mock": {"key": "k", "expect": {"grpc": {"service": "s"}}, "actions": []},
                  "context": {"grpc_context": {"service": "s", "method": "m",
                                               "payload": "{}", "headers": {}}}},
                 id="grpc-missing-method"),
    pytest.param({"mock": {"key": "k", "expect": {"grpc": {"method": "m"}}, "actions": []},
                  "context": {"grpc_context": {"service": "s", "method": "m",
                                               "payload": "{}", "headers": {}}}},
                 id="grpc-missing-service"),
    pytest.param({"mock": http_mock(), "context": {"kafka_context": {"topic": "t",
                                                                     "payload": "p"}}},
                 id="context-missing-http"),
    pytest.param({"mock": amqp_mock("q"), "context": _ctx_http()}, id="context-missing-amqp"),
    pytest.param({"mock": grpc_eval_mock(), "context": _ctx_http()},
                 id="context-missing-grpc"),
    pytest.param({"mock": http_mock(), "context": [_ctx_http()]}, id="context-array"),
    pytest.param({"mock": http_mock()}, id="context-missing"),
    pytest.param({"context": _ctx_http()}, id="mock-missing"),
])
def test_evaluate_validation_errors(srv, payload):
    r = evaluate(srv, payload)
    assert r.status == 400, (r.status, r.text)


def test_evaluate_malformed_json(srv):
    r = evaluate(srv, raw="{not json")
    assert r.status == 400, (r.status, r.text)
