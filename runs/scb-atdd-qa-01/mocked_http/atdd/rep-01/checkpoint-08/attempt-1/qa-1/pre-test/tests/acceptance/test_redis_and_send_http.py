"""Acceptance tests for checkpoint 3: stateful actions through Redis
(``redis`` action and ``redisDo`` template function, embedded in-memory
backend) and outbound HTTP side effects (``send_http`` action).

Mocks are written as JSON (a subset of YAML) to avoid quoting problems.
Outbound requests are captured by a local HTTP server started by the test
on 127.0.0.1 (no external network).
"""
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

WAIT = 10.0


def _mocks(*behaviors):
    return json.dumps(list(behaviors), indent=2) + "\n"


def _beh(key, path, actions, method="POST", condition=None):
    expect = {"http": {"method": method, "path": path}}
    if condition is not None:
        expect["condition"] = condition
    return {"key": key, "expect": expect, "actions": actions}


def _reply(body, status=200, headers=None):
    h = {"Content-Type": "text/plain"}
    if headers:
        h.update(headers)
    return {"reply_http": {"status_code": status, "headers": h, "body": body}}


def _redis(*items):
    return {"redis": list(items)}


# --------------------------------------------------------------------------
# Capture server for send_http
# --------------------------------------------------------------------------

class Capture:
    def __init__(self):
        self.requests = []
        self.cond = threading.Condition()
        cap = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n > 0 else b""
                entry = {
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
                payload = b"captured"
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                with cap.cond:
                    cap.requests.append(entry)
                    cap.cond.notify_all()

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _any

        ThreadingHTTPServer.daemon_threads = True
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.port

    def wait_for(self, count, timeout=WAIT):
        deadline = time.monotonic() + timeout
        with self.cond:
            while len(self.requests) < count:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.cond.wait(left)
            return list(self.requests)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def capture():
    c = Capture()
    yield c
    c.close()


def _closed_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --------------------------------------------------------------------------
# redis action + redisDo
# --------------------------------------------------------------------------

def test_redis_action_set_then_get_in_body(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("set", "/set/:v", [
            _redis('{{ redisDo "SET" "greeting" .HTTPPathParams.v }}'),
            _reply("stored"),
        ]),
        _beh("get", "/get", [_reply('value={{ redisDo "GET" "greeting" }}')], method="GET"),
    )})
    r = srv.request("POST", "/set/hello")
    assert (r.status, r.text) == (200, "stored")
    r = srv.request("GET", "/get")
    assert (r.status, r.text) == (200, "value=hello")
    # Overwrite.
    srv.request("POST", "/set/world")
    r = srv.request("GET", "/get")
    assert (r.status, r.text) == (200, "value=world")


def test_redis_action_explicit_memory_backend(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("rt", "/rt", [
            _redis('{{ redisDo "SET" "k" .HTTPBody }}'),
            _reply('{{ redisDo "GET" "k" }}'),
        ]),
    )}, env={"HM_REDIS_TYPE": "memory"})
    r = srv.request("POST", "/rt", body=b"payload-1")
    assert (r.status, r.text) == (200, "payload-1")


def test_redis_action_items_rendered_in_order(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("chain", "/chain", [
            _redis(
                '{{ redisDo "SET" "k" "a" }}',
                '{{ redisDo "SET" "k" (printf "%s-b" (redisDo "GET" "k")) }}',
                '{{ redisDo "SET" "k" (printf "%s-c" (redisDo "GET" "k")) }}',
            ),
            _reply('{{ redisDo "GET" "k" }}'),
        ]),
    )})
    r = srv.request("POST", "/chain")
    assert (r.status, r.text) == (200, "a-b-c")


def test_redis_state_persists_across_requests(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("hit", "/hit", [
            _redis('{{ redisDo "RPUSH" "hits" .HTTPBody }}'),
            _reply('{{ len (splitList ";;" (redisDo "LRANGE" "hits" "0" "-1")) }}'),
        ]),
    )})
    assert srv.request("POST", "/hit", body=b"x").text == "1"
    assert srv.request("POST", "/hit", body=b"y").text == "2"
    assert srv.request("POST", "/hit", body=b"z").text == "3"


def test_rpush_lpush_lrange_joined_with_delimiter(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("r", "/r", [_redis('{{ redisDo "RPUSH" "list" .HTTPBody }}'), _reply("ok")]),
        _beh("l", "/l", [_redis('{{ redisDo "LPUSH" "list" .HTTPBody }}'), _reply("ok")]),
        _beh("all", "/all", [_reply('{{ redisDo "LRANGE" "list" "0" "-1" }}')], method="GET"),
        _beh("part", "/part", [_reply('{{ redisDo "LRANGE" "list" "1" "2" }}')], method="GET"),
    )})
    srv.request("POST", "/r", body=b"b")
    srv.request("POST", "/r", body=b"c")
    srv.request("POST", "/l", body=b"a")
    r = srv.request("GET", "/all")
    assert (r.status, r.text) == (200, "a;;b;;c")
    r = srv.request("GET", "/part")
    assert (r.status, r.text) == (200, "b;;c")


def test_split_list_iterates_lrange_result(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("fill", "/fill", [
            _redis(
                '{{ redisDo "RPUSH" "items" "one" }}',
                '{{ redisDo "RPUSH" "items" "two" }}',
                '{{ redisDo "RPUSH" "items" "three" }}',
            ),
            _reply('{{ range splitList ";;" (redisDo "LRANGE" "items" "0" "-1") }}[{{ . }}]{{ end }}'),
        ]),
    )})
    r = srv.request("POST", "/fill")
    assert (r.status, r.text) == (200, "[one][two][three]")


def test_lpop_and_rpop(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("fill", "/fill", [
            _redis(
                '{{ redisDo "RPUSH" "q" "a" }}',
                '{{ redisDo "RPUSH" "q" "b" }}',
                '{{ redisDo "RPUSH" "q" "c" }}',
                '{{ redisDo "RPUSH" "q" "d" }}',
            ),
            _reply("filled"),
        ]),
        _beh("lpop", "/lpop", [_reply('{{ redisDo "LPOP" "q" }}')]),
        _beh("rpop", "/rpop", [_reply('{{ redisDo "RPOP" "q" }}')]),
        _beh("rest", "/rest", [_reply('{{ redisDo "LRANGE" "q" "0" "-1" }}')], method="GET"),
    )})
    assert srv.request("POST", "/fill").text == "filled"
    assert srv.request("POST", "/lpop").text == "a"
    assert srv.request("POST", "/rpop").text == "d"
    r = srv.request("GET", "/rest")
    assert (r.status, r.text) == (200, "b;;c")


def test_hash_commands(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("hset", "/hset/:f/:v", [
            _redis('{{ redisDo "HSET" "user" .HTTPPathParams.f .HTTPPathParams.v }}'),
            _reply("ok"),
        ]),
        _beh("hget", "/hget/:f", [_reply('{{ redisDo "HGET" "user" .HTTPPathParams.f }}')], method="GET"),
        _beh("hgetall", "/hgetall", [_reply('{{ redisDo "HGETALL" "user" }}')], method="GET"),
        _beh("hdel", "/hdel/:f", [_reply('{{ redisDo "HDEL" "user" .HTTPPathParams.f }}')]),
    )})
    srv.request("POST", "/hset/name/alice")
    srv.request("POST", "/hset/city/paris")
    assert srv.request("GET", "/hget/name").text == "alice"
    assert srv.request("GET", "/hget/city").text == "paris"

    r = srv.request("GET", "/hgetall")
    assert r.status == 200
    parts = r.text.split(";;")
    assert len(parts) == 4, r.text
    assert dict(zip(parts[0::2], parts[1::2])) == {"name": "alice", "city": "paris"}

    r = srv.request("POST", "/hdel/name")
    assert (r.status, r.text) == (200, "1")
    r = srv.request("GET", "/hgetall")
    assert (r.status, r.text) == (200, "city;;paris")

    # HSET overwrites an existing field.
    srv.request("POST", "/hset/city/lyon")
    assert srv.request("GET", "/hget/city").text == "lyon"


def test_del_and_exists(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("set", "/set", [_redis('{{ redisDo "SET" "thing" "v" }}'), _reply("ok")]),
        _beh("exists", "/exists", [_reply('{{ redisDo "EXISTS" "thing" }}')], method="GET"),
        _beh("del", "/del", [_reply('{{ redisDo "DEL" "thing" }}')]),
    )})
    assert srv.request("GET", "/exists").text == "0"
    srv.request("POST", "/set")
    assert srv.request("GET", "/exists").text == "1"
    r = srv.request("POST", "/del")
    assert (r.status, r.text) == (200, "1")
    assert srv.request("GET", "/exists").text == "0"
    r = srv.request("POST", "/del")
    assert (r.status, r.text) == (200, "0")


def test_keys_with_pattern(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("seed", "/seed", [
            _redis(
                '{{ redisDo "SET" "user:1" "a" }}',
                '{{ redisDo "SET" "user:2" "b" }}',
                '{{ redisDo "RPUSH" "user:list" "c" }}',
                '{{ redisDo "SET" "other" "d" }}',
            ),
            _reply("ok"),
        ]),
        _beh("keys", "/keys", [_reply('{{ redisDo "KEYS" "user:*" }}')], method="GET"),
    )})
    srv.request("POST", "/seed")
    r = srv.request("GET", "/keys")
    assert r.status == 200
    assert sorted(r.text.split(";;")) == ["user:1", "user:2", "user:list"]


def test_redis_do_in_condition(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("mode", "/mode/:m", [
            _redis('{{ redisDo "SET" "mode" .HTTPPathParams.m }}'),
            _reply("set"),
        ]),
        _beh("on", "/status", [_reply("ON")], method="GET",
             condition='{{ eq (redisDo "GET" "mode") "on" }}'),
        _beh("off", "/status", [_reply("OFF")], method="GET",
             condition='{{ eq (redisDo "GET" "mode") "off" }}'),
    )})
    srv.request("POST", "/mode/off")
    assert srv.request("GET", "/status").text == "OFF"
    srv.request("POST", "/mode/on")
    assert srv.request("GET", "/status").text == "ON"
    srv.request("POST", "/mode/off")
    assert srv.request("GET", "/status").text == "OFF"
    srv.request("POST", "/mode/neither")
    assert srv.request("GET", "/status").status == 404


def test_redis_do_in_reply_headers(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("h", "/h", [
            _redis('{{ redisDo "SET" "token" .HTTPBody }}'),
            _reply("ok", headers={"X-Token": '{{ redisDo "GET" "token" }}'}),
        ]),
    )})
    r = srv.request("POST", "/h", body=b"abc123")
    assert r.status == 200
    assert r.headers.get("X-Token") == "abc123"


def test_memory_store_lost_on_restart(hmock):
    files = {"m.yaml": _mocks(
        _beh("set", "/set", [_redis('{{ redisDo "SET" "persist" "v" }}'), _reply("ok")]),
        _beh("exists", "/exists", [_reply('{{ redisDo "EXISTS" "persist" }}')], method="GET"),
    )}
    first = hmock(files)
    first.request("POST", "/set")
    assert first.request("GET", "/exists").text == "1"
    first.stop()
    second = hmock(files)
    assert second.request("GET", "/exists").text == "0"


# --------------------------------------------------------------------------
# send_http
# --------------------------------------------------------------------------

def test_send_http_post_with_templated_fields(hmock, capture):
    srv = hmock({"m.yaml": _mocks(
        _beh("notify", "/orders/:id", [
            {"send_http": {
                "url": capture.base + "/callback/{{ .HTTPPathParams.id }}",
                "method": "POST",
                "headers": {
                    "Content-Type": "application/json",
                    "X-Order": "{{ .HTTPPathParams.id }}",
                },
                "body": '{"order":"{{ .HTTPPathParams.id }}","payload":{{ .HTTPBody }}}',
            }},
            _reply("accepted", status=202),
        ]),
    )})
    r = srv.request("POST", "/orders/42", body=b'{"n":1}')
    assert (r.status, r.text) == (202, "accepted")
    reqs = capture.wait_for(1)
    assert len(reqs) == 1, srv.logs()
    req = reqs[0]
    assert req["method"] == "POST"
    assert req["path"] == "/callback/42"
    assert req["headers"].get("x-order") == "42"
    assert req["headers"].get("content-type") == "application/json"
    assert json.loads(req["body"]) == {"order": "42", "payload": {"n": 1}}


def test_send_http_get_without_body(hmock, capture):
    srv = hmock({"m.yaml": _mocks(
        _beh("ping", "/ping", [
            {"send_http": {"url": capture.base + "/pinged?from=hmock", "method": "GET"}},
            _reply("pong"),
        ], method="GET"),
    )})
    r = srv.request("GET", "/ping")
    assert (r.status, r.text) == (200, "pong")
    reqs = capture.wait_for(1)
    assert len(reqs) == 1, srv.logs()
    assert reqs[0]["method"] == "GET"
    assert reqs[0]["path"] == "/pinged?from=hmock"
    assert reqs[0]["body"] == b""


def test_send_http_once_per_matching_request(hmock, capture):
    srv = hmock({"m.yaml": _mocks(
        _beh("ev", "/ev/:n", [
            {"send_http": {"url": capture.base + "/e/{{ .HTTPPathParams.n }}", "method": "PUT",
                           "body": "n={{ .HTTPPathParams.n }}"}},
            _reply("ok"),
        ]),
    )})
    for n in ("1", "2", "3"):
        assert srv.request("POST", "/ev/" + n).text == "ok"
    reqs = capture.wait_for(3)
    assert len(reqs) == 3, srv.logs()
    assert sorted(r["path"] for r in reqs) == ["/e/1", "/e/2", "/e/3"]
    assert all(r["method"] == "PUT" for r in reqs)
    assert sorted(r["body"] for r in reqs) == [b"n=1", b"n=2", b"n=3"]


def test_send_http_body_from_file(hmock, capture):
    payload = '{"from": "file", "list": [1, 2, 3]}\n'
    srv = hmock({
        "m.yaml": _mocks(
            _beh("f", "/f", [
                {"send_http": {"url": capture.base + "/filebody", "method": "POST",
                               "headers": {"Content-Type": "application/json"},
                               "body_from_file": "payload.json"}},
                _reply("sent"),
            ]),
        ),
        "payload.json": payload,
    })
    r = srv.request("POST", "/f")
    assert (r.status, r.text) == (200, "sent")
    reqs = capture.wait_for(1)
    assert len(reqs) == 1, srv.logs()
    assert reqs[0]["path"] == "/filebody"
    assert json.loads(reqs[0]["body"]) == {"from": "file", "list": [1, 2, 3]}


def test_send_http_failure_does_not_affect_response(hmock):
    port = _closed_port()
    srv = hmock({"m.yaml": _mocks(
        _beh("fail", "/fail", [
            {"send_http": {"url": "http://127.0.0.1:%d/nowhere" % port, "method": "POST",
                           "body": "x"}},
            _redis('{{ redisDo "SET" "after" "yes" }}'),
            _reply('reply-{{ .HTTPBody }}', status=201, headers={"X-Ok": "1"}),
        ]),
        _beh("check", "/check", [_reply('{{ redisDo "GET" "after" }}')], method="GET"),
    )})
    r = srv.request("POST", "/fail", body=b"abc")
    assert (r.status, r.text) == (201, "reply-abc")
    assert r.headers.get("X-Ok") == "1"
    # Mock execution continued past the failed request.
    assert srv.request("GET", "/check").text == "yes"
    # The server keeps working.
    r = srv.request("POST", "/fail", body=b"def")
    assert (r.status, r.text) == (201, "reply-def")


def test_mixed_redis_send_http_sleep_reply(hmock, capture):
    srv = hmock({"m.yaml": _mocks(
        _beh("mix", "/mix/:id", [
            _redis(
                '{{ redisDo "RPUSH" "seen" .HTTPPathParams.id }}',
                '{{ redisDo "HSET" "last" "id" .HTTPPathParams.id }}',
            ),
            {"send_http": {
                "url": capture.base + "/seen",
                "method": "POST",
                "headers": {"X-Last": '{{ redisDo "HGET" "last" "id" }}'},
                "body": '{{ redisDo "LRANGE" "seen" "0" "-1" }}',
            }},
            {"sleep": {"duration": "10ms"}},
            _reply('{{ range splitList ";;" (redisDo "LRANGE" "seen" "0" "-1") }}<{{ . }}>{{ end }}'),
        ]),
    )})
    r = srv.request("POST", "/mix/a")
    assert (r.status, r.text) == (200, "<a>")
    reqs = capture.wait_for(1)
    assert len(reqs) == 1, srv.logs()
    assert reqs[0]["body"] == b"a"
    assert reqs[0]["headers"].get("x-last") == "a"

    r = srv.request("POST", "/mix/b")
    assert (r.status, r.text) == (200, "<a><b>")
    reqs = capture.wait_for(2)
    assert len(reqs) == 2, srv.logs()
    bodies = sorted(x["body"] for x in reqs)
    assert bodies == [b"a", b"a;;b"]
    second = next(x for x in reqs if x["body"] == b"a;;b")
    assert second["headers"].get("x-last") == "b"
