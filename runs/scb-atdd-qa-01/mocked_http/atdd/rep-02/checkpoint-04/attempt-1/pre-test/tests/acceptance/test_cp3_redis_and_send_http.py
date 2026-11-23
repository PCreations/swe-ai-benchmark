"""Acceptance tests for checkpoint 3: stateful `redis` actions, the `redisDo`
template helper (embedded in-memory backend) and the outbound `send_http`
side-effect action."""
import http.server
import json
import socket
import threading
import time

import pytest

# The mock must reach our local receiver directly, never through a proxy.
NO_PROXY_ENV = {
    "HTTP_PROXY": "", "http_proxy": "",
    "HTTPS_PROXY": "", "https_proxy": "",
    "ALL_PROXY": "", "all_proxy": "",
    "NO_PROXY": "*", "no_proxy": "*",
}
MEM_ENV = dict(NO_PROXY_ENV, HM_REDIS_TYPE="memory")


def _q(s):
    """YAML single-quoted scalar."""
    return "'%s'" % s.replace("'", "''")


def _behavior(key, method, path, redis=None, body="", headers=None,
              condition=None, extra_actions="", status=200):
    out = "- key: %s\n  expect:\n" % key
    if condition is not None:
        out += "    condition: %s\n" % _q(condition)
    out += "    http:\n      method: %s\n      path: %s\n  actions:\n" % (method, path)
    if redis:
        out += "    - redis:\n"
        for item in redis:
            out += "        - %s\n" % _q(item)
    out += extra_actions
    out += "    - reply_http:\n        status_code: %d\n        headers:\n" % status
    hdrs = {"Content-Type": "text/plain"}
    hdrs.update(headers or {})
    for k, v in hdrs.items():
        out += "          %s: %s\n" % (k, _q(v))
    out += "        body: %s\n" % _q(body)
    return out


def _start(start_server, *behaviors, env=None, files=None):
    all_files = {"mocks.yaml": "".join(behaviors)}
    all_files.update(files or {})
    return start_server(all_files, env=dict(MEM_ENV, **(env or {})))


def _render(start_server, template, data=""):
    srv = _start(start_server, _behavior("t", "POST", "/t", body=template))
    r = srv.request("POST", "/t", body=data.encode("utf-8"),
                    headers={"Content-Type": "text/plain"})
    assert r.status == 200, r.text
    return r.text


# ---------------------------------------------------------------- receiver


class Receiver:
    def __init__(self):
        self.requests = []
        self.event = threading.Event()
        rec = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                rec.requests.append({
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body.decode("utf-8", "replace"),
                })
                rec.event.set()
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def __getattr__(self, name):
                if name.startswith("do_"):
                    return self._any
                raise AttributeError(name)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def wait(self, count=1, timeout=10.0):
        deadline = time.monotonic() + timeout
        while len(self.requests) < count and time.monotonic() < deadline:
            time.sleep(0.05)
        return list(self.requests)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def receiver():
    r = Receiver()
    yield r
    r.close()


def _closed_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _send_http(url, method, headers=None, body=None, body_from_file=None):
    out = "    - send_http:\n        url: %s\n        method: %s\n" % (_q(url), method)
    if headers:
        out += "        headers:\n"
        for k, v in headers.items():
            out += "          %s: %s\n" % (k, _q(v))
    if body is not None:
        out += "        body: %s\n" % _q(body)
    if body_from_file is not None:
        out += "        body_from_file: %s\n" % _q(body_from_file)
    return out


# ---------------------------------------------------------------- redisDo return values


def test_redis_set_returns_ok_and_get_returns_value(start_server):
    out = _render(start_server,
                  '[{{ redisDo "SET" "k1" "v1" }}][{{ redisDo "GET" "k1" }}]')
    assert out == "[OK][v1]"


def test_redis_rpush_returns_length_as_string(start_server):
    out = _render(start_server,
                  '{{ redisDo "RPUSH" "l" "a" }},{{ redisDo "RPUSH" "l" "b" }},'
                  '{{ redisDo "LPUSH" "l" "z" }}')
    assert out == "1,2,3"


def test_redis_lrange_joined_with_double_semicolon(start_server):
    out = _render(start_server,
                  '{{ redisDo "RPUSH" "l" "a" }}{{ redisDo "RPUSH" "l" "b" }}'
                  '{{ redisDo "LPUSH" "l" "z" }}|{{ redisDo "LRANGE" "l" "0" "-1" }}')
    assert out == "123|z;;a;;b"


def test_redis_lrange_split_list_back(start_server):
    out = _render(start_server,
                  '{{ redisDo "RPUSH" "l" "x" "y" "z" }}|'
                  '{{ $l := splitList ";;" (redisDo "LRANGE" "l" "0" "-1") }}'
                  '{{ len $l }}{{ range $l }}<{{ . }}>{{ end }}')
    assert out == "3|3<x><y><z>"


def test_redis_lpop_rpop(start_server):
    out = _render(start_server,
                  '{{ redisDo "RPUSH" "q" "a" "b" "c" }}|'
                  '{{ redisDo "LPOP" "q" }},{{ redisDo "RPOP" "q" }}|'
                  '{{ redisDo "LRANGE" "q" "0" "-1" }}')
    assert out == "3|a,c|b"


def test_redis_hash_commands(start_server):
    out = _render(start_server,
                  '{{ redisDo "HSET" "h" "a" "1" }}{{ redisDo "HSET" "h" "b" "2" }}|'
                  '{{ redisDo "HGET" "h" "b" }}|'
                  '{{ redisDo "HGETALL" "h" }}|'
                  '{{ redisDo "HDEL" "h" "a" }}|'
                  '{{ redisDo "HGETALL" "h" }}')
    assert out == "11|2|a;;1;;b;;2|1|b;;2"


def test_redis_exists_del(start_server):
    out = _render(start_server,
                  '{{ redisDo "SET" "k" "v" }}|{{ redisDo "EXISTS" "k" }}|'
                  '{{ redisDo "DEL" "k" }}|{{ redisDo "EXISTS" "k" }}')
    assert out == "OK|1|1|0"


def test_redis_keys_with_pattern(start_server):
    out = _render(start_server,
                  '{{ redisDo "SET" "user:1" "a" }}{{ redisDo "SET" "user:2" "b" }}'
                  '{{ redisDo "SET" "other" "c" }}|'
                  '{{ join "," (sortAlpha (splitList ";;" (redisDo "KEYS" "user:*"))) }}|'
                  '{{ redisDo "KEYS" "oth*" }}')
    assert out == "OKOKOK|user:1,user:2|other"


def test_redis_do_pipeline_last_argument(start_server):
    out = _render(start_server,
                  '{{ .HTTPBody | redisDo "SET" "piped" }}|{{ redisDo "GET" "piped" }}',
                  "hello")
    assert out == "OK|hello"


def test_redis_default_backend_is_memory(start_server, monkeypatch):
    monkeypatch.delenv("HM_REDIS_TYPE", raising=False)
    monkeypatch.delenv("HM_REDIS_URL", raising=False)
    srv = start_server(
        {"m.yaml": _behavior("t", "GET", "/t",
                             body='{{ redisDo "SET" "a" "b" }}{{ redisDo "GET" "a" }}')},
        env=NO_PROXY_ENV,
    )
    r = srv.get("/t")
    assert r.status == 200, r.text
    assert r.text == "OKb"


# ---------------------------------------------------------------- redis action


def test_redis_action_runs_before_reply_and_persists(start_server):
    srv = _start(
        start_server,
        _behavior("push", "POST", "/push",
                  redis=['{{ redisDo "RPUSH" "items" .HTTPBody }}'],
                  body='{{ redisDo "LRANGE" "items" "0" "-1" }}'),
        _behavior("list", "GET", "/list",
                  body='{{ redisDo "LRANGE" "items" "0" "-1" }}'),
    )
    r1 = srv.request("POST", "/push", body=b"one")
    assert r1.status == 200
    assert r1.text == "one"
    r2 = srv.request("POST", "/push", body=b"two")
    assert r2.text == "one;;two"
    r3 = srv.get("/list")
    assert r3.text == "one;;two"


def test_redis_action_items_rendered_in_order(start_server):
    srv = _start(
        start_server,
        _behavior("t", "GET", "/t",
                  redis=['{{ redisDo "SET" "k" "first" }}',
                         '{{ redisDo "RPUSH" "seen" (redisDo "GET" "k") }}',
                         '{{ redisDo "SET" "k" "second" }}',
                         '{{ redisDo "RPUSH" "seen" (redisDo "GET" "k") }}'],
                  body='{{ redisDo "LRANGE" "seen" "0" "-1" }}'),
    )
    r = srv.get("/t")
    assert r.status == 200, r.text
    assert r.text == "first;;second"


def test_redis_action_uses_request_context(start_server):
    srv = _start(
        start_server,
        _behavior("save", "POST", "/users/:id",
                  redis=['{{ redisDo "HSET" "users" (.HTTPContext.Param "id") '
                         '(.HTTPHeader.Get "X-Name") }}'],
                  body="saved"),
        _behavior("load", "GET", "/users/:id",
                  body='{{ redisDo "HGET" "users" (.HTTPContext.Param "id") }}'),
    )
    assert srv.request("POST", "/users/42", headers={"X-Name": "alice"}).text == "saved"
    assert srv.get("/users/42").text == "alice"


def test_redis_action_output_not_in_response(start_server):
    srv = _start(
        start_server,
        _behavior("t", "GET", "/t",
                  redis=['{{ redisDo "SET" "x" "y" }}'], body="body"),
    )
    r = srv.get("/t")
    assert r.text == "body"


def test_redis_do_in_condition(start_server):
    srv = _start(
        start_server,
        _behavior("on", "GET", "/state",
                  condition='{{ eq (redisDo "GET" "flag") "on" }}', body="is-on"),
        _behavior("off", "GET", "/state", body="is-off"),
        _behavior("set", "POST", "/flag",
                  redis=['{{ redisDo "SET" "flag" .HTTPBody }}'], body="ok"),
    )
    assert srv.get("/state").text == "is-off"
    assert srv.request("POST", "/flag", body=b"on").text == "ok"
    assert srv.get("/state").text == "is-on"
    assert srv.request("POST", "/flag", body=b"off").text == "ok"
    assert srv.get("/state").text == "is-off"


def test_redis_do_in_headers(start_server):
    srv = _start(
        start_server,
        _behavior("t", "GET", "/t",
                  redis=['{{ redisDo "SET" "hv" "from-redis" }}'],
                  headers={"X-Stored": '{{ redisDo "GET" "hv" }}'}, body="b"),
    )
    r = srv.get("/t")
    assert r.status == 200
    assert r.headers.get("x-stored") == "from-redis"


def test_memory_store_not_shared_between_restarts(start_server):
    beh = (_behavior("set", "POST", "/set",
                     redis=['{{ redisDo "SET" "persist" "yes" }}'], body="ok")
           + _behavior("get", "GET", "/get",
                       body='[{{ redisDo "EXISTS" "persist" }}]'))
    srv1 = start_server({"m.yaml": beh}, env=MEM_ENV)
    assert srv1.request("POST", "/set").text == "ok"
    assert srv1.get("/get").text == "[1]"
    srv1.stop()
    srv2 = start_server({"m.yaml": beh}, env=MEM_ENV)
    assert srv2.get("/get").text == "[0]"


# ---------------------------------------------------------------- send_http


def test_send_http_renders_url_method_headers_body(start_server, receiver):
    url = "http://127.0.0.1:%d/hook/{{ .HTTPContext.Param \"id\" }}" % receiver.port
    srv = _start(
        start_server,
        _behavior("t", "POST", "/orders/:id",
                  extra_actions=_send_http(
                      url, "POST",
                      headers={"X-Order": '{{ .HTTPContext.Param "id" }}',
                               "Content-Type": "application/json"},
                      body='{"got":"{{ .HTTPBody }}"}'),
                  body="accepted"),
    )
    r = srv.request("POST", "/orders/77", body=b"payload")
    assert r.status == 200
    assert r.text == "accepted"
    reqs = receiver.wait(1)
    assert len(reqs) == 1
    got = reqs[0]
    assert got["method"] == "POST"
    assert got["path"] == "/hook/77"
    assert got["headers"].get("x-order") == "77"
    assert json.loads(got["body"]) == {"got": "payload"}


def test_send_http_other_method(start_server, receiver):
    srv = _start(
        start_server,
        _behavior("t", "GET", "/t",
                  extra_actions=_send_http(
                      "http://127.0.0.1:%d/put-target" % receiver.port, "PUT",
                      body="data"),
                  body="ok"),
    )
    assert srv.get("/t").text == "ok"
    reqs = receiver.wait(1)
    assert len(reqs) == 1
    assert reqs[0]["method"] == "PUT"
    assert reqs[0]["path"] == "/put-target"
    assert reqs[0]["body"] == "data"


def test_send_http_body_from_file(start_server, receiver):
    srv = _start(
        start_server,
        _behavior("t", "POST", "/t",
                  extra_actions=_send_http(
                      "http://127.0.0.1:%d/file" % receiver.port, "POST",
                      body_from_file="payloads/out.json"),
                  body="ok"),
        files={"payloads/out.json": '{"from":"file"}'},
    )
    assert srv.request("POST", "/t", body=b"x").text == "ok"
    reqs = receiver.wait(1)
    assert len(reqs) == 1
    assert json.loads(reqs[0]["body"]) == {"from": "file"}


def test_send_http_failure_does_not_affect_response(start_server):
    port = _closed_port()
    srv = _start(
        start_server,
        _behavior("t", "GET", "/t",
                  extra_actions=_send_http("http://127.0.0.1:%d/x" % port, "POST",
                                           body="b"),
                  headers={"X-A": "1"}, body="still-fine", status=201),
    )
    r = srv.get("/t")
    assert r.status == 201
    assert r.text == "still-fine"
    assert r.headers.get("x-a") == "1"
    # Server keeps working afterwards.
    r2 = srv.get("/t")
    assert r2.status == 201
    assert r2.text == "still-fine"


def test_mixed_redis_send_http_sleep_reply(start_server, receiver):
    extra = (
        _send_http("http://127.0.0.1:%d/notify" % receiver.port, "POST",
                   body='{{ redisDo "LRANGE" "log" "0" "-1" }}')
        + "    - sleep:\n        duration: 10ms\n"
    )
    srv = _start(
        start_server,
        _behavior("t", "POST", "/t",
                  redis=['{{ redisDo "RPUSH" "log" .HTTPBody }}'],
                  extra_actions=extra,
                  body='count={{ len (splitList ";;" (redisDo "LRANGE" "log" "0" "-1")) }}'),
    )
    r1 = srv.request("POST", "/t", body=b"a")
    assert r1.status == 200
    assert r1.text == "count=1"
    reqs = receiver.wait(1)
    assert len(reqs) == 1
    assert reqs[0]["body"] == "a"
    r2 = srv.request("POST", "/t", body=b"b")
    assert r2.text == "count=2"
    reqs = receiver.wait(2)
    assert len(reqs) == 2
    assert sorted(x["body"] for x in reqs) == ["a", "a;;b"]
