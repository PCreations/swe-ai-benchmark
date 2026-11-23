"""Acceptance tests for problems reported by QA (checkpoint 4, round 1).

Root cause identified for the condition / regression scenarios: looking up a
key that is absent from a map (``.Values.flag`` when no ``flag`` value is
defined, ``.HTTPPathParams.id`` on a route without parameters) raises a
render error ("map has no entry for key").  Go templates (default
``missingkey`` option) yield the zero value / ``<no value>`` instead, which
is falsy.  Because of the error, a condition is treated as failed (404), and
a ``send_http`` whose templates touch such a key is dropped.

- "values in expect condition" (404 instead of 200): a condition that
  tests an optional value (``{{ if .Values.require_token }}``) must render
  when the child does not define it.
- "rejects invalid config [missing_parent_invalid_child]": when the parent
  is missing, the child is loaded with only its own fields; a child that has
  neither ``expect`` nor ``actions`` of its own is invalid and startup fails.
- checkpoint-1 "normalizes whitespace in body template" (404), "http log
  required fields" (``key`` None) and checkpoint-3 "send http no body" (no
  webhook): same missing-map-key root cause, in a multi-line condition, the
  request log of a matched behavior, and a bodiless ``send_http``.
"""
import pytest

from test_redis_and_send_http import Capture  # noqa: F401

OPTIONAL_TOKEN = """
- key: optional-token
  kind: AbstractBehavior
  values:
    expected_token: default-token
  expect:
    condition: '{{ if .Values.require_token }}{{ .HTTPHeader.Get "X-Token" | eq .Values.expected_token }}{{ else }}true{{ end }}'
    http:
      method: GET
      path: /optional
  actions:
    - reply_http:
        status_code: 200
        body: 'open'

- key: open-check
  kind: Behavior
  extend: optional-token
  values:
    expected_token: prod-secret-123
"""


def test_values_condition_with_undefined_value_matches(hmock):
    srv = hmock({"m.yaml": OPTIONAL_TOKEN})
    r = srv.request("GET", "/optional")
    assert r.status == 200, srv.logs()
    assert r.text == "open"


VALID = """
- key: valid
  kind: Behavior
  expect:
    http:
      method: GET
      path: /valid
  actions:
    - reply_http:
        status_code: 200
        body: ok
"""

ORPHANS = {
    "values-only": """
- key: orphan
  kind: Behavior
  extend: does-not-exist
  values:
    color: purple
""",
    "bare": """
- key: orphan
  kind: Behavior
  extend: does-not-exist
""",
}


@pytest.mark.parametrize("case", sorted(ORPHANS))
def test_missing_parent_child_without_own_fields_aborts_startup(hmock, case):
    ok = hmock({"valid.yaml": VALID})
    assert ok.request("GET", "/valid").status == 200

    srv = hmock({"valid.yaml": VALID, "m.yaml": ORPHANS[case]}, start=False)
    srv.start(expect_ready=False)
    started = srv.wait_ready_or_exit()
    assert not started, "Expected startup failure but server kept running"
    assert srv.proc.returncode != 0
    assert srv.json_logs(), srv.logs()


WS = (
    "- key: ws\n"
    "  expect:\n"
    "    condition: \"{{ if\\n\\t.HTTPPathParams.id }}false{{ else }}true{{ end }}\"\n"
    "    http:\n"
    "      method: GET\n"
    "      path: /ws\n"
    "  actions:\n"
    "    - reply_http:\n"
    "        status_code: 200\n"
    "        body: \"A\\n\\tB{{ if\\n .HTTPPathParams.id }}!{{ end }}\"\n"
)


def test_whitespace_normalized_with_absent_path_param(hmock):
    srv = hmock({"m.yaml": WS})
    r = srv.request("GET", "/ws")
    assert r.status == 200, srv.logs()
    assert r.text == "A  B"


def test_http_log_entry_has_matched_key(hmock):
    srv = hmock({"m.yaml": WS})
    srv.request("GET", "/ws")
    entry = None
    for e in srv.json_logs():
        if e.get("http_path") == "/ws" and e.get("http_method") == "GET":
            entry = e
            break
    assert entry is not None, srv.logs()
    assert entry.get("key") is not None, entry
    assert entry.get("http_status") == 200, entry
    for field in ("http_host", "http_req", "http_res"):
        assert field in entry, entry


def test_send_http_without_body_with_absent_param_in_header(hmock):
    cap = Capture()
    try:
        srv = hmock({"m.yaml": (
            "- key: hook\n"
            "  expect:\n"
            "    http:\n"
            "      method: POST\n"
            "      path: /hook\n"
            "  actions:\n"
            "    - send_http:\n"
            "        url: '%s/received'\n"
            "        method: POST\n"
            "        headers:\n"
            "          X-Trace: '{{ if .HTTPPathParams.trace }}t{{ else }}none{{ end }}'\n"
            "    - reply_http:\n"
            "        status_code: 202\n"
            "        body: queued\n" % cap.base
        )})
        r = srv.request("POST", "/hook")
        assert r.status == 202
        reqs = cap.wait_for(1)
        assert len(reqs) >= 1, "Expected at least 1 webhook request(s)\n" + srv.logs()
        assert reqs[0]["method"] == "POST"
        assert reqs[0]["body"] == b""
        assert reqs[0]["headers"].get("x-trace") == "none"
    finally:
        cap.close()
