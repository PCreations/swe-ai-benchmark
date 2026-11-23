"""QA round 3 for checkpoint 7 (Kafka / AMQP).

kafka config overrides: QA observed an empty consumer SASL username ('' ==
'consumer-user'), i.e. the consumer broker never saw an authenticated
consumer connection. With Kafka enabled the consumer client must be
configured and connect to its seed brokers with its resolved credentials,
independently of the producer, even before any ``expect.kafka`` topic is
loaded (the producer uses a different broker here, so every connection seen
by the consumer broker belongs to the consumer).

Earlier-checkpoint regressions are re-run in the configuration QA most likely
uses: Kafka and AMQP enabled with their default broker addresses
(``kafka:9092`` / ``amqp://guest:guest@rabbitmq:5672``, unreachable here)
while Kafka and AMQP mocks are loaded next to the HTTP mocks under test.
"""
import time

from test_qa_cp7_round1 import _file
from test_qa_cp7_round2 import TrackingKafka, _kafka_env, KAFKA_MOCK, AMQP_MOCK

WAIT = 30.0


def _users(broker):
    with broker.lock:
        return [c["user"] or "" for c in broker.conns]


def _wait_users(broker, timeout=WAIT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        users = [u for u in _users(broker) if u]
        if users:
            return users
        time.sleep(0.1)
    return _users(broker)


def _two_brokers():
    return TrackingKafka(), TrackingKafka()


def test_consumer_broker_sees_consumer_credentials_without_kafka_mock(hmock):
    producer, consumer = _two_brokers()
    try:
        env = _kafka_env(producer,
                         HM_KAFKA_PRODUCER_SEED_BROKERS=producer.address,
                         HM_KAFKA_CONSUMER_SEED_BROKERS=consumer.address,
                         HM_KAFKA_SASL_CONSUMER_USERNAME="consumer-user",
                         HM_KAFKA_SASL_CONSUMER_PASSWORD="consumer-pass",
                         HM_KAFKA_SASL_PRODUCER_USERNAME="producer-user",
                         HM_KAFKA_SASL_PRODUCER_PASSWORD="producer-pass")
        m = {"key": "h", "expect": {"http": {"method": "GET", "path": "/h"}},
             "actions": [{"reply_http": {"status_code": 200, "body": "ok"}}]}
        srv = hmock({"m.yaml": _file(m)}, env=env)
        users = _wait_users(consumer)
        assert users and users[0] == "consumer-user", (users, srv.logs()[-3000:])
        assert all(u == "consumer-user" for u in users), (users, srv.logs()[-3000:])
    finally:
        producer.close()
        consumer.close()


def test_consumer_broker_sees_consumer_username_with_shared_password_without_kafka_mock(hmock):
    producer, consumer = _two_brokers()
    try:
        env = _kafka_env(producer,
                         HM_KAFKA_SEED_BROKERS=producer.address,
                         HM_KAFKA_CONSUMER_SEED_BROKERS=consumer.address,
                         HM_KAFKA_SASL_USERNAME="shared-user",
                         HM_KAFKA_SASL_PASSWORD="shared-pass",
                         HM_KAFKA_SASL_CONSUMER_USERNAME="consumer-user")
        srv = hmock({}, env=env)
        users = _wait_users(consumer)
        assert users and users[0] == "consumer-user", (users, srv.logs()[-3000:])
    finally:
        producer.close()
        consumer.close()


# --------------------------------------------------------------------------
# Earlier-checkpoint regressions, Kafka + AMQP enabled with default brokers
# --------------------------------------------------------------------------

def _default_brokers_env():
    return {"HM_KAFKA_ENABLED": "true", "HM_AMQP_ENABLED": "true",
            "HM_KAFKA_SEED_BROKERS": "kafka:9092",
            "HM_AMQP_URL": "amqp://guest:guest@rabbitmq:5672"}


def _wait_log(srv, pred, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        entry = next((e for e in srv.json_logs() if pred(e)), None)
        if entry is not None:
            return entry
        time.sleep(0.1)
    return None


def test_http_log_fields_with_default_brokers(hmock):
    m = {"key": "hello", "expect": {"http": {"method": "GET", "path": "/hello"}},
         "actions": [{"reply_http": {"status_code": 200, "body": "hi"}}]}
    srv = hmock({"a.yaml": _file(KAFKA_MOCK, AMQP_MOCK), "b.yaml": _file(m)},
                env=_default_brokers_env())
    r = srv.request("GET", "/hello")
    assert r.status == 200, (r.text, srv.logs()[-3000:])
    entry = _wait_log(srv, lambda e: e.get("http_path") == "/hello")
    assert entry is not None, srv.logs()[-3000:]


def test_values_condition_with_default_brokers(hmock):
    m = {"key": "v", "values": {"want": "yes"},
         "expect": {"condition": '{{ eq .Values.want "yes" }}',
                    "http": {"method": "GET", "path": "/v"}},
         "actions": [{"reply_http": {"status_code": 200, "body": "ok"}}]}
    srv = hmock({"m.yaml": _file(KAFKA_MOCK, AMQP_MOCK, m)}, env=_default_brokers_env())
    r = srv.request("GET", "/v")
    assert r.status == 200, (r.text, srv.logs()[-3000:])
