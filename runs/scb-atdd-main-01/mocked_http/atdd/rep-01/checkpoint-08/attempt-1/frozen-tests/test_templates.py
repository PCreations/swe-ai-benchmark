import base64
import json

import pytest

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


def test_condition_routing(hmock):
    s = hmock({"t.yaml": TOKEN})
    assert s.request("GET", "/token", headers={"X-Token": "t1234"})[::2] == (200, "OK")
    assert s.request("GET", "/token", headers={"X-Token": "bad"})[::2] == (401, "unauthorized")
    assert s.request("GET", "/token")[::2] == (401, "unauthorized")


def test_first_matching_in_load_order(hmock):
    s = hmock({"a.yaml": """
    - key: a
      expect:
        condition: '{{ true }}'
        http: {method: GET, path: /order}
      actions:
        - reply_http: {status_code: 200, body: first}
    - key: b
      expect:
        http: {method: GET, path: /order}
      actions:
        - reply_http: {status_code: 200, body: second}
    """})
    assert s.request("GET", "/order")[::2] == (200, "first")


def test_condition_must_be_exactly_true(hmock):
    s = hmock({"a.yaml": """
    - key: a
      expect:
        condition: '{{ "yes" }}'
        http: {method: GET, path: /c}
      actions:
        - reply_http: {status_code: 200, body: yes}
    - key: b
      expect:
        condition: ' true'
        http: {method: GET, path: /c}
      actions:
        - reply_http: {status_code: 200, body: spaced}
    - key: c
      expect:
        condition: 'True'
        http: {method: GET, path: /c}
      actions:
        - reply_http: {status_code: 200, body: capital}
    - key: d
      expect:
        condition: ''
        http: {method: GET, path: /c}
      actions:
        - reply_http: {status_code: 200, body: empty}
    """})
    assert s.request("GET", "/c")[::2] == (200, "empty")


def test_condition_false_falls_to_404(hmock):
    s = hmock({"a.yaml": """
    - key: a
      expect:
        condition: '{{ false }}'
        http: {method: GET, path: /f}
      actions:
        - reply_http: {status_code: 200, body: no}
    """})
    assert s.request("GET", "/f")[::2] == (404, "not found")


def test_condition_render_error_skips_behavior(hmock):
    s = hmock({"a.yaml": """
    - key: a
      expect:
        condition: '{{ .NoSuchVariable }}'
        http: {method: GET, path: /err}
      actions:
        - reply_http: {status_code: 200, body: bad}
    - key: b
      expect:
        condition: '{{ eq .HTTPBody }}'
        http: {method: GET, path: /err}
      actions:
        - reply_http: {status_code: 200, body: bad2}
    - key: c
      expect:
        http: {method: GET, path: /err}
      actions:
        - reply_http: {status_code: 200, body: fallback}
    """})
    assert s.request("GET", "/err")[::2] == (200, "fallback")


def test_condition_on_body_with_newlines(hmock):
    s = hmock({"a.yaml": """
    - key: a
      expect:
        condition: |
          {{- if contains "hello" .HTTPBody -}}
            true
          {{- else -}}
            false
          {{- end -}}
        http: {method: POST, path: /body}
      actions:
        - reply_http: {status_code: 200, body: matched}
    """})
    assert s.request("POST", "/body", body="say hello there")[::2] == (200, "matched")
    assert s.request("POST", "/body", body="nope")[::2] == (404, "not found")


def test_condition_on_query_string(hmock):
    s = hmock({"a.yaml": """
    - key: a
      expect:
        condition: '{{ eq .HTTPQueryString "a=1&b=2" }}'
        http: {method: GET, path: /q}
      actions:
        - reply_http: {status_code: 200, body: q}
    """})
    assert s.request("GET", "/q?a=1&b=2")[::2] == (200, "q")
    assert s.request("GET", "/q?a=1")[::2] == (404, "not found")


def test_echo_request_body_and_header(hmock):
    s = hmock({"a.yaml": """
    - key: echo
      expect:
        http: {method: POST, path: /echo}
      actions:
        - reply_http:
            status_code: 200
            body: '{{ .HTTPHeader.Get "X-Name" }}:{{ .HTTPBody }}'
            headers:
              Content-Type: text/plain
              X-Echo: '{{ .HTTPHeader.Get "x-name" | lower }}'
    """})
    status, headers, body = s.request("POST", "/echo", headers={"X-Name": "Bob"}, body="payload")
    assert status == 200
    assert body == "Bob:payload"
    assert headers["x-echo"] == "bob"
    assert headers["content-length"] == str(len("Bob:payload"))


B64 = base64.b64encode(b"hello").decode()

CASES = [
    ('{{ `raw {{ text }}` }}', "raw {{ text }}"),
    ('{{ $x := "v" }}{{ $x }}', "v"),
    ('a {{- " b " -}} c', "a b c"),
    ('{{ if eq 1 1 }}yes{{ else }}no{{ end }}', "yes"),
    ('{{ if ne 1 1 }}yes{{ else }}no{{ end }}', "no"),
    ('{{ lt 1 2 }}{{ gt 1 2 }}{{ le 2 2 }}{{ ge 1 2 }}', "truefalsetruefalse"),
    ('{{ and true false }}{{ or false true }}{{ not false }}', "falsetruetrue"),
    ('{{ print "a" 1 }}', "a1"),
    ('{{ printf "%s-%d" "x" 5 }}', "x-5"),
    ('{{ println "a" }}', "a\n"),
    ('{{ html "<b>" }}', "&lt;b&gt;"),
    ('{{ urlquery "a b&c" }}', "a+b%26c"),
    ('{{ len "abcd" }}', "4"),
    ('{{ index (splitList "," "a,b,c") 1 }}', "b"),
    ('{{ range $i, $v := splitList "," "a,b,c" }}{{ $i }}={{ $v }};{{ end }}', "0=a;1=b;2=c;"),
    ('{{ contains "ell" "hello" }}', "true"),
    ('{{ hasPrefix "he" "hello" }}{{ hasSuffix "lo" "hello" }}', "truetrue"),
    ('{{ replace "l" "L" "hello" }}', "heLLo"),
    ('{{ trim "  x  " }}', "x"),
    ('{{ upper "ab" }}{{ lower "CD" }}', "ABcd"),
    ('{{ title "hello world" }}', "Hello World"),
    ('{{ join "-" (splitList "," "a,b") }}', "a-b"),
    ('{{ (split "," "a,b")._1 }}', "b"),
    ('{{ repeat 3 "ab" }}', "ababab"),
    ('{{ nospace "a b c" }}', "abc"),
    ('{{ toString 12 }}', "12"),
    ('{{ default "d" "" }}|{{ default "d" "v" }}', "d|v"),
    ('{{ empty "" }}{{ empty "x" }}', "truefalse"),
    ('{{ coalesce "" "" "z" }}', "z"),
    ('{{ ternary "y" "n" true }}{{ ternary "y" "n" false }}', "yn"),
    ('{{ b64enc "hello" }}', B64),
    ('{{ b64dec "' + B64 + '" }}', "hello"),
    ('{{ env "HM_TEST_VAR" }}', "envval"),
    ('{{ add 1 2 }} {{ sub 5 3 }} {{ mul 2 3 }} {{ div 7 2 }} {{ mod 7 3 }}', "3 2 6 3 1"),
    ('{{ max 1 5 3 }} {{ min 4 2 8 }}', "5 2"),
    ('{{ "abc" | upper | lower }}', "abc"),
    ('{{ .HTTPHeader.Get "X-Token" | eq "t1" }}', "true"),
    ('{{ len (uuidv4) }}', "36"),
]


def test_template_functions(hmock):
    entries = []
    for i, (tpl, _) in enumerate(CASES):
        entries.append({
            "key": f"case{i}",
            "expect": {"http": {"method": "GET", "path": f"/case/{i}"}},
            "actions": [{"reply_http": {
                "status_code": 200, "body": tpl,
                "headers": {"Content-Type": "text/plain"},
            }}],
        })
    # JSON is valid YAML
    s = hmock({"cases.yaml": json.dumps(entries)}, env_extra={"HM_TEST_VAR": "envval"})
    failures = []
    for i, (tpl, expected) in enumerate(CASES):
        status, _, body = s.request("GET", f"/case/{i}", headers={"X-Token": "t1"})
        if (status, body) != (200, expected):
            failures.append((tpl, expected, status, body))
    assert not failures, failures


def test_uuidv4_format(hmock):
    s = hmock({"a.yaml": """
    - key: u
      expect:
        http: {method: GET, path: /uuid}
      actions:
        - reply_http:
            status_code: 200
            body: '{{ uuidv4 }}'
    """})
    _, _, body = s.request("GET", "/uuid")
    import re
    assert re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", body), body


def test_newlines_tabs_replaced_in_body(hmock):
    s = hmock({"a.yaml": json.dumps([{
        "key": "nl",
        "expect": {"http": {"method": "GET", "path": "/nl"}},
        "actions": [{"reply_http": {"status_code": 200, "body": "a\nb\tc\r\nd",
                                    "headers": {"Content-Type": "text/plain"}}}],
    }])})
    assert s.request("GET", "/nl")[::2] == (200, "a b c d")
