"""Acceptance tests reproducing the problems reported by QA round 2.

QA round 2 still reported:
- "http log required fields": no request/response log entry was found
  (``assert None is not None``) although the round-1 test, which reads
  stderr, passes.  QA therefore observes the log on the program's standard
  output; the entry must be found there.
- "normalizes whitespace in condition" / "... in body template": requests got
  404, i.e. the behavior did not match.  Conditions written as YAML block
  scalars keep their trailing newline; after newline normalization the
  condition renders ``true `` (trailing space) instead of ``true``.  Files
  using tabs as YAML separators are also dropped depending on the YAML
  backend.
"""
import json


def _stdout_entries(srv):
    entries = []
    text = srv.stdout_path.read_bytes().decode("utf-8", "replace")
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            entries.append(obj)
    return entries


PING = """
- key: ping
  kind: Behavior
  expect:
    http:
      method: GET
      path: /ping
  actions:
    - reply_http:
        status_code: 200
        body: OK
        headers:
          Content-Type: text/plain
"""


# --------------------------------------------------------------------------
# http log required fields (structured JSON log on stdout)
# --------------------------------------------------------------------------

def test_http_log_required_fields_on_stdout(hmock):
    srv = hmock({"m.yaml": PING})
    r = srv.request("GET", "/ping", headers={"X-Probe": "p2"})
    assert r.status == 200
    # The entry is written before the response is sent: no waiting needed.
    entry = next(
        (e for e in _stdout_entries(srv) if e.get("http_path") == "/ping"),
        None,
    )
    assert entry is not None, srv.logs()
    for field in ("http_path", "http_method", "http_host", "http_req", "http_res"):
        assert field in entry, entry
    assert entry["http_method"] == "GET"
    assert str(srv.port) in entry["http_host"]
    assert "p2" in entry["http_req"]
    assert "200" in entry["http_res"]
    assert "OK" in entry["http_res"]
    level = str(entry.get("level", entry.get("lvl", ""))).lower()
    assert level == "info", entry


def test_unmatched_request_logged_on_stdout(hmock):
    srv = hmock({"m.yaml": PING})
    assert srv.request("GET", "/nope").status == 404
    entry = next(
        (e for e in _stdout_entries(srv) if e.get("http_path") == "/nope"),
        None,
    )
    assert entry is not None, srv.logs()
    assert entry["http_method"] == "GET"
    assert "404" in entry["http_res"]


# --------------------------------------------------------------------------
# whitespace normalization in conditions (block scalars)
# --------------------------------------------------------------------------

def test_normalizes_whitespace_in_block_scalar_condition(hmock):
    # Literal block scalar: newlines and tabs inside the template, plus the
    # trailing newline YAML keeps.  After replacing them with spaces the
    # template must still be considered a passing ("true") condition.
    srv = hmock({"m.yaml": (
        "- key: wscond\n"
        "  expect:\n"
        "    condition: |\n"
        "      {{\t.HTTPHeader.Get \"X-K\"\n"
        "        |\teq \"v\" }}\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /wscond\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        body: matched\n"
    )})
    r = srv.request("GET", "/wscond", headers={"X-K": "v"})
    assert r.status == 200, srv.logs()
    assert r.text == "matched"
    r2 = srv.request("GET", "/wscond", headers={"X-K": "other"})
    assert r2.status == 404
    assert r2.body == b"not found"


# --------------------------------------------------------------------------
# whitespace normalization in body templates
# --------------------------------------------------------------------------

def test_normalizes_whitespace_in_body_template_with_block_condition(hmock):
    srv = hmock({"m.yaml": (
        "- key: wsbody\n"
        "  expect:\n"
        "    condition: |\n"
        "      {{ eq .HTTPQueryString\n"
        "         \"a=1\" }}\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /wsbody\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: \"A\\tB\\n{{ if\\teq 1 1 }}yes{{\\r\\nelse }}no{{ end }}\"\n"
    )})
    r = srv.request("GET", "/wsbody?a=1")
    assert r.status == 200, srv.logs()
    assert r.text == "A B yes"
    assert r.headers["Content-Length"] == "7"


def test_normalizes_whitespace_in_body_template_tab_separated_yaml(hmock):
    # Tabs used as separation whitespace (after "-" and ":"), never as
    # indentation; the body template also contains tabs.
    srv = hmock({"m.yaml": (
        "- key:\twsbody2\n"
        "  expect:\n"
        "    http:\n"
        "      method:\tGET\n"
        "      path:\t/wsbody2\n"
        "  actions:\n"
        "    -\treply_http:\n"
        "        status_code:\t200\n"
        "        body:\tA\tB {{ if\teq 1 1 }}yes{{\telse }}no{{ end }}\n"
    )})
    r = srv.request("GET", "/wsbody2")
    assert r.status == 200, srv.logs()
    assert r.text == "A B yes"
