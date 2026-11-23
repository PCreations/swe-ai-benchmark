"""Acceptance tests for hmock HTTP mocking (checkpoint 1)."""
import time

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


def _reply(key, method, path, body, status=200, condition=None, extra=""):
    cond = ""
    if condition is not None:
        cond = "    condition: '%s'\n" % condition.replace("'", "''")
    return (
        "- key: %s\n"
        "  expect:\n"
        "%s"
        "    http:\n"
        "      method: %s\n"
        "      path: %s\n"
        "  actions:\n"
        "%s"
        "    - reply_http:\n"
        "        status_code: %d\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: '%s'\n"
    ) % (key, cond, method, path, extra, status, body.replace("'", "''"))


# ---------------------------------------------------------------- basics


def test_basic_get(start_server):
    srv = start_server({"ping.yaml": PING})
    r = srv.get("/ping")
    assert r.status == 200
    assert r.text == "OK"
    assert r.headers["content-type"] == "text/plain"
    assert r.headers["content-length"] == "2"


def test_unmatched_path_returns_404_not_found(start_server):
    srv = start_server({"ping.yaml": PING})
    r = srv.get("/nope")
    assert r.status == 404
    assert r.text == "not found"


def test_method_mismatch_returns_404(start_server):
    srv = start_server({"ping.yaml": PING})
    r = srv.request("POST", "/ping", body=b"x")
    assert r.status == 404
    assert r.text == "not found"


def test_default_content_type_is_json(start_server):
    srv = start_server({"a.yaml": """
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
    r = srv.get("/json")
    assert r.status == 201
    assert r.headers["content-type"].startswith("application/json")
    assert r.text == '{"a": 1}'
    assert r.headers["content-length"] == str(len(r.body))


def test_empty_body_default(start_server):
    srv = start_server({"a.yaml": """
        - key: empty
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


def test_content_length_counts_bytes_of_rendered_body(start_server):
    srv = start_server({"a.yaml": """
        - key: utf
          expect:
            http:
              method: GET
              path: /utf
          actions:
            - reply_http:
                status_code: 200
                headers:
                  Content-Type: text/plain
                body: '{{ "héllo" | upper }}'
        """})
    r = srv.get("/utf")
    assert r.status == 200
    assert r.text == "HÉLLO"
    assert r.headers["content-length"] == str(len(r.body))


def test_custom_headers_are_rendered(start_server):
    srv = start_server({"a.yaml": """
        - key: hdr
          expect:
            http:
              method: GET
              path: /hdr
          actions:
            - reply_http:
                status_code: 200
                headers:
                  Content-Type: text/plain
                  X-Echo: '{{ .HTTPHeader.Get "X-In" | upper }}'
                  X-Static: fixed
                body: ok
        """})
    r = srv.get("/hdr", headers={"X-In": "abc"})
    assert r.status == 200
    assert r.headers["x-echo"] == "ABC"
    assert r.headers["x-static"] == "fixed"


# ---------------------------------------------------------------- conditions


def test_condition_routing_valid_token(start_server):
    srv = start_server({"t.yaml": TOKEN})
    r = srv.get("/token", headers={"X-Token": "t1234"})
    assert r.status == 200
    assert r.text == "OK"


def test_condition_routing_invalid_token(start_server):
    srv = start_server({"t.yaml": TOKEN})
    r = srv.get("/token", headers={"X-Token": "bad"})
    assert r.status == 401
    assert r.text == "unauthorized"
    r = srv.get("/token")
    assert r.status == 401


def test_first_matching_behavior_in_load_order_wins(start_server):
    yaml = (
        _reply("first", "GET", "/order", "first")
        + _reply("second", "GET", "/order", "second")
    )
    srv = start_server({"o.yaml": yaml})
    r = srv.get("/order")
    assert r.text == "first"


def test_condition_must_render_exactly_true(start_server):
    yaml = (
        _reply("a", "GET", "/c", "a", condition="{{ \"TRUE\" }}")
        + _reply("b", "GET", "/c", "b", condition="{{ \" true \" }}")
        + _reply("c", "GET", "/c", "c", condition="yes")
        + _reply("d", "GET", "/c", "d", condition="{{ eq 1 1 }}")
    )
    srv = start_server({"c.yaml": yaml})
    r = srv.get("/c")
    assert r.text == "d"


def test_all_conditions_false_returns_404(start_server):
    yaml = _reply("a", "GET", "/c", "a", condition="{{ eq 1 2 }}")
    srv = start_server({"c.yaml": yaml})
    r = srv.get("/c")
    assert r.status == 404
    assert r.text == "not found"


def test_empty_condition_passes(start_server):
    yaml = _reply("a", "GET", "/c", "a", condition="")
    srv = start_server({"c.yaml": yaml})
    assert srv.get("/c").text == "a"


def test_condition_render_error_skips_behavior(start_server):
    yaml = (
        _reply("bad", "GET", "/c", "bad", condition="{{ .DoesNotExist }}")
        + _reply("broken", "GET", "/c", "broken", condition="{{ if }}")
        + _reply("good", "GET", "/c", "good")
    )
    srv = start_server({"c.yaml": yaml})
    r = srv.get("/c")
    assert r.status == 200
    assert r.text == "good"


def test_condition_newlines_and_tabs_are_spaces(start_server):
    srv = start_server({"c.yaml": """
        - key: ml
          expect:
            condition: "{{\\n\\teq\\r\\n(.HTTPHeader.Get \\"X-A\\")\\t\\"1\\"\\n}}"
            http:
              method: GET
              path: /ml
          actions:
            - reply_http:
                status_code: 200
                body: multi
        """})
    assert srv.get("/ml", headers={"X-A": "1"}).text == "multi"
    assert srv.get("/ml", headers={"X-A": "2"}).status == 404


def test_condition_on_body_and_query(start_server):
    yaml = (
        _reply("body", "POST", "/b", "body-match",
               condition='{{ contains "needle" .HTTPBody }}')
        + _reply("query", "POST", "/b", "query-match",
                 condition='{{ eq .HTTPQueryString "x=1&y=2" }}')
    )
    srv = start_server({"b.yaml": yaml})
    assert srv.request("POST", "/b", body=b"hay needle hay").text == "body-match"
    assert srv.request("POST", "/b?x=1&y=2", body=b"nothing").text == "query-match"
    assert srv.request("POST", "/b?x=1", body=b"nothing").status == 404


# ---------------------------------------------------------------- template context


def test_template_context_values_in_body(start_server):
    srv = start_server({"a.yaml": """
        - key: ctx
          expect:
            http:
              method: POST
              path: /api/v1/:id/resource
          actions:
            - reply_http:
                status_code: 200
                headers:
                  Content-Type: text/plain
                body: 'path={{ .HTTPPath }};qs={{ .HTTPQueryString }};body={{ .HTTPBody }};h={{ .HTTPHeader.Get "X-Name" }}'
        """})
    r = srv.request("POST", "/api/v1/42/resource?foo=bar", body=b"payload",
                    headers={"X-Name": "bob"})
    assert r.status == 200
    assert r.text == "path=/api/v1/42/resource?foo=bar;qs=foo=bar;body=payload;h=bob"


def test_path_params_match_any_segment(start_server):
    srv = start_server({"a.yaml": _reply("p", "GET", "/users/:id/items/:item", "matched")})
    assert srv.get("/users/7/items/abc").text == "matched"
    assert srv.get("/users/x-y/items/1?z=1").text == "matched"
    assert srv.get("/users/7/items").status == 404
    assert srv.get("/users/7/items/abc/extra").status == 404
    assert srv.get("/users/7/other/abc").status == 404


def test_missing_header_is_empty_string(start_server):
    srv = start_server({"a.yaml": _reply("h", "GET", "/h", "[{{ .HTTPHeader.Get \"X-None\" }}]")})
    assert srv.get("/h").text == "[]"


# ---------------------------------------------------------------- template language


def _render(start_server, template, headers=None):
    srv = start_server({"a.yaml": _reply("t", "GET", "/t", template)})
    r = srv.get("/t", headers=headers)
    assert r.status == 200, r.text
    return r.text


def test_template_builtins(start_server):
    tpl = (
        '{{ if and (lt 1 2) (gt 3 2) (le 2 2) (ge 2 2) (ne 1 2) (not false) }}cmp{{ end }}'
        '|{{ or "" "fallback" }}'
        '|{{ printf "%s-%d" "x" 5 }}'
        '|{{ print "a" "b" }}'
        '|{{ len "hello" }}'
        '|{{ index (splitList "," "a,b,c") 1 }}'
        '|{{ urlquery "a b&c" }}'
        '|{{ html "<b>" }}'
        '|{{ `raw "text"` }}'
    )
    out = _render(start_server, tpl)
    parts = out.split("|")
    assert parts[0] == "cmp"
    assert parts[1] == "fallback"
    assert parts[2] == "x-5"
    assert parts[3] == "ab"
    assert parts[4] == "5"
    assert parts[5] == "b"
    assert parts[6] == "a+b%26c"
    assert parts[7] == "&lt;b&gt;"
    assert parts[8] == 'raw "text"'


def test_template_if_else_and_pipeline(start_server):
    srv = start_server({"a.yaml": _reply(
        "t", "GET", "/t",
        '{{ if .HTTPHeader.Get "X-A" | eq "yes" }}Y{{ else }}N{{ end }}')})
    assert srv.get("/t", headers={"X-A": "yes"}).text == "Y"
    assert srv.get("/t", headers={"X-A": "no"}).text == "N"


def test_template_range_and_assignment(start_server):
    tpl = ('{{ $sep := "," }}'
           '{{ range $i, $v := splitList "," "a,b,c" }}{{ $i }}={{ $v }};{{ end }}'
           '{{ $sep }}')
    assert _render(start_server, tpl) == "0=a;1=b;2=c;,"


def test_template_whitespace_trim(start_server):
    tpl = 'a   {{- "b" -}}   c'
    assert _render(start_server, tpl) == "abc"


def test_template_string_functions(start_server):
    tpl = (
        '{{ upper "abc" }}|{{ lower "ABC" }}|{{ title "hello world" }}'
        '|{{ trim "  x  " }}|{{ replace "a" "b" "aaa" }}|{{ repeat 3 "ab" }}'
        '|{{ nospace "a b c" }}|{{ join "-" (splitList "," "1,2,3") }}'
        '|{{ hasPrefix "ab" "abc" }}|{{ hasSuffix "bc" "abc" }}|{{ contains "z" "abc" }}'
        '|{{ toString 42 }}'
    )
    assert _render(start_server, tpl) == (
        "ABC|abc|Hello World|x|bbb|ababab|abc|1-2-3|true|true|false|42"
    )


def test_template_default_and_fallback_functions(start_server):
    tpl = (
        '{{ default "dflt" "" }}|{{ default "dflt" "v" }}|{{ empty "" }}|{{ empty "x" }}'
        '|{{ coalesce "" "" "c" }}|{{ ternary "yes" "no" true }}|{{ ternary "yes" "no" false }}'
    )
    assert _render(start_server, tpl) == "dflt|v|true|false|c|yes|no"


def test_template_math_functions(start_server):
    tpl = ('{{ add 1 2 }}|{{ sub 10 4 }}|{{ mul 3 4 }}|{{ div 9 2 }}|{{ mod 9 4 }}'
           '|{{ max 1 7 3 }}|{{ min 5 2 8 }}')
    assert _render(start_server, tpl) == "3|6|12|4|1|7|2"


def test_template_base64_functions(start_server):
    tpl = '{{ b64enc "hello" }}|{{ b64dec "d29ybGQ=" }}'
    assert _render(start_server, tpl) == "aGVsbG8=|world"


def test_template_env_function(start_server):
    srv = start_server({"a.yaml": _reply("e", "GET", "/e", '{{ env "HM_TEST_VALUE" }}')},
                       env={"HM_TEST_VALUE": "from-env"})
    assert srv.get("/e").text == "from-env"


def test_template_uuidv4(start_server):
    import re
    out = _render(start_server, "{{ uuidv4 }}")
    assert re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", out
    ), out


# ---------------------------------------------------------------- actions


def test_sleep_action_delays_reply(start_server):
    extra = "    - sleep:\n        duration: 300ms\n"
    srv = start_server({"a.yaml": _reply("s", "GET", "/slow", "done", extra=extra)})
    t0 = time.monotonic()
    r = srv.get("/slow")
    elapsed = time.monotonic() - t0
    assert r.text == "done"
    assert elapsed >= 0.29


def test_sleep_after_reply_still_runs_with_units(start_server):
    srv = start_server({"a.yaml": """
        - key: units
          expect:
            http:
              method: GET
              path: /units
          actions:
            - sleep:
                duration: 1000us
            - sleep:
                duration: 1000000ns
            - reply_http:
                status_code: 200
                body: ok
            - sleep:
                duration: 1ms
        """})
    r = srv.get("/units")
    assert r.status == 200
    assert r.text == "ok"


# ---------------------------------------------------------------- loading


def test_recursive_scan_yaml_and_yml(start_server):
    srv = start_server({
        "a.yaml": _reply("a", "GET", "/a", "A"),
        "sub/b.yml": _reply("b", "GET", "/b", "B"),
        "sub/deeper/c.yaml": _reply("c", "GET", "/c", "C"),
        "ignored.txt": _reply("d", "GET", "/d", "D"),
    })
    assert srv.get("/a").text == "A"
    assert srv.get("/b").text == "B"
    assert srv.get("/c").text == "C"
    assert srv.get("/d").status == 404


def test_default_templates_dir(start_server):
    srv = start_server({"x.yaml": _reply("x", "GET", "/x", "default-dir")},
                       use_default_dir=True)
    assert srv.get("/x").text == "default-dir"


def test_kind_defaults_to_behavior(start_server):
    # _reply never sets kind
    srv = start_server({"a.yaml": _reply("nokind", "GET", "/k", "ok")})
    assert srv.get("/k").text == "ok"


def test_duplicate_key_last_wins_and_warns(start_server):
    yaml = (
        _reply("dup", "GET", "/dup", "old")
        + _reply("dup", "GET", "/dup", "new")
    )
    srv = start_server({"d.yaml": yaml})
    assert srv.get("/dup").text == "new"

    def is_warn(rec):
        return any(isinstance(v, str) and v.lower() in ("warn", "warning")
                   for v in rec.values())
    assert srv.wait_for_log(is_warn), srv.log_text()


def _rejected(start_server, yaml, path):
    """The behavior must not be served: either startup fails or path is 404."""
    srv = start_server({"bad.yaml": yaml}, allow_exit=True)
    if srv is None:
        return
    r = srv.get(path)
    assert r.status == 404, r.text


def test_reject_multiple_reply_http(start_server):
    yaml = """
    - key: two
      expect:
        http:
          method: GET
          path: /two
      actions:
        - reply_http:
            status_code: 200
            body: one
        - reply_http:
            status_code: 201
            body: two
    """
    _rejected(start_server, yaml, "/two")


def test_reject_missing_key(start_server):
    yaml = """
    - expect:
        http:
          method: GET
          path: /nokey
      actions:
        - reply_http:
            status_code: 200
            body: x
    """
    _rejected(start_server, yaml, "/nokey")


def test_reject_empty_key(start_server):
    yaml = """
    - key: ''
      expect:
        http:
          method: GET
          path: /emptykey
      actions:
        - reply_http:
            status_code: 200
            body: x
    """
    _rejected(start_server, yaml, "/emptykey")


# ---------------------------------------------------------------- logging


def test_request_response_logged_as_json(start_server):
    srv = start_server({"ping.yaml": PING})
    assert srv.get("/ping").status == 200

    def is_req_log(rec):
        return rec.get("http_path") == "/ping" and rec.get("http_method") == "GET"
    recs = srv.wait_for_log(is_req_log)
    assert recs, srv.log_text()
    rec = recs[0]
    for field in ("http_path", "http_method", "http_host", "http_req", "http_res"):
        assert field in rec, rec


def test_log_level_error_suppresses_info(start_server):
    srv = start_server({"ping.yaml": PING}, log_level="error")
    assert srv.get("/ping").status == 200
    assert srv.get("/ping").status == 200
    srv.stop()
    recs = [r for r in srv.log_records() if "http_path" in r]
    assert recs == []
