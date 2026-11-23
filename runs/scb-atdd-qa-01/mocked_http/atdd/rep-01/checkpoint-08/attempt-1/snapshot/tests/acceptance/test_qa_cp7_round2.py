"""QA round 2 for checkpoint 7 (Kafka / AMQP).

Reuses the fake Kafka broker from round 1, extended to track, per client
connection, the SASL PLAIN username it authenticated with and the topics it
asked metadata for. The consumer is the client that requests metadata for
the topic referenced by ``expect.kafka`` (the producer never publishes to it
in these scenarios), so its connection must carry the consumer credentials.

The earlier-checkpoint regressions QA reported are re-run with Kafka and
AMQP enabled and with both a Kafka and an AMQP mock loaded next to the HTTP
mocks under test.
"""
import json
import struct
import threading
import time

import pytest

from test_qa_cp7_round1 import FakeKafka, _kafka_env, _file, _i32

WAIT = 30.0


class TrackingKafka(FakeKafka):
    def __init__(self):
        self.conns = []  # list of dicts: {"user": str|None, "topics": set}
        super().__init__()

    def _serve(self, conn):
        info = {"user": None, "topics": set()}
        with self.lock:
            self.conns.append(info)
        conn.settimeout(WAIT)
        raw_sasl = False
        try:
            while not self.stop_ev.is_set():
                size = struct.unpack(">i", self._recv(conn, 4))[0]
                frame = self._recv(conn, size)
                if raw_sasl:
                    raw_sasl = False
                    parts = frame.split(b"\x00")
                    if len(parts) >= 3:
                        info["user"] = parts[1].decode("utf-8", "replace")
                    conn.sendall(_i32(0))
                    continue
                api_key, api_version, corr = struct.unpack(">hhi", frame[:8])
                cid_len = struct.unpack(">h", frame[8:10])[0]
                req = frame[10 + max(cid_len, 0):]
                if api_key == 3:
                    try:
                        n = struct.unpack(">i", req[:4])[0]
                        off = 4
                        for _ in range(max(n, 0)):
                            t, off = self._read_str(req, off)
                            info["topics"].add(t)
                    except struct.error:
                        pass
                body = self._respond(api_key, api_version, req)
                if body is None:
                    continue
                if api_key == 17:
                    raw_sasl = True
                payload = _i32(corr) + body
                conn.sendall(_i32(len(payload)) + payload)
        except (EOFError, OSError, struct.error):
            pass
        finally:
            conn.close()

    def users_for_topic(self, topic):
        with self.lock:
            return [c["user"] or "" for c in self.conns if topic in c["topics"]]

    def wait_users_for_topic(self, topic, timeout=WAIT):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            users = self.users_for_topic(topic)
            if users:
                return users
            time.sleep(0.1)
        return []


@pytest.fixture
def tracking_kafka():
    b = TrackingKafka()
    yield b
    b.close()


TOPIC = "source-events"
KAFKA_MOCK = {"key": "k", "expect": {"kafka": {"topic": TOPIC}},
              "actions": [{"publish_kafka": {"topic": "out", "payload": "x"}}]}
AMQP_MOCK = {"key": "a", "expect": {"amqp": {"exchange": "ex", "routing_key": "rk"}},
             "actions": [{"publish_amqp": {"exchange": "ex", "routing_key": "rk2",
                                           "payload": "{{ .AMQPPayload }}"}}]}


# --------------------------------------------------------------------------
# kafka config overrides: the consumer connection carries consumer creds
# --------------------------------------------------------------------------

def test_consumer_connection_uses_consumer_credentials_without_shared(hmock, tracking_kafka):
    env = _kafka_env(tracking_kafka,
                     HM_KAFKA_SASL_CONSUMER_USERNAME="consumer-user",
                     HM_KAFKA_SASL_CONSUMER_PASSWORD="consumer-pass")
    srv = hmock({"m.yaml": _file(KAFKA_MOCK)}, env=env)
    users = tracking_kafka.wait_users_for_topic(TOPIC)
    assert users, srv.logs()[-3000:]
    assert all(u == "consumer-user" for u in users), (users, srv.logs()[-3000:])


def test_consumer_connection_uses_consumer_username_with_shared_password(hmock, tracking_kafka):
    env = _kafka_env(tracking_kafka,
                     HM_KAFKA_SASL_USERNAME="shared-user",
                     HM_KAFKA_SASL_PASSWORD="shared-pass",
                     HM_KAFKA_SASL_CONSUMER_USERNAME="consumer-user")
    srv = hmock({"m.yaml": _file(KAFKA_MOCK)}, env=env)
    users = tracking_kafka.wait_users_for_topic(TOPIC)
    assert users, srv.logs()[-3000:]
    assert all(u == "consumer-user" for u in users), (users, srv.logs()[-3000:])


# --------------------------------------------------------------------------
# kafka payload from file (multi-line file, subdirectory, trailing newline)
# --------------------------------------------------------------------------

def test_payload_from_file_multiline_template_keeps_json_escapes(hmock, tracking_kafka):
    m = {"key": "p", "expect": {"http": {"method": "POST", "path": "/p"}},
         "actions": [{"publish_kafka": {"topic": "out-events",
                                        "payload_from_file": "payloads/out.json.tmpl"}},
                     {"reply_http": {"status_code": 200, "body": "ok"}}]}
    tmpl = ('{{- $m := dict "payload" .HTTPBody "topic" "source-events" -}}\n'
            '{{ $m | toJson }}\n')
    srv = hmock({"m.yaml": _file(m), "payloads/out.json.tmpl": tmpl},
                env=_kafka_env(tracking_kafka))
    assert srv.request("POST", "/p", body='{"id":"9"}').status == 200
    expected = b'{"payload":"{\\"id\\":\\"9\\"}","topic":"source-events"}'
    assert tracking_kafka.wait_for(expected), \
        (tracking_kafka.data()[-500:], srv.logs()[-3000:])


# --------------------------------------------------------------------------
# Earlier-checkpoint regressions with Kafka + AMQP mocks loaded and enabled
# --------------------------------------------------------------------------

def _all_on(broker):
    env = _kafka_env(broker)
    env.update({"HM_AMQP_ENABLED": "true",
                "HM_AMQP_URL": "amqp://guest:guest@127.0.0.1:1/"})
    return env


def test_http_mock_served_with_kafka_and_amqp_mocks(hmock, tracking_kafka):
    m = {"key": "hello", "expect": {"http": {"method": "GET", "path": "/hello"}},
         "actions": [{"reply_http": {"status_code": 200, "body": "hi"}}]}
    srv = hmock({"a.yaml": _file(KAFKA_MOCK, AMQP_MOCK), "b.yaml": _file(m)},
                env=_all_on(tracking_kafka))
    r = srv.request("GET", "/hello")
    assert r.status == 200, (r.text, srv.logs()[-3000:])
    deadline = time.monotonic() + 10
    entry = None
    while time.monotonic() < deadline and entry is None:
        entry = next((e for e in srv.json_logs() if e.get("http_path") == "/hello"), None)
        time.sleep(0.1)
    assert entry is not None, srv.logs()


def test_values_condition_with_kafka_and_amqp_mocks(hmock, tracking_kafka):
    m = {"key": "v", "values": {"want": "yes"},
         "expect": {"condition": '{{ eq .Values.want "yes" }}',
                    "http": {"method": "GET", "path": "/v"}},
         "actions": [{"reply_http": {"status_code": 200, "body": "ok"}}]}
    srv = hmock({"m.yaml": _file(KAFKA_MOCK, AMQP_MOCK, m)}, env=_all_on(tracking_kafka))
    r = srv.request("GET", "/v")
    assert r.status == 200, (r.text, srv.logs()[-3000:])
