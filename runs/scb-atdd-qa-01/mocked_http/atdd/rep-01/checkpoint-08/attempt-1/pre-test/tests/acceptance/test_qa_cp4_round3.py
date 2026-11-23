"""Acceptance tests for problems reported by QA (checkpoint 4, round 3).

Rounds 1-2 covered template rendering (``.Values``, ``index .HTTPHeader``,
``.HTTPURL.Query.Get``), log format/order and many YAML layouts; those all
pass.  An in-process probe of the loader found a defect that drops entire
mock sets: mock files are decoded as strict UTF-8.

- A YAML stream may be encoded as UTF-16 with a byte-order mark (the YAML
  spec requires UTF-8 and UTF-16 support; Go YAML loaders accept it).  The
  program raises ``UnicodeDecodeError`` and aborts, so the "values in expect
  condition" behaviour is never served (404 / no server).
- A file whose bytes are not valid UTF-8 (e.g. a Latin-1 ``é`` in a body)
  is not a "file that cannot be loaded" handled like unreadable files or
  YAML syntax errors (logged, skipped); it crashes the whole loader.  Valid
  behaviours in sibling files -- the checkpoint-1 whitespace body template,
  the request/response log entry, the checkpoint-3 bodiless ``send_http``
  -- are then never loaded: 404, no log entry, no webhook request.
"""
from test_redis_and_send_http import Capture  # noqa: F401

VALUES_CONDITION = """\
- key: configurable-check
  kind: AbstractBehavior
  values:
    expected_token: default-token
  expect:
    condition: '{{.HTTPHeader.Get "X-Token" | eq .Values.expected_token}}'
    http:
      method: GET
      path: /secured

- key: prod-check
  kind: Behavior
  extend: configurable-check
  values:
    expected_token: prod-secret-123
"""

# A sibling mock file that is not valid UTF-8 (Latin-1 encoded "é").
LATIN1_SIBLING = (
    "- key: latin\n"
    "  expect:\n"
    "    http:\n"
    "      method: GET\n"
    "      path: /latin\n"
    "  actions:\n"
    "    - reply_http:\n"
    "        status_code: 200\n"
    "        body: \"caf\xe9\"\n"
).encode("latin-1")


def _server_with_bytes(hmock, text_files, binary_files):
    srv = hmock(text_files, start=False)
    for name, data in binary_files.items():
        (srv.templates / name).write_bytes(data)
    srv.start()
    return srv


def test_values_in_expect_condition_utf16_mock_file(hmock):
    srv = _server_with_bytes(hmock, {}, {
        "values.yaml": VALUES_CONDITION.encode("utf-16"),  # with BOM
    })
    r = srv.request("GET", "/secured", headers={"X-Token": "prod-secret-123"})
    assert r.status == 200, srv.logs()
    assert srv.request("GET", "/secured", headers={"X-Token": "default-token"}).status == 404


def test_values_in_expect_condition_with_non_utf8_sibling(hmock):
    srv = _server_with_bytes(hmock, {"values.yaml": VALUES_CONDITION},
                             {"zz-latin.yaml": LATIN1_SIBLING})
    r = srv.request("GET", "/secured", headers={"X-Token": "prod-secret-123"})
    assert r.status == 200, srv.logs()


WS = (
    "- key: wsbody\n"
    "  expect:\n"
    "    http:\n"
    "      method: POST\n"
    "      path: /wsbody\n"
    "  actions:\n"
    "    - reply_http:\n"
    "        status_code: 200\n"
    "        body: \"A\\n\\tB {{ if\\n\\teq .HTTPBody \\\"x\\\" }}yes{{ end }}\"\n"
)


def test_normalizes_whitespace_in_body_template_with_non_utf8_sibling(hmock):
    srv = _server_with_bytes(hmock, {"ws.yaml": WS}, {"latin.yaml": LATIN1_SIBLING})
    r = srv.request("POST", "/wsbody", body=b"x")
    assert r.status == 200, srv.logs()
    assert r.text == "A  B yes"


VALID = """\
- key: valid
  expect:
    http:
      method: GET
      path: /valid
  actions:
    - reply_http:
        status_code: 200
        body: ok
"""


def test_http_log_required_fields_with_non_utf8_sibling(hmock):
    srv = _server_with_bytes(hmock, {"valid.yaml": VALID}, {"latin.yaml": LATIN1_SIBLING})
    r = srv.request("GET", "/valid")
    assert r.status == 200, srv.logs()
    entry = next((e for e in srv.json_logs()
                  if e.get("http_path") == "/valid" and e.get("key") == "valid"), None)
    assert entry is not None, srv.logs()
    assert entry["http_method"] == "GET"
    assert entry.get("http_status") == 200
    for field in ("http_host", "http_req", "http_res"):
        assert field in entry, entry


def test_send_http_no_body_with_non_utf8_sibling(hmock):
    cap = Capture()
    try:
        srv = _server_with_bytes(hmock, {"hook.yaml": (
            "- key: hook\n"
            "  expect:\n"
            "    http:\n"
            "      method: POST\n"
            "      path: /hook\n"
            "  actions:\n"
            "    - send_http:\n"
            "        url: '%s/received'\n"
            "        method: POST\n"
            "    - reply_http:\n"
            "        status_code: 202\n"
            "        body: queued\n" % cap.base
        )}, {"latin.yaml": LATIN1_SIBLING})
        r = srv.request("POST", "/hook")
        assert r.status == 202, srv.logs()
        reqs = cap.wait_for(1)
        assert len(reqs) >= 1, "Expected at least 1 webhook request(s)\n" + srv.logs()
        assert reqs[0]["method"] == "POST"
        assert reqs[0]["body"] == b""
    finally:
        cap.close()
