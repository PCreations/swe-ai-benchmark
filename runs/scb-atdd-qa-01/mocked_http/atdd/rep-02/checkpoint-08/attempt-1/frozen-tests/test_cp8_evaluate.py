"""Acceptance tests for checkpoint 8: the dry-run `POST /api/v1/evaluate`
endpoint of the admin API."""
import http.client
import json

import pytest

MEM_ENV = {"HM_REDIS_TYPE": "memory"}

HTTP_PING = """
- key: ping
  expect:
    http:
      method: GET
      path: /ping
  actions:
    - reply_http:
        status_code: 200
        headers:
          Content-Type: text/plain
        body: pong
"""

# Reads a redis key so tests can check that evaluate executed no side effect.
REDIS_PROBE = """
- key: probe
  expect:
    http:
      method: GET
      path: /probe
  actions:
    - reply_http:
        status_code: 200
        headers:
          Content-Type: text/plain
        body: '[{{ redisDo "GET" "evalkey" }}]'
"""


def _post(srv, path, body, raw=False):
    data = body if raw else json.dumps(body).encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", srv.admin_port, timeout=10)
    try:
        conn.request("POST", path, body=data, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _get_admin(srv, path):
    conn = http.client.HTTPConnection("127.0.0.1", srv.admin_port, timeout=10)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


@pytest.fixture
def srv(start_server):
    return start_server({"ping.yaml": HTTP_PING, "probe.yaml": REDIS_PROBE}, env=MEM_ENV)


def _evaluate(srv, mock, context):
    status, data = _post(srv, "/api/v1/evaluate", {"mock": mock, "context": context})
    assert status == 200, data
    return json.loads(data)


def _http_ctx(method="POST", path="/users", body="", headers=None, query=""):
    return {
        "http_context": {
            "method": method,
            "path": path,
            "body": body,
            "headers": headers or {},
            "query_string": query,
        }
    }


HTTP_MOCK = {
    "key": "create-user",
    "expect": {
        "condition": '{{ eq (gJsonPath "name" .HTTPBody) "alice" }}',
        "http": {"method": "POST", "path": "/users"},
    },
    "actions": [
        {
            "reply_http": {
                "status_code": 201,
                "body": '{"hello":"{{ gJsonPath "name" .HTTPBody }}","m":"{{ .HTTPMethod }}"}',
                "headers": {"X-Trace": 'id-{{ .HTTPHeader.Get "X-Req" }}'},
            }
        }
    ],
}


# ---------------------------------------------------------------- HTTP


def test_evaluate_http_match_renders_reply(srv):
    res = _evaluate(srv, HTTP_MOCK, _http_ctx(body='{"name":"alice"}', headers={"X-Req": "42"}))
    assert res["expect_passed"] is True
    assert res["condition_passed"] is True
    assert res["condition_rendered"] == "true"
    actions = res["actions_performed"]
    assert len(actions) == 1
    reply = actions[0]["reply_http_action_performed"]
    assert reply["status_code"] == "201"
    assert reply["content_type"] == "application/json"
    expected_body = '{"hello":"alice","m":"POST"}'
    assert reply["body"] == expected_body
    hdrs = {k.lower(): v for k, v in reply["headers"].items()}
    assert hdrs["x-trace"] == "id-42"
    assert hdrs["content-type"] == "application/json"
    assert hdrs["content-length"] == str(len(expected_body))


def test_evaluate_http_custom_content_type(srv):
    mock = {
        "key": "txt",
        "expect": {"http": {"method": "GET", "path": "/t"}},
        "actions": [
            {"reply_http": {"status_code": 200, "body": "plain",
                            "headers": {"Content-Type": "text/plain"}}}
        ],
    }
    res = _evaluate(srv, mock, _http_ctx(method="GET", path="/t"))
    reply = res["actions_performed"][0]["reply_http_action_performed"]
    assert reply["status_code"] == "200"
    assert reply["content_type"] == "text/plain"
    assert reply["body"] == "plain"
    hdrs = {k.lower(): v for k, v in reply["headers"].items()}
    assert hdrs["content-type"] == "text/plain"
    assert hdrs["content-length"] == "5"


def test_evaluate_http_query_string_in_context(srv):
    mock = {
        "key": "q",
        "expect": {"http": {"method": "GET", "path": "/q"}},
        "actions": [{"reply_http": {"status_code": 200,
                                    "body": '{{ .HTTPQueryString }}'}}],
    }
    res = _evaluate(srv, mock, _http_ctx(method="GET", path="/q", query="a=1&b=2"))
    assert res["expect_passed"] is True
    assert res["actions_performed"][0]["reply_http_action_performed"]["body"] == "a=1&b=2"


def test_evaluate_http_mismatch(srv):
    res = _evaluate(srv, HTTP_MOCK, _http_ctx(method="GET", path="/other"))
    assert res["expect_passed"] is False
    assert res.get("actions_performed") in ([], None)
    assert not res.get("actions_performed")


def test_evaluate_condition_false(srv):
    res = _evaluate(srv, HTTP_MOCK, _http_ctx(body='{"name":"bob"}'))
    assert res["expect_passed"] is True
    assert res["condition_passed"] is False
    assert res["condition_rendered"] == "false"
    assert res["actions_performed"] == []


def test_evaluate_condition_rendered_raw_output(srv):
    mock = {
        "key": "raw",
        "expect": {"condition": "nope-{{ .HTTPMethod }}",
                   "http": {"method": "PUT", "path": "/r"}},
        "actions": [{"reply_http": {"status_code": 200, "body": "x"}}],
    }
    res = _evaluate(srv, mock, _http_ctx(method="PUT", path="/r"))
    assert res["expect_passed"] is True
    assert res["condition_passed"] is False
    assert res["condition_rendered"] == "nope-PUT"
    assert res["actions_performed"] == []


def test_evaluate_empty_condition_passes(srv):
    mock = {
        "key": "nocond",
        "expect": {"http": {"method": "GET", "path": "/n"}},
        "actions": [{"reply_http": {"status_code": 204, "body": ""}}],
    }
    res = _evaluate(srv, mock, _http_ctx(method="GET", path="/n"))
    assert res["expect_passed"] is True
    assert res["condition_passed"] is True
    assert len(res["actions_performed"]) == 1
    assert res["actions_performed"][0]["reply_http_action_performed"]["status_code"] == "204"


# ---------------------------------------------------------------- actions


def test_evaluate_actions_sorted_and_only_reply_and_kafka_listed(srv):
    mock = {
        "key": "multi",
        "expect": {"http": {"method": "POST", "path": "/m"}},
        "actions": [
            {"order": 3, "reply_http": {"status_code": 200, "body": "done"}},
            {"order": 2, "publish_kafka": {"topic": "t2", "payload": "second {{ .HTTPBody }}"}},
            {"order": 1, "publish_kafka": {"topic": "t1", "payload": "first"}},
            {"order": 0, "redis": ['{{ redisDo "SET" "evalkey" "touched" }}']},
            {"order": 4, "send_http": {"url": "http://127.0.0.1:1/x", "method": "POST",
                                       "body": "x"}},
            {"order": 5, "publish_amqp": {"exchange": "ex", "routing_key": "rk",
                                          "payload": "p"}},
            {"order": 0, "sleep": {"duration": "1ms"}},
        ],
    }
    res = _evaluate(srv, mock, _http_ctx(path="/m", body="B"))
    assert res["expect_passed"] is True
    assert res["condition_passed"] is True
    acts = res["actions_performed"]
    assert len(acts) == 3
    assert acts[0] == {"publish_kafka_action_performed": {"topic": "t1", "payload": "first"}}
    assert acts[1] == {"publish_kafka_action_performed": {"topic": "t2", "payload": "second B"}}
    assert acts[2]["reply_http_action_performed"]["body"] == "done"


def test_evaluate_has_no_side_effects(srv):
    mock = {
        "key": "side",
        "expect": {"http": {"method": "GET", "path": "/s"}},
        "actions": [
            {"redis": ['{{ redisDo "SET" "evalkey" "touched" }}']},
            {"reply_http": {"status_code": 200,
                            "body": '{{ redisDo "SET" "evalkey" "body" }}ok'}},
        ],
    }
    _evaluate(srv, mock, _http_ctx(method="GET", path="/s"))
    r = srv.get("/probe")
    assert r.status == 200
    assert r.text != "[touched]"
    # The evaluated mock is not registered.
    status, data = _get_admin(srv, "/api/v1/templates")
    assert status == 200
    assert "side" not in [m.get("key") for m in json.loads(data)]
    assert srv.get("/s").status == 404


# ---------------------------------------------------------------- Kafka


KAFKA_MOCK = {
    "key": "kafka-echo",
    "expect": {"condition": '{{ contains "hello" .KafkaPayload }}',
               "kafka": {"topic": "input-topic"}},
    "actions": [{"publish_kafka": {"topic": "output-topic",
                                   "payload": "got {{ .KafkaPayload }} on {{ .KafkaTopic }}"}}],
}


def test_evaluate_kafka_match(srv):
    res = _evaluate(srv, KAFKA_MOCK,
                    {"kafka_context": {"topic": "input-topic", "payload": "hello world"}})
    assert res["expect_passed"] is True
    assert res["condition_passed"] is True
    assert res["actions_performed"] == [
        {"publish_kafka_action_performed": {"topic": "output-topic",
                                            "payload": "got hello world on input-topic"}}
    ]


def test_evaluate_kafka_wrong_topic(srv):
    res = _evaluate(srv, KAFKA_MOCK,
                    {"kafka_context": {"topic": "other", "payload": "hello"}})
    assert res["expect_passed"] is False
    assert not res.get("actions_performed")


def test_evaluate_kafka_condition_false(srv):
    res = _evaluate(srv, KAFKA_MOCK,
                    {"kafka_context": {"topic": "input-topic", "payload": "bye"}})
    assert res["expect_passed"] is True
    assert res["condition_passed"] is False
    assert res["condition_rendered"] == "false"
    assert res["actions_performed"] == []


# ---------------------------------------------------------------- AMQP


AMQP_MOCK = {
    "key": "amqp-mock",
    "expect": {"amqp": {"exchange": "ex1", "routing_key": "rk1"}},
    "actions": [{"publish_kafka": {"topic": "out",
                                   "payload": "{{ .AMQPPayload }}"}}],
}


def test_evaluate_amqp_queue_defaults_to_routing_key(srv):
    ctx = {"amqp_context": {"exchange": "ex1", "routing_key": "rk1", "queue": "rk1",
                            "payload": "msg"}}
    res = _evaluate(srv, AMQP_MOCK, ctx)
    assert res["expect_passed"] is True
    assert res["actions_performed"] == [
        {"publish_kafka_action_performed": {"topic": "out", "payload": "msg"}}
    ]


def test_evaluate_amqp_queue_mismatch(srv):
    ctx = {"amqp_context": {"exchange": "ex1", "routing_key": "rk1", "queue": "other",
                            "payload": "msg"}}
    res = _evaluate(srv, AMQP_MOCK, ctx)
    assert res["expect_passed"] is False
    assert not res.get("actions_performed")


def test_evaluate_amqp_exchange_mismatch(srv):
    ctx = {"amqp_context": {"exchange": "ex2", "routing_key": "rk1", "queue": "rk1",
                            "payload": "msg"}}
    res = _evaluate(srv, AMQP_MOCK, ctx)
    assert res["expect_passed"] is False


def test_evaluate_amqp_explicit_queue(srv):
    mock = dict(AMQP_MOCK, expect={"amqp": {"exchange": "ex1", "routing_key": "rk1",
                                            "queue": "q1"}})
    ok = _evaluate(srv, mock, {"amqp_context": {"exchange": "ex1", "routing_key": "rk1",
                                                "queue": "q1", "payload": "p"}})
    assert ok["expect_passed"] is True
    bad = _evaluate(srv, mock, {"amqp_context": {"exchange": "ex1", "routing_key": "rk1",
                                                 "queue": "rk1", "payload": "p"}})
    assert bad["expect_passed"] is False


# ---------------------------------------------------------------- gRPC


GRPC_MOCK = {
    "key": "grpc-mock",
    "expect": {"condition": '{{ eq (gJsonPath "name" .GRPCPayload) "alice" }}',
               "grpc": {"service": "demo.v1.Greeter", "method": "SayHello"}},
    "actions": [{"publish_kafka": {
        "topic": "grpc-out",
        "payload": '{{ .GRPCService }}/{{ .GRPCMethod }}/{{ .GRPCHeader.Get "x-user" }}'}}],
}


def test_evaluate_grpc_match(srv):
    ctx = {"grpc_context": {"service": "demo.v1.Greeter", "method": "SayHello",
                            "payload": '{"name":"alice"}', "headers": {"x-user": "u1"}}}
    res = _evaluate(srv, GRPC_MOCK, ctx)
    assert res["expect_passed"] is True
    assert res["condition_passed"] is True
    assert res["actions_performed"] == [
        {"publish_kafka_action_performed": {"topic": "grpc-out",
                                            "payload": "demo.v1.Greeter/SayHello/u1"}}
    ]


def test_evaluate_grpc_method_mismatch(srv):
    ctx = {"grpc_context": {"service": "demo.v1.Greeter", "method": "Other",
                            "payload": '{"name":"alice"}', "headers": {}}}
    res = _evaluate(srv, GRPC_MOCK, ctx)
    assert res["expect_passed"] is False
    assert not res.get("actions_performed")


def test_evaluate_grpc_condition_false(srv):
    ctx = {"grpc_context": {"service": "demo.v1.Greeter", "method": "SayHello",
                            "payload": '{"name":"bob"}', "headers": {}}}
    res = _evaluate(srv, GRPC_MOCK, ctx)
    assert res["expect_passed"] is True
    assert res["condition_passed"] is False
    assert res["actions_performed"] == []


# ---------------------------------------------------------------- merged context


def test_evaluate_merges_multiple_contexts(srv):
    mock = {
        "key": "merged",
        "expect": {"http": {"method": "GET", "path": "/merge"}},
        "actions": [{"reply_http": {"status_code": 200,
                                    "body": "{{ .HTTPPath }}|{{ .KafkaTopic }}|{{ .KafkaPayload }}"}}],
    }
    ctx = _http_ctx(method="GET", path="/merge")
    ctx["kafka_context"] = {"topic": "kt", "payload": "kp"}
    res = _evaluate(srv, mock, ctx)
    assert res["expect_passed"] is True
    assert res["actions_performed"][0]["reply_http_action_performed"]["body"] == "/merge|kt|kp"


# ---------------------------------------------------------------- validation


def _status(srv, body, raw=False):
    status, _ = _post(srv, "/api/v1/evaluate", body, raw=raw)
    return status


@pytest.mark.parametrize("body", [
    # empty / missing key
    {"mock": {"key": "", "expect": {"http": {"method": "GET", "path": "/x"}},
              "actions": []}, "context": _http_ctx("GET", "/x")},
    {"mock": {"expect": {"http": {"method": "GET", "path": "/x"}},
              "actions": []}, "context": _http_ctx("GET", "/x")},
    # no supported matcher
    {"mock": {"key": "k", "expect": {}, "actions": []}, "context": _http_ctx("GET", "/x")},
    {"mock": {"key": "k", "expect": {"condition": "true"}, "actions": []},
     "context": _http_ctx("GET", "/x")},
    # missing required matcher fields
    {"mock": {"key": "k", "expect": {"http": {"method": "GET"}}, "actions": []},
     "context": _http_ctx("GET", "/x")},
    {"mock": {"key": "k", "expect": {"kafka": {}}, "actions": []},
     "context": {"kafka_context": {"topic": "t", "payload": "p"}}},
    {"mock": {"key": "k", "expect": {"amqp": {"exchange": "ex"}}, "actions": []},
     "context": {"amqp_context": {"exchange": "ex", "routing_key": "rk", "queue": "rk",
                                  "payload": "p"}}},
    {"mock": {"key": "k", "expect": {"amqp": {"routing_key": "rk"}}, "actions": []},
     "context": {"amqp_context": {"exchange": "ex", "routing_key": "rk", "queue": "rk",
                                  "payload": "p"}}},
    {"mock": {"key": "k", "expect": {"grpc": {"service": "a.B"}}, "actions": []},
     "context": {"grpc_context": {"service": "a.B", "method": "M", "payload": "{}",
                                  "headers": {}}}},
    # missing channel context for the declared matcher
    {"mock": {"key": "k", "expect": {"http": {"method": "GET", "path": "/x"}},
              "actions": []},
     "context": {"kafka_context": {"topic": "t", "payload": "p"}}},
    {"mock": {"key": "k", "expect": {"kafka": {"topic": "t"}}, "actions": []},
     "context": _http_ctx("GET", "/x")},
    {"mock": {"key": "k", "expect": {"grpc": {"service": "a.B", "method": "M"}},
              "actions": []},
     "context": {}},
    # context must be an object, not an array
    {"mock": {"key": "k", "expect": {"http": {"method": "GET", "path": "/x"}},
              "actions": []},
     "context": [_http_ctx("GET", "/x")]},
    # missing mock / context
    {"context": _http_ctx("GET", "/x")},
    {"mock": {"key": "k", "expect": {"http": {"method": "GET", "path": "/x"}},
              "actions": []}},
])
def test_evaluate_validation_errors(srv, body):
    assert _status(srv, body) == 400


def test_evaluate_invalid_json_is_400(srv):
    assert _status(srv, b"{not json", raw=True) == 400


def test_evaluate_does_not_break_http_mocks(srv):
    _evaluate(srv, HTTP_MOCK, _http_ctx(body='{"name":"alice"}'))
    r = srv.get("/ping")
    assert r.status == 200
    assert r.text == "pong"
