"""Acceptance tests: Kafka and AMQP mock definitions and publish actions.

No message broker is available in the test environment, so these tests exercise the
externally observable behaviour with Kafka/AMQP disabled (the default) or with the
messaging mocks merely loaded: definitions are accepted, listed by the admin API,
do not interfere with HTTP matching, and publish actions do not break HTTP replies.
"""
import json
import time

RELOAD_TIMEOUT = 20.0


def yaml_of(*mocks):
    return json.dumps(list(mocks), indent=2) + "\n"


def http_behavior(key, path, body, extra_actions=()):
    return {
        "key": key,
        "expect": {"http": {"method": "GET", "path": path}},
        "actions": [
            {"order": 0, "reply_http": {"status_code": 200,
                                        "headers": {"Content-Type": "text/plain"},
                                        "body": body}},
            *extra_actions,
        ],
    }


KAFKA_MOCK = {
    "key": "kafka-in",
    "expect": {
        "kafka": {"topic": "orders-in"},
        "condition": '{{ contains "ok" .KafkaPayload }}',
    },
    "actions": [
        {"publish_kafka": {"topic": "orders-out",
                           "payload": "got {{ .KafkaPayload }} on {{ .KafkaTopic }}"}},
    ],
}

AMQP_MOCK = {
    "key": "amqp-in",
    "expect": {
        "amqp": {"exchange": "ex-in", "routing_key": "rk-in", "queue": "q-in"},
    },
    "actions": [
        {"publish_amqp": {"exchange": "ex-out", "routing_key": "rk-out",
                          "payload": "{{ .AMQPExchange }}/{{ .AMQPRoutingKey }}/"
                                     "{{ .AMQPQueue }}/{{ .AMQPPayload }}"}},
    ],
}

AMQP_MOCK_NO_QUEUE = {
    "key": "amqp-noqueue",
    "expect": {"amqp": {"exchange": "ex-in", "routing_key": "rk-default"}},
    "actions": [
        {"publish_amqp": {"exchange": "ex-out", "routing_key": "rk-out", "payload": "x"}},
    ],
}


def keys_of(resp):
    data = json.loads(resp.body)
    assert isinstance(data, list), data
    return [m.get("key") for m in data if isinstance(m, dict)]


def eventually(fn, pred, timeout=RELOAD_TIMEOUT):
    deadline = time.monotonic() + timeout
    while True:
        last = fn()
        if pred(last):
            return last
        if time.monotonic() > deadline:
            return last
        time.sleep(0.1)


def boot(start_server, files, env=None):
    return start_server(files, env=env, wait_admin=True)


def test_messaging_mocks_load_alongside_http_mocks(start_server):
    s = boot(start_server, {"m.yaml": yaml_of(
        KAFKA_MOCK, AMQP_MOCK, AMQP_MOCK_NO_QUEUE, http_behavior("h", "/h", "hello"))})
    r = s.get("/h")
    assert (r.status, r.text) == (200, "hello")
    assert s.alive()


def test_messaging_mocks_listed_by_admin_api(start_server):
    s = boot(start_server, {"m.yaml": yaml_of(
        KAFKA_MOCK, AMQP_MOCK, AMQP_MOCK_NO_QUEUE, http_behavior("h", "/h", "hello"))})
    r = s.admin("GET", "/api/v1/templates")
    assert r.status == 200, r.text
    ks = keys_of(r)
    for k in ("kafka-in", "amqp-in", "amqp-noqueue", "h"):
        assert k in ks, ks


def test_messaging_mocks_in_separate_files(start_server):
    s = boot(start_server, {
        "kafka.yaml": yaml_of(KAFKA_MOCK),
        "amqp.yaml": yaml_of(AMQP_MOCK),
        "http.yaml": yaml_of(http_behavior("h", "/h", "hello")),
    })
    assert s.get("/h").text == "hello"
    ks = keys_of(s.admin("GET", "/api/v1/templates"))
    assert "kafka-in" in ks and "amqp-in" in ks


def test_messaging_mocks_do_not_match_http_requests(start_server):
    s = boot(start_server, {"m.yaml": yaml_of(KAFKA_MOCK, AMQP_MOCK)})
    for path in ("/", "/orders-in", "/q-in", "/rk-in"):
        assert s.get(path).status == 404, path
    assert s.alive()


def test_publish_kafka_action_does_not_break_http_reply(start_server):
    b = http_behavior("pk", "/pk", "replied", extra_actions=[
        {"order": 1, "publish_kafka": {"topic": "t-out", "payload": "p {{ .HTTPPath }}"}},
    ])
    s = boot(start_server, {"m.yaml": yaml_of(b)})
    for _ in range(2):
        r = s.get("/pk")
        assert (r.status, r.text) == (200, "replied")
    assert s.alive()


def test_publish_amqp_action_does_not_break_http_reply(start_server):
    b = http_behavior("pa", "/pa", "replied", extra_actions=[
        {"order": 1, "publish_amqp": {"exchange": "ex", "routing_key": "rk",
                                      "payload": "p {{ .HTTPPath }}"}},
    ])
    s = boot(start_server, {"m.yaml": yaml_of(b)})
    for _ in range(2):
        r = s.get("/pa")
        assert (r.status, r.text) == (200, "replied")
    assert s.alive()


def test_publish_payload_from_file_mocks_load(start_server):
    b = http_behavior("pf", "/pf", "file-ok", extra_actions=[
        {"order": 1, "publish_kafka": {"topic": "t-out", "payload_from_file": "kp.txt"}},
        {"order": 2, "publish_amqp": {"exchange": "ex", "routing_key": "rk",
                                      "payload_from_file": "ap.txt"}},
    ])
    s = boot(start_server, {
        "m.yaml": yaml_of(b),
        "kp.txt": "kafka {{ .HTTPPath }}\n",
        "ap.txt": "amqp {{ .HTTPPath }}\n",
    })
    r = s.get("/pf")
    assert (r.status, r.text) == (200, "file-ok")


def test_admin_post_accepts_messaging_mocks(start_server):
    s = boot(start_server, {"m.yaml": yaml_of(http_behavior("h", "/h", "hello"))})
    r = s.admin("POST", "/api/v1/templates", [KAFKA_MOCK, AMQP_MOCK, AMQP_MOCK_NO_QUEUE])
    assert r.status == 200, r.text
    assert sorted(keys_of(r)) == ["amqp-in", "amqp-noqueue", "kafka-in"]
    r = eventually(lambda: s.admin("GET", "/api/v1/templates"),
                   lambda r: r.status == 200 and "kafka-in" in keys_of(r))
    ks = keys_of(r)
    assert "kafka-in" in ks and "amqp-in" in ks and "h" in ks
    assert s.get("/h").text == "hello"


def test_kafka_and_amqp_explicitly_disabled(start_server):
    env = {"HM_KAFKA_ENABLED": "false", "HM_AMQP_ENABLED": "false",
           "HM_KAFKA_SEED_BROKERS": "127.0.0.1:1",
           "HM_AMQP_URL": "amqp://guest:guest@127.0.0.1:1"}
    b = http_behavior("pk", "/pk", "replied", extra_actions=[
        {"order": 1, "publish_kafka": {"topic": "t", "payload": "x"}},
        {"order": 2, "publish_amqp": {"exchange": "e", "routing_key": "r", "payload": "x"}},
    ])
    s = boot(start_server, {"m.yaml": yaml_of(KAFKA_MOCK, AMQP_MOCK, b)}, env=env)
    r = s.get("/pk")
    assert (r.status, r.text) == (200, "replied")
    assert s.alive()


def test_extend_merges_kafka_expectation(start_server):
    parent = {
        "key": "kafka-parent", "kind": "AbstractBehavior",
        "expect": {"kafka": {"topic": "base-topic"}},
        "actions": [{"publish_kafka": {"topic": "out", "payload": "parent"}}],
    }
    child = {"key": "kafka-child", "extend": "kafka-parent",
             "actions": [{"publish_kafka": {"topic": "out2", "payload": "child"}}]}
    s = boot(start_server, {"m.yaml": yaml_of(parent, child, http_behavior("h", "/h", "ok"))})
    assert s.get("/h").text == "ok"
    ks = keys_of(s.admin("GET", "/api/v1/templates"))
    assert "kafka-child" in ks
