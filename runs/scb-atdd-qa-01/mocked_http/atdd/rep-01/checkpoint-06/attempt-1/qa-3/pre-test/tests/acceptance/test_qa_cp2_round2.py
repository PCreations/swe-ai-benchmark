"""Acceptance tests reproducing problems reported by QA (checkpoint 2, round 2).

- Helper / regex scenarios answered 500.  Every failing scenario uses the
  regex helpers; regex patterns are naturally written with a single
  backslash inside YAML block scalars (``"(\\d+)"``, ``"(\\w+)"``).  The
  template lexer rejects such string literals with "unknown escape
  sequence", so the whole template fails to render.  Unknown escapes in a
  template string literal must be kept verbatim (backslash + char) so the
  regex receives ``\\d``.
- "http log required fields" (checkpoint 1): the request/response log entry
  carries the request *body* in ``http_req`` and the response *body* in
  ``http_res`` (body-dump logging).  The program writes full HTTP dumps
  (request line, headers, status line), so a lookup by body equality finds
  nothing (``None``).  The earlier tests asserting headers/status inside
  those fields were my own guesses, not the specification, and are
  corrected accordingly.
- "normalizes whitespace in body template" (checkpoint 1): 404.  Whitespace
  around ``method``/``path`` values and tab-indented continuation lines of a
  plain multi-line body must not cause the mock to be dropped/unmatched.
"""
import hashlib
import hmac
import json


def _entries(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _block_mock(key, path, body_lines):
    body = "".join("          %s\n" % l for l in body_lines)
    return (
        "- key: %s\n"
        "  expect:\n"
        "    http:\n"
        "      method: POST\n"
        "      path: %s\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: |-\n%s" % (key, path, body)
    )


DOC = json.dumps({"ref": "ORD-2024-77", "context": {"type": "order"}}).encode()


def test_regex_helpers_single_backslash_patterns_in_block_scalar(hmock):
    files = {"m.yaml": "".join([
        _block_mock("a", "/a", ['{{ regexFindAllSubmatch "([A-Z]+)-(\\d+)-(\\d+)" (gJsonPath "ref" .HTTPBody) | toJson }}']),
        _block_mock("b", "/b", ['{{ regexFindFirstSubmatch "-(\\d+)$" (gJsonPath "ref" .HTTPBody) }}']),
        _block_mock("c", "/c", ['{{ $m := regexFindAllSubmatch "(\\w+)@(\\w+)\\.(\\w+)" "bob@example.com" }}'
                               '{{ index $m 0 }}|{{ index $m 1 }}|{{ index $m 2 }}|{{ index $m 3 }}']),
        _block_mock("d", "/d", ['[{{ regexFindAllSubmatch "z(\\d)" "abc" | len }}]'
                               '[{{ regexFindFirstSubmatch "z(\\d)" "abc" }}]']),
        _block_mock("e", "/e", ['{{ hmacSHA256 "secret" .HTTPBody }}|{{ gJsonPath "context.type" .HTTPBody }}'
                               '|{{ regexFindFirstSubmatch "(\\d{4})" .HTTPBody }}']),
    ])}
    srv = hmock(files)
    sig = hmac.new(b"secret", DOC, hashlib.sha256).hexdigest()
    expected = {
        "/a": '["ORD-2024-77","ORD","2024","77"]',
        "/b": "77",
        "/c": "bob@example.com|bob|example|com",
        "/d": "[0][]",
        "/e": "%s|order|2024" % sig,
    }
    failures = {}
    for path, want in expected.items():
        r = srv.request("POST", path, body=DOC)
        if r.status != 200 or r.text != want:
            failures[path] = (r.status, r.text, want)
    assert not failures, failures


ECHO = """
- key: echo
  expect:
    http:
      method: POST
      path: /echo
  actions:
    - reply_http:
        status_code: 201
        headers:
          Content-Type: text/plain
        body: pong-body
"""


def test_http_log_req_and_res_are_bodies(hmock):
    srv = hmock({"m.yaml": ECHO})
    r = srv.request("POST", "/echo", headers={"Content-Type": "text/plain"}, body=b"ping-body")
    assert r.status == 201 and r.text == "pong-body"
    entries = _entries(srv.stdout_path.read_bytes().decode("utf-8", "replace"))
    entry = next((e for e in entries if e.get("http_req") == "ping-body"), None)
    assert entry is not None, entries
    assert entry["http_res"] == "pong-body"
    assert entry["http_path"] == "/echo"
    assert entry["http_method"] == "POST"
    assert str(srv.port) in entry["http_host"]


def test_normalizes_whitespace_around_method_and_path(hmock):
    srv = hmock({"m.yaml": (
        "- key: ws\n"
        "  expect:\n"
        "    http:\n"
        "      method: ' get '\n"
        "      path: ' /wsp '\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: |\n"
        "          A\n"
        "             {{ if eq 1 1 }}yes{{ end }}\n"
    )})
    r = srv.request("GET", "/wsp")
    assert r.status == 200, srv.logs()
    assert r.text.split() == ["A", "yes"]


def test_normalizes_whitespace_in_plain_multiline_body_with_tabs(hmock):
    srv = hmock({"m.yaml": (
        "- key: wsplain\n"
        "  expect:\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /wsplain\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: A\n"
        "\t\t  {{ if eq 1 1 }}yes{{ end }}\n"
    )})
    r = srv.request("GET", "/wsplain")
    assert r.status == 200, srv.logs()
    assert r.text.split() == ["A", "yes"]
