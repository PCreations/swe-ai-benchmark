"""Acceptance tests for checkpoint 7: Kafka and AMQP message handling.

No Kafka or AMQP broker is available to the test harness (no network), so
these tests cover the broker-independent, externally observable behaviour:

* mocks using `expect.kafka` / `expect.amqp` (without `expect.http`) and the
  `publish_kafka` / `publish_amqp` actions are accepted by the loader, both
  from the templates directory and through the admin API;
* with Kafka/AMQP disabled (the default) the server starts and HTTP mocks keep
  working, including HTTP behaviours that carry publish actions;
* required fields of the publish actions are validated.
"""
import http.client
import json
import socket
import time

import pytest

MEM_ENV = {"HM_REDIS_TYPE": "memory"}
DISABLED_ENV = dict(MEM_ENV, HM_KAFKA_ENABLED="false", HM_AMQP_ENABLED="false")


def _wait_port(port, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _admin(srv, method, path, body=None):
    headers = {}
    if body is not None:
        body = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection("127.0.0.1", srv.admin_port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _listed_keys(srv):
    status, data = _admin(srv, "GET", "/api/v1/templates")
    assert status == 200, data
    return [m.get("key") for m in json.loads(data)]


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

KAFKA_MOCK = """
- key: kafka-echo
  expect:
    condition: '{{ contains "hello" .KafkaPayload }}'
    kafka:
      topic: input-topic
  actions:
    - publish_kafka:
        topic: output-topic
        payload: 'got {{ .KafkaPayload }} on {{ .KafkaTopic }}'
"""

AMQP_MOCK = """
- key: amqp-echo
  expect:
    amqp:
      exchange: in-exchange
      routing_key: in.key
      queue: in-queue
  actions:
    - publish_amqp:
        exchange: out-exchange
        routing_key: out.key
        payload: '{{ .AMQPExchange }}/{{ .AMQPRoutingKey }}/{{ .AMQPQueue }}/{{ .AMQPPayload }}'
"""

AMQP_MOCK_NO_QUEUE = """
- key: amqp-no-queue
  expect:
    amqp:
      exchange: in-exchange
      routing_key: other.key
  actions:
    - publish_amqp:
        exchange: out-exchange
        routing_key: out.key
        payload: x
"""


# ------------------------------------------------------------ loading (fs)


def test_kafka_behavior_loads_and_http_still_served(start_server):
    srv = start_server({"mocks.yaml": HTTP_PING + KAFKA_MOCK}, env=DISABLED_ENV)
    r = srv.get("/ping")
    assert r.status == 200
    assert r.text == "pong"


def test_amqp_behavior_loads_and_http_still_served(start_server):
    srv = start_server({"mocks.yaml": HTTP_PING + AMQP_MOCK + AMQP_MOCK_NO_QUEUE},
                       env=DISABLED_ENV)
    r = srv.get("/ping")
    assert r.status == 200
    assert r.text == "pong"


def test_kafka_and_amqp_mocks_in_separate_files(start_server):
    srv = start_server({"http.yaml": HTTP_PING, "kafka.yaml": KAFKA_MOCK,
                        "amqp.yaml": AMQP_MOCK}, env=DISABLED_ENV)
    assert srv.get("/ping").text == "pong"


def test_default_env_has_brokers_disabled(start_server):
    # No HM_KAFKA_* / HM_AMQP_* variables at all: both default to disabled,
    # so the server starts without contacting any broker.
    srv = start_server({"mocks.yaml": HTTP_PING + KAFKA_MOCK + AMQP_MOCK}, env=MEM_ENV)
    assert srv.get("/ping").text == "pong"


def test_kafka_only_behavior_does_not_answer_http(start_server):
    srv = start_server({"mocks.yaml": HTTP_PING + KAFKA_MOCK + AMQP_MOCK},
                       env=DISABLED_ENV)
    assert srv.get("/input-topic").status == 404
    assert srv.get("/in-queue").status == 404


def test_http_behavior_with_publish_actions_still_replies_when_disabled(start_server):
    yaml = """
    - key: pub
      expect:
        http:
          method: POST
          path: /pub
      actions:
        - publish_kafka:
            topic: t1
            payload: 'k:{{ .HTTPBody }}'
        - publish_amqp:
            exchange: ex
            routing_key: rk
            payload: 'a:{{ .HTTPBody }}'
        - reply_http:
            status_code: 202
            headers:
              Content-Type: text/plain
            body: 'queued {{ .HTTPBody }}'
    """
    srv = start_server({"mocks.yaml": yaml}, env=DISABLED_ENV)
    r = srv.request("POST", "/pub", body=b"abc", headers={"Content-Type": "text/plain"})
    assert r.status == 202
    assert r.text == "queued abc"


def test_publish_payload_from_file_loads(start_server):
    yaml = """
    - key: pub-file
      expect:
        http:
          method: GET
          path: /pubfile
      actions:
        - publish_kafka:
            topic: t1
            payload_from_file: payloads/kafka.json
        - publish_amqp:
            exchange: ex
            routing_key: rk
            payload_from_file: payloads/amqp.json
        - reply_http:
            status_code: 200
            headers:
              Content-Type: text/plain
            body: ok
    """
    srv = start_server({"mocks.yaml": yaml,
                        "payloads/kafka.json": '{"k": "{{ .HTTPPath }}"}',
                        "payloads/amqp.json": '{"a": "{{ .HTTPPath }}"}'},
                       env=DISABLED_ENV)
    r = srv.get("/pubfile")
    assert r.status == 200
    assert r.text == "ok"


def test_kafka_behavior_with_extend_template(start_server):
    yaml = """
    - key: base-kafka
      kind: AbstractBehavior
      expect:
        kafka:
          topic: base-topic
    - key: child-kafka
      extend: base-kafka
      actions:
        - publish_kafka:
            topic: out
            payload: '{{ .KafkaPayload }}'
    """
    srv = start_server({"mocks.yaml": HTTP_PING + yaml}, env=DISABLED_ENV)
    assert srv.get("/ping").text == "pong"


# ------------------------------------------------------------ admin API


def test_admin_accepts_kafka_and_amqp_behaviors(start_server):
    srv = start_server({"mocks.yaml": HTTP_PING}, env=DISABLED_ENV)
    assert _wait_port(srv.admin_port), srv.log_text()
    mocks = [
        {"key": "k1", "kind": "Behavior",
         "expect": {"kafka": {"topic": "topic-a"}},
         "actions": [{"publish_kafka": {"topic": "topic-b", "payload": "{{ .KafkaPayload }}"}}]},
        {"key": "a1", "kind": "Behavior",
         "expect": {"amqp": {"exchange": "ex", "routing_key": "rk"}},
         "actions": [{"publish_amqp": {"exchange": "ex2", "routing_key": "rk2",
                                       "payload": "{{ .AMQPPayload }}"}}]},
    ]
    status, data = _admin(srv, "POST", "/api/v1/templates", mocks)
    assert status == 200, data
    keys = _listed_keys(srv)
    assert "k1" in keys and "a1" in keys
    assert srv.get("/ping").text == "pong"


def _http_with(action):
    return {"key": "bad-pub", "kind": "Behavior",
            "expect": {"http": {"method": "GET", "path": "/bad"}},
            "actions": [action, {"reply_http": {"status_code": 200, "body": "x"}}]}


@pytest.mark.parametrize("action", [
    {"publish_kafka": {"payload": "no topic"}},
    {"publish_kafka": {"topic": "t"}},
    {"publish_amqp": {"routing_key": "rk", "payload": "p"}},
    {"publish_amqp": {"exchange": "ex", "payload": "p"}},
    {"publish_amqp": {"exchange": "ex", "routing_key": "rk"}},
], ids=["kafka-no-topic", "kafka-no-payload", "amqp-no-exchange",
        "amqp-no-routing-key", "amqp-no-payload"])
def test_admin_rejects_publish_missing_required_fields(start_server, action):
    srv = start_server({"mocks.yaml": HTTP_PING}, env=DISABLED_ENV)
    assert _wait_port(srv.admin_port), srv.log_text()
    status, data = _admin(srv, "POST", "/api/v1/templates", [_http_with(action)])
    assert status == 400, data
    assert "bad-pub" not in _listed_keys(srv)
    assert srv.get("/bad").status == 404
    assert srv.get("/ping").text == "pong"


@pytest.mark.parametrize("action", [
    {"publish_kafka": {"topic": "t", "payload_from_file": "does/not/exist.json"}},
    {"publish_amqp": {"exchange": "ex", "routing_key": "rk",
                      "payload_from_file": "does/not/exist.json"}},
], ids=["kafka", "amqp"])
def test_admin_rejects_missing_payload_file(start_server, action):
    srv = start_server({"mocks.yaml": HTTP_PING}, env=DISABLED_ENV)
    assert _wait_port(srv.admin_port), srv.log_text()
    status, data = _admin(srv, "POST", "/api/v1/templates", [_http_with(action)])
    assert status == 400, data
    assert srv.get("/bad").status == 404
