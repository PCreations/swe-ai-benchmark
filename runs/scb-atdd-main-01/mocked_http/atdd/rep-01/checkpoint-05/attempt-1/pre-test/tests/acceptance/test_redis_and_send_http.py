"""Acceptance tests: redis action, redisDo template function, send_http action."""
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


def _reply(body="", headers=None, status=200, extra=None):
    r = {"status_code": status, "headers": headers or {"Content-Type": "text/plain"}}
    if body is not None:
        r["body"] = body
    if extra:
        r.update(extra)
    return {"reply_http": r}


def _mock(key, path, actions, method="GET", condition=None):
    expect = {"http": {"method": method, "path": path}}
    if condition is not None:
        expect["condition"] = condition
    return {"key": key, "expect": expect, "actions": actions}


def _files(*mocks, extra=None):
    f = {"mocks.yaml": json.dumps(list(mocks))}
    if extra:
        f.update(extra)
    return f


# ---------------------------------------------------------------------------
# redis action + redisDo
# ---------------------------------------------------------------------------

SET_GET = [
    _mock("set", "/set/:k/:v", [
        {"redis": ['{{ redisDo "SET" .HTTPPathParams.k .HTTPPathParams.v }}']},
        _reply("stored"),
    ], method="POST"),
    _mock("get", "/get/:k", [
        _reply('[{{ redisDo "GET" .HTTPPathParams.k }}]'),
    ]),
]


@pytest.mark.parametrize("env", [None, {"HM_REDIS_TYPE": "memory"}])
def test_redis_set_then_get_across_requests(hmock, env):
    s = hmock(_files(*SET_GET), env_extra=env)
    assert s.request("POST", "/set/color/blue", body="") [::2] == (200, "stored")
    status, _, body = s.request("GET", "/get/color")
    assert (status, body) == (200, "[blue]")
    # overwrite
    s.request("POST", "/set/color/red", body="")
    assert s.request("GET", "/get/color")[2] == "[red]"


def test_redis_get_missing_key_is_empty(hmock):
    s = hmock(_files(*SET_GET))
    status, _, body = s.request("GET", "/get/nothing-here")
    assert (status, body) == (200, "[]")


def test_redis_memory_data_lost_on_restart(hmock):
    files = _files(*SET_GET)
    s1 = hmock(files)
    s1.request("POST", "/set/k1/v1", body="")
    assert s1.request("GET", "/get/k1")[2] == "[v1]"
    s1.stop()
    s2 = hmock(files)
    assert s2.request("GET", "/get/k1")[2] == "[]"


def test_redis_action_items_rendered_in_order_with_request_context(hmock):
    s = hmock(_files(
        _mock("push", "/push", [
            {"redis": [
                '{{ redisDo "RPUSH" "mylist" (gJsonPath "a" .HTTPBody) }}',
                '{{ redisDo "RPUSH" "mylist" (gJsonPath "b" .HTTPBody) }}',
                '{{ redisDo "RPUSH" "mylist" (.HTTPHeader.Get "X-C") }}',
            ]},
            _reply("ok"),
        ], method="POST"),
        _mock("list", "/list", [_reply('{{ redisDo "LRANGE" "mylist" 0 -1 }}')]),
    ))
    s.request("POST", "/push", headers={"X-C": "three"}, body='{"a": "one", "b": "two"}')
    status, _, body = s.request("GET", "/list")
    assert (status, body) == (200, "one;;two;;three")
    s.request("POST", "/push", headers={"X-C": "z"}, body='{"a": "x", "b": "y"}')
    assert s.request("GET", "/list")[2] == "one;;two;;three;;x;;y;;z"


def test_redis_action_runs_before_reply_in_same_behavior(hmock):
    s = hmock(_files(
        _mock("both", "/both", [
            {"redis": ['{{ redisDo "SET" "same" "now" }}']},
            _reply('[{{ redisDo "GET" "same" }}]'),
        ]),
    ))
    assert s.request("GET", "/both")[2] == "[now]"


def test_lrange_split_list_round_trip(hmock):
    s = hmock(_files(
        _mock("push", "/push/:v", [
            {"redis": ['{{ redisDo "RPUSH" "items" .HTTPPathParams.v }}']},
            _reply("ok"),
        ], method="POST"),
        _mock("list", "/list", [_reply(
            '{{ $l := splitList ";;" (redisDo "LRANGE" "items" 0 -1) }}'
            '{{ len $l }}:{{ range $i, $v := $l }}<{{ $v }}>{{ end }}'
        )]),
    ))
    for v in ("a", "b", "c"):
        s.request("POST", "/push/" + v, body="")
    assert s.request("GET", "/list")[2] == "3:<a><b><c>"


def test_lpush_lpop_rpop(hmock):
    s = hmock(_files(
        _mock("setup", "/setup", [
            {"redis": [
                '{{ redisDo "LPUSH" "q" "1" }}',
                '{{ redisDo "LPUSH" "q" "2" }}',
                '{{ redisDo "LPUSH" "q" "3" }}',
            ]},
            _reply("ok"),
        ], method="POST"),
        _mock("range", "/range", [_reply('{{ redisDo "LRANGE" "q" 0 -1 }}')]),
        _mock("lpop", "/lpop", [_reply('[{{ redisDo "LPOP" "q" }}]')], method="POST"),
        _mock("rpop", "/rpop", [_reply('[{{ redisDo "RPOP" "q" }}]')], method="POST"),
    ))
    s.request("POST", "/setup", body="")
    assert s.request("GET", "/range")[2] == "3;;2;;1"
    assert s.request("POST", "/lpop", body="")[2] == "[3]"
    assert s.request("POST", "/rpop", body="")[2] == "[1]"
    assert s.request("GET", "/range")[2] == "2"
    assert s.request("POST", "/lpop", body="")[2] == "[2]"
    assert s.request("GET", "/range")[2] == ""


def test_hash_commands(hmock):
    s = hmock(_files(
        _mock("hset", "/h/:f/:v", [
            {"redis": ['{{ redisDo "HSET" "user:1" .HTTPPathParams.f .HTTPPathParams.v }}']},
            _reply("ok"),
        ], method="POST"),
        _mock("hdel", "/h/:f", [
            {"redis": ['{{ redisDo "HDEL" "user:1" .HTTPPathParams.f }}']},
            _reply("ok"),
        ], method="DELETE"),
        _mock("hget", "/h/:f", [_reply('[{{ redisDo "HGET" "user:1" .HTTPPathParams.f }}]')]),
        _mock("hall", "/hall", [_reply('{{ redisDo "HGETALL" "user:1" }}')]),
    ))
    s.request("POST", "/h/name/ann", body="")
    s.request("POST", "/h/city/paris", body="")
    assert s.request("GET", "/h/name")[2] == "[ann]"
    assert s.request("GET", "/h/city")[2] == "[paris]"
    assert s.request("GET", "/h/zip")[2] == "[]"
    parts = s.request("GET", "/hall")[2].split(";;")
    assert len(parts) == 4
    pairs = {parts[i]: parts[i + 1] for i in range(0, 4, 2)}
    assert pairs == {"name": "ann", "city": "paris"}
    s.request("DELETE", "/h/name")
    assert s.request("GET", "/h/name")[2] == "[]"
    assert s.request("GET", "/hall")[2] == "city;;paris"


def test_del_and_keys(hmock):
    s = hmock(_files(
        _mock("setup", "/setup", [
            {"redis": [
                '{{ redisDo "SET" "pre:a" "1" }}',
                '{{ redisDo "SET" "pre:b" "2" }}',
                '{{ redisDo "SET" "other" "3" }}',
            ]},
            _reply("ok"),
        ], method="POST"),
        _mock("del", "/del/:k", [
            {"redis": ['{{ redisDo "DEL" .HTTPPathParams.k }}']},
            _reply("ok"),
        ], method="POST"),
        _mock("keys", "/keys", [_reply(
            '{{ redisDo "KEYS" "pre:*" }}'
        )]),
        _mock("get", "/get/:k", [_reply('[{{ redisDo "GET" .HTTPPathParams.k }}]')]),
    ))
    s.request("POST", "/setup", body="")
    assert sorted(s.request("GET", "/keys")[2].split(";;")) == ["pre:a", "pre:b"]
    s.request("POST", "/del/pre:a", body="")
    assert s.request("GET", "/get/pre:a")[2] == "[]"
    assert s.request("GET", "/get/other")[2] == "[3]"
    assert s.request("GET", "/keys")[2] == "pre:b"


def test_exists(hmock):
    s = hmock(_files(
        _mock("setup", "/setup", [
            {"redis": ['{{ redisDo "SET" "present" "x" }}']},
            _reply("ok"),
        ], method="POST"),
        _mock("ex", "/ex/:k", [_reply('{{ redisDo "EXISTS" .HTTPPathParams.k }}')]),
    ))
    s.request("POST", "/setup", body="")
    assert s.request("GET", "/ex/present")[2] == "1"
    assert s.request("GET", "/ex/absent")[2] == "0"


def test_redis_do_in_condition(hmock):
    s = hmock(_files(
        _mock("on", "/flag/on", [
            {"redis": ['{{ redisDo "SET" "flag" "on" }}']},
            _reply("ok"),
        ], method="POST"),
        _mock("enabled", "/status", [_reply("enabled")],
              condition='{{ eq (redisDo "GET" "flag") "on" }}'),
        _mock("disabled", "/status", [_reply("disabled")]),
    ))
    assert s.request("GET", "/status")[2] == "disabled"
    s.request("POST", "/flag/on", body="")
    assert s.request("GET", "/status")[2] == "enabled"


def test_redis_do_in_header(hmock):
    s = hmock(_files(
        _mock("set", "/set", [
            {"redis": ['{{ redisDo "SET" "token" "abc123" }}']},
            _reply("ok"),
        ], method="POST"),
        _mock("h", "/h", [_reply("x", headers={"Content-Type": "text/plain",
                                               "X-Token": '{{ redisDo "GET" "token" }}'})]),
    ))
    s.request("POST", "/set", body="")
    status, headers, _ = s.request("GET", "/h")
    assert status == 200
    assert headers["x-token"] == "abc123"


def test_redis_state_shared_between_behaviors_and_counter_pattern(hmock):
    s = hmock(_files(
        _mock("hit", "/hit", [
            {"redis": ['{{ redisDo "RPUSH" "hits" "x" }}']},
            _reply('{{ len (splitList ";;" (redisDo "LRANGE" "hits" 0 -1)) }}'),
        ], method="POST"),
    ))
    assert [s.request("POST", "/hit", body="")[2] for _ in range(3)] == ["1", "2", "3"]


# ---------------------------------------------------------------------------
# send_http
# ---------------------------------------------------------------------------

class Receiver:
    def __init__(self):
        self.requests = []
        self.cond = threading.Condition()
        recv = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n).decode("utf-8", "replace") if n else ""
                with recv.cond:
                    recv.requests.append({
                        "method": self.command,
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    })
                    recv.cond.notify_all()
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _any

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def wait(self, n=1, timeout=10):
        deadline = time.monotonic() + timeout
        with self.cond:
            while len(self.requests) < n:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.cond.wait(left)
            return list(self.requests)

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def receiver():
    r = Receiver()
    yield r
    r.close()


def test_send_http_templated_url_headers_body(hmock, receiver):
    s = hmock(_files(
        _mock("trigger", "/trigger/:id", [
            {"send_http": {
                "url": "http://127.0.0.1:%d/callback/{{ .HTTPPathParams.id }}" % receiver.port,
                "method": "POST",
                "headers": {"Content-Type": "application/json",
                            "X-Req": '{{ .HTTPHeader.Get "X-Req" }}'},
                "body": '{"name": "{{ gJsonPath "name" .HTTPBody }}", "up": "{{ upper "abc" }}"}',
            }},
            _reply("accepted", status=202),
        ], method="POST"),
    ))
    status, _, body = s.request("POST", "/trigger/42", headers={"X-Req": "r-1"},
                                body='{"name": "ann"}')
    assert (status, body) == (202, "accepted")
    reqs = receiver.wait(1)
    assert len(reqs) == 1
    r = reqs[0]
    assert r["method"] == "POST"
    assert r["path"] == "/callback/42"
    assert r["headers"]["x-req"] == "r-1"
    assert r["headers"]["content-type"] == "application/json"
    assert json.loads(r["body"]) == {"name": "ann", "up": "ABC"}


def test_send_http_get_without_body(hmock, receiver):
    s = hmock(_files(
        _mock("trigger", "/go", [
            {"send_http": {"url": "http://127.0.0.1:%d/ping?x=1" % receiver.port,
                           "method": "GET"}},
            _reply("done"),
        ]),
    ))
    assert s.request("GET", "/go")[::2] == (200, "done")
    reqs = receiver.wait(1)
    assert len(reqs) == 1
    assert reqs[0]["method"] == "GET"
    assert reqs[0]["path"] == "/ping?x=1"
    assert reqs[0]["body"] == ""


def test_send_http_body_from_file(hmock, receiver):
    s = hmock(_files(
        _mock("trigger", "/go", [
            {"send_http": {"url": "http://127.0.0.1:%d/file" % receiver.port,
                           "method": "PUT",
                           "body_from_file": "payloads/out.txt"}},
            _reply("done"),
        ], method="POST"),
        extra={"payloads/out.txt": "file payload content"},
    ))
    assert s.request("POST", "/go", body="")[::2] == (200, "done")
    reqs = receiver.wait(1)
    assert len(reqs) == 1
    assert reqs[0]["method"] == "PUT"
    assert reqs[0]["path"] == "/file"
    assert reqs[0]["body"] == "file payload content"


def test_send_http_one_request_per_inbound(hmock, receiver):
    s = hmock(_files(
        _mock("trigger", "/go/:n", [
            {"send_http": {"url": "http://127.0.0.1:%d/n/{{ .HTTPPathParams.n }}" % receiver.port,
                           "method": "POST", "body": "{{ .HTTPPathParams.n }}"}},
            _reply("done"),
        ], method="POST"),
    ))
    for n in ("1", "2", "3"):
        assert s.request("POST", "/go/" + n, body="")[0] == 200
    reqs = receiver.wait(3)
    assert sorted(r["path"] for r in reqs) == ["/n/1", "/n/2", "/n/3"]
    assert sorted(r["body"] for r in reqs) == ["1", "2", "3"]


def _closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_send_http_failure_does_not_affect_response(hmock):
    s = hmock(_files(
        _mock("trigger", "/go", [
            {"send_http": {"url": "http://127.0.0.1:%d/nowhere" % _closed_port(),
                           "method": "POST", "body": "x"}},
            _reply("still fine", status=201, headers={"Content-Type": "text/plain",
                                                     "X-A": "b"}),
        ], method="POST"),
        _mock("bad-url", "/bad", [
            {"send_http": {"url": "not a valid url {{ .HTTPBody }}", "method": "GET"}},
            _reply("also fine"),
        ], method="POST"),
    ))
    status, headers, body = s.request("POST", "/go", body="")
    assert (status, body) == (201, "still fine")
    assert headers["x-a"] == "b"
    assert s.request("POST", "/bad", body="zz")[::2] == (200, "also fine")
    # server still alive afterwards
    assert s.request("POST", "/go", body="")[::2] == (201, "still fine")


def test_mixed_redis_send_http_sleep_reply(hmock, receiver):
    s = hmock(_files(
        _mock("mixed", "/mixed/:id", [
            {"redis": ['{{ redisDo "SET" "last" .HTTPPathParams.id }}']},
            {"sleep": {"duration": "10ms"}},
            {"send_http": {"url": "http://127.0.0.1:%d/notify" % receiver.port,
                           "method": "POST",
                           "body": 'id={{ redisDo "GET" "last" }}'}},
            _reply('last={{ redisDo "GET" "last" }}'),
        ], method="POST"),
    ))
    status, _, body = s.request("POST", "/mixed/77", body="")
    assert (status, body) == (200, "last=77")
    reqs = receiver.wait(1)
    assert len(reqs) == 1
    assert reqs[0]["path"] == "/notify"
    assert reqs[0]["body"] == "id=77"
