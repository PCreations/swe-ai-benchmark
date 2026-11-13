import base64
import json
import re

import pytest


def echo_mock(key, path, body, condition=None, method="GET"):
    """Build a YAML behavior using JSON-quoted strings (JSON is valid YAML)."""
    lines = [
        f"- key: {json.dumps(key)}",
        "  expect:",
        "    http:",
        f"      method: {method}",
        f"      path: {json.dumps(path)}",
    ]
    if condition is not None:
        lines.append(f"    condition: {json.dumps(condition)}")
    lines += [
        "  actions:",
        "    - reply_http:",
        "        status_code: 200",
        "        headers:",
        "          Content-Type: text/plain",
        f"        body: {json.dumps(body)}",
    ]
    return "\n".join(lines) + "\n"


FALLBACK = """
- key: fallback
  expect:
    http:
      method: GET
      path: /t
  actions:
    - reply_http:
        status_code: 418
        body: fallback
"""


CASES = [
    ('{{ "abc" | upper }}', "ABC"),
    ('{{ lower "ABC" }}', "abc"),
    ('{{ title "hello world" }}', "Hello World"),
    ('{{ replace "a" "o" "banana" }}', "bonono"),
    ('{{ trim "  x  " }}', "x"),
    ('{{ repeat 3 "ab" }}', "ababab"),
    ('{{ nospace "a b c" }}', "abc"),
    ('{{ splitList "," "a,b,c" | join "-" }}', "a-b-c"),
    ('{{ $p := split "," "a,b" }}{{ $p._1 }}', "b"),
    ('{{ contains "ell" "hello" }}', "true"),
    ('{{ hasPrefix "he" "hello" }}', "true"),
    ('{{ hasSuffix "xx" "hello" }}', "false"),
    ("{{ toString 42 }}", "42"),
    ('{{ default "dflt" "" }}', "dflt"),
    ('{{ default "dflt" "given" }}', "given"),
    ('{{ empty "" }}', "true"),
    ('{{ coalesce "" "x" "y" }}', "x"),
    ('{{ ternary "yes" "no" true }}', "yes"),
    ('{{ ternary "yes" "no" false }}', "no"),
    ('{{ "hello" | b64enc }}', "aGVsbG8="),
    ('{{ b64dec "aGVsbG8=" }}', "hello"),
    ("{{ add 1 2 }}", "3"),
    ("{{ sub 5 3 }}", "2"),
    ("{{ mul 3 4 }}", "12"),
    ("{{ div 7 2 }}", "3"),
    ("{{ mod 7 3 }}", "1"),
    ("{{ max 1 5 3 }}", "5"),
    ("{{ min 4 2 8 }}", "2"),
    ('{{ printf "%d-%s" 5 "x" }}', "5-x"),
    ('{{ print "a" "b" }}', "ab"),
    ('{{ println "x" }}', "x\n"),
    ('{{ html "<a>" }}', "&lt;a&gt;"),
    ('{{ urlquery "a b&c" }}', "a+b%26c"),
    ('{{ len "hello" }}', "5"),
    ('{{ index (splitList "," "a,b,c") 1 }}', "b"),
    ("{{ eq 1 1 }}", "true"),
    ('{{ ne "a" "b" }}', "true"),
    ("{{ lt 1 2 }}", "true"),
    ("{{ gt 1 2 }}", "false"),
    ("{{ le 2 2 }}", "true"),
    ("{{ ge 1 2 }}", "false"),
    ("{{ and true false }}", "false"),
    ('{{ or false "x" }}', "x"),
    ("{{ not false }}", "true"),
    ("{{ if eq 1 1 }}Y{{ else }}N{{ end }}", "Y"),
    ("{{ if eq 1 2 }}Y{{ else }}N{{ end }}", "N"),
    ('{{ range $i, $v := splitList "," "a,b" }}{{ $i }}={{ $v }};{{ end }}', "0=a;1=b;"),
    ('{{ $x := "val" }}{{ $x }}', "val"),
    ("{{ `raw text` }}", "raw text"),
    # Trim markers remove whitespace from the adjacent *text* only; the action's
    # own output (" b ") is preserved, as in Go text/template.
    ('a {{- " b " -}} c', "a b c"),
    ("plain text", "plain text"),
    ("line1\nline2\tend", "line1 line2 end"),
    ('{{\tupper\n"x" }}', "X"),
]


@pytest.mark.parametrize("tmpl,expected", CASES, ids=[c[0] for c in CASES])
def test_template_functions(start_server, tmpl, expected):
    s = start_server({"t.yaml": echo_mock("t", "/t", tmpl)})
    r = s.get("/t")
    assert r.status == 200, r.text
    assert r.text == expected


def test_env_function(start_server):
    s = start_server(
        {"t.yaml": echo_mock("t", "/t", '{{ env "HM_ACCEPT_TEST_VAR" }}')},
        env={"HM_ACCEPT_TEST_VAR": "from-env"},
    )
    assert s.get("/t").text == "from-env"


def test_uuidv4_function(start_server):
    s = start_server({"t.yaml": echo_mock("t", "/t", "{{ uuidv4 }}")})
    r = s.get("/t")
    assert re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", r.text
    ), r.text


def test_request_context_in_body(start_server):
    body = '{{ .HTTPHeader.Get "X-A" }}|{{ .HTTPBody }}|{{ .HTTPPath }}|{{ .HTTPQueryString }}'
    s = start_server({"t.yaml": echo_mock("t", "/ctx", body, method="POST")})
    r = s.request("POST", "/ctx?x=1&y=2", headers={"X-A": "hv"}, body=b"payload")
    assert r.status == 200
    assert r.text == "hv|payload|/ctx?x=1&y=2|x=1&y=2"
    assert r.headers["content-length"] == str(len(r.body))


def test_header_get_is_case_insensitive(start_server):
    s = start_server({"t.yaml": echo_mock("t", "/t", '{{ .HTTPHeader.Get "x-token" }}')})
    assert s.get("/t", headers={"X-Token": "abc"}).text == "abc"


def test_b64_of_request_body(start_server):
    s = start_server({"t.yaml": echo_mock("t", "/b", "{{ .HTTPBody | b64enc }}", method="PUT")})
    r = s.request("PUT", "/b", body=b"some body")
    assert r.text == base64.b64encode(b"some body").decode()


TOKEN = """
- key: header-token-200
  kind: Behavior
  expect:
    condition: '{{.HTTPHeader.Get "X-Token" | eq "t1234"}}'
    http:
      method: GET
      path: /token
  actions:
    - reply_http:
        status_code: 200
        body: OK

- key: header-token-401
  kind: Behavior
  expect:
    condition: '{{.HTTPHeader.Get "X-Token" | ne "t1234"}}'
    http:
      method: GET
      path: /token
  actions:
    - reply_http:
        status_code: 401
        body: unauthorized
"""


def test_condition_routing_by_header(start_server):
    s = start_server({"token.yaml": TOKEN})
    r = s.get("/token", headers={"X-Token": "t1234"})
    assert (r.status, r.body) == (200, b"OK")
    r = s.get("/token", headers={"X-Token": "other"})
    assert (r.status, r.body) == (401, b"unauthorized")
    r = s.get("/token")
    assert (r.status, r.body) == (401, b"unauthorized")


def test_condition_on_body_query_and_path(start_server):
    yaml = (
        echo_mock("body", "/c", "by-body", condition='{{ contains "magic" .HTTPBody }}', method="POST")
        + echo_mock("query", "/c", "by-query", condition='{{ eq .HTTPQueryString "q=1" }}', method="POST")
        + echo_mock("path", "/c", "by-path", condition='{{ hasPrefix "/c?z" .HTTPPath }}', method="POST")
        + echo_mock("rest", "/c", "rest", method="POST")
    )
    s = start_server({"c.yaml": yaml})
    assert s.request("POST", "/c", body=b"a magic word").text == "by-body"
    assert s.request("POST", "/c?q=1", body=b"x").text == "by-query"
    assert s.request("POST", "/c?z=9", body=b"x").text == "by-path"
    assert s.request("POST", "/c", body=b"x").text == "rest"


def test_condition_false_everywhere_gives_404(start_server):
    yaml = echo_mock("never", "/t", "x", condition="{{ eq 1 2 }}")
    s = start_server({"c.yaml": yaml})
    r = s.get("/t")
    assert (r.status, r.body) == (404, b"not found")


def test_condition_must_be_exactly_true(start_server):
    yaml = (
        echo_mock("spaced", "/t", "spaced", condition='{{ "true " }}')
        + echo_mock("upper", "/t", "upper", condition="TRUE")
        + echo_mock("yes", "/t", "yes", condition="yes")
        + echo_mock("literal", "/t", "literal", condition="true")
    )
    s = start_server({"c.yaml": yaml})
    assert s.get("/t").text == "literal"


def test_empty_condition_passes(start_server):
    yaml = echo_mock("empty", "/t", "empty-cond", condition="")
    s = start_server({"c.yaml": yaml})
    assert s.get("/t").text == "empty-cond"


def test_condition_render_error_skips_behavior(start_server):
    yaml = (
        echo_mock("undef", "/t", "undef", condition="{{ .NoSuchVariable }}")
    )
    s = start_server({"c.yaml": yaml + FALLBACK})
    r = s.get("/t")
    assert (r.status, r.body) == (418, b"fallback")
