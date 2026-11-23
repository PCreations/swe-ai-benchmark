"""Acceptance tests for QA round 3 findings on checkpoint 4 (regressions).

QA scenario "gjson invalid json render error" got a 200: gJsonPath on a body
that is not valid JSON must be a template render error (reply is not 200),
whatever the first character of the body is. The current code only raises
when the body starts with `{`, `[` or `"` and returns "" for other text.
"""
import pytest

MEM_ENV = {"HM_REDIS_TYPE": "memory"}


def _mock_yaml(template):
    return (
        "- key: g\n  kind: Behavior\n  expect:\n    http:\n"
        "      method: POST\n      path: /g\n"
        "  actions:\n    - reply_http:\n        status_code: 200\n"
        "        headers:\n          Content-Type: text/plain\n"
        "        body: '%s'\n" % template.replace("'", "''")
    )


@pytest.mark.parametrize("body", [
    "not json",
    "invalid json",
    "this is not json at all",
    "a=1&b=2",
    "<xml/>",
])
def test_gjson_on_non_json_text_is_render_error(start_server, body):
    srv = start_server({"g.yaml": _mock_yaml('[{{ gJsonPath "a" .HTTPBody }}]MARK')},
                       env=dict(MEM_ENV))
    r = srv.request("POST", "/g", body=body.encode("utf-8"),
                    headers={"Content-Type": "application/json"})
    assert r.status != 200, (r.status, r.text)
    assert "MARK" not in r.text


def test_gjson_on_valid_json_still_renders(start_server):
    srv = start_server({"g.yaml": _mock_yaml('[{{ gJsonPath "a" .HTTPBody }}]')},
                       env=dict(MEM_ENV))
    r = srv.request("POST", "/g", body=b'{"a": "x"}',
                    headers={"Content-Type": "application/json"})
    assert r.status == 200, r.text
    assert r.text == "[x]"


# ------------------------------------------------------- send_http (cp3)

import http.server  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402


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


def test_send_http_without_method_or_body_defaults_to_get(start_server):
    hook = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Hook)
    hook.got = []
    t = threading.Thread(target=hook.serve_forever, kwargs={"poll_interval": 0.1},
                         daemon=True)
    t.start()
    try:
        yaml_text = (
            "- key: nm\n  kind: Behavior\n  expect:\n    http:\n"
            "      method: POST\n      path: /nm\n"
            "  actions:\n"
            "    - send_http:\n        url: http://127.0.0.1:%d/hook\n"
            "    - reply_http:\n        status_code: 200\n" % hook.server_address[1])
        srv = start_server({"m.yaml": yaml_text}, env=dict(MEM_ENV))
        r = srv.request("POST", "/nm", body=b"")
        assert r.status == 200
        deadline = time.monotonic() + 10
        while not hook.got and time.monotonic() < deadline:
            time.sleep(0.1)
        assert hook.got, "Expected at least 1 webhook request(s)"
        assert hook.got[0] == ("GET", "/hook", b"")
    finally:
        hook.shutdown()
        hook.server_close()
