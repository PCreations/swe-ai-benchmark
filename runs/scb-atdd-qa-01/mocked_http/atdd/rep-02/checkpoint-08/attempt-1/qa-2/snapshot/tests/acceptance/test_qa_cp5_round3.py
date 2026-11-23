"""Acceptance tests for QA round 3 findings on checkpoint 5.

1. "restart preserves fs and sets after delete all" still answered 404 after
   the round-2 fix, which keys the persistent store by the absolute templates
   directory path. A restarted process (same working directory, same
   filesystem mock content) whose templates directory is provisioned at a new
   path (e.g. a fresh temporary directory per start) loses its persisted
   template sets. The specification requires persisted mocks to survive a
   process restart, without tying them to the templates directory location.

2. Regressions from checkpoints 1-3 (HTTP log fields, helper functions,
   send_http without a body). They are exercised here the way an HTTP client
   library such as `requests` talks to the mock: one keep-alive connection
   reused for several requests, a JSON content type and the default
   `requests` headers.
"""
import hashlib
import hmac
import http.client
import http.server
import json
import threading

from test_qa_cp5_round1 import FS_YAML, Proc, _behavior, _req

CLIENT_HEADERS = {
    "User-Agent": "python-requests/2.32.3",
    "Accept-Encoding": "gzip, deflate",
    "Accept": "*/*",
    "Connection": "keep-alive",
}


# ------------------------------------------------------------ 1. restart


def _templates(tmp_path, name):
    tdir = tmp_path / name
    tdir.mkdir()
    (tdir / "mocks.yaml").write_text(FS_YAML, encoding="utf-8")
    return tdir


def test_restart_with_new_templates_dir_path_preserves_fs_and_sets_after_delete_all(tmp_path):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    p = Proc(cwd, _templates(tmp_path, "templates_run1"), tmp_path / "run1.log",
             store=tmp_path / "store.json")
    try:
        assert _req(p.admin, "POST", "/api/v1/templates",
                    [_behavior("api-mock", "/api", "from-api")])[0] == 200
        assert _req(p.admin, "POST", "/api/v1/template_sets/s1",
                    [_behavior("set-mock", "/set", "from-set")])[0] == 200
        assert _req(p.admin, "DELETE", "/api/v1/templates")[0] == 204
        assert _req(p.port, "GET", "/set") == (200, "from-set")
    finally:
        p.stop()

    p = Proc(cwd, _templates(tmp_path, "templates_run2"), tmp_path / "run2.log",
             store=tmp_path / "store.json")
    try:
        assert _req(p.port, "GET", "/fs") == (200, "from-fs")
        assert _req(p.port, "GET", "/set") == (200, "from-set")
        assert _req(p.port, "GET", "/api")[0] == 404
        status, data = _req(p.admin, "GET", "/api/v1/templates")
        assert status == 200
        keys = [m.get("key") for m in json.loads(data)]
        assert "fs-mock" in keys and "set-mock" in keys and "api-mock" not in keys
    finally:
        p.stop()


# ------------------------------------------------------- 2. regressions


def _keepalive_requests(port, reqs):
    """Send several requests over one persistent connection."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    out = []
    try:
        for method, path, body in reqs:
            headers = dict(CLIENT_HEADERS)
            data = None
            if body is not None:
                data = body.encode("utf-8")
                headers["Content-Type"] = "application/json"
                headers["Content-Length"] = str(len(data))
            conn.request(method, path, body=data, headers=headers)
            r = conn.getresponse()
            out.append((r.status, r.read().decode("utf-8", "replace")))
    finally:
        conn.close()
    return out


def _mock(key, method, path, body_line, extra=""):
    return (
        "- key: %s\n"
        "  expect:\n"
        "    http:\n"
        "      method: %s\n"
        "      path: %s\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "%s%s"
    ) % (key, method, path, body_line, extra)


def _single(body_template):
    return "        body: '%s'\n" % body_template.replace("'", "''")


def _start(tmp_path, yaml_text):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    tdir = tmp_path / "templates"
    tdir.mkdir()
    (tdir / "mocks.yaml").write_text(yaml_text, encoding="utf-8")
    return Proc(cwd, tdir, tmp_path / "server.log")


def test_helpers_gjson_regex_hmac_over_keepalive_json(tmp_path):
    yaml_text = (
        _mock("warm", "GET", "/warm", "        body: warm\n")
        + _mock("h", "POST", "/h", _single(
            '{{ gJsonPath "order.id" .HTTPBody }}'
            '|{{ last (regexFindAllSubmatch `ord-(\\d+)` (gJsonPath "order.id" .HTTPBody)) }}'
            '|{{ hmacSHA256 "k" (gJsonPath "order.id" .HTTPBody) }}'))
    )
    p = _start(tmp_path, yaml_text)
    try:
        res = _keepalive_requests(p.port, [
            ("GET", "/warm", None),
            ("POST", "/h", json.dumps({"order": {"id": "ord-77"}})),
        ])
    finally:
        p.stop()
    mac = hmac.new(b"k", b"ord-77", hashlib.sha256).hexdigest()
    assert res == [(200, "warm"), (200, "ord-77|77|" + mac)]


def test_regex_find_all_submatch_index_ordering_and_no_match_over_keepalive(tmp_path):
    yaml_text = (
        _mock("order", "POST", "/order", _single(
            '{{ range $i, $g := regexFindAllSubmatch `(\\w+)-(\\d+)` .HTTPBody }}'
            '{{ $i }}={{ $g }};{{ end }}'))
        + _mock("none", "POST", "/none", _single(
            '[{{ len (regexFindAllSubmatch `zzz(\\d+)` .HTTPBody) }}]'))
    )
    p = _start(tmp_path, yaml_text)
    try:
        res = _keepalive_requests(p.port, [
            ("POST", "/order", '"x order-123 item-456"'),
            ("POST", "/none", '"no digits here"'),
        ])
    finally:
        p.stop()
    assert res == [(200, "0=order-123;1=order;2=123;"), (200, "[0]")]


def test_additional_helpers_over_keepalive(tmp_path):
    yaml_text = _mock("add", "POST", "/add", _single(
        '{{ $a := splitList "," (gJsonPath "v" .HTTPBody) }}'
        '{{ range $i, $e := $a }}{{ htmlEscapeString $e }}'
        '{{ if not (isLastIndex $i $a) }}+{{ end }}{{ end }}'))
    p = _start(tmp_path, yaml_text)
    try:
        res = _keepalive_requests(p.port, [
            ("POST", "/add", json.dumps({"v": "<a>,b&c"})),
            ("POST", "/add", json.dumps({"v": "x"})),
        ])
    finally:
        p.stop()
    assert res == [(200, "&lt;a&gt;+b&amp;c"), (200, "x")]


def test_http_log_required_fields_over_keepalive(tmp_path):
    p = _start(tmp_path, _mock("ping", "GET", "/ping", "        body: OK\n"))
    try:
        res = _keepalive_requests(p.port, [("GET", "/ping?x=1", None),
                                           ("GET", "/ping", None)])
        assert res == [(200, "OK"), (200, "OK")]
        records = []
        import time
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            records = []
            for line in p.log_path.read_text(errors="replace").splitlines():
                line = line.strip()
                if line.startswith("{"):
                    try:
                        records.append(json.loads(line))
                    except ValueError:
                        pass
            hits = [r for r in records if r.get("http_path") == "/ping"]
            if len(hits) >= 2:
                break
            time.sleep(0.1)
    finally:
        p.stop()
    hits = [r for r in records if r.get("http_path") == "/ping"]
    assert len(hits) >= 2, records
    for rec in hits:
        for f in ("http_method", "http_path", "http_host", "http_req", "http_res"):
            assert rec.get(f) is not None, (f, rec)


class _Hook(http.server.BaseHTTPRequestHandler):
    received = None

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        type(self).received.append(("POST", self.path, body))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST

    def log_message(self, *a):
        pass


def test_send_http_without_body_over_keepalive(tmp_path):
    _Hook.received = []
    hook = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=hook.serve_forever, kwargs={"poll_interval": 0.1},
                     daemon=True).start()
    extra = (
        "    - send_http:\n"
        "        url: http://127.0.0.1:%d/hook\n"
        "        method: POST\n" % hook.server_address[1]
    )
    p = _start(tmp_path, _mock("trigger", "POST", "/trigger", "        body: ok\n", extra))
    try:
        res = _keepalive_requests(p.port, [("POST", "/trigger", "{}")])
        assert res == [(200, "ok")]
        import time
        deadline = time.monotonic() + 8
        while not _Hook.received and time.monotonic() < deadline:
            time.sleep(0.1)
    finally:
        p.stop()
        hook.shutdown()
        hook.server_close()
    assert _Hook.received, "expected at least 1 webhook request"
    assert _Hook.received[0][:2] == ("POST", "/hook")
    assert _Hook.received[0][2] == b""
