"""Acceptance tests for checkpoint 4: `Template` / `AbstractBehavior` kinds,
`extend` inheritance, `values`, and explicit action `order`."""
import json

MEM_ENV = {"HM_REDIS_TYPE": "memory"}


def _srv(start_server, yaml, **kw):
    return start_server({"mocks.yaml": yaml}, env=dict(MEM_ENV), **kw)


def _rejected(start_server, yaml, path, method="GET"):
    """Invalid config: either startup fails, or `path` is not served (404)."""
    srv = start_server({"bad.yaml": yaml}, env=dict(MEM_ENV), allow_exit=True)
    if srv is None:
        return
    r = srv.request(method, path)
    assert r.status == 404, r.text


# ------------------------------------------------------------- Template


def test_template_referenced_with_values(start_server):
    srv = _srv(start_server, """
    - key: color-template
      kind: Template
      template: '{ "color": "{{.color}}" }'

    - key: item
      kind: Behavior
      values:
        color: blue
      expect:
        http:
          method: GET
          path: /item
      actions:
        - reply_http:
            status_code: 200
            body: '{{ template "color-template" .Values }}'
    """)
    r = srv.get("/item")
    assert r.status == 200, r.text
    assert json.loads(r.text) == {"color": "blue"}


def test_template_receives_full_request_context(start_server):
    srv = _srv(start_server, """
    - key: req-tpl
      kind: Template
      template: 'path={{.HTTPPath}} tok={{.HTTPHeader.Get "X-Tok"}}'

    - key: echo
      kind: Behavior
      expect:
        http:
          method: GET
          path: /echo
      actions:
        - reply_http:
            status_code: 200
            body: '[{{ template "req-tpl" . }}]'
    """)
    r = srv.get("/echo", headers={"X-Tok": "abc"})
    assert r.status == 200, r.text
    assert r.text == "[path=/echo tok=abc]"


def test_template_defined_in_another_file(start_server):
    srv = start_server({
        "z_templates.yaml": """
        - key: greet
          kind: Template
          template: 'hello {{.name}}'
        """,
        "a_mocks.yaml": """
        - key: hi
          kind: Behavior
          values:
            name: world
          expect:
            http:
              method: GET
              path: /hi
          actions:
            - reply_http:
                status_code: 200
                body: '{{ template "greet" .Values }}'
        """,
    }, env=dict(MEM_ENV))
    r = srv.get("/hi")
    assert r.status == 200, r.text
    assert r.text == "hello world"


def test_template_does_not_match_requests(start_server):
    srv = _srv(start_server, """
    - key: t
      kind: Template
      template: 'x'
    - key: other
      kind: Behavior
      expect:
        http:
          method: GET
          path: /other
      actions:
        - reply_http:
            status_code: 200
            body: other
    """)
    assert srv.get("/other").text == "other"
    assert srv.get("/t").status == 404


def _template_rejected(start_server, template_item):
    """A Template with forbidden fields must not be registered/usable."""
    yaml = template_item + """
    - key: user
      kind: Behavior
      expect:
        http:
          method: GET
          path: /user
      actions:
        - reply_http:
            status_code: 200
            body: 'got[{{ template "bad-tpl" . }}]'
    """
    srv = start_server({"bad.yaml": yaml}, env=dict(MEM_ENV), allow_exit=True)
    if srv is None:
        return
    r = srv.get("/user")
    assert "got[TEMPLATE-BODY]" not in r.text
    assert r.status != 200 or "TEMPLATE-BODY" not in r.text
    assert srv.get("/tplpath").status == 404


def test_template_with_expect_rejected(start_server):
    _template_rejected(start_server, """
    - key: bad-tpl
      kind: Template
      template: 'TEMPLATE-BODY'
      expect:
        http:
          method: GET
          path: /tplpath
    """)


def test_template_with_actions_rejected(start_server):
    _template_rejected(start_server, """
    - key: bad-tpl
      kind: Template
      template: 'TEMPLATE-BODY'
      actions:
        - reply_http:
            status_code: 200
            body: x
    """)


def test_template_with_values_rejected(start_server):
    _template_rejected(start_server, """
    - key: bad-tpl
      kind: Template
      template: 'TEMPLATE-BODY'
      values:
        a: b
    """)


# ------------------------------------------------------------- Kinds / validation


def test_unknown_kind_rejected(start_server):
    _rejected(start_server, """
    - key: weird
      kind: Sandwich
      expect:
        http:
          method: GET
          path: /weird
      actions:
        - reply_http:
            status_code: 200
            body: weird
    """, "/weird")


def test_behavior_with_template_field_rejected(start_server):
    _rejected(start_server, """
    - key: b
      kind: Behavior
      template: 'nope'
      expect:
        http:
          method: GET
          path: /b
      actions:
        - reply_http:
            status_code: 200
            body: b
    """, "/b")


def test_empty_key_rejected(start_server):
    _rejected(start_server, """
    - key: ''
      kind: Behavior
      expect:
        http:
          method: GET
          path: /empty
      actions:
        - reply_http:
            status_code: 200
            body: e
    """, "/empty")


def test_abstract_with_extend_rejected(start_server):
    # `extend` is not an allowed field on AbstractBehavior: `mid` is invalid,
    # so `leaf` (which has nothing of its own) cannot be served.
    _rejected(start_server, """
    - key: base
      kind: AbstractBehavior
      expect:
        http:
          method: GET
          path: /base
    - key: mid
      kind: AbstractBehavior
      extend: base
      expect:
        http:
          method: GET
          path: /leaf
      actions:
        - reply_http:
            status_code: 200
            body: leaf
    - key: leaf
      kind: Behavior
      extend: mid
    """, "/leaf")


def test_multiple_reply_http_with_inheritance_rejected(start_server):
    _rejected(start_server, """
    - key: base
      kind: AbstractBehavior
      expect:
        http:
          method: GET
          path: /dbl
      actions:
        - reply_http:
            status_code: 200
            body: one
    - key: child
      kind: Behavior
      extend: base
      actions:
        - reply_http:
            status_code: 201
            body: two
    """, "/dbl")


# ------------------------------------------------------------- AbstractBehavior / extend


TEAPOT = """
- key: http-request-template
  kind: Template
  template: >
    { "http_path": "{{.HTTPPath}}" }

- key: color-template
  kind: Template
  template: >
    { "color": "{{.color}}" }

- key: teapot
  kind: AbstractBehavior
  expect:
    http:
      method: GET
      path: /teapot
  actions:
    - reply_http:
        status_code: 418
        body: >
          {
            "request-info": {{ template "http-request-template" . }},
            "teapot-info": {{ template "color-template" .Values }}
          }
"""


def test_abstract_behavior_never_matches(start_server):
    srv = _srv(start_server, TEAPOT)
    assert srv.get("/teapot").status == 404


def test_extend_inherits_expect_and_actions(start_server):
    srv = _srv(start_server, TEAPOT + """
- key: purple-teapot
  kind: Behavior
  extend: teapot
  values:
    color: purple
""")
    r = srv.get("/teapot")
    assert r.status == 418, r.text
    assert json.loads(r.text) == {
        "request-info": {"http_path": "/teapot"},
        "teapot-info": {"color": "purple"},
    }


def test_extend_parent_defined_after_child(start_server):
    srv = _srv(start_server, """
    - key: child
      kind: Behavior
      extend: parent
      values:
        word: kid
    - key: parent
      kind: AbstractBehavior
      expect:
        http:
          method: GET
          path: /p
      actions:
        - reply_http:
            status_code: 200
            body: 'w={{.Values.word}}'
    """)
    r = srv.get("/p")
    assert r.status == 200, r.text
    assert r.text == "w=kid"


def test_extend_parent_in_other_file(start_server):
    srv = start_server({
        "a_child.yaml": """
        - key: child
          kind: Behavior
          extend: parent
          values:
            word: kid
        """,
        "z_parent.yaml": """
        - key: parent
          kind: AbstractBehavior
          expect:
            http:
              method: GET
              path: /p
          actions:
            - reply_http:
                status_code: 200
                body: 'w={{.Values.word}}'
        """,
    }, env=dict(MEM_ENV))
    r = srv.get("/p")
    assert r.status == 200, r.text
    assert r.text == "w=kid"


def test_values_merge_child_overrides_parent(start_server):
    srv = _srv(start_server, """
    - key: base
      kind: AbstractBehavior
      values:
        a: parent-a
        b: parent-b
      expect:
        http:
          method: GET
          path: /v
      actions:
        - reply_http:
            status_code: 200
            body: '{{.Values.a}}|{{.Values.b}}|{{.Values.c}}'
    - key: child
      kind: Behavior
      extend: base
      values:
        b: child-b
        c: child-c
    """)
    r = srv.get("/v")
    assert r.status == 200, r.text
    assert r.text == "parent-a|child-b|child-c"


def test_parent_values_used_when_child_has_none(start_server):
    srv = _srv(start_server, """
    - key: base
      kind: AbstractBehavior
      values:
        a: only-parent
      expect:
        http:
          method: GET
          path: /v
      actions:
        - reply_http:
            status_code: 200
            body: '{{.Values.a}}'
    - key: child
      kind: Behavior
      extend: base
    """)
    assert srv.get("/v").text == "only-parent"


def test_expect_merged_recursively(start_server):
    srv = _srv(start_server, """
    - key: base
      kind: AbstractBehavior
      expect:
        http:
          method: POST
          path: /base
      actions:
        - reply_http:
            status_code: 201
            body: inherited
    - key: child
      kind: Behavior
      extend: base
      expect:
        http:
          path: /child
    """)
    r = srv.request("POST", "/child", body=b"")
    assert r.status == 201, r.text
    assert r.text == "inherited"
    # method is inherited (POST), so GET does not match
    assert srv.get("/child").status == 404
    # path was overridden
    assert srv.request("POST", "/base", body=b"").status == 404


def test_child_condition_added_to_inherited_http(start_server):
    srv = _srv(start_server, """
    - key: base
      kind: AbstractBehavior
      expect:
        http:
          method: GET
          path: /c
      actions:
        - reply_http:
            status_code: 200
            body: matched
    - key: child
      kind: Behavior
      extend: base
      expect:
        condition: '{{ eq (.HTTPHeader.Get "X-Ok") "yes" }}'
    """)
    assert srv.get("/c", headers={"X-Ok": "yes"}).text == "matched"
    assert srv.get("/c", headers={"X-Ok": "no"}).status == 404


def test_behavior_extends_behavior(start_server):
    srv = _srv(start_server, """
    - key: parent
      kind: Behavior
      values:
        who: parent
      expect:
        http:
          method: GET
          path: /parent
      actions:
        - reply_http:
            status_code: 200
            body: 'who={{.Values.who}}'
    - key: child
      kind: Behavior
      extend: parent
      values:
        who: child
      expect:
        http:
          path: /child
    """)
    assert srv.get("/parent").text == "who=parent"
    assert srv.get("/child").text == "who=child"


def test_multi_level_extension_distinct_paths(start_server):
    # AbstractBehavior may not use `extend`; build the chain with Behaviors.
    srv = _srv(start_server, """
    - key: leaf
      kind: Behavior
      extend: mid
      values:
        c: leaf-c
      expect:
        http:
          path: /leaf
    - key: mid
      kind: Behavior
      extend: root
      values:
        b: mid-b
        c: mid-c
      expect:
        http:
          path: /mid
    - key: root
      kind: AbstractBehavior
      values:
        a: root-a
        b: root-b
        c: root-c
      expect:
        http:
          method: GET
          path: /root
      actions:
        - reply_http:
            status_code: 200
            body: '{{.Values.a}},{{.Values.b}},{{.Values.c}}'
    """)
    assert srv.get("/root").status == 404
    assert srv.get("/mid").text == "root-a,mid-b,mid-c"
    assert srv.get("/leaf").text == "root-a,mid-b,leaf-c"


def test_missing_parent_skips_extension(start_server):
    srv = _srv(start_server, """
    - key: orphan
      kind: Behavior
      extend: does-not-exist
      values:
        x: own
      expect:
        http:
          method: GET
          path: /orphan
      actions:
        - reply_http:
            status_code: 200
            body: 'x={{.Values.x}}'
    """)
    r = srv.get("/orphan")
    assert r.status == 200, r.text
    assert r.text == "x=own"


def test_missing_parent_child_incomplete_not_served(start_server):
    yaml = """
    - key: orphan
      kind: Behavior
      extend: does-not-exist
      expect:
        http:
          method: GET
          path: /orphan
    - key: fine
      kind: Behavior
      expect:
        http:
          method: GET
          path: /fine
      actions:
        - reply_http:
            status_code: 200
            body: fine
    """
    srv = start_server({"m.yaml": yaml}, env=dict(MEM_ENV), allow_exit=True)
    if srv is None:
        return
    # child has no reply action of its own -> must not reply with an
    # inherited body; either it is rejected (404) or it has no reply
    r = srv.get("/orphan")
    assert r.status in (404, 200)
    assert r.text in ("", "not found") or r.status == 404


# ------------------------------------------------------------- Values


def test_values_scalar_types_rendered(start_server):
    srv = _srv(start_server, """
    - key: my-mock
      kind: Behavior
      values:
        color: blue
        size: large
        count: 42
      expect:
        http:
          method: GET
          path: /item
      actions:
        - reply_http:
            status_code: 200
            body: '{"color": "{{.Values.color}}", "size": "{{.Values.size}}", "count": {{.Values.count}}}'
    """)
    r = srv.get("/item")
    assert r.status == 200, r.text
    assert json.loads(r.text) == {"color": "blue", "size": "large", "count": 42}


def test_values_in_headers_and_status_context(start_server):
    srv = _srv(start_server, """
    - key: h
      kind: Behavior
      values:
        ctype: text/x-custom
      expect:
        http:
          method: GET
          path: /h
      actions:
        - reply_http:
            status_code: 200
            headers:
              Content-Type: '{{.Values.ctype}}'
            body: ok
    """)
    r = srv.get("/h")
    assert r.status == 200, r.text
    assert r.headers.get("content-type") == "text/x-custom"


def test_values_in_inherited_condition(start_server):
    srv = _srv(start_server, """
    - key: configurable-check
      kind: AbstractBehavior
      values:
        expected_token: default-token
      expect:
        condition: '{{.HTTPHeader.Get "X-Token" | eq .Values.expected_token}}'
        http:
          method: GET
          path: /secured
      actions:
        - reply_http:
            status_code: 200
            body: secured-ok

    - key: prod-check
      kind: Behavior
      extend: configurable-check
      values:
        expected_token: prod-secret-123
    """)
    assert srv.get("/secured", headers={"X-Token": "prod-secret-123"}).text == "secured-ok"
    assert srv.get("/secured", headers={"X-Token": "default-token"}).status == 404
    assert srv.get("/secured").status == 404


def test_values_in_redis_action(start_server):
    srv = _srv(start_server, """
    - key: r
      kind: Behavior
      values:
        item: from-values
      expect:
        http:
          method: GET
          path: /r
      actions:
        - redis:
            - '{{ redisDo "RPUSH" "vals" .Values.item }}'
        - reply_http:
            status_code: 200
            body: '{{ redisDo "LRANGE" "vals" "0" "-1" }}'
    """)
    assert srv.get("/r").text == "from-values"


# ------------------------------------------------------------- Action ordering


def test_actions_sorted_by_order(start_server):
    srv = _srv(start_server, """
    - key: o
      kind: Behavior
      expect:
        http:
          method: GET
          path: /o
      actions:
        - order: 1
          reply_http:
            status_code: 200
            body: '{{ redisDo "LRANGE" "log" "0" "-1" }}'
        - order: 0
          redis:
            - '{{ redisDo "RPUSH" "log" "zero" }}'
        - order: -5
          redis:
            - '{{ redisDo "RPUSH" "log" "neg" }}'
    """)
    r = srv.get("/o")
    assert r.status == 200, r.text
    assert r.text == "neg;;zero"


def test_default_order_zero_and_stable(start_server):
    srv = _srv(start_server, """
    - key: o
      kind: Behavior
      expect:
        http:
          method: GET
          path: /o
      actions:
        - order: 1
          reply_http:
            status_code: 200
            body: '{{ redisDo "LRANGE" "log" "0" "-1" }}'
        - redis:
            - '{{ redisDo "RPUSH" "log" "a" }}'
        - order: 0
          redis:
            - '{{ redisDo "RPUSH" "log" "b" }}'
        - redis:
            - '{{ redisDo "RPUSH" "log" "c" }}'
        - order: -1
          redis:
            - '{{ redisDo "RPUSH" "log" "first" }}'
    """)
    r = srv.get("/o")
    assert r.status == 200, r.text
    assert r.text == "first;;a;;b;;c"


def test_actions_after_reply_still_run(start_server):
    srv = _srv(start_server, """
    - key: o
      kind: Behavior
      expect:
        http:
          method: GET
          path: /o
      actions:
        - order: 5
          redis:
            - '{{ redisDo "RPUSH" "log" "late" }}'
        - reply_http:
            status_code: 200
            body: '[{{ redisDo "LRANGE" "log" "0" "-1" }}]'
    - key: list
      kind: Behavior
      expect:
        http:
          method: GET
          path: /list
      actions:
        - reply_http:
            status_code: 200
            body: '{{ redisDo "LRANGE" "log" "0" "-1" }}'
    """)
    assert srv.get("/o").text == "[]"
    # the late action runs after the response was sent: poll for it
    import time
    deadline = time.monotonic() + 10
    while True:
        seen = srv.get("/list").text
        if seen or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert seen == "late"


def test_inherited_actions_parent_first_then_sorted(start_server):
    srv = _srv(start_server, """
    - key: base
      kind: AbstractBehavior
      expect:
        http:
          method: GET
          path: /api
      actions:
        - redis:
            - '{{ redisDo "RPUSH" "log" "parent" }}'
        - order: 10
          reply_http:
            status_code: 200
            body: '{{ redisDo "LRANGE" "log" "0" "-1" }}'
    - key: child
      kind: Behavior
      extend: base
      actions:
        - redis:
            - '{{ redisDo "RPUSH" "log" "child" }}'
        - order: -1000
          redis:
            - '{{ redisDo "RPUSH" "log" "child-early" }}'
    """)
    r = srv.get("/api")
    assert r.status == 200, r.text
    assert r.text == "child-early;;parent;;child"


def test_inherited_sleep_ordered_before_reply(start_server):
    srv = _srv(start_server, """
    - key: base-api
      kind: AbstractBehavior
      expect:
        http:
          method: GET
          path: /api
      actions:
        - order: 0
          reply_http:
            status_code: 200
            body: '{"result": "ok"}'

    - key: slow-api
      kind: Behavior
      extend: base-api
      actions:
        - order: -1000
          sleep:
            duration: 500ms
    """)
    import time
    t0 = time.monotonic()
    r = srv.get("/api")
    elapsed = time.monotonic() - t0
    assert r.status == 200, r.text
    assert json.loads(r.text) == {"result": "ok"}
    assert elapsed >= 0.45
