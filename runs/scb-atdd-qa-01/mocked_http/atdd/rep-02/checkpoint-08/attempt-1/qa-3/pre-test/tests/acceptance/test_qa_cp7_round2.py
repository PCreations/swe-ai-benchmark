"""QA round 2 for checkpoint 7 (Kafka / AMQP).

No broker is reachable from the test harness, so brokers are pointed at a
closed local port (127.0.0.1:1). This reproduces the externally observable
parts of QA's report: the resolved Kafka producer/consumer configuration
(as reported in the startup log) and the earlier-checkpoint behaviour that
must keep working while the Kafka/AMQP integrations are enabled.
"""
import json

import pytest

DEAD = "127.0.0.1:1"
BASE_ENV = {"HM_REDIS_TYPE": "memory"}
BROKERS_ON = dict(BASE_ENV, HM_KAFKA_ENABLED="true", HM_KAFKA_SEED_BROKERS=DEAD,
                  HM_AMQP_ENABLED="true", HM_AMQP_URL="amqp://guest:guest@%s/" % DEAD)

KAFKA_MOCK = """
- key: kafka-in
  expect:
    kafka:
      topic: source-events
  actions:
    - publish_kafka:
        topic: target-events
        payload: '{{ .KafkaPayload }}'
"""


def _kafka_cfg(srv, role):
    recs = srv.wait_for_log(lambda r: r.get("role") == role
                            and "kafka" in str(r.get("msg", "")), timeout=10)
    assert recs, srv.log_text()
    return recs[0]


def _env_kafka(**extra):
    env = dict(BASE_ENV, HM_KAFKA_ENABLED="true", HM_KAFKA_SEED_BROKERS=DEAD)
    for k in list(env):
        pass
    env.update(extra)
    return env


def _clean(monkeypatch):
    for name in ("HM_KAFKA_SASL_USERNAME", "HM_KAFKA_SASL_PASSWORD",
                 "HM_KAFKA_SASL_PRODUCER_USERNAME", "HM_KAFKA_SASL_PRODUCER_PASSWORD",
                 "HM_KAFKA_SASL_CONSUMER_USERNAME", "HM_KAFKA_SASL_CONSUMER_PASSWORD",
                 "HM_KAFKA_PRODUCER_SEED_BROKERS", "HM_KAFKA_CONSUMER_SEED_BROKERS",
                 "HM_KAFKA_TLS_ENABLED", "HM_KAFKA_TLS_PRODUCER_ENABLED",
                 "HM_KAFKA_TLS_CONSUMER_ENABLED"):
        monkeypatch.delenv(name, raising=False)


# --------------------------------------------------- kafka config overrides


def test_kafka_consumer_username_override_reported_without_password(start_server,
                                                                    monkeypatch):
    # QA: "kafka config overrides: assert '' == 'consumer-user'".
    # The consumer-specific username overrides the shared one even when SASL
    # ends up disabled (no password): the resolved username is consumer-user.
    _clean(monkeypatch)
    srv = start_server({"k.yaml": KAFKA_MOCK},
                       env=_env_kafka(HM_KAFKA_SASL_USERNAME="shared-user",
                                      HM_KAFKA_SASL_CONSUMER_USERNAME="consumer-user"))
    cons = _kafka_cfg(srv, "consumer")
    prod = _kafka_cfg(srv, "producer")
    assert cons.get("sasl_enabled") is False
    assert prod.get("sasl_enabled") is False
    assert cons.get("username") == "consumer-user"
    assert prod.get("username") == "shared-user"


def test_kafka_overrides_resolved_per_role(start_server, monkeypatch):
    _clean(monkeypatch)
    srv = start_server({"k.yaml": KAFKA_MOCK},
                       env=_env_kafka(HM_KAFKA_SASL_USERNAME="shared-user",
                                      HM_KAFKA_SASL_PASSWORD="shared-pass",
                                      HM_KAFKA_SASL_CONSUMER_USERNAME="consumer-user",
                                      HM_KAFKA_PRODUCER_SEED_BROKERS="127.0.0.1:2",
                                      HM_KAFKA_TLS_CONSUMER_ENABLED="false"))
    cons = _kafka_cfg(srv, "consumer")
    prod = _kafka_cfg(srv, "producer")
    assert cons.get("sasl_enabled") is True
    assert cons.get("username") == "consumer-user"
    assert prod.get("username") == "shared-user"
    assert prod.get("seed_brokers") == "127.0.0.1:2"
    assert cons.get("seed_brokers") == DEAD


# ------------------------------- earlier checkpoints with brokers enabled


def _render_mock(body_line):
    return """
- key: render
  expect:
    http:
      method: POST
      path: /render
  actions:
    - reply_http:
        status_code: 200
        headers:
          Content-Type: text/plain
        body: %s
""" % body_line


@pytest.mark.parametrize("tpl,data,expected", [
    # Two-argument form returns the first match as [full, group1, ...]
    # (same semantics as test_qa_cp2_round1's ordering test).
    ("'{{ $m := regexFindAllSubmatch `(\\w+)-(\\d+)` .HTTPBody }}"
     "{{ first $m }}|{{ index $m 1 }}|{{ last $m }}'", "ab-1 cd-2", "ab-1|ab|1"),
    ("'{{ $m := regexFindAllSubmatch `zzz(\\d+)` .HTTPBody }}{{ len $m }}'", "abc", "0"),
    ("'{{ gJsonPath \"order.id\" .HTTPBody }}|{{ hmacSHA256 \"k\" \"d\" | len }}'",
     '{"order":{"id":"ord-7"}}', "ord-7|64"),
], ids=["submatch-ordering", "submatch-no-match", "gjson-hmac"])
def test_helpers_still_work_with_brokers_enabled(start_server, tpl, data, expected):
    srv = start_server({"m.yaml": _render_mock(tpl)}, env=BROKERS_ON)
    r = srv.request("POST", "/render", body=data.encode(),
                    headers={"Content-Type": "text/plain"})
    assert r.status == 200, r.text
    assert r.text == expected


def test_http_log_required_fields_with_brokers_enabled(start_server):
    srv = start_server({"m.yaml": _render_mock("pong")}, env=BROKERS_ON)
    r = srv.request("POST", "/render?x=1", body=b"in")
    assert r.status == 200
    recs = srv.wait_for_log(lambda r: r.get("http_path") == "/render", timeout=10)
    assert recs, srv.log_text()
    rec = recs[0]
    for f in ("level", "msg", "time", "http_path", "http_method", "http_host",
              "http_req", "http_res", "http_status"):
        assert rec.get(f) is not None, (f, rec)
    assert rec["http_method"] == "POST"
    assert rec["http_req"] == "in"
    assert rec["http_res"] == "pong"
    assert rec["http_status"] == 200


def test_publish_payload_from_file_keeps_json_escaping_in_template(start_server):
    # The payload file is rendered with the normal template engine: toJson of
    # a JSON-looking string must escape its quotes. Observed through an HTTP
    # reply that uses the same file-loading rules.
    yaml = """
- key: f
  expect:
    http:
      method: POST
      path: /f
  actions:
    - publish_kafka:
        topic: target-events
        payload_from_file: payload.tmpl
    - reply_http:
        status_code: 200
        body_from_file: payload.tmpl
"""
    tmpl = '{{ dict "topic" "source-events" "payload" .HTTPBody | toJson }}'
    srv = start_server({"m.yaml": yaml, "payload.tmpl": tmpl}, env=BASE_ENV)
    r = srv.request("POST", "/f", body=b'{"id":"9"}')
    assert r.status == 200, r.text
    assert json.loads(r.text) == {"payload": '{"id":"9"}', "topic": "source-events"}
    assert r.text == '{"payload":"{\\"id\\":\\"9\\"}","topic":"source-events"}'
