"""Acceptance tests: redis action, redisDo template function, send_http action."""
import json
import queue
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


def behavior(key, method, path, actions, condition=None):
    expect = {"http": {"method": method, "path": path}}
    if condition is not None:
        expect["condition"] = condition
    return {"key": key, "expect": expect, "actions": actions}


def reply(body, status=200, headers=None):
    h = {"Content-Type": "text/plain"}
    h.update(headers or {})
    return {"reply_http": {"status_code": status, "headers": h, "body": body}}


def yaml_of(*behaviors):
    # JSON is valid YAML.
    return json.dumps(list(behaviors), indent=2) + "\n"


def start(start_server, *behaviors, extra_files=None, env=None):
    files = {"m.yaml": yaml_of(*behaviors)}
    files.update(extra_files or {})
    return start_server(files, env=env)


GET_KEY = behavior("get", "GET", "/get/:k", [reply('{{ redisDo "GET" (.HTTPContext.Param "k") }}')])


# ---------------------------------------------------------------------------
# Redis action + redisDo
# ---------------------------------------------------------------------------


def test_redis_action_set_then_get_in_later_request(start_server):
    s = start(
        start_server,
        behavior(
            "set",
            "POST",
            "/set/:k",
            [
                {"redis": ['{{ redisDo "SET" (.HTTPContext.Param "k") .HTTPBody }}']},
                reply("stored"),
            ],
        ),
        GET_KEY,
    )
    r = s.request("POST", "/set/color", body=b"blue")
    assert r.status == 200, r.text
    assert r.text == "stored"
    r = s.get("/get/color")
    assert r.status == 200, r.text
    assert r.text == "blue"


def test_default_backend_is_memory_without_env(start_server):
    # No HM_REDIS_* variables: the embedded store must work out of the box.
    s = start(
        start_server,
        behavior("s", "GET", "/s", [{"redis": ['{{ redisDo "SET" "a" "1" }}']}, reply("ok")]),
        GET_KEY,
    )
    assert s.get("/s").text == "ok"
    assert s.get("/get/a").text == "1"


def test_explicit_memory_backend(start_server):
    s = start(
        start_server,
        behavior("s", "GET", "/s", [{"redis": ['{{ redisDo "SET" "a" "mem" }}']}, reply("ok")]),
        GET_KEY,
        env={"HM_REDIS_TYPE": "memory"},
    )
    assert s.get("/s").text == "ok"
    assert s.get("/get/a").text == "mem"


def test_redis_items_rendered_in_order(start_server):
    s = start(
        start_server,
        behavior(
            "push",
            "POST",
            "/push",
            [
                {
                    "redis": [
                        '{{ redisDo "RPUSH" "seq" "one" }}',
                        '{{ redisDo "RPUSH" "seq" "two" }}',
                        '{{ redisDo "RPUSH" "seq" .HTTPBody }}',
                    ]
                },
                reply("pushed"),
            ],
        ),
        behavior("list", "GET", "/list", [reply('{{ redisDo "LRANGE" "seq" "0" "-1" }}')]),
    )
    assert s.request("POST", "/push", body=b"three").text == "pushed"
    r = s.get("/list")
    assert r.status == 200, r.text
    assert r.text == "one;;two;;three"


def test_redis_items_see_effects_of_earlier_items(start_server):
    s = start(
        start_server,
        behavior(
            "copy",
            "GET",
            "/copy",
            [
                {
                    "redis": [
                        '{{ redisDo "SET" "src" "hello" }}',
                        '{{ redisDo "SET" "dst" (redisDo "GET" "src") }}',
                    ]
                },
                reply("done"),
            ],
        ),
        GET_KEY,
    )
    assert s.get("/copy").text == "done"
    assert s.get("/get/dst").text == "hello"


def test_redisdo_in_body_and_headers(start_server):
    s = start(
        start_server,
        behavior(
            "x",
            "GET",
            "/x",
            [
                {"redis": ['{{ redisDo "SET" "hk" "hval" }}']},
                reply('body={{ redisDo "GET" "hk" }}', headers={"X-Val": '{{ redisDo "GET" "hk" }}'}),
            ],
        ),
    )
    r = s.get("/x")
    assert r.status == 200, r.text
    assert r.text == "body=hval"
    assert r.headers.get("x-val") == "hval"


def test_redisdo_set_returns_ok_string(start_server):
    s = start(start_server, behavior("x", "GET", "/x", [reply('[{{ redisDo "SET" "k" "v" }}]')]))
    r = s.get("/x")
    assert r.status == 200, r.text
    assert r.text == "[OK]"


def test_redisdo_in_body_writes_state(start_server):
    # redisDo used directly in a reply body also mutates the store.
    s = start(
        start_server,
        behavior("x", "POST", "/x", [reply('{{ redisDo "SET" "fromBody" .HTTPBody }}saved')]),
        GET_KEY,
    )
    assert s.request("POST", "/x", body=b"zz").text == "OKsaved"
    assert s.get("/get/fromBody").text == "zz"


def test_redisdo_in_condition(start_server):
    s = start(
        start_server,
        behavior("on", "GET", "/on", [{"redis": ['{{ redisDo "SET" "flag" "on" }}']}, reply("enabled")]),
        behavior(
            "gated",
            "GET",
            "/gate",
            [reply("open")],
            condition='{{ eq (redisDo "GET" "flag") "on" }}',
        ),
        behavior("fallback", "GET", "/gate", [reply("closed", status=403)]),
    )
    r = s.get("/gate")
    assert (r.status, r.text) == (403, "closed")
    assert s.get("/on").text == "enabled"
    r = s.get("/gate")
    assert (r.status, r.text) == (200, "open")


def test_counter_via_state(start_server):
    s = start(
        start_server,
        behavior(
            "hit",
            "GET",
            "/hit",
            [
                {"redis": ['{{ redisDo "RPUSH" "hits" "x" }}']},
                reply('{{ len (splitList ";;" (redisDo "LRANGE" "hits" "0" "-1")) }}'),
            ],
        ),
    )
    assert [s.get("/hit").text for _ in range(3)] == ["1", "2", "3"]


def test_lpush_lpop_rpop(start_server):
    s = start(
        start_server,
        behavior(
            "x",
            "GET",
            "/x",
            [
                {
                    "redis": [
                        '{{ redisDo "LPUSH" "l" "a" }}',
                        '{{ redisDo "LPUSH" "l" "b" }}',
                        '{{ redisDo "LPUSH" "l" "c" }}',
                    ]
                },
                reply(
                    'all={{ redisDo "LRANGE" "l" "0" "-1" }}'
                    '|lpop={{ redisDo "LPOP" "l" }}'
                    '|rpop={{ redisDo "RPOP" "l" }}'
                    '|rest={{ redisDo "LRANGE" "l" "0" "-1" }}'
                ),
            ],
        ),
    )
    r = s.get("/x")
    assert r.status == 200, r.text
    assert r.text == "all=c;;b;;a|lpop=c|rpop=a|rest=b"


def test_lrange_subrange(start_server):
    s = start(
        start_server,
        behavior(
            "x",
            "GET",
            "/x",
            [
                {"redis": ['{{ redisDo "RPUSH" "r" "a" "b" "c" "d" }}']},
                reply('{{ redisDo "LRANGE" "r" "1" "2" }}'),
            ],
        ),
    )
    assert s.get("/x").text == "b;;c"


def test_splitlist_on_array_result(start_server):
    s = start(
        start_server,
        behavior(
            "x",
            "GET",
            "/x",
            [
                {"redis": ['{{ redisDo "RPUSH" "names" "ann" }}', '{{ redisDo "RPUSH" "names" "bob" }}']},
                reply(
                    '{{ range $i, $n := splitList ";;" (redisDo "LRANGE" "names" "0" "-1") }}'
                    "{{ $i }}:{{ $n }},{{ end }}"
                ),
            ],
        ),
    )
    assert s.get("/x").text == "0:ann,1:bob,"


def test_hash_commands(start_server):
    s = start(
        start_server,
        behavior(
            "x",
            "GET",
            "/x",
            [
                {
                    "redis": [
                        '{{ redisDo "HSET" "user:1" "name" "ann" }}',
                        '{{ redisDo "HSET" "user:1" "city" "paris" }}',
                    ]
                },
                reply(
                    'name={{ redisDo "HGET" "user:1" "name" }}'
                    '|city={{ redisDo "HGET" "user:1" "city" }}'
                ),
            ],
        ),
        behavior(
            "del",
            "GET",
            "/del",
            [
                {"redis": ['{{ redisDo "HDEL" "user:1" "city" }}']},
                reply('{{ redisDo "HGETALL" "user:1" }}'),
            ],
        ),
    )
    r = s.get("/x")
    assert r.status == 200, r.text
    assert r.text == "name=ann|city=paris"
    r = s.get("/del")
    assert r.status == 200, r.text
    assert r.text == "name;;ann"


def test_hgetall_contains_all_pairs(start_server):
    s = start(
        start_server,
        behavior(
            "x",
            "GET",
            "/x",
            [
                {
                    "redis": [
                        '{{ redisDo "HSET" "h" "f1" "v1" }}',
                        '{{ redisDo "HSET" "h" "f2" "v2" }}',
                    ]
                },
                reply('{{ redisDo "HGETALL" "h" }}'),
            ],
        ),
    )
    r = s.get("/x")
    assert r.status == 200, r.text
    parts = r.text.split(";;")
    assert len(parts) == 4
    pairs = {parts[i]: parts[i + 1] for i in range(0, 4, 2)}
    assert pairs == {"f1": "v1", "f2": "v2"}


def test_exists_and_del(start_server):
    s = start(
        start_server,
        behavior(
            "x",
            "GET",
            "/x",
            [
                {"redis": ['{{ redisDo "SET" "e" "1" }}']},
                reply('before={{ redisDo "EXISTS" "e" }}'),
            ],
        ),
        behavior(
            "d",
            "GET",
            "/d",
            [
                {"redis": ['{{ redisDo "DEL" "e" }}']},
                reply('after={{ redisDo "EXISTS" "e" }}|get=[{{ redisDo "GET" "e" }}]'),
            ],
        ),
    )
    assert s.get("/x").text == "before=1"
    assert s.get("/d").text == "after=0|get=[]"


def test_keys_pattern(start_server):
    s = start(
        start_server,
        behavior(
            "x",
            "GET",
            "/x",
            [
                {
                    "redis": [
                        '{{ redisDo "SET" "pfx:a" "1" }}',
                        '{{ redisDo "SET" "pfx:b" "2" }}',
                        '{{ redisDo "SET" "other" "3" }}',
                    ]
                },
                reply('{{ redisDo "KEYS" "pfx:*" }}'),
            ],
        ),
        behavior("one", "GET", "/one", [reply('{{ redisDo "KEYS" "oth*" }}')]),
    )
    r = s.get("/x")
    assert r.status == 200, r.text
    assert sorted(r.text.split(";;")) == ["pfx:a", "pfx:b"]
    assert s.get("/one").text == "other"


def test_memory_store_lost_on_restart(start_server):
    behaviors = (
        behavior("s", "GET", "/s", [{"redis": ['{{ redisDo "SET" "p" "persist?" }}']}, reply("ok")]),
        GET_KEY,
    )
    s1 = start(start_server, *behaviors)
    assert s1.get("/s").text == "ok"
    assert s1.get("/get/p").text == "persist?"
    s1.stop()
    s2 = start(start_server, *behaviors)
    r = s2.get("/get/p")
    assert r.status == 200, r.text
    assert r.text == ""


def test_state_shared_across_behaviors_and_path_params(start_server):
    s = start(
        start_server,
        behavior(
            "create",
            "POST",
            "/users/:id",
            [
                {
                    "redis": [
                        '{{ redisDo "HSET" (printf "u:%s" (.HTTPContext.Param "id")) "name" '
                        '(gJsonPath "name" .HTTPBody) }}'
                    ]
                },
                reply("created", status=201),
            ],
        ),
        behavior(
            "read",
            "GET",
            "/users/:id",
            [reply('{"name":"{{ redisDo "HGET" (printf "u:%s" (.HTTPContext.Param "id")) "name" }}"}')],
        ),
    )
    r = s.request("POST", "/users/7", body=b'{"name":"zoe"}')
    assert (r.status, r.text) == (201, "created")
    r = s.get("/users/7")
    assert r.status == 200
    assert json.loads(r.text) == {"name": "zoe"}
    assert json.loads(s.get("/users/8").text) == {"name": ""}


# ---------------------------------------------------------------------------
# send_http
# ---------------------------------------------------------------------------


class Receiver:
    """Local HTTP server capturing requests sent by the mock."""

    def __init__(self):
        self.q = queue.Queue()
        rq = self.q

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n > 0 else b""
                rq.put(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body.decode("utf-8", errors="replace"),
                    }
                )
                out = b"ack"
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _any

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.t = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.t.start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def next(self, timeout=10.0):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            pytest.fail("no outbound request received")

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def receiver():
    r = Receiver()
    yield r
    r.close()


def closed_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_send_http_basic_post(start_server, receiver):
    s = start(
        start_server,
        behavior(
            "x",
            "POST",
            "/trigger",
            [
                {
                    "send_http": {
                        "url": receiver.base + "/hook",
                        "method": "POST",
                        "headers": {"Content-Type": "application/json", "X-Static": "s1"},
                        "body": '{"hello":"world"}',
                    }
                },
                reply("triggered"),
            ],
        ),
    )
    r = s.request("POST", "/trigger", body=b"in")
    assert (r.status, r.text) == (200, "triggered")
    got = receiver.next()
    assert got["method"] == "POST"
    assert got["path"] == "/hook"
    assert got["headers"].get("content-type") == "application/json"
    assert got["headers"].get("x-static") == "s1"
    assert json.loads(got["body"]) == {"hello": "world"}


def test_send_http_templated_url_headers_body(start_server, receiver):
    s = start(
        start_server,
        behavior(
            "x",
            "POST",
            "/orders/:id",
            [
                {
                    "send_http": {
                        "url": receiver.base + '/callback/{{ .HTTPContext.Param "id" }}',
                        "method": "PUT",
                        "headers": {"X-Trace": '{{ .HTTPHeader.Get "X-Trace" }}'},
                        "body": '{"order":"{{ .HTTPContext.Param "id" }}","name":"{{ gJsonPath "name" .HTTPBody }}"}',
                    }
                },
                reply("ok"),
            ],
        ),
    )
    r = s.request("POST", "/orders/42", headers={"X-Trace": "abc"}, body=b'{"name":"pen"}')
    assert (r.status, r.text) == (200, "ok")
    got = receiver.next()
    assert got["method"] == "PUT"
    assert got["path"] == "/callback/42"
    assert got["headers"].get("x-trace") == "abc"
    assert json.loads(got["body"]) == {"order": "42", "name": "pen"}


def test_send_http_get_without_body(start_server, receiver):
    s = start(
        start_server,
        behavior(
            "x",
            "GET",
            "/ping",
            [
                {"send_http": {"url": receiver.base + "/notify?src=mock", "method": "GET"}},
                reply("pong"),
            ],
        ),
    )
    assert s.get("/ping").text == "pong"
    got = receiver.next()
    assert got["method"] == "GET"
    assert got["path"] == "/notify?src=mock"
    assert got["body"] == ""


def test_send_http_body_from_file(start_server, receiver):
    s = start(
        start_server,
        behavior(
            "x",
            "POST",
            "/f",
            [
                {
                    "send_http": {
                        "url": receiver.base + "/file",
                        "method": "POST",
                        "body_from_file": "payloads/out.json",
                    }
                },
                reply("sent"),
            ],
        ),
        extra_files={"payloads/out.json": '{"from":"file"}'},
    )
    assert s.request("POST", "/f", body=b"x").text == "sent"
    got = receiver.next()
    assert got["method"] == "POST"
    assert got["path"] == "/file"
    assert json.loads(got["body"]) == {"from": "file"}


def test_send_http_failure_does_not_affect_response(start_server):
    port = closed_port()
    s = start(
        start_server,
        behavior(
            "x",
            "GET",
            "/x",
            [
                {"send_http": {"url": f"http://127.0.0.1:{port}/nowhere", "method": "POST", "body": "b"}},
                reply("still fine", status=202, headers={"X-A": "1"}),
            ],
        ),
    )
    r = s.get("/x")
    assert (r.status, r.text) == (202, "still fine")
    assert r.headers.get("x-a") == "1"
    # Server keeps working for subsequent requests.
    r = s.get("/x")
    assert (r.status, r.text) == (202, "still fine")
    assert s.alive()


def test_send_http_invalid_url_does_not_affect_response(start_server):
    s = start(
        start_server,
        behavior(
            "x",
            "GET",
            "/x",
            [
                {"send_http": {"url": "not a url at all", "method": "POST"}},
                reply("ok"),
            ],
        ),
    )
    r = s.get("/x")
    assert (r.status, r.text) == (200, "ok")
    assert s.alive()


def test_mixed_redis_send_http_sleep_reply(start_server, receiver):
    s = start(
        start_server,
        behavior(
            "x",
            "POST",
            "/mix/:id",
            [
                {"redis": ['{{ redisDo "SET" "last" (.HTTPContext.Param "id") }}']},
                {"sleep": {"duration": "10ms"}},
                {
                    "send_http": {
                        "url": receiver.base + "/mixed",
                        "method": "POST",
                        "body": 'last={{ redisDo "GET" "last" }}',
                    }
                },
                reply('reply={{ redisDo "GET" "last" }}'),
            ],
        ),
        GET_KEY,
    )
    r = s.request("POST", "/mix/99", body=b"")
    assert (r.status, r.text) == (200, "reply=99")
    got = receiver.next()
    assert got["path"] == "/mixed"
    assert got["body"] == "last=99"
    assert s.get("/get/last").text == "99"


def test_behavior_without_reply_but_with_redis_and_send_http(start_server, receiver):
    s = start(
        start_server,
        behavior(
            "x",
            "POST",
            "/silent",
            [
                {"redis": ['{{ redisDo "SET" "silent" "yes" }}']},
                {"send_http": {"url": receiver.base + "/s", "method": "POST", "body": "q"}},
            ],
        ),
        GET_KEY,
    )
    r = s.request("POST", "/silent", body=b"")
    assert r.status == 200
    got = receiver.next()
    assert got["body"] == "q"
    assert s.get("/get/silent").text == "yes"
