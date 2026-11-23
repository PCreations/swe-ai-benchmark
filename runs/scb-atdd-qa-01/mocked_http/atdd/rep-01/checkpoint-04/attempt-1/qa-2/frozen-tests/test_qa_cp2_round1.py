"""Acceptance tests reproducing problems reported by QA (checkpoint 2, round 1).

Findings behind each group:

- Helper scenarios answered 500 (template render error).  The new helpers
  are normally combined with the general-purpose (Sprig) template functions
  that the server exposes, e.g. ``toJson``, ``list``, ``quote``, ``first``,
  ``last``.  Most of those are not defined, so a template such as
  ``{{ regexFindAllSubmatch ... | toJson }}`` fails to render.  The regex
  helpers also take Go (RE2) syntax; RE2 constructs that Python's ``re``
  rejects (``\\z``) or reads differently (``[[:digit:]]``) break them.
- "missing body from file rejects startup": a ``body_from_file`` naming a
  file that does not exist is silently replaced by an empty body; the
  configuration must be rejected and startup must fail.
- "http log required fields" (checkpoint 1): the structured log is written
  with spaces after ``:`` and ``,`` (``"http_path": "/x"``).  Structured
  JSON loggers write compact lines (``"http_path":"/x"``), which is what a
  line/substring lookup expects; the lookup comes back empty.
- "normalizes whitespace in body template" (checkpoint 1): 404, the mock
  file is dropped.  A block-scalar body whose continuation lines are
  indented with tabs makes the YAML loader reject the whole file.
"""
import hashlib
import hmac
import json
import textwrap


def _q(s):
    return "'" + s.replace("'", "''") + "'"


def _behavior(key, path, body_tpl, method="POST"):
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
        "        body: %s\n" % (key, method, path, _q(body_tpl))
    )


def _run_cases(hmock, cases):
    entries = [_behavior("c%d" % i, "/c/%d" % i, tpl) for i, (tpl, _, _) in enumerate(cases)]
    srv = hmock({"cases.yaml": "".join(entries)})
    failures = []
    for i, (tpl, data, expected) in enumerate(cases):
        r = srv.request("POST", "/c/%d" % i, body=data)
        got = r.body.decode("utf-8", "replace")
        if r.status != 200 or got != expected:
            failures.append({"tpl": tpl, "expected": expected, "status": r.status, "got": got})
    assert not failures, failures


DOC = json.dumps({
    "context": {"type": "order"},
    "items": [{"id": 1}, {"id": 2}],
    "ref": "ORD-2024-77",
}).encode()


# --------------------------------------------------------------------------
# helpers combined with the standard template functions
# --------------------------------------------------------------------------

def test_gjson_regex_hmac_with_standard_functions(hmock):
    sig = hmac.new(b"secret", DOC, hashlib.sha256).hexdigest()
    _run_cases(hmock, [
        ('{{ gJsonPath "context.type" .HTTPBody | quote }}', DOC, '"order"'),
        ('{{ regexFindAllSubmatch "([A-Z]+)-([0-9]+)-([0-9]+)" (gJsonPath "ref" .HTTPBody) | toJson }}',
         DOC, '["ORD-2024-77","ORD","2024","77"]'),
        ('{{ $m := regexFindAllSubmatch "([A-Z]+)-([0-9]+)" "x ORD-2024" }}{{ first $m }}|{{ last $m }}',
         DOC, "ORD-2024|2024"),
        ('{"sig": {{ hmacSHA256 "secret" .HTTPBody | quote }}}', DOC, '{"sig": "%s"}' % sig),
        ('{{ toJson (list (gJsonPath "items.#" .HTTPBody) (regexFindFirstSubmatch "-([0-9]+)$" "a-9")) }}',
         DOC, '["2","9"]'),
    ])


def test_regex_find_all_submatch_index_ordering_to_json(hmock):
    _run_cases(hmock, [
        ('{{ regexFindAllSubmatch "(\\\\w+)@(\\\\w+)\\\\.(\\\\w+)" "mail bob@example.com now" | toJson }}',
         b"", '["bob@example.com","bob","example","com"]'),
        ('{{ $m := regexFindAllSubmatch "(a)(b)(c)" "xabc" }}'
         '{{ range $i, $v := $m }}{{ $i }}={{ $v | quote }}{{ if not (isLastIndex $i $m) }},{{ end }}{{ end }}',
         b"", '0="abc",1="a",2="b",3="c"'),
    ])


def test_regex_find_all_submatch_no_match_to_json(hmock):
    _run_cases(hmock, [
        ('{{ regexFindAllSubmatch "z(q)" "abc" | toJson }}', b"", "[]"),
        ('{{ regexFindAllSubmatch "z(q)" "abc" | len }}', b"", "0"),
        ('[{{ regexFindFirstSubmatch "z(q)" "abc" | quote }}]', b"", '[""]'),
    ])


def test_regex_helpers_accept_re2_syntax(hmock):
    _run_cases(hmock, [
        ('{{ regexFindFirstSubmatch "id=([[:digit:]]+)" "id=:d1 id=42" }}', b"", "42"),
        ('{{ index (regexFindAllSubmatch "([[:alpha:]]+)([[:digit:]]+)" "--ab12") 1 }}', b"", "ab"),
        ('{{ regexFindFirstSubmatch "([a-z]+)\\\\z" "abc def" }}', b"", "def"),
    ])


def test_additional_helpers_with_standard_functions(hmock):
    raw = "<b>\"Tom\" & 'Jerry'</b>"
    _run_cases(hmock, [
        ('{{ $l := list "a" "b" "c" }}{{ range $i, $v := $l }}{{ $v }}{{ if not (isLastIndex $i $l) }}-{{ end }}{{ end }}',
         b"", "a-b-c"),
        ('{{ isLastIndex 1 (list 1 2) }}', b"", "true"),
        ('{{ htmlEscapeString .HTTPBody | trimSuffix "&gt;" }}', raw.encode(),
         "&lt;b&gt;&#34;Tom&#34; &amp; &#39;Jerry&#39;&lt;/b"),
        ('{{ uuidv5 "x" | upper | len }}', b"", "36"),
        ('{{ xmlPath "//a" "<r><a>v</a></r>" | quote }}', b"", '"v"'),
        ('{{ jsonPath "//type" .HTTPBody | quote }}', DOC, '"order"'),
    ])


# --------------------------------------------------------------------------
# body_from_file pointing to a missing file
# --------------------------------------------------------------------------

VALID = """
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

MISSING_FILE = """
- key: missingfile
  expect:
    http:
      method: GET
      path: /missing
  actions:
    - reply_http:
        status_code: 200
        body_from_file: does-not-exist.json
"""


def test_missing_body_from_file_rejects_startup(hmock):
    ok = hmock({"valid.yaml": VALID})
    assert ok.request("GET", "/valid").status == 200

    srv = hmock({"valid.yaml": VALID, "m.yaml": textwrap.dedent(MISSING_FILE)}, start=False)
    srv.start(expect_ready=False)
    started = srv.wait_ready_or_exit()
    assert not started, "Expected startup failure but server kept running"
    assert srv.proc.returncode != 0


# --------------------------------------------------------------------------
# checkpoint 1 regression: compact structured request log
# --------------------------------------------------------------------------

def test_http_log_lines_are_compact_json(hmock):
    srv = hmock({"valid.yaml": VALID})
    r = srv.request("GET", "/valid", headers={"X-Probe": "p4"})
    assert r.status == 200
    out = srv.stdout_path.read_bytes().decode("utf-8", "replace")
    lines = [l for l in out.splitlines() if '"http_path":"/valid"' in l]
    assert lines, out
    entry = json.loads(lines[0])
    assert entry["http_method"] == "GET"
    assert '"http_method":"GET"' in lines[0]
    assert str(srv.port) in entry["http_host"]
    assert "ok" in entry["http_res"]


# --------------------------------------------------------------------------
# checkpoint 1 regression: whitespace normalization in body template
# --------------------------------------------------------------------------

def test_normalizes_whitespace_in_tab_indented_block_body(hmock):
    srv = hmock({"m.yaml": (
        "- key: wstab\n"
        "  expect:\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /wstab\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: |\n"
        "          A\n"
        "\t\t\tB {{ if\teq 1 1 }}yes{{ else }}no{{ end }}\n"
    )})
    r = srv.request("GET", "/wstab")
    assert r.status == 200, srv.logs()
    assert r.text.split() == ["A", "B", "yes"]
