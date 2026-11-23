"""Acceptance tests for QA round 2 findings on checkpoint 3.

QA failures reproduced here:
- send_http without a body never reached the webhook receiver;
- the structured `http request` log record was not found (checkpoint 1);
- body templates with whitespace (tabs/newlines) inside actions failed to load;
- helper functions (gjson / regex / hmac / regexFindAllSubmatch) answered 500.
"""
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time

from test_cp3_redis_and_send_http import (  # noqa: F401  (fixture re-export)
    MEM_ENV, _behavior, _q, _send_http, _start, receiver,
)
from conftest import HMOCK, _free_port, _wait_ready


# ------------------------------------------------------------- send_http no body


def test_send_http_without_body_after_reply_localhost(start_server, receiver):
    srv = _start(
        start_server,
        "- key: nb\n  expect:\n    http:\n      method: GET\n      path: /nb\n"
        "  actions:\n"
        "    - reply_http:\n        status_code: 202\n"
        "    - send_http:\n"
        "        url: 'http://localhost:%d/hook'\n"
        "        method: POST\n" % receiver.port,
    )
    r = srv.get("/nb")
    assert r.status == 202
    got = receiver.wait(1, timeout=10)
    assert len(got) >= 1, "Expected at least 1 webhook request(s)"
    assert got[0]["method"] == "POST"
    assert got[0]["path"] == "/hook"
    assert got[0]["body"] == ""


def test_send_http_get_without_body_or_headers(start_server, receiver):
    srv = _start(
        start_server,
        _behavior("g", "GET", "/g", body="done",
                  extra_actions="    - send_http:\n"
                                "        url: http://127.0.0.1:%d/ping\n"
                                "        method: get\n" % receiver.port),
    )
    r = srv.get("/g")
    assert r.status == 200 and r.text == "done"
    got = receiver.wait(1, timeout=10)
    assert len(got) >= 1, "Expected at least 1 webhook request(s)"
    assert got[0]["method"] == "GET"
    assert got[0]["body"] == ""


# ------------------------------------------------------------- http log (cp1)


def test_http_log_required_fields_on_stderr_pipe(tmp_path):
    tdir = tmp_path / "templates"
    tdir.mkdir()
    (tdir / "m.yaml").write_text(
        "- key: lg\n  expect:\n    http:\n      method: POST\n      path: /lg\n"
        "  actions:\n    - reply_http:\n        status_code: 201\n"
        "        body: 'pong {{ .HTTPBody }}'\n", encoding="utf-8")
    port = _free_port()
    env = dict(os.environ, **MEM_ENV)
    env.update(HM_HTTP_PORT=str(port), HM_HTTP_HOST="127.0.0.1",
               HM_TEMPLATES_DIR=str(tdir), PYTHONUNBUFFERED="1")
    env.pop("HM_LOG_LEVEL", None)
    out_path, err_path = tmp_path / "out.log", tmp_path / "err.log"
    with open(out_path, "wb") as o, open(err_path, "wb") as e:
        proc = subprocess.Popen([sys.executable, str(HMOCK)], cwd=str(tmp_path), env=env,
                                stdin=subprocess.DEVNULL, stdout=o, stderr=e)
    try:
        assert _wait_ready(proc, port)
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("POST", "/lg?x=1", body=b"ping")
        resp = c.getresponse()
        assert resp.read() == b"pong ping"
        c.close()

        def find():
            text = out_path.read_text(errors="replace") + "\n" + \
                err_path.read_text(errors="replace")
            for line in text.splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("http_path") == "/lg":
                    return rec
            return None

        deadline = time.monotonic() + 10
        rec = find()
        while rec is None and time.monotonic() < deadline:
            time.sleep(0.1)
            rec = find()
        assert rec is not None
        assert rec["level"] == "info"
        assert rec["http_method"] == "POST"
        assert rec["http_host"] == "127.0.0.1:%d" % port
        assert rec["http_req"] == "ping"
        assert rec["http_res"] == "pong ping"
        assert rec["http_status"] == 201
        assert "time" in rec and "msg" in rec
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


# ------------------------------------------------------------- whitespace (cp1)


def test_body_template_double_quoted_with_tab_and_newline_escapes(start_server):
    yaml_text = (
        "- key: ws\n  expect:\n    http:\n      method: POST\n      path: /ws\n"
        "  actions:\n    - reply_http:\n        status_code: 200\n"
        '        body: "{{\\t.HTTPBody\\n|\\tupper\\r\\n}}"\n'
    )
    srv = start_server({"m.yaml": yaml_text}, env=MEM_ENV)
    r = srv.request("POST", "/ws", body=b"abc")
    assert r.status == 200
    assert r.text == "ABC"


def test_body_template_plain_scalar_with_tab_inside_action_and_colon(start_server):
    yaml_text = (
        "- key: ws2\n  expect:\n    http:\n      method: POST\n      path: /ws2\n"
        "  actions:\n    - reply_http:\n        status_code: 200\n"
        "        body: {{\tprintf \"v: %s\"\n"
        "\t\t.HTTPBody\t}}\n"
    )
    srv = start_server({"m.yaml": yaml_text}, env=MEM_ENV)
    r = srv.request("POST", "/ws2", body=b"abc")
    assert r.status == 200
    assert r.text == "v: abc"


# ------------------------------------------------------------- helpers (cp2)


def _render(start_server, template, data):
    srv = _start(start_server, _behavior("t", "POST", "/t", body=template))
    r = srv.request("POST", "/t", body=data.encode("utf-8"),
                    headers={"Content-Type": "application/json"})
    assert r.status == 200, r.text
    return r.text


def test_helpers_gjson_regex_hmac_combined(start_server):
    data = '{"user":{"name":"bob","id":"u-42"},"items":[{"n":1},{"n":2}]}'
    out = _render(
        start_server,
        '{{ gJsonPath "user.name" .HTTPBody }}|{{ gJsonPath "items.#" .HTTPBody }}|'
        '{{ regexFindFirstSubmatch `u-(\\d+)` .HTTPBody }}|'
        '{{ hmacSHA256 "secret" (gJsonPath "user.id" .HTTPBody) }}',
        data,
    )
    expected = hmac.new(b"secret", b"u-42", hashlib.sha256).hexdigest()
    assert out == "bob|2|42|" + expected


def test_regex_find_all_submatch_range_index_ordering(start_server):
    out = _render(
        start_server,
        '{{ range $i, $v := regexFindAllSubmatch `(\\w+)=(\\d+)` .HTTPBody }}'
        '{{ $i }}:{{ $v }};{{ end }}',
        "a=1 b=2",
    )
    assert out == "0:a=1;1:a;2:1;"


def test_regex_find_all_submatch_no_match_if_else(start_server):
    out = _render(
        start_server,
        '{{ $m := regexFindAllSubmatch `(\\d+)` .HTTPBody }}'
        '{{ if $m }}yes{{ else }}none{{ end }}|{{ len $m }}',
        "abc",
    )
    assert out == "none|0"
