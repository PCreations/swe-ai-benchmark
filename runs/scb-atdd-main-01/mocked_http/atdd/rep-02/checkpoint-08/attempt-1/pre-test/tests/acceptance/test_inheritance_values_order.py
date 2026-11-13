"""Acceptance tests: kinds (Template / AbstractBehavior), extend, values, action order."""
import json
import time


def _maybe_not_served(s, path, method="GET"):
    """An invalid mock must never be served; rejecting all config at startup is OK."""
    if not s.ready:
        return False
    assert s.alive()
    r = s.request(method, path)
    assert r.status == 404, r.text
    assert r.body == b"not found"
    return True


PLAIN = "Content-Type: text/plain"


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

def test_template_referenced_with_dot_context(start_server):
    y = """
- key: path-tpl
  kind: Template
  template: 'path={{.HTTPPath}}'

- key: use
  kind: Behavior
  expect:
    http: {method: GET, path: /use}
  actions:
    - reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: '[{{ template "path-tpl" . }}]'
"""
    s = start_server({"m.yaml": y})
    r = s.get("/use")
    assert r.status == 200, r.text
    assert r.text == "[path=/use]"


def test_template_receives_values_context(start_server):
    y = """
- key: color-template
  kind: Template
  template: '{ "color": "{{.color}}" }'

- key: c
  kind: Behavior
  values:
    color: blue
  expect:
    http: {method: GET, path: /color}
  actions:
    - reply_http:
        status_code: 200
        body: '{{ template "color-template" .Values }}'
"""
    s = start_server({"m.yaml": y})
    r = s.get("/color")
    assert r.status == 200, r.text
    assert json.loads(r.text) == {"color": "blue"}


def test_template_defined_in_other_file_loaded_later(start_server):
    use = """
- key: use
  kind: Behavior
  expect:
    http: {method: GET, path: /later}
  actions:
    - reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: '<{{ template "late-tpl" . }}>'
"""
    tpl = """
- key: late-tpl
  kind: Template
  template: 'late'
"""
    s = start_server({"a.yaml": use, "z.yaml": tpl})
    r = s.get("/later")
    assert r.status == 200, r.text
    assert r.text == "<late>"


def test_template_with_expect_and_actions_is_rejected(start_server):
    y = """
- key: bad-tpl
  kind: Template
  template: 'BADTPL'
  expect:
    http: {method: GET, path: /badtpl}
  actions:
    - reply_http: {status_code: 200, body: served}

- key: ok
  kind: Behavior
  expect:
    http: {method: GET, path: /ok}
  actions:
    - reply_http: {status_code: 200, body: fine}
"""
    s = start_server({"m.yaml": y}, require_ready=False)
    if _maybe_not_served(s, "/badtpl"):
        assert s.get("/ok").text == "fine"


def test_template_with_values_is_rejected_and_not_registered(start_server):
    y = """
- key: bad-tpl
  kind: Template
  template: 'BADTPL'
  values:
    a: b

- key: ok
  kind: Behavior
  expect:
    http: {method: GET, path: /ok}
  actions:
    - reply_http: {status_code: 200, body: fine}

- key: user
  kind: Behavior
  expect:
    http: {method: GET, path: /user}
  actions:
    - reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: 'x{{ template "bad-tpl" . }}x'
"""
    s = start_server({"m.yaml": y}, require_ready=False)
    if not s.ready:
        return
    assert s.get("/ok").text == "fine"
    r = s.get("/user")
    assert "BADTPL" not in r.text


def test_behavior_with_template_field_is_rejected(start_server):
    y = """
- key: weird
  kind: Behavior
  template: 'nope'
  expect:
    http: {method: GET, path: /weird}
  actions:
    - reply_http: {status_code: 200, body: served}

- key: ok
  kind: Behavior
  expect:
    http: {method: GET, path: /ok}
  actions:
    - reply_http: {status_code: 200, body: fine}
"""
    s = start_server({"m.yaml": y}, require_ready=False)
    if _maybe_not_served(s, "/weird"):
        assert s.get("/ok").text == "fine"


def test_unknown_kind_is_rejected(start_server):
    y = """
- key: odd
  kind: Mystery
  expect:
    http: {method: GET, path: /odd}
  actions:
    - reply_http: {status_code: 200, body: served}

- key: ok
  kind: Behavior
  expect:
    http: {method: GET, path: /ok}
  actions:
    - reply_http: {status_code: 200, body: fine}
"""
    s = start_server({"m.yaml": y}, require_ready=False)
    if _maybe_not_served(s, "/odd"):
        assert s.get("/ok").text == "fine"


def test_template_with_empty_key_is_rejected(start_server):
    y = """
- key: ""
  kind: Template
  template: 'x'

- key: ok
  kind: Behavior
  expect:
    http: {method: GET, path: /ok}
  actions:
    - reply_http: {status_code: 200, body: fine}
"""
    s = start_server({"m.yaml": y}, require_ready=False)
    if s.ready:
        assert s.get("/ok").text == "fine"


# ---------------------------------------------------------------------------
# AbstractBehavior and extend
# ---------------------------------------------------------------------------

def test_abstract_behavior_never_matches(start_server):
    y = """
- key: abstract
  kind: AbstractBehavior
  expect:
    http: {method: GET, path: /abstract}
  actions:
    - reply_http: {status_code: 200, body: should-not-serve}
"""
    s = start_server({"m.yaml": y})
    r = s.get("/abstract")
    assert r.status == 404
    assert r.body == b"not found"


SPEC_TEAPOT = """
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

- key: purple-teapot
  kind: Behavior
  extend: teapot
  values:
    color: purple
"""


def test_spec_teapot_example(start_server):
    s = start_server({"m.yaml": SPEC_TEAPOT})
    r = s.get("/teapot")
    assert r.status == 418, r.text
    assert json.loads(r.text) == {
        "request-info": {"http_path": "/teapot"},
        "teapot-info": {"color": "purple"},
    }


def test_parent_resolved_regardless_of_definition_order(start_server):
    child = """
- key: child
  kind: Behavior
  extend: parent
  values:
    who: child
"""
    parent = """
- key: parent
  kind: AbstractBehavior
  expect:
    http: {method: GET, path: /who}
  actions:
    - reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: 'who={{.Values.who}}'
"""
    s = start_server({"a.yaml": child, "b.yaml": parent})
    r = s.get("/who")
    assert r.status == 200, r.text
    assert r.text == "who=child"


def test_values_merge_child_overrides_parent(start_server):
    y = """
- key: base
  kind: AbstractBehavior
  values:
    a: pa
    b: pb
  expect:
    http: {method: GET, path: /vals}
  actions:
    - reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: '{{.Values.a}}-{{.Values.b}}-{{.Values.c}}'

- key: kid
  kind: Behavior
  extend: base
  values:
    b: kb
    c: kc
"""
    s = start_server({"m.yaml": y})
    r = s.get("/vals")
    assert r.status == 200, r.text
    assert r.text == "pa-kb-kc"


def test_values_on_plain_behavior(start_server):
    y = """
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
"""
    s = start_server({"m.yaml": y})
    r = s.get("/item")
    assert r.status == 200, r.text
    assert json.loads(r.text) == {"color": "blue", "size": "large", "count": 42}


def test_values_usable_in_headers(start_server):
    y = """
- key: h
  kind: Behavior
  values:
    hv: from-values
  expect:
    http: {method: GET, path: /hv}
  actions:
    - reply_http:
        status_code: 200
        headers:
          X-V: '{{.Values.hv}}'
        body: ok
"""
    s = start_server({"m.yaml": y})
    r = s.get("/hv")
    assert r.status == 200
    assert r.headers["x-v"] == "from-values"


def test_expect_merge_child_overrides_path_inherits_method(start_server):
    y = """
- key: base
  kind: AbstractBehavior
  expect:
    http: {method: POST, path: /base}
  actions:
    - reply_http: {status_code: 200, body: merged}

- key: kid
  kind: Behavior
  extend: base
  expect:
    http:
      path: /kid
"""
    s = start_server({"m.yaml": y})
    r = s.request("POST", "/kid", body=b"x")
    assert r.status == 200, r.text
    assert r.text == "merged"
    assert s.request("POST", "/base", body=b"x").status == 404
    assert s.get("/kid").status == 404


def test_expect_merge_child_overrides_method_inherits_path(start_server):
    y = """
- key: base
  kind: AbstractBehavior
  expect:
    http: {method: GET, path: /res}
  actions:
    - reply_http: {status_code: 200, body: put-ok}

- key: kid
  kind: Behavior
  extend: base
  expect:
    http:
      method: PUT
"""
    s = start_server({"m.yaml": y})
    r = s.request("PUT", "/res", body=b"x")
    assert r.status == 200, r.text
    assert r.text == "put-ok"
    assert s.get("/res").status == 404


def test_expect_merge_child_adds_condition_keeps_http(start_server):
    y = """
- key: base
  kind: AbstractBehavior
  expect:
    http: {method: GET, path: /cond}
  actions:
    - reply_http: {status_code: 200, body: yes}

- key: kid
  kind: Behavior
  extend: base
  expect:
    condition: '{{ eq (.HTTPHeader.Get "X-K") "1" }}'
"""
    s = start_server({"m.yaml": y})
    assert s.get("/cond", headers={"X-K": "1"}).text == "yes"
    assert s.get("/cond", headers={"X-K": "2"}).status == 404
    assert s.get("/other", headers={"X-K": "1"}).status == 404


def test_values_in_conditions(start_server):
    y = """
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
    - reply_http: {status_code: 200, body: granted}

- key: prod-check
  kind: Behavior
  extend: configurable-check
  values:
    expected_token: prod-secret-123
"""
    s = start_server({"m.yaml": y})
    r = s.get("/secured", headers={"X-Token": "prod-secret-123"})
    assert r.status == 200, r.text
    assert r.text == "granted"
    assert s.get("/secured", headers={"X-Token": "default-token"}).status == 404
    assert s.get("/secured").status == 404


def test_behavior_can_extend_concrete_behavior(start_server):
    y = """
- key: parent
  kind: Behavior
  values:
    name: parent
  expect:
    http: {method: GET, path: /parent}
  actions:
    - reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: 'name={{.Values.name}}'

- key: child
  kind: Behavior
  extend: parent
  values:
    name: child
  expect:
    http:
      path: /child
"""
    s = start_server({"m.yaml": y})
    assert s.get("/parent").text == "name=parent"
    assert s.get("/child").text == "name=child"


def test_multi_level_inheritance_chain(start_server):
    # Behavior -> Behavior -> AbstractBehavior chain.
    y = """
- key: grand
  kind: AbstractBehavior
  values:
    a: g
    b: g
    c: g
  expect:
    http: {method: GET, path: /chain}
  actions:
    - reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: '{{.Values.a}}{{.Values.b}}{{.Values.c}}'

- key: mid
  kind: Behavior
  extend: grand
  values:
    b: m
    c: m
  expect:
    http: {path: /mid}

- key: leaf
  kind: Behavior
  extend: mid
  values:
    c: l
  expect:
    http: {path: /leaf}
"""
    s = start_server({"m.yaml": y})
    assert s.get("/chain").status == 404
    assert s.get("/mid").text == "gmm"
    assert s.get("/leaf").text == "gml"


def test_missing_parent_loads_child_with_own_fields(start_server):
    y = """
- key: orphan
  kind: Behavior
  extend: does-not-exist
  values:
    v: own
  expect:
    http: {method: GET, path: /orphan}
  actions:
    - reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: 'v={{.Values.v}}'
"""
    s = start_server({"m.yaml": y})
    r = s.get("/orphan")
    assert r.status == 200, r.text
    assert r.text == "v=own"


def test_inherited_plus_child_reply_http_is_rejected(start_server):
    y = """
- key: base
  kind: AbstractBehavior
  expect:
    http: {method: GET, path: /dup}
  actions:
    - reply_http: {status_code: 200, body: parent}

- key: kid
  kind: Behavior
  extend: base
  actions:
    - reply_http: {status_code: 201, body: child}

- key: ok
  kind: Behavior
  expect:
    http: {method: GET, path: /ok}
  actions:
    - reply_http: {status_code: 200, body: fine}
"""
    s = start_server({"m.yaml": y}, require_ready=False)
    if _maybe_not_served(s, "/dup"):
        assert s.get("/ok").text == "fine"


# ---------------------------------------------------------------------------
# Action ordering (observed via redis list pushes; reply runs last)
# ---------------------------------------------------------------------------

LIST = """
- key: list
  kind: Behavior
  expect:
    http: {method: GET, path: /list}
  actions:
    - reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: '{{ redisDo "LRANGE" "seq" "0" "-1" }}'
"""


def test_actions_sorted_by_order_stable_with_negative_and_default(start_server):
    y = """
- key: run
  kind: Behavior
  expect:
    http: {method: GET, path: /run}
  actions:
    - order: 100
      reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: '{{ redisDo "LRANGE" "seq" "0" "-1" }}'
    - order: 2
      redis: ['{{ redisDo "RPUSH" "seq" "two" }}']
    - redis: ['{{ redisDo "RPUSH" "seq" "zeroA" }}']
    - order: -5
      redis: ['{{ redisDo "RPUSH" "seq" "minus5" }}']
    - order: 0
      redis: ['{{ redisDo "RPUSH" "seq" "zeroB" }}']
    - order: 1
      redis: ['{{ redisDo "RPUSH" "seq" "one" }}']
    - redis: ['{{ redisDo "RPUSH" "seq" "zeroC" }}']
"""
    s = start_server({"m.yaml": y + LIST})
    r = s.get("/run")
    assert r.status == 200, r.text
    assert r.text == "minus5;;zeroA;;zeroB;;zeroC;;one;;two"
    assert s.get("/list").text == "minus5;;zeroA;;zeroB;;zeroC;;one;;two"


def test_parent_actions_precede_child_actions_at_same_order(start_server):
    y = """
- key: base
  kind: AbstractBehavior
  expect:
    http: {method: GET, path: /inh}
  actions:
    - redis: ['{{ redisDo "RPUSH" "seq" "parent1" }}']
    - order: 10
      reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: '{{ redisDo "LRANGE" "seq" "0" "-1" }}'
    - redis: ['{{ redisDo "RPUSH" "seq" "parent2" }}']

- key: kid
  kind: Behavior
  extend: base
  actions:
    - redis: ['{{ redisDo "RPUSH" "seq" "child1" }}']
    - redis: ['{{ redisDo "RPUSH" "seq" "child2" }}']
"""
    s = start_server({"m.yaml": y})
    r = s.get("/inh")
    assert r.status == 200, r.text
    assert r.text == "parent1;;parent2;;child1;;child2"


def test_inherited_actions_included_in_sort(start_server):
    y = """
- key: base
  kind: AbstractBehavior
  expect:
    http: {method: GET, path: /inhsort}
  actions:
    - order: 0
      redis: ['{{ redisDo "RPUSH" "seq" "parent" }}']
    - order: 5
      reply_http:
        status_code: 200
        headers: {Content-Type: text/plain}
        body: '{{ redisDo "LRANGE" "seq" "0" "-1" }}'

- key: kid
  kind: Behavior
  extend: base
  actions:
    - order: -1000
      redis: ['{{ redisDo "RPUSH" "seq" "child-first" }}']
    - order: 3
      redis: ['{{ redisDo "RPUSH" "seq" "child-late" }}']
"""
    s = start_server({"m.yaml": y})
    r = s.get("/inhsort")
    assert r.status == 200, r.text
    assert r.text == "child-first;;parent;;child-late"


def test_spec_slow_api_sleep_runs_before_inherited_reply(start_server):
    y = """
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
"""
    s = start_server({"m.yaml": y})
    t0 = time.monotonic()
    r = s.get("/api")
    elapsed = time.monotonic() - t0
    assert r.status == 200, r.text
    assert json.loads(r.text) == {"result": "ok"}
    assert elapsed >= 0.48


def test_order_moves_sleep_before_reply(start_server):
    y = """
- key: ordered
  kind: Behavior
  expect:
    http: {method: GET, path: /ordered}
  actions:
    - order: 1
      reply_http:
        status_code: 200
        body: response
    - order: 0
      sleep:
        duration: 1s
"""
    s = start_server({"m.yaml": y})
    t0 = time.monotonic()
    r = s.get("/ordered")
    elapsed = time.monotonic() - t0
    assert r.status == 200
    assert r.text == "response"
    assert elapsed >= 0.95
