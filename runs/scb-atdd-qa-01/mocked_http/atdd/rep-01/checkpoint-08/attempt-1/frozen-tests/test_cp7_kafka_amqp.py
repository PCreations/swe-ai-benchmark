"""Acceptance tests for checkpoint 7: Kafka and AMQP message handling.

No Kafka or RabbitMQ broker is available to the test harness (no network),
so these tests cover the externally observable behavior that does not need
a broker:

* mocks using ``expect.kafka`` / ``expect.amqp`` are valid and load (both
  from the templates directory and through the admin API);
* ``publish_kafka`` / ``publish_amqp`` actions are valid actions, validated
  for their required fields, and ``payload_from_file`` follows the same
  load rules as other ``*_from_file`` fields;
* with Kafka/AMQP disabled (the default), the server starts and serves HTTP
  normally, and the message-only mocks never match HTTP requests.
"""
import json

import pytest

ALL_OFF = {"HM_KAFKA_ENABLED": "false", "HM_AMQP_ENABLED": "false"}


def _file(*mocks):
    return json.dumps(list(mocks), indent=2) + "\n"


def _http(key, path, actions, method="GET"):
    return {"key": key, "expect": {"http": {"method": method, "path": path}},
            "actions": actions}


def _reply(body, status=200):
    return {"reply_http": {"status_code": status,
                           "headers": {"Content-Type": "text/plain"},
                           "body": body}}


def _kafka_mock(key, topic, actions=None, condition=None):
    expect = {"kafka": {"topic": topic}}
    if condition is not None:
        expect["condition"] = condition
    return {"key": key, "expect": expect,
            "actions": actions if actions is not None else [
                {"publish_kafka": {"topic": topic + "_out",
                                   "payload": "{{ .KafkaPayload }}"}}]}


def _amqp_mock(key, exchange, routing_key, queue=None, actions=None):
    amqp = {"exchange": exchange, "routing_key": routing_key}
    if queue is not None:
        amqp["queue"] = queue
    return {"key": key, "expect": {"amqp": amqp},
            "actions": actions if actions is not None else [
                {"publish_amqp": {"exchange": exchange,
                                  "routing_key": routing_key + "_out",
                                  "payload": "{{ .AMQPPayload }}"}}]}


VALID = _http("valid", "/valid", [_reply("ok")])


def _assert_rejected(hmock, files, probe_path):
    """An invalid mock must not be served: either startup is refused with a
    non-zero exit code, or the server runs without serving that mock."""
    srv = hmock(files, env=ALL_OFF, start=False)
    srv.start(expect_ready=False)
    if srv.wait_ready_or_exit():
        r = srv.request("GET", probe_path)
        assert r.status == 404, r.text
    else:
        assert srv.proc.returncode != 0
        assert srv.json_logs(), srv.logs()


# --------------------------------------------------------------------------
# Loading message-driven mocks
# --------------------------------------------------------------------------

def test_kafka_mock_loads_and_http_still_served(hmock):
    srv = hmock({"m.yaml": _file(VALID, _kafka_mock("k1", "orders"))}, env=ALL_OFF)
    r = srv.request("GET", "/valid")
    assert r.status == 200 and r.body == b"ok"


def test_kafka_mock_loads_with_default_environment(hmock):
    # No HM_KAFKA_* / HM_AMQP_* variables at all: both default to disabled.
    srv = hmock({"m.yaml": _file(VALID, _kafka_mock("k1", "orders"),
                                 _amqp_mock("a1", "ex", "rk"))},
                start=False)
    for k in list(srv.env):
        if k.startswith("HM_KAFKA") or k.startswith("HM_AMQP"):
            del srv.env[k]
    srv.start()
    assert srv.request("GET", "/valid").status == 200


def test_amqp_mock_loads_and_http_still_served(hmock):
    srv = hmock({"m.yaml": _file(VALID, _amqp_mock("a1", "exchange1", "key1"))},
                env=ALL_OFF)
    r = srv.request("GET", "/valid")
    assert r.status == 200 and r.body == b"ok"


def test_amqp_mock_without_queue_loads(hmock):
    srv = hmock({"m.yaml": _file(VALID, _amqp_mock("a1", "ex", "rk"),
                                 _amqp_mock("a2", "ex", "rk2", queue=""),
                                 _amqp_mock("a3", "ex", "rk3", queue="q3"))},
                env=ALL_OFF)
    assert srv.request("GET", "/valid").status == 200


def test_kafka_mock_with_condition_loads(hmock):
    m = _kafka_mock("k1", "orders",
                    condition='{{ eq .KafkaTopic "orders" }}')
    srv = hmock({"m.yaml": _file(VALID, m)}, env=ALL_OFF)
    assert srv.request("GET", "/valid").status == 200


def test_message_mocks_never_match_http(hmock):
    files = {"m.yaml": _file(VALID,
                             _kafka_mock("k1", "orders"),
                             _amqp_mock("a1", "ex", "rk"))}
    srv = hmock(files, env=ALL_OFF)
    for path in ("/", "/orders", "/ex", "/rk", "/k1", "/a1"):
        r = srv.request("GET", path)
        assert r.status == 404, (path, r.text)
        assert r.body == b"not found"
    assert srv.request("GET", "/valid").body == b"ok"


def test_multiple_kafka_mocks_same_topic_load(hmock):
    files = {"m.yaml": _file(VALID,
                             _kafka_mock("k1", "orders"),
                             _kafka_mock("k2", "orders"),
                             _kafka_mock("k3", "payments"))}
    srv = hmock(files, env=ALL_OFF)
    assert srv.request("GET", "/valid").status == 200


def test_kafka_mock_extending_abstract_behavior_loads(hmock):
    abstract = {"key": "base", "kind": "AbstractBehavior",
                "expect": {"kafka": {"topic": "orders"}}}
    child = {"key": "child", "extend": "base",
             "actions": [{"publish_kafka": {"topic": "out",
                                            "payload": "x"}}]}
    srv = hmock({"m.yaml": _file(VALID, abstract, child)}, env=ALL_OFF)
    assert srv.request("GET", "/valid").status == 200


def test_kafka_and_amqp_mocks_in_yaml_syntax_load(hmock):
    content = """\
    - key: valid
      expect:
        http:
          method: GET
          path: /valid
      actions:
        - reply_http:
            status_code: 200
            body: ok
    - key: kafka-echo
      expect:
        kafka:
          topic: hello_kafka_in
      actions:
        - publish_kafka:
            topic: hello_kafka_out
            payload: >
              {
                "kafka": "OK",
                "data": {{ .KafkaPayload }}
              }
    - key: amqp-echo
      expect:
        amqp:
          exchange: exchange_1
          routing_key: key_in
          queue: key_in
      actions:
        - publish_amqp:
            exchange: exchange_1
            routing_key: key_out
            payload: >
              {"amqp": "OK", "q": "{{ .AMQPQueue }}", "rk": "{{ .AMQPRoutingKey }}"}
    """
    srv = hmock({"m.yaml": content}, env=ALL_OFF)
    assert srv.request("GET", "/valid").body == b"ok"


# --------------------------------------------------------------------------
# publish_* actions on HTTP behaviors (brokers disabled)
# --------------------------------------------------------------------------

def test_http_behavior_with_publish_kafka_still_replies(hmock):
    m = _http("pk", "/pk", [
        {"publish_kafka": {"topic": "t", "payload": "{{ .HTTPPath }}"}},
        _reply("replied"),
    ])
    srv = hmock({"m.yaml": _file(m)}, env=ALL_OFF)
    r = srv.request("GET", "/pk")
    assert r.status == 200, r.text
    assert r.body == b"replied"


def test_http_behavior_with_publish_amqp_still_replies(hmock):
    m = _http("pa", "/pa", [
        {"publish_amqp": {"exchange": "ex", "routing_key": "rk",
                          "payload": "{{ .HTTPPath }}"}},
        _reply("replied"),
    ])
    srv = hmock({"m.yaml": _file(m)}, env=ALL_OFF)
    r = srv.request("GET", "/pa")
    assert r.status == 200, r.text
    assert r.body == b"replied"


def test_publish_kafka_with_payload_from_file_loads(hmock):
    m = _http("pf", "/pf", [
        {"publish_kafka": {"topic": "t", "payload_from_file": "payloads/p.json"}},
        _reply("ok-file"),
    ])
    srv = hmock({"m.yaml": _file(m),
                 "payloads/p.json": '{"path": "{{ .HTTPPath }}"}\n'}, env=ALL_OFF)
    r = srv.request("GET", "/pf")
    assert r.status == 200 and r.body == b"ok-file"


def test_publish_amqp_with_payload_from_file_loads(hmock):
    m = _http("pf", "/pf", [
        {"publish_amqp": {"exchange": "ex", "routing_key": "rk",
                          "payload_from_file": "p.txt"}},
        _reply("ok-file"),
    ])
    srv = hmock({"m.yaml": _file(m), "p.txt": "hello {{ .HTTPPath }}\n"},
                env=ALL_OFF)
    r = srv.request("GET", "/pf")
    assert r.status == 200 and r.body == b"ok-file"


def test_publish_kafka_missing_payload_file_rejects_startup(hmock):
    m = _http("pf", "/pf", [
        {"publish_kafka": {"topic": "t", "payload_from_file": "does-not-exist.json"}},
        _reply("ok"),
    ])
    srv = hmock({"valid.yaml": _file(VALID), "m.yaml": _file(m)},
                env=ALL_OFF, start=False)
    srv.start(expect_ready=False)
    assert not srv.wait_ready_or_exit(), "expected startup failure"
    assert srv.proc.returncode != 0


def test_publish_amqp_missing_payload_file_rejects_startup(hmock):
    m = _http("pf", "/pf", [
        {"publish_amqp": {"exchange": "ex", "routing_key": "rk",
                          "payload_from_file": "does-not-exist.json"}},
        _reply("ok"),
    ])
    srv = hmock({"valid.yaml": _file(VALID), "m.yaml": _file(m)},
                env=ALL_OFF, start=False)
    srv.start(expect_ready=False)
    assert not srv.wait_ready_or_exit(), "expected startup failure"
    assert srv.proc.returncode != 0


# --------------------------------------------------------------------------
# Validation of required fields
# --------------------------------------------------------------------------

@pytest.mark.parametrize("spec", [
    {"payload": "x"},                              # missing topic
    {"topic": "", "payload": "x"},                 # empty topic
    {"topic": "t"},                                # no payload nor file
], ids=["no-topic", "empty-topic", "no-payload"])
def test_invalid_publish_kafka_is_rejected(hmock, spec):
    m = _http("bad", "/bad", [{"publish_kafka": spec}, _reply("bad")])
    _assert_rejected(hmock, {"valid.yaml": _file(VALID), "m.yaml": _file(m)}, "/bad")


@pytest.mark.parametrize("spec", [
    {"routing_key": "rk", "payload": "x"},         # missing exchange
    {"exchange": "ex", "payload": "x"},            # missing routing_key
    {"exchange": "ex", "routing_key": "rk"},       # no payload nor file
], ids=["no-exchange", "no-routing-key", "no-payload"])
def test_invalid_publish_amqp_is_rejected(hmock, spec):
    m = _http("bad", "/bad", [{"publish_amqp": spec}, _reply("bad")])
    _assert_rejected(hmock, {"valid.yaml": _file(VALID), "m.yaml": _file(m)}, "/bad")


# --------------------------------------------------------------------------
# Admin API
# --------------------------------------------------------------------------

def test_admin_accepts_kafka_and_amqp_mocks(hmock):
    srv = hmock({"valid.yaml": _file(VALID)}, env=ALL_OFF)
    srv.wait_admin()
    items = [_kafka_mock("api-k", "topic_a"), _amqp_mock("api-a", "ex", "rk")]
    r = srv.admin("POST", "/api/v1/templates", items)
    assert r.status == 200, r.text
    r = srv.admin("GET", "/api/v1/templates")
    assert r.status == 200
    keys = {d.get("key") for d in json.loads(r.body)}
    assert {"api-k", "api-a", "valid"} <= keys
    assert srv.request("GET", "/valid").body == b"ok"


def test_admin_accepts_http_mock_with_publish_actions(hmock):
    srv = hmock({"valid.yaml": _file(VALID)}, env=ALL_OFF)
    srv.wait_admin()
    m = _http("api-pub", "/api-pub", [
        {"publish_kafka": {"topic": "t", "payload": "p"}},
        {"publish_amqp": {"exchange": "e", "routing_key": "r", "payload": "p"}},
        _reply("published"),
    ])
    r = srv.admin("POST", "/api/v1/templates", [m])
    assert r.status == 200, r.text
    r = srv.request("GET", "/api-pub")
    assert r.status == 200 and r.body == b"published"


def test_admin_rejects_invalid_publish_kafka(hmock):
    srv = hmock({"valid.yaml": _file(VALID)}, env=ALL_OFF)
    srv.wait_admin()
    m = _http("api-bad", "/api-bad", [{"publish_kafka": {"payload": "p"}}, _reply("x")])
    r = srv.admin("POST", "/api/v1/templates", [m])
    assert r.status == 400, r.text
    assert srv.request("GET", "/api-bad").status == 404
