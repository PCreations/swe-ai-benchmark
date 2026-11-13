"""Acceptance tests: Template kind, AbstractBehavior, extend, values, action order."""
import json

import pytest


def _rejected(s, path):
    if s.proc.poll() is not None:
        return True
    try:
        status, _, body = s.request("GET", path)
    except OSError:
        return True
    return status == 404 and body == "not found"


def _files(*mocks):
    return {"mocks.yaml": json.dumps(list(mocks))}


def _reply(body, status=200):
    return {"reply_http": {"status_code": status, "body": body,
                           "headers": {"Content-Type": "text/plain"}}}


def _push(key, val, order=None):
    a = {"redis": ['{{ redisDo "RPUSH" "%s" "%s" }}' % (key, val)]}
    if order is not None:
        a["order"] = order
    return a


def _lrange_reply(key, order=None):
    a = _reply('{{ redisDo "LRANGE" "%s" 0 -1 }}' % key)
    if order is not None:
        a["order"] = order
    return a


SPEC_EXAMPLE = """
- key: http-request-template
  kind: Template
  template: '{ "http_path": "{{.HTTPPath}}" }'

- key: color-template
  kind: Template
  template: '{ "color": "{{.color}}" }'

- key: teapot
  kind: AbstractBehavior
  expect:
    http:
      method: GET
      path: /teapot
  actions:
    - reply_http:
        status_code: 418
        body: '{"request-info": {{ template "http-request-template" . }}, "teapot-info": {{ template "color-template" .Values }}}'

- key: purple-teapot
  kind: Behavior
  extend: teapot
  values:
    color: purple
"""


# ---------------------------------------------------------------------------
# Templates and inheritance
# ---------------------------------------------------------------------------

def test_template_and_inheritance_spec_example(hmock):
    s = hmock({"a.yaml": SPEC_EXAMPLE})
    status, _, body = s.request("GET", "/teapot")
    assert status == 418
    assert json.loads(body) == {
        "request-info": {"http_path": "/teapot"},
        "teapot-info": {"color": "purple"},
    }


def test_template_with_values_context(hmock):
    s = hmock({"a.yaml": """
    - key: greet
      kind: Template
      template: 'hello {{.name}}'
    - key: m
      kind: Behavior
      values:
        name: world
      expect:
        http: {method: GET, path: /greet}
      actions:
        - reply_http:
            status_code: 200
            body: '[{{ template "greet" .Values }}]'
            headers: {Content-Type: text/plain}
    """})
    assert s.request("GET", "/greet")[::2] == (200, "[hello world]")


def test_template_defined_in_other_file(hmock):
    s = hmock({
        "z_templates.yaml": """
        - key: shout
          kind: Template
          template: '{{ .HTTPPath | upper }}'
        """,
        "a_mock.yaml": """
        - key: m
          expect:
            http: {method: GET, path: /loud}
          actions:
            - reply_http:
                status_code: 200
                body: '{{ template "shout" . }}'
                headers: {Content-Type: text/plain}
        """,
    })
    assert s.request("GET", "/loud")[::2] == (200, "/LOUD")


def test_template_kind_never_matches(hmock):
    s = hmock({"a.yaml": """
    - key: t
      kind: Template
      template: 'x'
    - key: ping
      expect:
        http: {method: GET, path: /ping}
      actions:
        - reply_http: {status_code: 200, body: OK}
    """})
    assert s.request("GET", "/ping")[::2] == (200, "OK")
    assert s.request("GET", "/")[::2] == (404, "not found")


def test_abstract_behavior_never_matches(hmock):
    s = hmock({"a.yaml": """
    - key: base
      kind: AbstractBehavior
      expect:
        http: {method: GET, path: /abstract}
      actions:
        - reply_http: {status_code: 200, body: abstract}
    """})
    assert s.request("GET", "/abstract")[::2] == (404, "not found")


def test_extend_parent_defined_after_child_and_in_other_file(hmock):
    s = hmock({
        "a_child.yaml": """
        - key: child
          kind: Behavior
          extend: parent
          values:
            who: child
        """,
        "b_parent.yaml": """
        - key: parent
          kind: AbstractBehavior
          values:
            who: parent
          expect:
            http: {method: GET, path: /who}
          actions:
            - reply_http:
                status_code: 200
                body: '{{ .Values.who }}'
                headers: {Content-Type: text/plain}
        """,
    })
    assert s.request("GET", "/who")[::2] == (200, "child")


def test_values_merge_child_overrides_parent_keeps_others(hmock):
    s = hmock({"a.yaml": """
    - key: parent
      kind: AbstractBehavior
      values:
        a: pa
        b: pb
      expect:
        http: {method: GET, path: /vals}
      actions:
        - reply_http:
            status_code: 200
            body: '{{ .Values.a }}-{{ .Values.b }}-{{ .Values.c }}'
            headers: {Content-Type: text/plain}
    - key: child
      extend: parent
      values:
        b: cb
        c: cc
    """})
    assert s.request("GET", "/vals")[::2] == (200, "pa-cb-cc")


def test_expect_merge_child_overrides_method_inherits_path(hmock):
    s = hmock({"a.yaml": """
    - key: parent
      kind: AbstractBehavior
      expect:
        http: {method: GET, path: /merge}
      actions:
        - reply_http: {status_code: 200, body: merged, headers: {Content-Type: text/plain}}
    - key: child
      kind: Behavior
      extend: parent
      expect:
        http:
          method: POST
    """})
    assert s.request("POST", "/merge", body="x")[::2] == (200, "merged")
    assert s.request("GET", "/merge")[::2] == (404, "not found")


def test_expect_merge_child_overrides_path_inherits_method(hmock):
    s = hmock({"a.yaml": """
    - key: parent
      kind: AbstractBehavior
      expect:
        http: {method: PUT, path: /orig}
      actions:
        - reply_http: {status_code: 201, body: moved, headers: {Content-Type: text/plain}}
    - key: child
      extend: parent
      expect:
        http:
          path: /moved
    """})
    assert s.request("PUT", "/moved", body="x")[::2] == (201, "moved")
    assert s.request("GET", "/moved")[::2] == (404, "not found")
    assert s.request("PUT", "/orig", body="x")[::2] == (404, "not found")


def test_expect_merge_inherits_condition(hmock):
    s = hmock({"a.yaml": """
    - key: parent
      kind: AbstractBehavior
      expect:
        condition: '{{ .HTTPHeader.Get "X-K" | eq "yes" }}'
        http: {method: GET, path: /cond}
      actions:
        - reply_http: {status_code: 200, body: ok, headers: {Content-Type: text/plain}}
    - key: child
      extend: parent
      expect:
        http:
          path: /cond2
    """})
    assert s.request("GET", "/cond2", headers={"X-K": "yes"})[::2] == (200, "ok")
    assert s.request("GET", "/cond2", headers={"X-K": "no"})[::2] == (404, "not found")


def test_values_in_condition_spec_example(hmock):
    s = hmock({"a.yaml": """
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
        - reply_http: {status_code: 200, body: granted, headers: {Content-Type: text/plain}}

    - key: prod-check
      kind: Behavior
      extend: configurable-check
      values:
        expected_token: prod-secret-123
    """})
    assert s.request("GET", "/secured", headers={"X-Token": "prod-secret-123"})[::2] == (200, "granted")
    assert s.request("GET", "/secured", headers={"X-Token": "default-token"})[::2] == (404, "not found")


def test_extend_concrete_behavior(hmock):
    s = hmock({"a.yaml": """
    - key: parent
      kind: Behavior
      values:
        msg: from-parent
      expect:
        http: {method: GET, path: /parent}
      actions:
        - reply_http:
            status_code: 200
            body: '{{ .Values.msg }}'
            headers: {Content-Type: text/plain}
    - key: child
      kind: Behavior
      extend: parent
      values:
        msg: from-child
      expect:
        http:
          path: /child
    """})
    assert s.request("GET", "/parent")[::2] == (200, "from-parent")
    assert s.request("GET", "/child")[::2] == (200, "from-child")


def test_multi_level_extend(hmock):
    s = hmock({"a.yaml": """
    - key: grandchild
      extend: child
      values:
        c: g
    - key: child
      kind: Behavior
      extend: root
      values:
        b: c
        c: c
      expect:
        http: {path: /multi}
    - key: root
      kind: AbstractBehavior
      values:
        a: r
        b: r
        c: r
      expect:
        http: {method: GET, path: /root}
      actions:
        - reply_http:
            status_code: 200
            body: '{{ .Values.a }}{{ .Values.b }}{{ .Values.c }}'
            headers: {Content-Type: text/plain}
    """})
    # first loaded matching behavior wins: grandchild is defined first
    assert s.request("GET", "/multi")[::2] == (200, "rcg")
    assert s.request("GET", "/root")[::2] == (404, "not found")


def test_missing_parent_skips_extension(hmock):
    s = hmock({"a.yaml": """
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
            body: '{{ .Values.v }}'
            headers: {Content-Type: text/plain}
    """})
    assert s.request("GET", "/orphan")[::2] == (200, "own")


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

def test_values_in_plain_behavior_body_and_headers(hmock):
    s = hmock({"a.yaml": """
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
            headers:
              X-Color: '{{ .Values.color | upper }}'
    """})
    status, headers, body = s.request("GET", "/item")
    assert status == 200
    assert json.loads(body) == {"color": "blue", "size": "large", "count": 42}
    assert headers["x-color"] == "BLUE"


def test_values_in_redis_action(hmock):
    s = hmock(_files({
        "key": "v",
        "values": {"item": "fromvalues"},
        "expect": {"http": {"method": "GET", "path": "/rv"}},
        "actions": [
            {"redis": ['{{ redisDo "RPUSH" "rv" .Values.item }}']},
            _lrange_reply("rv"),
        ],
    }))
    assert s.request("GET", "/rv")[::2] == (200, "fromvalues")


# ---------------------------------------------------------------------------
# Action ordering
# ---------------------------------------------------------------------------

def test_actions_sorted_by_order(hmock):
    s = hmock(_files({
        "key": "o",
        "expect": {"http": {"method": "GET", "path": "/order"}},
        "actions": [
            _lrange_reply("ol", order=100),
            _push("ol", "c", order=5),
            _push("ol", "a", order=-3),
            _push("ol", "b"),
        ],
    }))
    assert s.request("GET", "/order")[::2] == (200, "a;;b;;c")


def test_actions_equal_order_is_stable(hmock):
    s = hmock(_files({
        "key": "o",
        "expect": {"http": {"method": "GET", "path": "/stable"}},
        "actions": [
            _push("sl", "x1", order=1),
            _push("sl", "z0"),
            _push("sl", "x2", order=1),
            _push("sl", "y0", order=0),
            _lrange_reply("sl", order=2),
            _push("sl", "x3", order=1),
        ],
    }))
    assert s.request("GET", "/stable")[::2] == (200, "z0;;y0;;x1;;x2;;x3")


def test_reply_with_default_order_before_higher_order_action(hmock):
    s = hmock(_files(
        {
            "key": "early",
            "expect": {"http": {"method": "GET", "path": "/early"}},
            "actions": [
                _push("el", "late", order=1),
                _lrange_reply("el"),
            ],
        },
        {
            "key": "check",
            "expect": {"http": {"method": "GET", "path": "/check"}},
            "actions": [_lrange_reply("el")],
        },
    ))
    # reply (order 0) renders before the push (order 1) runs
    assert s.request("GET", "/early")[::2] == (200, "")
    assert s.request("GET", "/check")[::2] == (200, "late")


def test_parent_actions_precede_child_actions(hmock):
    s = hmock(_files(
        {
            "key": "parent",
            "kind": "AbstractBehavior",
            "expect": {"http": {"method": "GET", "path": "/pc"}},
            "actions": [_push("pc", "p1"), _push("pc", "p2")],
        },
        {
            "key": "child",
            "extend": "parent",
            "actions": [_push("pc", "c1"), _lrange_reply("pc")],
        },
    ))
    assert s.request("GET", "/pc")[::2] == (200, "p1;;p2;;c1")


def test_inherited_actions_included_in_sort(hmock):
    s = hmock(_files(
        {
            "key": "base-api",
            "kind": "AbstractBehavior",
            "expect": {"http": {"method": "GET", "path": "/api"}},
            "actions": [
                {"order": 0, "reply_http": {
                    "status_code": 200,
                    "body": '{"result": "ok", "log": "{{ redisDo "LRANGE" "api" 0 -1 }}"}'}},
            ],
        },
        {
            "key": "slow-api",
            "kind": "Behavior",
            "extend": "base-api",
            "actions": [
                {"order": -1000, "sleep": {"duration": "10ms"}},
                _push("api", "pre", order=-1000),
            ],
        },
    ))
    status, _, body = s.request("GET", "/api")
    assert status == 200
    assert json.loads(body) == {"result": "ok", "log": "pre"}


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

GOOD = {
    "key": "good",
    "expect": {"http": {"method": "GET", "path": "/good"}},
    "actions": [_reply("good")],
}


def test_good_mock_loads_alongside_valid_kinds(hmock):
    s = hmock(_files(
        GOOD,
        {"key": "t", "kind": "Template", "template": "x"},
        {"key": "ab", "kind": "AbstractBehavior", "values": {"a": 1}},
    ))
    assert s.request("GET", "/good")[::2] == (200, "good")


@pytest.mark.parametrize("bad", [
    {"key": "x", "kind": "Unknown", "expect": {"http": {"method": "GET", "path": "/x"}},
     "actions": [_reply("x")]},
    {"key": "x", "kind": "behavior", "expect": {"http": {"method": "GET", "path": "/x"}},
     "actions": [_reply("x")]},
    {"key": "t", "kind": "Template", "template": "x",
     "expect": {"http": {"method": "GET", "path": "/x"}}},
    {"key": "t", "kind": "Template", "template": "x", "actions": [_reply("x")]},
    {"key": "t", "kind": "Template", "template": "x", "values": {"a": "b"}},
    {"key": "t", "kind": "Template", "template": "x", "extend": "good"},
    {"kind": "Template", "template": "x"},
    {"key": "", "kind": "Template", "template": "x"},
    {"key": "x", "kind": "Behavior", "template": "x",
     "expect": {"http": {"method": "GET", "path": "/x"}}, "actions": [_reply("x")]},
    {"key": "x", "kind": "AbstractBehavior", "template": "x"},
    {"key": "x", "kind": "AbstractBehavior", "extend": "good"},
    {"kind": "AbstractBehavior", "expect": {"http": {"method": "GET", "path": "/x"}}},
    {"key": "", "kind": "AbstractBehavior"},
], ids=[
    "unknown-kind", "lowercase-kind", "template-expect", "template-actions",
    "template-values", "template-extend", "template-no-key", "template-empty-key",
    "behavior-template", "abstract-template", "abstract-extend", "abstract-no-key",
    "abstract-empty-key",
])
def test_invalid_definitions_rejected(hmock, bad):
    s = hmock(_files(GOOD, bad), expect_up=False)
    assert _rejected(s, "/good")
