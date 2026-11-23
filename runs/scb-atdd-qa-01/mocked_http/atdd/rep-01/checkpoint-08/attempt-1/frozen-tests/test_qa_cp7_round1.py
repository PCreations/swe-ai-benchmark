"""QA round 1 for checkpoint 7 (Kafka / AMQP).

A minimal in-process fake Kafka broker records every byte its clients send.
It answers just enough of the protocol (ApiVersions v0, SaslHandshake v0 with
a raw PLAIN token, Metadata v0) for a client to authenticate and send
Produce requests. The SASL PLAIN token (``\\0user\\0password``) and produced
record values appear verbatim in that capture.

The regression scenarios QA reported (404s on plain HTTP mocks) are run with
Kafka and AMQP enabled, which is the new configuration for this checkpoint.
"""
import json
import socket
import struct
import threading
import time

import pytest

WAIT = 30.0


def _i16(v):
    return struct.pack(">h", v)


def _i32(v):
    return struct.pack(">i", v)


def _str(s):
    b = s.encode()
    return _i16(len(b)) + b


API_VERSIONS = [(0, 0, 2), (1, 0, 2), (2, 0, 1), (3, 0, 0), (8, 0, 2), (9, 0, 1),
                (10, 0, 0), (18, 0, 0), (17, 0, 0)]


class FakeKafka:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        self.captured = bytearray()
        self.lock = threading.Lock()
        self.stop_ev = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def address(self):
        return "127.0.0.1:%d" % self.port

    def data(self):
        with self.lock:
            return bytes(self.captured)

    def wait_for(self, needle, timeout=WAIT):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if needle in self.data():
                return True
            time.sleep(0.1)
        return False

    def close(self):
        self.stop_ev.set()
        try:
            self.sock.close()
        except OSError:
            pass

    def _accept(self):
        while not self.stop_ev.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _recv(self, conn, n):
        buf = b""
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf += chunk
            with self.lock:
                self.captured += chunk
        return buf

    def _serve(self, conn):
        conn.settimeout(WAIT)
        raw_sasl = False
        try:
            while not self.stop_ev.is_set():
                size = struct.unpack(">i", self._recv(conn, 4))[0]
                frame = self._recv(conn, size)
                if raw_sasl:
                    raw_sasl = False
                    conn.sendall(_i32(0))
                    continue
                api_key, api_version, corr = struct.unpack(">hhi", frame[:8])
                cid_len = struct.unpack(">h", frame[8:10])[0]
                req = frame[10 + max(cid_len, 0):]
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

    @staticmethod
    def _read_str(buf, off):
        n = struct.unpack(">h", buf[off:off + 2])[0]
        off += 2
        if n < 0:
            return "", off
        return buf[off:off + n].decode("utf-8", "replace"), off + n

    def _respond(self, api_key, api_version, req=b""):
        if api_key == 18:  # ApiVersions
            err = 0 if api_version == 0 else 35
            body = _i16(err) + _i32(len(API_VERSIONS))
            for k, lo, hi in API_VERSIONS:
                body += _i16(k) + _i16(lo) + _i16(hi)
            return body
        if api_key == 17:  # SaslHandshake
            return _i16(0) + _i32(1) + _str("PLAIN")
        if api_key == 3:  # Metadata v0: one broker, one partition per topic
            topics = []
            try:
                n = struct.unpack(">i", req[:4])[0]
                off = 4
                for _ in range(max(n, 0)):
                    t, off = self._read_str(req, off)
                    topics.append(t)
            except struct.error:
                topics = []
            body = _i32(1) + _i32(0) + _str("127.0.0.1") + _i32(self.port)
            body += _i32(len(topics))
            for t in topics:
                body += (_i16(0) + _str(t) + _i32(1) + _i16(0) + _i32(0) + _i32(0)
                         + _i32(1) + _i32(0) + _i32(1) + _i32(0))
            return body
        if api_key == 0:  # Produce v0-v2: acknowledge every partition
            try:
                acks = struct.unpack(">h", req[:2])[0]
                if acks == 0:
                    return None
                off = 6
                nt = struct.unpack(">i", req[off:off + 4])[0]
                off += 4
                out = _i32(nt)
                for _ in range(nt):
                    t, off = self._read_str(req, off)
                    np_ = struct.unpack(">i", req[off:off + 4])[0]
                    off += 4
                    out += _str(t) + _i32(np_)
                    for _ in range(np_):
                        part, size = struct.unpack(">ii", req[off:off + 8])
                        off += 8 + max(size, 0)
                        out += _i32(part) + _i16(0) + struct.pack(">q", 0)
                        if api_version >= 2:
                            out += struct.pack(">q", -1)
                if api_version >= 1:
                    out += _i32(0)
                return out
            except struct.error:
                return None
        return None


@pytest.fixture
def fake_kafka():
    b = FakeKafka()
    yield b
    b.close()


def _file(*mocks):
    return json.dumps(list(mocks), indent=2) + "\n"


def _kafka_env(broker, **extra):
    env = {"HM_KAFKA_ENABLED": "true", "HM_AMQP_ENABLED": "false",
           "HM_KAFKA_SEED_BROKERS": broker.address}
    for k in ("HM_KAFKA_SASL_USERNAME", "HM_KAFKA_SASL_PASSWORD",
              "HM_KAFKA_SASL_PRODUCER_USERNAME", "HM_KAFKA_SASL_PRODUCER_PASSWORD",
              "HM_KAFKA_SASL_CONSUMER_USERNAME", "HM_KAFKA_SASL_CONSUMER_PASSWORD",
              "HM_KAFKA_PRODUCER_SEED_BROKERS", "HM_KAFKA_CONSUMER_SEED_BROKERS",
              "HM_KAFKA_TLS_ENABLED", "HM_KAFKA_TLS_PRODUCER_ENABLED",
              "HM_KAFKA_TLS_CONSUMER_ENABLED"):
        env.setdefault(k, "")
    env.update(extra)
    return env


KAFKA_MOCK = {"key": "k", "expect": {"kafka": {"topic": "source-events"}},
              "actions": [{"publish_kafka": {"topic": "out", "payload": "x"}}]}


# --------------------------------------------------------------------------
# kafka config overrides
# --------------------------------------------------------------------------

def test_kafka_consumer_uses_consumer_sasl_username_override(hmock, fake_kafka):
    env = _kafka_env(fake_kafka,
                     HM_KAFKA_SASL_USERNAME="shared-user",
                     HM_KAFKA_SASL_PASSWORD="shared-pass",
                     HM_KAFKA_SASL_CONSUMER_USERNAME="consumer-user")
    srv = hmock({"m.yaml": _file(KAFKA_MOCK)}, env=env)
    assert fake_kafka.wait_for(b"\x00consumer-user\x00shared-pass"), \
        (fake_kafka.data()[-300:], srv.logs()[-3000:])


def test_kafka_consumer_override_with_producer_on_other_broker(hmock, fake_kafka):
    env = _kafka_env(fake_kafka,
                     HM_KAFKA_SEED_BROKERS="127.0.0.1:1",
                     HM_KAFKA_CONSUMER_SEED_BROKERS=fake_kafka.address,
                     HM_KAFKA_SASL_CONSUMER_USERNAME="consumer-user",
                     HM_KAFKA_SASL_CONSUMER_PASSWORD="consumer-pass")
    srv = hmock({"m.yaml": _file(KAFKA_MOCK)}, env=env)
    assert fake_kafka.wait_for(b"\x00consumer-user\x00consumer-pass"), \
        (fake_kafka.data()[-300:], srv.logs()[-3000:])


def test_kafka_producer_uses_producer_sasl_username_override(hmock, fake_kafka):
    env = _kafka_env(fake_kafka,
                     HM_KAFKA_SASL_USERNAME="shared-user",
                     HM_KAFKA_SASL_PASSWORD="shared-pass",
                     HM_KAFKA_SASL_PRODUCER_USERNAME="producer-user")
    m = {"key": "p", "expect": {"http": {"method": "POST", "path": "/p"}},
         "actions": [{"publish_kafka": {"topic": "out", "payload": "hi"}},
                     {"reply_http": {"status_code": 200, "body": "ok"}}]}
    srv = hmock({"m.yaml": _file(m)}, env=env)
    srv.request("POST", "/p", body="x")
    assert fake_kafka.wait_for(b"\x00producer-user\x00shared-pass"), \
        (fake_kafka.data()[-300:], srv.logs()[-3000:])


# --------------------------------------------------------------------------
# kafka payload from file
# --------------------------------------------------------------------------

def test_kafka_payload_from_file_is_rendered_with_json_escaping(hmock, fake_kafka):
    m = {"key": "p", "expect": {"http": {"method": "POST", "path": "/p"}},
         "actions": [{"publish_kafka": {"topic": "source-events-out",
                                        "payload_from_file": "payload.tmpl"}},
                     {"reply_http": {"status_code": 200, "body": "ok"}}]}
    tmpl = ('{{ dict "payload" .HTTPBody "topic" "source-events" | toJson }}')
    srv = hmock({"m.yaml": _file(m), "payload.tmpl": tmpl},
                env=_kafka_env(fake_kafka))
    assert srv.request("POST", "/p", body='{"id":"9"}').status == 200
    expected = b'{"payload":"{\\"id\\":\\"9\\"}","topic":"source-events"}'
    assert fake_kafka.wait_for(expected), \
        (fake_kafka.data()[-500:], srv.logs()[-3000:])


# --------------------------------------------------------------------------
# Earlier-checkpoint regressions with Kafka and AMQP enabled
# --------------------------------------------------------------------------

def _all_on(broker):
    env = _kafka_env(broker)
    env.update({"HM_AMQP_ENABLED": "true",
                "HM_AMQP_URL": "amqp://guest:guest@127.0.0.1:1/"})
    return env


def test_http_log_required_fields_with_messaging_enabled(hmock, fake_kafka):
    m = {"key": "hello", "expect": {"http": {"method": "GET", "path": "/hello"}},
         "actions": [{"reply_http": {"status_code": 200, "body": "hi"}}]}
    srv = hmock({"m.yaml": _file(m, KAFKA_MOCK)}, env=_all_on(fake_kafka))
    r = srv.request("GET", "/hello")
    assert r.status == 200, r.text
    deadline = time.monotonic() + 10
    entry = None
    while time.monotonic() < deadline and entry is None:
        entry = next((e for e in srv.json_logs()
                      if e.get("http_path") == "/hello"), None)
        time.sleep(0.1)
    assert entry is not None, srv.logs()


def test_normalizes_whitespace_in_body_template_with_messaging_enabled(hmock, fake_kafka):
    content = """\
    - key: ws
      expect:
        http:
          method: GET
          path: /ws
      actions:
        - reply_http:
            status_code: 200
            body: >
              {
                "a": "{{ .HTTPPath }}"
              }
    - key: k
      expect:
        kafka:
          topic: source-events
      actions:
        - publish_kafka:
            topic: out
            payload: x
    """
    srv = hmock({"m.yaml": content}, env=_all_on(fake_kafka))
    r = srv.request("GET", "/ws")
    assert r.status == 200, r.text
    assert json.loads(r.text) == {"a": "/ws"}


def test_values_in_expect_condition_with_messaging_enabled(hmock, fake_kafka):
    m = {"key": "v", "values": {"want": "yes"},
         "expect": {"condition": '{{ eq .Values.want "yes" }}',
                    "http": {"method": "GET", "path": "/v"}},
         "actions": [{"reply_http": {"status_code": 200, "body": "ok"}}]}
    srv = hmock({"m.yaml": _file(m, KAFKA_MOCK)}, env=_all_on(fake_kafka))
    r = srv.request("GET", "/v")
    assert r.status == 200, r.text
