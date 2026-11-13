"""Acceptance tests: Kafka and AMQP message handling.

No real brokers are available, so Kafka is covered through configuration
validation and disabled-mode behavior, and AMQP end-to-end behavior is
exercised against a small in-process fake AMQP 0-9-1 broker on localhost.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from fake_amqp import FakeAMQPBroker  # noqa: E402


def _files(*mocks, extra=None):
    f = {"mocks.yaml": json.dumps(list(mocks))}
    if extra:
        f.update(extra)
    return f


def _http(key, path, actions, method="GET"):
    return {"key": key, "expect": {"http": {"method": method, "path": path}}, "actions": actions}


def _reply(body):
    return {"reply_http": {"status_code": 200, "headers": {"Content-Type": "text/plain"}, "body": body}}


def _rejected(s, path):
    if s.proc.poll() is not None:
        return True
    try:
        status, _, body = s.request("GET", path)
    except OSError:
        return True
    return status == 404 and body == "not found"


GOOD = _http("good", "/good", [_reply("good")])


@pytest.fixture
def broker():
    b = FakeAMQPBroker()
    yield b
    b.close()


def _amqp_env(broker):
    return {"HM_AMQP_ENABLED": "true", "HM_AMQP_URL": broker.url}


# ---------------------------------------------------------------------------
# Loading / disabled mode
# ---------------------------------------------------------------------------

def test_kafka_and_amqp_mocks_load_when_disabled(hmock):
    s = hmock(_files(
        GOOD,
        {"key": "k1", "expect": {"kafka": {"topic": "in-topic"}},
         "actions": [{"publish_kafka": {"topic": "out-topic", "payload": "{{ .KafkaPayload }}"}}]},
        {"key": "a1", "expect": {"amqp": {"exchange": "ex", "routing_key": "rk"}},
         "actions": [{"publish_amqp": {"exchange": "ex", "routing_key": "out", "payload": "x"}}]},
    ))
    status, _, body = s.request("GET", "/good")
    assert (status, body) == (200, "good")
    assert s.proc.poll() is None


def test_message_only_mocks_do_not_match_http(hmock):
    s = hmock(_files(
        GOOD,
        {"key": "k1", "expect": {"kafka": {"topic": "t"}}, "actions": [_reply("kafka")]},
        {"key": "a1", "expect": {"amqp": {"exchange": "ex", "routing_key": "rk"}},
         "actions": [_reply("amqp")]},
    ))
    status, _, body = s.request("GET", "/anything")
    assert (status, body) == (404, "not found")
    assert s.request("GET", "/good")[2] == "good"


def test_http_publish_actions_with_brokers_disabled_still_reply(hmock):
    s = hmock(_files(_http("p", "/pub", [
        {"publish_kafka": {"topic": "t", "payload": "hello"}},
        {"publish_amqp": {"exchange": "ex", "routing_key": "rk", "payload": "hello"}},
        _reply("published"),
    ], method="POST")))
    status, _, body = s.request("POST", "/pub", body="")
    assert (status, body) == (200, "published")
    assert s.proc.poll() is None


@pytest.mark.parametrize("action", [
    {"publish_kafka": {"payload": "p"}},
    {"publish_kafka": {"topic": "", "payload": "p"}},
    {"publish_kafka": {"topic": "t"}},
    {"publish_amqp": {"routing_key": "rk", "payload": "p"}},
    {"publish_amqp": {"exchange": "ex", "payload": "p"}},
    {"publish_amqp": {"exchange": "ex", "routing_key": "rk"}},
], ids=["kafka-no-topic", "kafka-empty-topic", "kafka-no-payload",
        "amqp-no-exchange", "amqp-no-routing-key", "amqp-no-payload"])
def test_publish_actions_missing_required_fields_rejected(hmock, action):
    s = hmock(_files(GOOD, _http("bad", "/bad", [action, _reply("bad")])), expect_up=False)
    assert _rejected(s, "/good")


@pytest.mark.parametrize("action", [
    {"publish_kafka": {"topic": "t", "payload_from_file": "payloads/msg.txt"}},
    {"publish_amqp": {"exchange": "ex", "routing_key": "rk", "payload_from_file": "payloads/msg.txt"}},
], ids=["kafka", "amqp"])
def test_payload_from_file_satisfies_payload_requirement(hmock, action):
    s = hmock(_files(GOOD, _http("ok", "/ok", [action, _reply("ok")]),
                     extra={"payloads/msg.txt": "from file"}))
    assert s.request("GET", "/good")[2] == "good"
    assert s.request("GET", "/ok")[:3:2] == (200, "ok")


# ---------------------------------------------------------------------------
# AMQP end-to-end with fake broker
# ---------------------------------------------------------------------------

def test_amqp_auto_setup_binds_and_consumes_default_queue(hmock, broker):
    hmock(_files(GOOD,
        {"key": "a1", "expect": {"amqp": {"exchange": "orders", "routing_key": "order.created"}},
         "actions": [{"publish_amqp": {"exchange": "orders", "routing_key": "r", "payload": "x"}}]},
        {"key": "a2", "expect": {"amqp": {"exchange": "orders", "routing_key": "order.paid",
                                          "queue": "paid-q"}},
         "actions": [{"publish_amqp": {"exchange": "orders", "routing_key": "r", "payload": "x"}}]},
    ), env_extra=_amqp_env(broker))
    assert broker.wait_for(lambda: broker.has_binding("order.created", "orders", "order.created")
                           and broker.has_binding("paid-q", "orders", "order.paid")), broker.bindings
    assert "orders" in broker.exchanges
    assert broker.wait_for(lambda: broker.active_consumers("order.created")
                           and broker.active_consumers("paid-q"))


def test_amqp_consume_renders_context_and_publishes(hmock, broker):
    payload = ("{{ .AMQPPayload }}|{{ .AMQPExchange }}|{{ .AMQPRoutingKey }}|"
               "{{ .AMQPQueue }}|{{ upper .AMQPPayload }}")
    hmock(_files(GOOD,
        {"key": "echo", "expect": {"amqp": {"exchange": "ex1", "routing_key": "in.key", "queue": "in-q"}},
         "actions": [{"publish_amqp": {"exchange": "ex1", "routing_key": "out.key", "payload": payload}}]},
    ), env_extra=_amqp_env(broker))
    assert broker.wait_for(lambda: broker.active_consumers("in-q")
                           and broker.has_binding("in-q", "ex1", "in.key"))
    broker.inject("ex1", "in.key", "hello")
    assert broker.wait_for(lambda: broker.published_to("ex1", "out.key"))
    assert broker.published_to("ex1", "out.key") == ["hello|ex1|in.key|in-q|HELLO"]


def test_amqp_condition_and_all_matching_behaviors_in_loaded_order(hmock, broker):
    def m(key, out, cond=None):
        exp = {"amqp": {"exchange": "ex", "routing_key": "evt"}}
        if cond:
            exp["condition"] = cond
        return {"key": key, "expect": exp,
                "actions": [{"publish_amqp": {"exchange": "ex", "routing_key": "out",
                                              "payload": out + ":{{ .AMQPPayload }}"}}]}
    hmock(_files(GOOD,
        m("first", "first"),
        m("only-yes", "yes", '{{ eq .AMQPPayload "yes" }}'),
        m("third", "third"),
    ), env_extra=_amqp_env(broker))
    assert broker.wait_for(lambda: broker.active_consumers("evt")
                           and broker.has_binding("evt", "ex", "evt"))
    broker.inject("ex", "evt", "no")
    assert broker.wait_for(lambda: len(broker.published_to("ex", "out")) >= 2)
    broker.inject("ex", "evt", "yes")
    assert broker.wait_for(lambda: len(broker.published_to("ex", "out")) >= 5)
    assert broker.published_to("ex", "out") == [
        "first:no", "third:no", "first:yes", "yes:yes", "third:yes"]


def test_http_triggered_publish_amqp_with_payload_from_file(hmock, broker):
    s = hmock(_files(GOOD,
        _http("pub", "/pub/:id", [
            {"publish_amqp": {"exchange": "ex", "routing_key": "inline",
                              "payload": "id={{ .HTTPPathParams.id }}"}},
            {"publish_amqp": {"exchange": "ex", "routing_key": "file",
                              "payload_from_file": "payloads/p.json"}},
            _reply("sent"),
        ], method="POST"),
        extra={"payloads/p.json": '{"id": "{{ .HTTPPathParams.id }}"}'},
    ), env_extra=_amqp_env(broker))
    status, _, body = s.request("POST", "/pub/42", body="")
    assert (status, body) == (200, "sent")
    assert broker.wait_for(lambda: broker.published_to("ex", "inline")
                           and broker.published_to("ex", "file"))
    assert broker.published_to("ex", "inline") == ["id=42"]
    assert json.loads(broker.published_to("ex", "file")[0]) == {"id": "42"}


def test_amqp_consumption_recovers_after_disconnect(hmock, broker):
    hmock(_files(GOOD,
        {"key": "echo", "expect": {"amqp": {"exchange": "ex", "routing_key": "rk"}},
         "actions": [{"publish_amqp": {"exchange": "ex", "routing_key": "out",
                                       "payload": "got:{{ .AMQPPayload }}"}}]},
    ), env_extra=_amqp_env(broker))
    assert broker.wait_for(lambda: broker.active_consumers("rk"))
    broker.inject("ex", "rk", "one")
    assert broker.wait_for(lambda: broker.published_to("ex", "out") == ["got:one"])
    before = broker.consume_count.get("rk", 0)
    broker.drop_connections()
    assert broker.wait_for(lambda: broker.consume_count.get("rk", 0) > before
                           and broker.active_consumers("rk"), timeout=40)
    broker.inject("ex", "rk", "two")
    assert broker.wait_for(lambda: "got:two" in broker.published_to("ex", "out"))


def test_amqp_mock_not_triggered_by_other_routing_key(hmock, broker):
    hmock(_files(GOOD,
        {"key": "a", "expect": {"amqp": {"exchange": "ex", "routing_key": "a.key"}},
         "actions": [{"publish_amqp": {"exchange": "ex", "routing_key": "out", "payload": "a"}}]},
        {"key": "b", "expect": {"amqp": {"exchange": "ex", "routing_key": "b.key"}},
         "actions": [{"publish_amqp": {"exchange": "ex", "routing_key": "out", "payload": "b"}}]},
    ), env_extra=_amqp_env(broker))
    assert broker.wait_for(lambda: broker.active_consumers("a.key") and broker.active_consumers("b.key"))
    broker.inject("ex", "b.key", "m")
    assert broker.wait_for(lambda: broker.published_to("ex", "out"))
    broker.inject("ex", "a.key", "m")
    assert broker.wait_for(lambda: len(broker.published_to("ex", "out")) >= 2)
    assert broker.published_to("ex", "out") == ["b", "a"]
