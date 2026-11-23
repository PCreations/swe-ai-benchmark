"""Acceptance tests for checkpoint 4: kinds (Behavior / Template /
AbstractBehavior), ``extend`` inheritance, ``values`` and action ``order``.

Mocks are written as JSON (a subset of YAML) to avoid quoting problems.
Action ordering is observed via the embedded Redis backend: actions run in
order and the reply body is rendered when the reply action runs.
"""
import json
import textwrap
import time

import pytest


def _mocks(*items):
    return json.dumps(list(items), indent=2) + "\n"


def _reply(body, status=200, order=None):
    a = {"reply_http": {"status_code": status,
                        "headers": {"Content-Type": "text/plain"},
                        "body": body}}
    if order is not None:
        a["order"] = order
    return a


def _push(value, order=None):
    a = {"redis": ['{{ redisDo "RPUSH" "seq" "%s" }}' % value]}
    if order is not None:
        a["order"] = order
    return a


SEQ = '{{ redisDo "LRANGE" "seq" "0" "-1" }}'


def _http(method, path, condition=None):
    e = {"http": {"method": method, "path": path}}
    if condition is not None:
        e["condition"] = condition
    return e


def _get(srv, path, headers=None):
    return srv.request("GET", path, headers=headers)


VALID = _mocks({"key": "valid", "kind": "Behavior", "expect": _http("GET", "/valid"),
                "actions": [_reply("ok")]})


# --------------------------------------------------------------------------
# Template
# --------------------------------------------------------------------------

def test_template_used_with_values(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "color-template", "kind": "Template",
         "template": '{ "color": "{{.color}}" }'},
        {"key": "b", "kind": "Behavior", "values": {"color": "blue"},
         "expect": _http("GET", "/c"),
         "actions": [_reply('{{ template "color-template" .Values }}')]},
    )})
    r = _get(srv, "/c")
    assert r.status == 200, srv.logs()
    assert json.loads(r.text) == {"color": "blue"}


def test_template_with_request_context(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "path-tpl", "kind": "Template", "template": "path={{.HTTPPath}}"},
        {"key": "b", "kind": "Behavior", "expect": _http("GET", "/ctx"),
         "actions": [_reply('[{{ template "path-tpl" . }}]')]},
    )})
    r = _get(srv, "/ctx")
    assert r.status == 200, srv.logs()
    assert r.text == "[path=/ctx]"


def test_template_defined_in_other_file(hmock):
    srv = hmock({
        "a.yaml": _mocks({"key": "b", "kind": "Behavior", "values": {"n": "x"},
                          "expect": _http("GET", "/t"),
                          "actions": [_reply('{{ template "zz-tpl" .Values }}')]}),
        "z.yaml": _mocks({"key": "zz-tpl", "kind": "Template", "template": "n={{.n}}"}),
    })
    r = _get(srv, "/t")
    assert r.status == 200, srv.logs()
    assert r.text == "n=x"


def test_template_in_condition(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "is-true", "kind": "Template", "template": "true"},
        {"key": "b", "kind": "Behavior",
         "expect": _http("GET", "/tc", condition='{{ template "is-true" . }}'),
         "actions": [_reply("matched")]},
    )})
    r = _get(srv, "/tc")
    assert r.status == 200, srv.logs()
    assert r.text == "matched"


def test_template_is_not_a_behavior(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "tpl", "kind": "Template", "template": "hello"},
    ) + ""})
    assert _get(srv, "/").status == 404
    assert _get(srv, "/tpl").status == 404


# --------------------------------------------------------------------------
# AbstractBehavior / extend
# --------------------------------------------------------------------------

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

- key: purple-teapot
  kind: Behavior
  extend: teapot
  values:
    color: purple
"""


def test_spec_teapot_example(hmock):
    srv = hmock({"m.yaml": TEAPOT})
    r = _get(srv, "/teapot")
    assert r.status == 418, srv.logs()
    assert json.loads(r.text) == {
        "request-info": {"http_path": "/teapot"},
        "teapot-info": {"color": "purple"},
    }


def test_abstract_behavior_never_matches(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "abs", "kind": "AbstractBehavior", "expect": _http("GET", "/abs"),
         "actions": [_reply("abstract", status=200)]},
    )})
    r = _get(srv, "/abs")
    assert r.status == 404
    assert r.body == b"not found"


def test_abstract_parent_path_not_served_when_child_overrides_path(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "abs", "kind": "AbstractBehavior", "expect": _http("GET", "/parent"),
         "actions": [_reply("from-parent")]},
        {"key": "child", "kind": "Behavior", "extend": "abs",
         "expect": {"http": {"path": "/child"}}},
    )})
    r = _get(srv, "/child")
    assert r.status == 200, srv.logs()
    assert r.text == "from-parent"
    assert _get(srv, "/parent").status == 404


def test_expect_merged_recursively_inherits_method(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "abs", "kind": "AbstractBehavior", "expect": _http("POST", "/p"),
         "actions": [_reply("ok")]},
        {"key": "child", "kind": "Behavior", "extend": "abs",
         "expect": {"http": {"path": "/q"}}},
    )})
    assert srv.request("POST", "/q", body=b"").status == 200, srv.logs()
    assert _get(srv, "/q").status == 404


def test_child_overrides_method_keeps_path(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "abs", "kind": "AbstractBehavior", "expect": _http("POST", "/m"),
         "actions": [_reply("ok")]},
        {"key": "child", "kind": "Behavior", "extend": "abs",
         "expect": {"http": {"method": "GET"}}},
    )})
    assert _get(srv, "/m").status == 200, srv.logs()
    assert srv.request("POST", "/m", body=b"").status == 404


def test_condition_inherited_from_parent(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "abs", "kind": "AbstractBehavior",
         "expect": _http("GET", "/cond", condition='{{ .HTTPHeader.Get "X-A" | eq "yes" }}'),
         "actions": [_reply("ok")]},
        {"key": "child", "kind": "Behavior", "extend": "abs"},
    )})
    assert _get(srv, "/cond", {"X-A": "yes"}).status == 200, srv.logs()
    assert _get(srv, "/cond", {"X-A": "no"}).status == 404


def test_values_merge_child_overrides_parent(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "abs", "kind": "AbstractBehavior",
         "values": {"a": "pa", "b": "pb"},
         "expect": _http("GET", "/v"),
         "actions": [_reply("{{.Values.a}}-{{.Values.b}}-{{.Values.c}}")]},
        {"key": "child", "kind": "Behavior", "extend": "abs",
         "values": {"b": "cb", "c": "cc"}},
    )})
    r = _get(srv, "/v")
    assert r.status == 200, srv.logs()
    assert r.text == "pa-cb-cc"


def test_parent_defined_after_child(hmock):
    srv = hmock({
        "a.yaml": _mocks({"key": "child", "kind": "Behavior", "extend": "zparent",
                          "values": {"x": "1"}}),
        "z.yaml": _mocks({"key": "zparent", "kind": "AbstractBehavior",
                          "expect": _http("GET", "/late"),
                          "actions": [_reply("x={{.Values.x}}")]}),
    })
    r = _get(srv, "/late")
    assert r.status == 200, srv.logs()
    assert r.text == "x=1"


def test_parent_later_in_same_file(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "child", "kind": "Behavior", "extend": "parent", "values": {"x": "2"}},
        {"key": "parent", "kind": "AbstractBehavior", "expect": _http("GET", "/same"),
         "actions": [_reply("x={{.Values.x}}")]},
    )})
    r = _get(srv, "/same")
    assert r.status == 200, srv.logs()
    assert r.text == "x=2"


def test_behavior_extends_behavior(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "base", "kind": "Behavior", "values": {"who": "base"},
         "expect": _http("GET", "/base"),
         "actions": [_reply("who={{.Values.who}}")]},
        {"key": "derived", "kind": "Behavior", "extend": "base",
         "values": {"who": "derived"},
         "expect": {"http": {"path": "/derived"}}},
    )})
    r1 = _get(srv, "/base")
    assert r1.status == 200, srv.logs()
    assert r1.text == "who=base"
    r2 = _get(srv, "/derived")
    assert r2.status == 200, srv.logs()
    assert r2.text == "who=derived"


def test_multi_level_inheritance(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "grand", "kind": "AbstractBehavior",
         "values": {"a": "g", "b": "g", "c": "g"},
         "expect": _http("GET", "/ml"),
         "actions": [_reply("{{.Values.a}}{{.Values.b}}{{.Values.c}}")]},
        {"key": "mid", "kind": "Behavior", "extend": "grand",
         "values": {"b": "m", "c": "m"},
         "expect": {"http": {"path": "/mid"}}},
        {"key": "leaf", "kind": "Behavior", "extend": "mid",
         "values": {"c": "l"},
         "expect": {"http": {"path": "/leaf"}}},
    )})
    r = _get(srv, "/leaf")
    assert r.status == 200, srv.logs()
    assert r.text == "gml"
    r = _get(srv, "/mid")
    assert r.status == 200, srv.logs()
    assert r.text == "gmm"


def test_missing_parent_child_loaded_with_own_fields(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "orphan", "kind": "Behavior", "extend": "does-not-exist",
         "values": {"v": "own"},
         "expect": _http("GET", "/orphan"),
         "actions": [_reply("v={{.Values.v}}")]},
    )})
    r = _get(srv, "/orphan")
    assert r.status == 200, srv.logs()
    assert r.text == "v=own"


def test_spec_values_in_conditions_example(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "configurable-check", "kind": "AbstractBehavior",
         "values": {"expected_token": "default-token"},
         "expect": _http("GET", "/secured",
                         condition='{{.HTTPHeader.Get "X-Token" | eq .Values.expected_token}}'),
         "actions": [_reply("granted")]},
        {"key": "prod-check", "kind": "Behavior", "extend": "configurable-check",
         "values": {"expected_token": "prod-secret-123"}},
    )})
    r = _get(srv, "/secured", {"X-Token": "prod-secret-123"})
    assert r.status == 200, srv.logs()
    assert r.text == "granted"
    assert _get(srv, "/secured", {"X-Token": "default-token"}).status == 404


# --------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------

def test_values_in_reply_body(hmock):
    srv = hmock({"m.yaml": """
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
        """})
    r = _get(srv, "/item")
    assert r.status == 200, srv.logs()
    assert json.loads(r.text) == {"color": "blue", "size": "large", "count": 42}


def test_values_in_reply_headers(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "h", "kind": "Behavior", "values": {"hv": "from-values"},
         "expect": _http("GET", "/hv"),
         "actions": [{"reply_http": {"status_code": 200,
                                     "headers": {"X-V": "{{.Values.hv}}"},
                                     "body": "ok"}}]},
    )})
    r = _get(srv, "/hv")
    assert r.status == 200, srv.logs()
    assert r.headers.get("X-V") == "from-values"


def test_values_in_condition_without_inheritance(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "c", "kind": "Behavior", "values": {"tok": "abc"},
         "expect": _http("GET", "/vc", condition='{{ .HTTPHeader.Get "X-T" | eq .Values.tok }}'),
         "actions": [_reply("yes")]},
    )})
    assert _get(srv, "/vc", {"X-T": "abc"}).status == 200, srv.logs()
    assert _get(srv, "/vc", {"X-T": "xyz"}).status == 404


def test_kind_omitted_still_behavior(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "nokind", "values": {"a": "1"}, "expect": _http("GET", "/nk"),
         "actions": [_reply("a={{.Values.a}}")]},
    )})
    r = _get(srv, "/nk")
    assert r.status == 200, srv.logs()
    assert r.text == "a=1"


# --------------------------------------------------------------------------
# Action ordering
# --------------------------------------------------------------------------

def test_order_sorts_actions_ascending(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "o", "kind": "Behavior", "expect": _http("GET", "/o"),
         "actions": [_reply(SEQ, order=10), _push("c", order=5),
                     _push("a", order=-3), _push("b", order=0)]},
    )})
    r = _get(srv, "/o")
    assert r.status == 200, srv.logs()
    assert r.text == "a;;b;;c"


def test_order_default_zero_and_stable(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "o", "kind": "Behavior", "expect": _http("GET", "/o"),
         "actions": [_push("x"), _push("y", order=0), _push("z"),
                     _reply(SEQ, order=1), _push("w", order=-1)]},
    )})
    r = _get(srv, "/o")
    assert r.status == 200, srv.logs()
    assert r.text == "w;;x;;y;;z"


def test_reply_before_redis_when_ordered_first(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "o", "kind": "Behavior", "expect": _http("GET", "/o"),
         "actions": [_push("late", order=1), _reply(SEQ, order=0)]},
    )})
    r = _get(srv, "/o")
    assert r.status == 200, srv.logs()
    assert r.text == ""
    r = _get(srv, "/o")
    assert r.text == "late"


def test_inherited_actions_precede_child_actions(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "p", "kind": "AbstractBehavior", "expect": _http("GET", "/inh"),
         "actions": [_push("parent"), _reply(SEQ, order=100)]},
        {"key": "c", "kind": "Behavior", "extend": "p",
         "actions": [_push("child")]},
    )})
    r = _get(srv, "/inh")
    assert r.status == 200, srv.logs()
    assert r.text == "parent;;child"


def test_inherited_actions_included_in_sort(hmock):
    srv = hmock({"m.yaml": _mocks(
        {"key": "p", "kind": "AbstractBehavior", "expect": _http("GET", "/srt"),
         "actions": [_push("parent", order=5), _reply(SEQ, order=100)]},
        {"key": "c", "kind": "Behavior", "extend": "p",
         "actions": [_push("child-first", order=-1000), _push("child-mid", order=6)]},
    )})
    r = _get(srv, "/srt")
    assert r.status == 200, srv.logs()
    assert r.text == "child-first;;parent;;child-mid"


def test_spec_slow_api_example(hmock):
    srv = hmock({"m.yaml": """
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
        """})
    start = time.monotonic()
    r = _get(srv, "/api")
    elapsed = time.monotonic() - start
    assert r.status == 200, srv.logs()
    assert json.loads(r.text) == {"result": "ok"}
    assert elapsed >= 0.5


# --------------------------------------------------------------------------
# Validation (invalid mocks abort startup, as in earlier checkpoints)
# --------------------------------------------------------------------------

INVALID = {
    "unknown-kind": _mocks(
        {"key": "x", "kind": "Mock", "expect": _http("GET", "/x"),
         "actions": [_reply("x")]}),
    "template-with-expect": _mocks(
        {"key": "t", "kind": "Template", "template": "hi",
         "expect": _http("GET", "/t")}),
    "template-with-actions": _mocks(
        {"key": "t", "kind": "Template", "template": "hi",
         "actions": [_reply("x")]}),
    "template-with-values": _mocks(
        {"key": "t", "kind": "Template", "template": "hi", "values": {"a": "b"}}),
    "template-with-extend": _mocks(
        {"key": "t", "kind": "Template", "template": "hi", "extend": "valid"}),
    "template-missing-key": _mocks(
        {"kind": "Template", "template": "hi"}),
    "template-empty-key": _mocks(
        {"key": "", "kind": "Template", "template": "hi"}),
    "behavior-with-template": _mocks(
        {"key": "b", "kind": "Behavior", "template": "hi",
         "expect": _http("GET", "/b"), "actions": [_reply("x")]}),
    "abstract-with-template": _mocks(
        {"key": "a", "kind": "AbstractBehavior", "template": "hi",
         "expect": _http("GET", "/a"), "actions": [_reply("x")]}),
    "abstract-missing-key": _mocks(
        {"kind": "AbstractBehavior",
         "expect": _http("GET", "/a"), "actions": [_reply("x")]}),
    "two-replies-with-order": _mocks(
        {"key": "b", "kind": "Behavior", "expect": _http("GET", "/b"),
         "actions": [_reply("x", order=1), _reply("y", order=2)]}),
}


@pytest.mark.parametrize("case", sorted(INVALID))
def test_invalid_mock_aborts_startup(hmock, case):
    ok = hmock({"valid.yaml": VALID})
    assert _get(ok, "/valid").status == 200

    srv = hmock({"valid.yaml": VALID, "m.yaml": INVALID[case]}, start=False)
    srv.start(expect_ready=False)
    started = srv.wait_ready_or_exit()
    assert not started, "Expected startup failure but server kept running"
    assert srv.proc.returncode != 0
    assert srv.json_logs(), srv.logs()
