"""Acceptance tests for QA round 2 findings on checkpoint 2.

The regex helpers must follow Go (RE2) regexp semantics, since templates are
Go templates. These cases use RE2 syntax that Python's `re` does not accept
or interprets differently.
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


def test_regex_find_all_submatch_negated_posix_class(start_server):
    out = _render(
        start_server,
        '{{ $m := regexFindAllSubmatch `([[:^digit:]]+)([[:digit:]]+)` .HTTPBody }}'
        '{{ len $m }}|{{ join "," $m }}',
        "ab12",
    )
    assert out == "3|ab12,ab,12"


def test_regex_find_first_submatch_negated_posix_class(start_server):
    out = _render(
        start_server,
        '{{ regexFindFirstSubmatch `id=([[:^space:]]+)` .HTTPBody }}',
        "x id=abc-9 y",
    )
    assert out == "abc-9"


def test_regex_find_all_submatch_ungreedy_flag(start_server):
    # RE2 (?U) swaps greedy and lazy quantifiers.
    out = _render(
        start_server,
        '{{ join "," (regexFindAllSubmatch `(?U)a(b+)` .HTTPBody) }}',
        "abbb",
    )
    assert out == "ab,b"


_HEAD = (
    "- key: %s\n"
    "  expect:\n"
    "    http:\n"
    "      method: POST\n"
    "      path: /%s\n"
    "  actions:\n"
    "    - reply_http:\n"
    "        status_code: 200\n"
    "        headers:\n"
    "          Content-Type: text/plain\n"
)


def test_block_scalar_bodies_kept_when_file_has_plain_template_values(start_server):
    # One mock uses an unquoted `{{ ... }}` body; the folded block body of
    # another mock in the same file must stay untouched.
    yaml = (
        _HEAD % ("plain", "plain")
        + '        body: {{ gJsonPath "items.#" .HTTPBody }}\n'
        + _HEAD % ("folded", "folded")
        + "        body: >-\n"
        + '          id: {{ gJsonPath "items.0.id" .HTTPBody }}\n'
        + '          sku: {{ regexFindFirstSubmatch `(\\w+)-\\d+` .HTTPBody }}\n'
    )
    srv = start_server({"m.yaml": yaml})
    data = b'{"items": [{"id": "ab-1"}, {"id": "cd-2"}]}'
    r = srv.request("POST", "/plain", body=data)
    assert (r.status, r.text) == (200, "2")
    r = srv.request("POST", "/folded", body=data)
    assert (r.status, r.text) == (200, "id: ab-1 sku: ab")


def test_plain_template_value_trailing_comment_ignored(start_server):
    yaml = _HEAD % ("c", "c") + "        body: {{ .HTTPPath }} # comment\n"
    srv = start_server({"c.yaml": yaml})
    r = srv.request("POST", "/c", body=b"")
    assert (r.status, r.text) == (200, "/c")
