"""QA round 1 for checkpoint 8: when the channel matcher of `POST /api/v1/evaluate`
fails, the response must be exactly `{"expect_passed": false, "actions_performed": []}`
(no `condition_passed` / `condition_rendered` keys), and the condition must
not be rendered at all (so a condition that would error is never reached)."""
import http.client
import json

MEM_ENV = {"HM_REDIS_TYPE": "memory"}


def _evaluate(srv, body):
    conn = http.client.HTTPConnection("127.0.0.1", srv.admin_port, timeout=10)
    try:
        conn.request("POST", "/api/v1/evaluate", body=json.dumps(body).encode("utf-8"),
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _mock(condition=""):
    m = {
        "key": "eval-mismatch",
        "expect": {"http": {"method": "POST", "path": "/orders"}},
        "actions": [{"reply_http": {"status_code": 201, "body": "created"}}],
    }
    if condition:
        m["expect"]["condition"] = condition
    return m


HTTP_CTX = {"http_context": {"method": "GET", "path": "/other", "body": "",
                             "headers": {}, "query_string": ""}}


def test_evaluate_expect_mismatch_returns_only_expect_passed_and_actions(start_server):
    srv = start_server({}, env=MEM_ENV)
    status, raw = _evaluate(srv, {"mock": _mock('{{ eq .HTTPPath "/other" }}'),
                                  "context": HTTP_CTX})
    assert status == 200, raw
    assert json.loads(raw) == {"expect_passed": False, "actions_performed": []}


def test_evaluate_kafka_topic_mismatch_returns_only_expect_passed(start_server):
    srv = start_server({}, env=MEM_ENV)
    mock = {
        "key": "eval-kafka",
        "expect": {"kafka": {"topic": "orders"}},
        "actions": [{"publish_kafka": {"topic": "out", "payload": "x"}}],
    }
    status, raw = _evaluate(srv, {"mock": mock, "context": {
        "kafka_context": {"topic": "payments", "payload": "{}"}}})
    assert status == 200, raw
    assert json.loads(raw) == {"expect_passed": False, "actions_performed": []}


def test_evaluate_short_circuits_before_condition_render_error(start_server):
    srv = start_server({}, env=MEM_ENV)
    # The condition calls an undefined function: rendering it would fail.
    status, raw = _evaluate(srv, {"mock": _mock("{{ thisFunctionDoesNotExist 1 }}"),
                                  "context": HTTP_CTX})
    assert status == 200, raw
    assert json.loads(raw) == {"expect_passed": False, "actions_performed": []}
