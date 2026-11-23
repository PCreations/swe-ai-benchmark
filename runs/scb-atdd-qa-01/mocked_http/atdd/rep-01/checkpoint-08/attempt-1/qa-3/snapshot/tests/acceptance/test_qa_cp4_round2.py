"""Acceptance tests for problems reported by QA (checkpoint 4, round 2).

Root cause found for this round: the request context objects do not behave
like the Go values they stand for.  ``.HTTPHeader`` is an ``http.Header``
(``map[string][]string``) and ``.HTTPURL`` a ``*url.URL`` in Go templates, so
the following are valid template expressions:

- ``{{ index .HTTPHeader "X-Token" 0 }}`` (map index, then slice index);
- ``{{ .HTTPURL.Query.Get "token" }}`` (niladic method, then method call).

The program fails to render both ("can't index item of type HeaderMap",
"can't evaluate field Query").  A condition that does not render is treated
as not matching (404), a body that does not render gives no matched entry,
and a ``send_http`` whose templates fail to render is dropped.

- "values in expect condition" (404): a condition comparing a header /
  query value with ``.Values`` through these accessors must match.
- checkpoint-1 "normalizes whitespace in body template" (404) and "http log
  required fields" (no entry for the matched behavior), checkpoint-3 "send
  http no body" (no webhook): same accessors in a multi-line condition /
  body, and in the headers of a bodiless ``send_http``.
"""
from test_redis_and_send_http import Capture  # noqa: F401

VALUES_INDEX = """
- key: configurable-check
  kind: AbstractBehavior
  values:
    expected_token: default-token
  expect:
    condition: '{{ index .HTTPHeader "X-Token" 0 | eq .Values.expected_token }}'
    http:
      method: GET
      path: /secured

- key: prod-check
  kind: Behavior
  extend: configurable-check
  values:
    expected_token: prod-secret-123
"""


def test_values_condition_with_indexed_header(hmock):
    srv = hmock({"m.yaml": VALUES_INDEX})
    r = srv.request("GET", "/secured", headers={"X-Token": "prod-secret-123"})
    assert r.status == 200, srv.logs()
    r2 = srv.request("GET", "/secured", headers={"X-Token": "default-token"})
    assert r2.status == 404


VALUES_QUERY = """
- key: query-check
  kind: AbstractBehavior
  values:
    expected_token: default-token
  expect:
    condition: '{{ eq (.HTTPURL.Query.Get "token") .Values.expected_token }}'
    http:
      method: GET
      path: /q
  actions:
    - reply_http:
        status_code: 200
        body: 'ok-{{ .Values.expected_token }}'

- key: prod-query
  kind: Behavior
  extend: query-check
  values:
    expected_token: prod-secret-123
"""


def test_values_condition_with_url_query(hmock):
    srv = hmock({"m.yaml": VALUES_QUERY})
    r = srv.request("GET", "/q?token=prod-secret-123")
    assert r.status == 200, srv.logs()
    assert r.text == "ok-prod-secret-123"
    assert srv.request("GET", "/q?token=nope").status == 404


WS = (
    "- key: ws-index\n"
    "  expect:\n"
    "    condition: \"{{ eq\\n\\t(index .HTTPHeader \\\"X-Probe\\\" 0)\\n\\t\\\"p\\\" }}\"\n"
    "    http:\n"
    "      method: GET\n"
    "      path: /wsidx\n"
    "  actions:\n"
    "    - reply_http:\n"
    "        status_code: 200\n"
    "        body: \"A\\n\\tB {{ index .HTTPHeader \\\"X-Probe\\\" 0 }}\"\n"
)


def test_whitespace_normalized_with_indexed_header(hmock):
    srv = hmock({"m.yaml": WS})
    r = srv.request("GET", "/wsidx", headers={"X-Probe": "p"})
    assert r.status == 200, srv.logs()
    assert r.text == "A  B p"


def test_http_log_entry_for_indexed_header_behavior(hmock):
    srv = hmock({"m.yaml": WS})
    srv.request("GET", "/wsidx", headers={"X-Probe": "p"})
    entry = next((e for e in srv.json_logs()
                  if e.get("http_path") == "/wsidx" and e.get("key") is not None), None)
    assert entry is not None, srv.logs()
    assert entry["key"] == "ws-index"
    assert entry.get("http_status") == 200, entry
    for field in ("http_method", "http_host", "http_req", "http_res"):
        assert field in entry, entry


def test_send_http_without_body_with_query_header(hmock):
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
            "          X-Trace: '{{ .HTTPURL.Query.Get \"trace\" }}'\n"
            "    - reply_http:\n"
            "        status_code: 202\n"
            "        body: queued\n" % cap.base
        )})
        r = srv.request("POST", "/hook?trace=t1")
        assert r.status == 202
        reqs = cap.wait_for(1)
        assert len(reqs) >= 1, "Expected at least 1 webhook request(s)\n" + srv.logs()
        assert reqs[0]["method"] == "POST"
        assert reqs[0]["body"] == b""
        assert reqs[0]["headers"].get("x-trace") == "t1"
    finally:
        cap.close()
