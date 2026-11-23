"""Acceptance tests for QA round 3 findings on checkpoint 2.

QA saw HTTP 500 from templates using regexFindAllSubmatch / regexFindFirstSubmatch
(including the no-match and index-ordering cases). The regex helpers must accept
Go RE2 syntax, and the result list must behave like a Go []string in templates.
"""


def _mock(body_line):
    return (
        "- key: t\n"
        "  expect:\n"
        "    http:\n"
        "      method: POST\n"
        "      path: /t\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "%s"
    ) % body_line


def _render(start_server, template, data=""):
    body_line = "        body: '%s'\n" % template.replace("'", "''")
    srv = start_server({"a.yaml": _mock(body_line)})
    r = srv.request("POST", "/t", body=data.encode("utf-8"),
                    headers={"Content-Type": "application/octet-stream"})
    assert r.status == 200, r.text
    return r.text


def test_regex_find_all_submatch_hex_brace_escape(start_server):
    # RE2 accepts \x{41}; Python's re does not.
    out = _render(
        start_server,
        '{{ join "," (regexFindAllSubmatch `(\\x{41})(\\d+)` .HTTPBody) }}',
        "zA12",
    )
    assert out == "A12,A,12"


def test_regex_find_first_submatch_hex_brace_escape(start_server):
    out = _render(
        start_server,
        '{{ regexFindFirstSubmatch `\\x{2D}(\\w+)` .HTTPBody }}',
        "id-abc",
    )
    assert out == "abc"


def test_regex_find_all_submatch_unicode_script_class(start_server):
    out = _render(
        start_server,
        '{{ $m := regexFindAllSubmatch `(\\p{Greek}+)` .HTTPBody }}'
        '{{ len $m }}|{{ index $m 0 }}|{{ index $m 1 }}',
        "abc αβγ def",
    )
    assert out == "2|αβγ|αβγ"


def test_regex_find_all_submatch_index_ordering_printf_q(start_server):
    # Go formats a []string with %q element by element.
    out = _render(
        start_server,
        '{{ printf "%q" (regexFindAllSubmatch `(\\w+)-(\\d+)` .HTTPBody) }}',
        "x ab-12 y",
    )
    assert out == '["ab-12" "ab" "12"]'


def test_regex_find_all_submatch_no_match_kind(start_server):
    # sprig's kindOf is available; a no-match result is still a slice.
    out = _render(
        start_server,
        '{{ $m := regexFindAllSubmatch `(\\d+)` .HTTPBody }}'
        '{{ kindOf $m }}|{{ len $m }}',
        "no digits",
    )
    assert out == "slice|0"
