"""Acceptance tests for problems reported by QA (checkpoint 3, round 1).

- "send http no body": a ``send_http`` action without ``body`` (and without
  ``headers``) must still perform the outbound request.  Covered for the
  methods that normally carry a body (POST/PUT/PATCH/DELETE), with and
  without a ``reply_http`` action in the behavior.
- "http log required fields" (checkpoint 1): the request/response entry
  with ``http_path``/``http_method``/``http_host``/``http_req``/``http_res``
  must be present for a POST carrying a body.
- "normalizes whitespace in body template" (checkpoint 1): a body template
  spread over lines with tabs, in a behavior that also has a condition,
  must match and render with tabs/newlines turned into spaces.
"""
import json

import pytest

from test_redis_and_send_http import Capture, _beh, _mocks, _reply  # noqa: F401


@pytest.fixture
def capture():
    c = Capture()
    yield c
    c.close()


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_send_http_without_body_reaches_webhook(hmock, capture, method):
    srv = hmock({"m.yaml": _mocks(
        _beh("nobody", "/trigger", [
            {"send_http": {"url": capture.base + "/webhook", "method": method}},
            _reply("sent"),
        ]),
    )})
    r = srv.request("POST", "/trigger")
    assert (r.status, r.text) == (200, "sent"), srv.logs()
    reqs = capture.wait_for(1)
    assert len(reqs) >= 1, srv.logs()
    assert reqs[0]["method"] == method
    assert reqs[0]["path"] == "/webhook"
    assert reqs[0]["body"] == b""


def test_send_http_without_body_as_only_action(hmock, capture):
    srv = hmock({"m.yaml": _mocks(
        _beh("only", "/only", [
            {"send_http": {"url": capture.base + "/hook/{{ .HTTPPathParams.id }}",
                           "method": "POST"}},
        ]),
    ).replace("/only", "/only/:id", 1)})
    r = srv.request("POST", "/only/7")
    assert r.status == 200, srv.logs()
    reqs = capture.wait_for(1)
    assert len(reqs) >= 1, srv.logs()
    assert reqs[0]["path"] == "/hook/7"


def _entries(srv):
    out = []
    for line in srv.logs().splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
    return out


def test_http_log_required_fields_for_post_with_body(hmock):
    srv = hmock({"m.yaml": _mocks(
        _beh("echo", "/echo", [_reply('got {{ .HTTPBody }}')]),
    )})
    r = srv.request("POST", "/echo", headers={"Content-Type": "application/json"},
                    body=b'{"a":1}')
    assert (r.status, r.text) == (200, 'got {"a":1}')
    entry = next((e for e in _entries(srv) if e.get("http_path") == "/echo"), None)
    assert entry is not None, srv.logs()
    assert entry["http_method"] == "POST"
    assert entry["http_req"] == '{"a":1}'
    assert entry["http_res"] == 'got {"a":1}'
    assert str(srv.port) in entry["http_host"]


def test_normalizes_whitespace_in_body_template_with_condition(hmock):
    srv = hmock({"m.yaml": (
        "- key: wscond\n"
        "  expect:\n"
        "    condition: '{{ .HTTPHeader.Get \"X-Mode\" | eq \"ws\" }}'\n"
        "    http:\n"
        "      method: POST\n"
        "      path: /wsbody\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: \"{{ if\\n\\teq .HTTPBody \\\"hi\\\" }}\\n\\thello\\tworld\\n{{ end }}\"\n"
    )})
    r = srv.request("POST", "/wsbody", headers={"X-Mode": "ws"}, body=b"hi")
    assert r.status == 200, srv.logs()
    assert r.text == "  hello world "
