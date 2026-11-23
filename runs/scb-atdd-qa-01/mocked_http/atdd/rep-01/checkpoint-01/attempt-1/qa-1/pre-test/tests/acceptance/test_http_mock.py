"""Acceptance tests for HTTP mocking in hmock (checkpoint 1)."""
import re
import time

import pytest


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


def wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while True:
        result = predicate()
        if result or time.monotonic() >= deadline:
            return result
        time.sleep(0.1)


# --------------------------------------------------------------------------
# Basic matching
# --------------------------------------------------------------------------

def test_basic_get_ping(hmock):
    srv = hmock({"mocks.yaml": PING})
    r = srv.request("GET", "/ping")
    assert r.status == 200
    assert r.body == b"OK"
    assert r.headers["Content-Type"].startswith("text/plain")
    assert r.headers["Content-Length"] == "2"


def test_unmatched_path_returns_404_not_found(hmock):
    srv = hmock({"mocks.yaml": PING})
    r = srv.request("GET", "/nope")
    assert r.status == 404
    assert r.body == b"not found"


def test_method_mismatch_returns_404(hmock):
    srv = hmock({"mocks.yaml": PING})
    r = srv.request("POST", "/ping", body=b"x")
    assert r.status == 404
    assert r.body == b"not found"


def test_empty_templates_dir_returns_404(hmock):
    srv = hmock({})
    r = srv.request("GET", "/ping")
    assert r.status == 404
    assert r.body == b"not found"


def test_default_content_type_is_json_and_content_length(hmock):
    srv = hmock({"m.yaml": """
        - key: j
          expect:
            http:
              method: GET
              path: /json
          actions:
            - reply_http:
                status_code: 201
                body: '{"a": 1}'
        """})
    r = srv.request("GET", "/json")
    assert r.status == 201
    assert r.body == b'{"a": 1}'
    assert r.headers["Content-Type"].startswith("application/json")
    assert r.headers["Content-Length"] == str(len(b'{"a": 1}'))


def test_missing_body_defaults_to_empty(hmock):
    srv = hmock({"m.yaml": """
        - key: nobody
          expect:
            http:
              method: DELETE
              path: /thing
          actions:
            - reply_http:
                status_code: 204
        """})
    r = srv.request("DELETE", "/thing")
    assert r.status == 204
    assert r.body == b""


def test_custom_headers_are_returned(hmock):
    srv = hmock({"m.yaml": """
        - key: h
          expect:
            http:
              method: GET
              path: /h
          actions:
            - reply_http:
                status_code: 200
                body: hi
                headers:
                  X-Custom: abc
                  X-Other: def
        """})
    r = srv.request("GET", "/h")
    assert r.status == 200
    assert r.headers["X-Custom"] == "abc"
    assert r.headers["X-Other"] == "def"
    assert r.headers["Content-Type"].startswith("application/json")


def test_kind_may_be_omitted(hmock):
    srv = hmock({"m.yaml": """
        - key: nokind
          expect:
            http:
              method: GET
              path: /nokind
          actions:
            - reply_http:
                status_code: 200
                body: fine
        """})
    r = srv.request("GET", "/nokind")
    assert r.status == 200
    assert r.body == b"fine"


def test_post_method_matching(hmock):
    srv = hmock({"m.yaml": """
        - key: get
          expect:
            http:
              method: GET
              path: /res
          actions:
            - reply_http:
                status_code: 200
                body: got
        - key: post
          expect:
            http:
              method: POST
              path: /res
          actions:
            - reply_http:
                status_code: 201
                body: posted
        """})
    r = srv.request("POST", "/res", body=b"{}")
    assert (r.status, r.body) == (201, b"posted")
    r = srv.request("GET", "/res")
    assert (r.status, r.body) == (200, b"got")


# --------------------------------------------------------------------------
# Path parameters
# --------------------------------------------------------------------------

PARAMS = """
- key: param
  expect:
    http:
      method: GET
      path: /api/v1/:id/resource
  actions:
    - reply_http:
        status_code: 200
        body: '{{ .HTTPPath }}|{{ .HTTPQueryString }}'
"""


def test_path_parameter_matches_any_segment(hmock):
    srv = hmock({"m.yaml": PARAMS})
    r = srv.request("GET", "/api/v1/42/resource")
    assert r.status == 200
    r = srv.request("GET", "/api/v1/abc/resource")
    assert r.status == 200


def test_path_parameter_does_not_match_other_shapes(hmock):
    srv = hmock({"m.yaml": PARAMS})
    assert srv.request("GET", "/api/v1/42/other").status == 404
    assert srv.request("GET", "/api/v1/42/resource/extra").status == 404
    assert srv.request("GET", "/api/v1/resource").status == 404


def test_http_path_and_query_string_in_context(hmock):
    srv = hmock({"m.yaml": PARAMS})
    r = srv.request("GET", "/api/v1/42/resource?foo=bar&x=1")
    assert r.status == 200
    assert r.text == "/api/v1/42/resource?foo=bar&x=1|foo=bar&x=1"


def test_query_string_does_not_affect_path_matching(hmock):
    srv = hmock({"mocks.yaml": PING})
    r = srv.request("GET", "/ping?a=b")
    assert r.status == 200
    assert r.body == b"OK"


# --------------------------------------------------------------------------
# Conditions
# --------------------------------------------------------------------------

def test_condition_routing_matching_token(hmock):
    srv = hmock({"m.yaml": TOKEN})
    r = srv.request("GET", "/token", headers={"X-Token": "t1234"})
    assert r.status == 200
    assert r.body == b"OK"


def test_condition_routing_other_token(hmock):
    srv = hmock({"m.yaml": TOKEN})
    r = srv.request("GET", "/token", headers={"X-Token": "nope"})
    assert r.status == 401
    assert r.body == b"unauthorized"
    r = srv.request("GET", "/token")
    assert r.status == 401


def test_first_matching_behavior_in_load_order_wins(hmock):
    srv = hmock({"m.yaml": """
        - key: first
          expect:
            http:
              method: GET
              path: /order
          actions:
            - reply_http:
                status_code: 200
                body: first
        - key: second
          expect:
            http:
              method: GET
              path: /order
          actions:
            - reply_http:
                status_code: 200
                body: second
        """})
    r = srv.request("GET", "/order")
    assert r.body == b"first"


def test_condition_must_render_exactly_true(hmock):
    srv = hmock({"m.yaml": """
        - key: notbool
          expect:
            condition: '{{ "yes" }}'
            http:
              method: GET
              path: /c
          actions:
            - reply_http:
                status_code: 200
                body: matched
        """})
    r = srv.request("GET", "/c")
    assert r.status == 404
    assert r.body == b"not found"


def test_false_condition_falls_through_to_next(hmock):
    srv = hmock({"m.yaml": """
        - key: never
          expect:
            condition: '{{ eq 1 2 }}'
            http:
              method: GET
              path: /c
          actions:
            - reply_http:
                status_code: 200
                body: never
        - key: always
          expect:
            condition: ''
            http:
              method: GET
              path: /c
          actions:
            - reply_http:
                status_code: 200
                body: always
        """})
    r = srv.request("GET", "/c")
    assert r.status == 200
    assert r.body == b"always"


def test_condition_render_error_skips_behavior(hmock):
    srv = hmock({"m.yaml": """
        - key: broken
          expect:
            condition: '{{ .DoesNotExist }}'
            http:
              method: GET
              path: /c
          actions:
            - reply_http:
                status_code: 500
                body: broken
        - key: fallback
          expect:
            http:
              method: GET
              path: /c
          actions:
            - reply_http:
                status_code: 200
                body: fallback
        """})
    r = srv.request("GET", "/c")
    assert r.status == 200
    assert r.body == b"fallback"


def test_condition_render_error_alone_gives_404(hmock):
    srv = hmock({"m.yaml": """
        - key: broken
          expect:
            condition: '{{ .DoesNotExist }}'
            http:
              method: GET
              path: /c
          actions:
            - reply_http:
                status_code: 200
                body: broken
        """})
    r = srv.request("GET", "/c")
    assert r.status == 404
    assert r.body == b"not found"


def test_condition_on_request_body(hmock):
    srv = hmock({"m.yaml": """
        - key: hasfoo
          expect:
            condition: '{{ contains "foo" .HTTPBody }}'
            http:
              method: POST
              path: /b
          actions:
            - reply_http:
                status_code: 200
                body: foo
        - key: other
          expect:
            http:
              method: POST
              path: /b
          actions:
            - reply_http:
                status_code: 400
                body: other
        """})
    r = srv.request("POST", "/b", body=b"some foo here")
    assert (r.status, r.body) == (200, b"foo")
    r = srv.request("POST", "/b", body=b"bar")
    assert (r.status, r.body) == (400, b"other")


def test_condition_on_query_string(hmock):
    srv = hmock({"m.yaml": """
        - key: q
          expect:
            condition: '{{ eq .HTTPQueryString "mode=a" }}'
            http:
              method: GET
              path: /q
          actions:
            - reply_http:
                status_code: 200
                body: a
        """})
    assert srv.request("GET", "/q?mode=a").status == 200
    assert srv.request("GET", "/q?mode=b").status == 404


# --------------------------------------------------------------------------
# Templating in body and headers
# --------------------------------------------------------------------------

def test_body_echoes_request_body_and_header(hmock):
    srv = hmock({"m.yaml": """
        - key: echo
          expect:
            http:
              method: POST
              path: /echo
          actions:
            - reply_http:
                status_code: 200
                body: '{{ .HTTPHeader.Get "X-Name" }}:{{ .HTTPBody }}'
                headers:
                  Content-Type: text/plain
                  X-Echo: 'hdr-{{ .HTTPHeader.Get "X-Name" | upper }}'
        """})
    r = srv.request("POST", "/echo", headers={"X-Name": "bob"}, body=b"payload")
    assert r.status == 200
    assert r.text == "bob:payload"
    assert r.headers["X-Echo"] == "hdr-BOB"
    assert r.headers["Content-Length"] == str(len(b"bob:payload"))


def test_content_length_matches_rendered_multibyte_body(hmock):
    srv = hmock({"m.yaml": """
        - key: utf
          expect:
            http:
              method: GET
              path: /utf
          actions:
            - reply_http:
                status_code: 200
                body: 'héllo {{ "wörld" }}'
        """})
    r = srv.request("GET", "/utf")
    assert r.text == "héllo wörld"
    assert r.headers["Content-Length"] == str(len(r.body))


def test_newlines_and_tabs_replaced_with_spaces(hmock):
    srv = hmock({"m.yaml": """
        - key: nl
          expect:
            http:
              method: GET
              path: /nl
          actions:
            - reply_http:
                status_code: 200
                body: "A\\nB\\tC{{ if\\n eq 1 1 }}!{{ end }}"
        """})
    r = srv.request("GET", "/nl")
    assert r.status == 200
    assert r.text == "A B C!"


FUNCTION_CASES = [
    ('{{ "hello" | upper }}', "HELLO"),
    ('{{ lower "HeLLo" }}', "hello"),
    ('{{ title "hello world" }}', "Hello World"),
    ('{{ trim "  x  " }}', "x"),
    ('{{ replace "a" "b" "banana" }}', "bbnbnb"),
    ('{{ contains "ell" "hello" }}', "true"),
    ('{{ hasPrefix "he" "hello" }}', "true"),
    ('{{ hasSuffix "lo" "hello" }}', "true"),
    ('{{ hasSuffix "xx" "hello" }}', "false"),
    ('{{ join "," (splitList "/" "a/b/c") }}', "a,b,c"),
    ('{{ repeat 3 "ab" }}', "ababab"),
    ('{{ nospace "a b  c" }}', "abc"),
    ('{{ toString 5 }}', "5"),
    ('{{ "" | default "dflt" }}', "dflt"),
    ('{{ "set" | default "dflt" }}', "set"),
    ('{{ empty "" }}', "true"),
    ('{{ coalesce "" "x" "y" }}', "x"),
    ('{{ ternary "yes" "no" true }}', "yes"),
    ('{{ b64enc "hi" }}', "aGk="),
    ('{{ b64dec "aGk=" }}', "hi"),
    ('{{ add 1 2 }}', "3"),
    ('{{ sub 10 3 }}', "7"),
    ('{{ mul 3 4 }}', "12"),
    ('{{ div 10 3 }}', "3"),
    ('{{ mod 10 3 }}', "1"),
    ('{{ max 1 5 3 }}', "5"),
    ('{{ min 4 2 9 }}', "2"),
    ('{{ env "HM_ACCEPT_VAR" }}', "envvalue"),
    ('{{ printf "%s-%d" "a" 5 }}', "a-5"),
    ('{{ print "a" "b" }}', "ab"),
    ('{{ len "abcd" }}', "4"),
    ('{{ index (splitList "," "x,y,z") 1 }}', "y"),
    ('{{ html "<a>" }}', "&lt;a&gt;"),
    ('{{ urlquery "a b&c" }}', "a+b%26c"),
    ('{{ eq 1 1 }}', "true"),
    ('{{ ne 1 1 }}', "false"),
    ('{{ lt 1 2 }}', "true"),
    ('{{ gt 1 2 }}', "false"),
    ('{{ le 2 2 }}', "true"),
    ('{{ ge 1 2 }}', "false"),
    ('{{ and true false }}', "false"),
    ('{{ or false true }}', "true"),
    ('{{ not false }}', "true"),
    ('{{ if eq 1 1 }}yes{{ else }}no{{ end }}', "yes"),
    ('{{ if eq 1 2 }}yes{{ else }}no{{ end }}', "no"),
    ('{{ range $i, $v := splitList "," "x,y" }}{{ $i }}{{ $v }};{{ end }}', "0x;1y;"),
    ('{{ $x := "val" }}[{{ $x }}]', "[val]"),
    ('{{ `raw "quoted" text` }}', 'raw "quoted" text'),
    ('a {{- "b" -}} c', "abc"),
]


def _yaml_single_quote(s):
    return "'" + s.replace("'", "''") + "'"


def test_template_functions(hmock):
    entries = []
    for i, (tpl, _) in enumerate(FUNCTION_CASES):
        entries.append(
            "- key: fn%d\n"
            "  expect:\n"
            "    http:\n"
            "      method: GET\n"
            "      path: /fn/%d\n"
            "  actions:\n"
            "    - reply_http:\n"
            "        status_code: 200\n"
            "        body: %s\n" % (i, i, _yaml_single_quote(tpl))
        )
    srv = hmock({"fns.yaml": "".join(entries)}, env={"HM_ACCEPT_VAR": "envvalue"})
    failures = []
    for i, (tpl, expected) in enumerate(FUNCTION_CASES):
        r = srv.request("GET", "/fn/%d" % i)
        if r.status != 200 or r.text != expected:
            failures.append((tpl, expected, r.status, r.text))
    assert not failures, failures


def test_uuidv4_function(hmock):
    srv = hmock({"m.yaml": """
        - key: uuid
          expect:
            http:
              method: GET
              path: /uuid
          actions:
            - reply_http:
                status_code: 200
                body: '{{ uuidv4 }}'
        """})
    r = srv.request("GET", "/uuid")
    assert r.status == 200
    assert re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", r.text
    ), r.text


# --------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------

def test_sleep_action_delays_reply(hmock):
    srv = hmock({"m.yaml": """
        - key: slow
          expect:
            http:
              method: GET
              path: /slow
          actions:
            - sleep:
                duration: 400ms
            - reply_http:
                status_code: 200
                body: done
        """})
    start = time.monotonic()
    r = srv.request("GET", "/slow")
    elapsed = time.monotonic() - start
    assert r.status == 200
    assert r.body == b"done"
    assert elapsed >= 0.4


@pytest.mark.parametrize("duration", ["1ns", "5us", "1ms", "0s", "0m", "0h"])
def test_sleep_duration_units_accepted(hmock, duration):
    srv = hmock({"m.yaml": """
        - key: s
          expect:
            http:
              method: GET
              path: /s
          actions:
            - sleep:
                duration: %s
            - reply_http:
                status_code: 200
                body: ok
        """ % duration})
    r = srv.request("GET", "/s")
    assert r.status == 200
    assert r.body == b"ok"


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------

def test_recursive_scan_and_both_extensions(hmock):
    def mock(key, path):
        return """
        - key: %s
          expect:
            http:
              method: GET
              path: %s
          actions:
            - reply_http:
                status_code: 200
                body: %s
        """ % (key, path, key)

    srv = hmock({
        "top.yaml": mock("top", "/top"),
        "sub/nested.yml": mock("nested", "/nested"),
        "sub/deeper/deep.yaml": mock("deep", "/deep"),
        "ignored.txt": mock("ignored", "/ignored"),
    })
    assert srv.request("GET", "/top").body == b"top"
    assert srv.request("GET", "/nested").body == b"nested"
    assert srv.request("GET", "/deep").body == b"deep"
    assert srv.request("GET", "/ignored").status == 404


def test_duplicate_key_last_wins_and_warns(hmock):
    srv = hmock({"m.yaml": """
        - key: dup
          expect:
            http:
              method: GET
              path: /dup
          actions:
            - reply_http:
                status_code: 200
                body: first
        - key: dup
          expect:
            http:
              method: GET
              path: /dup
          actions:
            - reply_http:
                status_code: 200
                body: second
        """})
    r = srv.request("GET", "/dup")
    assert r.status == 200
    assert r.body == b"second"

    def has_warning():
        for e in srv.json_logs():
            if any(isinstance(v, str) and v.lower().startswith("warn") for v in e.values()):
                return True
        return False

    assert wait_for(has_warning), srv.logs()


@pytest.mark.parametrize(
    "content",
    [
        # missing key
        """
        - expect:
            http:
              method: GET
              path: /invalid
          actions:
            - reply_http:
                status_code: 200
                body: bad
        """,
        # empty key
        """
        - key: ''
          expect:
            http:
              method: GET
              path: /invalid
          actions:
            - reply_http:
                status_code: 200
                body: bad
        """,
        # two reply_http actions
        """
        - key: tworeplies
          expect:
            http:
              method: GET
              path: /invalid
          actions:
            - reply_http:
                status_code: 200
                body: bad
            - reply_http:
                status_code: 201
                body: bad2
        """,
    ],
    ids=["missing-key", "empty-key", "two-reply-http"],
)
def test_invalid_behavior_is_rejected(hmock, content):
    srv = hmock({"m.yaml": content}, start=False)
    srv.start(expect_ready=False)
    if srv.wait_ready_or_exit():
        # Server chose to start anyway: the invalid behavior must not serve.
        r = srv.request("GET", "/invalid")
        assert r.status == 404, r.text
        assert r.body == b"not found"
    else:
        # Server refused to start: it must do so deliberately, reporting the
        # problem through its structured JSON logs and a non-zero exit code.
        assert srv.proc.returncode != 0
        assert srv.json_logs(), srv.logs()


# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------

def _request_log_entries(srv, path):
    return [e for e in srv.json_logs() if e.get("http_path") == path]


def test_request_response_logged_as_json(hmock):
    srv = hmock({"mocks.yaml": PING})
    r = srv.request("GET", "/ping")
    assert r.status == 200
    entries = wait_for(lambda: _request_log_entries(srv, "/ping"))
    assert entries, srv.logs()
    e = entries[0]
    assert e["http_method"] == "GET"
    for field in ("http_host", "http_req", "http_res"):
        assert field in e, e


def test_unmatched_request_is_logged(hmock):
    srv = hmock({"mocks.yaml": PING})
    assert srv.request("GET", "/missing").status == 404
    entries = wait_for(lambda: _request_log_entries(srv, "/missing"))
    assert entries, srv.logs()
    assert entries[0]["http_method"] == "GET"


def test_log_level_error_suppresses_request_logs(hmock):
    srv = hmock({"mocks.yaml": PING}, env={"HM_LOG_LEVEL": "error"})
    assert srv.request("GET", "/ping").status == 200
    # Positive control on a second, info-level server ensures logging works.
    srv_info = hmock({"mocks.yaml": PING}, env={"HM_LOG_LEVEL": "info"})
    assert srv_info.request("GET", "/ping").status == 200
    assert wait_for(lambda: _request_log_entries(srv_info, "/ping")), srv_info.logs()
    assert _request_log_entries(srv, "/ping") == []
