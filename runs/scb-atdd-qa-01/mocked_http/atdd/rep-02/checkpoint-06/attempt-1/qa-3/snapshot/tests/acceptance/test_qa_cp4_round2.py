"""Acceptance tests for QA round 2 findings on checkpoint 4 (regressions).

QA's helper scenarios (checkpoint 2) answered 500. The suspected cause is
the round-1 change that made gJsonPath raise on invalid JSON: a template that
combines gJsonPath with other helpers then fails for every non-JSON body.
gjson semantics: an invalid document yields an empty result, never an error.

The http-log (checkpoint 1) and send_http-without-body (checkpoint 3)
scenarios are reproduced as QA describes them, with a requests-like client.
"""
import hashlib
import hmac
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time

from conftest import HMOCK, _free_port, _wait_ready

MEM_ENV = {"HM_REDIS_TYPE": "memory"}

# One mock exercising every helper at once, as a shared QA fixture might.
# Corrected in QA round 3: QA requires gJsonPath on a non-JSON body to be a
# render error, so the non-JSON-body scenarios use the helpers without gJsonPath.
NON_JSON = (
    '{{ regexFindFirstSubmatch `id=(\\d+)` .HTTPBody }}'
    '|{{ $m := regexFindAllSubmatch `(\\w+)=(\\d+)` .HTTPBody -1 }}'
    '{{ range $i, $v := $m }}{{ $i }}:{{ index $v 1 }}-{{ index $v 2 }};{{ end }}'
    '|{{ len $m }}'
    '|{{ hmacSHA256 "k" .HTTPBody }}'
    '|{{ htmlEscapeString .HTTPBody }}'
)
COMBINED = '{{ gJsonPath "user.name" .HTTPBody }}|' + NON_JSON


def _mock_yaml(template):
    return (
        "- key: helpers\n  kind: Behavior\n  expect:\n    http:\n"
        "      method: POST\n      path: /helpers\n"
        "  actions:\n    - reply_http:\n        status_code: 200\n"
        "        headers:\n          Content-Type: text/plain\n"
        "        body: '%s'\n" % template.replace("'", "''")
    )


def _requests_like(srv, body):
    return srv.request("POST", "/helpers", body=body.encode("utf-8"), headers={
        "User-Agent": "python-requests/2.32.3", "Accept-Encoding": "gzip, deflate",
        "Accept": "*/*", "Connection": "keep-alive",
    })


def _mac(data):
    return hmac.new(b"k", data.encode(), hashlib.sha256).hexdigest()


def test_combined_helpers_regex_ordering_with_non_json_body(start_server):
    srv = start_server({"h.yaml": _mock_yaml(NON_JSON)}, env=dict(MEM_ENV))
    body = "id=7 b=2"
    r = _requests_like(srv, body)
    assert r.status == 200, r.text
    assert r.text == "7|0:id-7;1:b-2;|2|%s|id=7 b=2" % _mac(body)


def test_combined_helpers_regex_no_match_with_non_json_body(start_server):
    srv = start_server({"h.yaml": _mock_yaml(NON_JSON)}, env=dict(MEM_ENV))
    body = "<no match>"
    r = _requests_like(srv, body)
    assert r.status == 200, r.text
    assert r.text == "||0|%s|&lt;no match&gt;" % _mac(body)


def test_combined_helpers_with_json_body_still_work(start_server):
    srv = start_server({"h.yaml": _mock_yaml(COMBINED)}, env=dict(MEM_ENV))
    body = '{"user":{"name":"bob"}}'
    r = _requests_like(srv, body)
    assert r.status == 200, r.text
    assert r.text.startswith("bob||")


def test_gjson_hmac_on_plain_text_body(start_server):
    tpl = '[{{ gJsonPath "a.b" .HTTPBody }}]{{ hmacSHA256 "k" .HTTPBody }}'
    srv = start_server({"h.yaml": _mock_yaml(tpl)}, env=dict(MEM_ENV))
    r = _requests_like(srv, "plain text")
    # Corrected in QA round 3: invalid JSON for gJsonPath is a render error.
    assert r.status != 200, r.text


# ------------------------------------------------------------ http log (cp1)


def test_http_log_record_read_from_pipes_after_shutdown(tmp_path):
    tdir = tmp_path / "templates"
    tdir.mkdir()
    (tdir / "p.yaml").write_text(
        "- key: ping\n  expect:\n    http:\n      method: POST\n      path: /ping\n"
        "  actions:\n    - reply_http:\n        status_code: 200\n        body: pong\n",
        encoding="utf-8")
    port = _free_port()
    env = dict(os.environ, HM_TEMPLATES_DIR=str(tdir), HM_HTTP_PORT=str(port),
               HM_HTTP_HOST="127.0.0.1")
    env.pop("HM_LOG_LEVEL", None)
    env.pop("PYTHONUNBUFFERED", None)
    proc = subprocess.Popen([sys.executable, str(HMOCK)], cwd=str(tmp_path), env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    try:
        assert _wait_ready(proc, port)
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("POST", "/ping", body=b"hi")
        assert c.getresponse().read() == b"pong"
        c.close()
        time.sleep(0.5)
    finally:
        proc.terminate()
        try:
            out, err = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate(timeout=5)
    rec = None
    for line in (out + b"\n" + err).decode("utf-8", "replace").splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("http_path") == "/ping":
            rec = obj
            break
    assert rec is not None, (out, err)
    for f in ("http_method", "http_host", "http_req", "http_res"):
        assert f in rec
    assert rec["http_req"] == "hi" and rec["http_res"] == "pong"


# ------------------------------------------------------------ send_http (cp3)


class _Hook(http.server.BaseHTTPRequestHandler):
    def _any(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        self.server.got.append((self.command, self.path, body))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_GET = do_PUT = _any

    def log_message(self, *a):
        pass


def test_send_http_no_body_ordered_before_reply(start_server):
    hook = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Hook)
    hook.got = []
    t = threading.Thread(target=hook.serve_forever, kwargs={"poll_interval": 0.1},
                         daemon=True)
    t.start()
    try:
        yaml_text = (
            "- key: nb\n  kind: Behavior\n  expect:\n    http:\n"
            "      method: POST\n      path: /nb\n"
            "  actions:\n"
            "    - order: 1\n      reply_http:\n        status_code: 200\n"
            "    - send_http:\n        url: http://127.0.0.1:%d/hook\n"
            "        method: POST\n" % hook.server_address[1])
        srv = start_server({"m.yaml": yaml_text}, env=dict(MEM_ENV))
        r = srv.request("POST", "/nb", body=b"")
        assert r.status == 200
        deadline = time.monotonic() + 10
        while not hook.got and time.monotonic() < deadline:
            time.sleep(0.1)
        assert hook.got, "Expected at least 1 webhook request(s)"
        assert hook.got[0] == ("POST", "/hook", b"")
    finally:
        hook.shutdown()
        hook.server_close()
