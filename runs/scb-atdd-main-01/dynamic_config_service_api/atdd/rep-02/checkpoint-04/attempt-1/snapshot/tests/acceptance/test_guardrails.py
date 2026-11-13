"""Checkpoint 4: organization-level guardrails (policy bundles, bindings, enforcement).

All tests share one server, so every binding selector includes a unique
``tenant`` value derived from the test name; this keeps bindings created by one
test from ever matching configs used by another test.
"""
import json

import pytest

TLS_REGO = """package guardrails

prod_target {
  input.target.scope.env == "prod"
}

deny[v] {
  prod_target
  not input.target.resolved_config.db.tls
  v := {
    "id": "db_tls_required",
    "message": "prod must set db.tls=true",
    "path": "/db/tls",
    "target": input.target.name,
    "evidence": {"actual": false, "expected": true}
  }
}

warn[v] {
  input.target.resolved_config.db.pool < 4
  v := {
    "id": "db_pool_low",
    "message": "db.pool < 4 in prod",
    "path": "/db/pool",
    "target": input.target.name
  }
}
"""

EMPTY_REGO = """package guardrails

deny[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}

warn[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}
"""

ALWAYS_DENY_REGO = """package guardrails

deny[v] {
  v := {"id": "always_deny", "message": "always denied", "path": "", "target": input.target.name}
}

warn[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}
"""

MULTI_WARN_REGO = """package guardrails

deny[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}

warn[v] {
  input.target.resolved_config.b == 1
  v := {"id": "zeta_rule", "message": "b is one", "path": "/b", "target": input.target.name}
}

warn[v] {
  input.target.resolved_config.a == 1
  v := {"id": "alpha_rule", "message": "a is one", "path": "/a", "target": input.target.name}
}
"""

DATA_REGO = """package guardrails

deny[v] {
  input.target.resolved_config.db.pool > data.constants.max_pool
  v := {"id": "pool_too_big", "message": "pool too big", "path": "/db/pool", "target": input.target.name}
}

warn[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}
"""


def graph_rego(peer):
    return """package guardrails

deny[v] {
  input.graph.by_name["%s"]
  v := {"id": "peer_present", "message": "peer config present", "path": "", "target": input.target.name}
}

warn[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}
""" % peer


# ----------------------------------------------------------------- helpers


def assert_error(resp, status, code=None):
    assert resp.status == status, resp
    assert resp.json is not None, resp
    err = resp.json.get("error")
    assert isinstance(err, dict), resp
    assert isinstance(err.get("code"), str)
    assert isinstance(err.get("message"), str)
    if code is not None:
        if isinstance(code, (tuple, list)):
            assert err["code"] in code, resp
        else:
            assert err["code"] == code, resp
    return err


def create_bundle(c, name, modules, data=None, metadata=None):
    body = {"rego_modules": modules}
    if data is not None:
        body["data"] = data
    if metadata is not None:
        body["metadata"] = metadata
    return c.post("/v1/policies/bundles/%s/versions" % name, body)


def make_bundle(c, name, rego, data=None):
    r = create_bundle(c, name, {"main.rego": rego}, data=data)
    assert r.status == 201, r
    return r.json["version"]


def create_binding(c, bundle, version, selector, graph_keys=None, priority=None):
    body = {"bundle": {"name": bundle, "version": version}, "selector": selector}
    if graph_keys is not None:
        body["graph_keys"] = graph_keys
    if priority is not None:
        body["priority"] = priority
    return c.post("/v1/policies/bindings", body)


def bind(c, bundle, version, selector, graph_keys=None, priority=100):
    r = create_binding(c, bundle, version, selector, graph_keys, priority)
    assert r.status == 201, r
    return r.json


def stack(c, name, scope):
    return c.post("/v1/policies/stack", {"name": name, "scope": scope})


def stack_list(resp_json):
    if isinstance(resp_json, list):
        return resp_json
    return resp_json["policy_stack"]


def evaluate(c, name, scope, **extra):
    body = {"name": name, "scope": scope}
    body.update(extra)
    return c.post("/v1/policies/evaluate", body)


def get_proposal(c, pid):
    return c.post("/v1/proposals/%s:get" % pid, {})


def list_proposals(c, name, scope):
    return c.post("/v1/configs/%s/proposals:list" % name, {"scope": scope})


def proposals_of(resp_json):
    if isinstance(resp_json, list):
        return resp_json
    return resp_json["proposals"]


def setup_active(c, name, scope, config):
    r = c.create_draft(name, scope, config)
    assert r.status == 201, r
    m = c.publish(name, r.json["version"], scope)
    assert m.status == 200, m
    return r.json["version"]


def check_sorted_keys(raw):
    def hook(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), keys
        return dict(pairs)

    return json.loads(raw.decode("utf-8"), object_pairs_hook=hook)


def assert_result_shape(result):
    assert isinstance(result, dict), result
    assert isinstance(result["policy_stack"], list)
    assert isinstance(result["violations"], list)
    tally = result["tally"]
    errors = sum(1 for v in result["violations"] if v["severity"] == "error")
    warns = sum(1 for v in result["violations"] if v["severity"] == "warn")
    assert tally["errors"] == errors
    assert tally["warnings"] == warns


@pytest.fixture
def tenant(uniq):
    return uniq("tenant")


@pytest.fixture
def scope(tenant):
    return {"env": "prod", "tenant": tenant}


# ----------------------------------------------------------------- bundles


def test_create_bundle_versions_increment(c, uniq):
    b = uniq("bundle")
    r = create_bundle(c, b, {"main.rego": TLS_REGO}, data={"constants": {"x": 1}},
                      metadata={"version_label": "2025-09-12"})
    assert r.status == 201, r
    assert r.json["bundle_name"] == b
    assert r.json["version"] == 1
    r2 = create_bundle(c, b, {"main.rego": TLS_REGO})
    assert r2.status == 201, r2
    assert r2.json == {"bundle_name": b, "version": 2} or r2.json["version"] == 2
    assert r2.raw.endswith(b"\n")
    assert r2.header("Content-Type").startswith("application/json")


def test_bundle_versions_are_per_bundle(c, uniq):
    assert make_bundle(c, uniq("a"), EMPTY_REGO) == 1
    assert make_bundle(c, uniq("b"), EMPTY_REGO) == 1


def test_get_bundle_version_returns_stored_content(c, uniq):
    b = uniq("bundle")
    data = {"constants": {"prod_requires_tls": True}}
    meta = {"version_label": "2025-09-12"}
    r = create_bundle(c, b, {"main.rego": TLS_REGO}, data=data, metadata=meta)
    assert r.status == 201, r
    g = c.post("/v1/policies/bundles/%s/versions/1:get" % b, {})
    assert g.status == 200, g
    assert g.json["rego_modules"] == {"main.rego": TLS_REGO}
    assert g.json["data"] == data
    assert g.json["metadata"] == meta
    check_sorted_keys(g.raw)


def test_list_bundle_versions_ascending(c, uniq):
    b = uniq("bundle")
    for label in ("one", "two", "three"):
        r = create_bundle(c, b, {"main.rego": EMPTY_REGO}, metadata={"version_label": label})
        assert r.status == 201, r
    r = c.post("/v1/policies/bundles/%s/versions:list" % b, {})
    assert r.status == 200, r
    versions = r.json if isinstance(r.json, list) else r.json["versions"]
    assert [v["version"] for v in versions] == [1, 2, 3]


def test_get_missing_bundle_version(c, uniq):
    b = uniq("bundle")
    assert_error(c.post("/v1/policies/bundles/%s/versions/1:get" % b, {}), 404,
                 "policy_not_found")
    make_bundle(c, b, EMPTY_REGO)
    assert_error(c.post("/v1/policies/bundles/%s/versions/2:get" % b, {}), 404,
                 "policy_not_found")


def test_list_missing_bundle(c, uniq):
    assert_error(c.post("/v1/policies/bundles/%s/versions:list" % uniq("nope"), {}), 404,
                 "policy_not_found")


def test_bundle_unparseable_rego(c, uniq):
    r = create_bundle(c, uniq("bundle"), {"main.rego": "package guardrails\n deny[v] {{{ ((("})
    assert_error(r, 422, "policy_invalid")


def test_bundle_missing_entrypoints(c, uniq):
    rego = 'package other\n\nallow { true }\n'
    assert_error(create_bundle(c, uniq("bundle"), {"main.rego": rego}), 422, "policy_invalid")


def test_bundle_missing_warn_entrypoint(c, uniq):
    rego = ('package guardrails\n\ndeny[v] {\n  false\n'
            '  v := {"id": "x", "message": "x", "path": "", "target": "x"}\n}\n')
    assert_error(create_bundle(c, uniq("bundle"), {"main.rego": rego}), 422, "policy_invalid")


def test_invalid_bundle_does_not_consume_version(c, uniq):
    b = uniq("bundle")
    assert_error(create_bundle(c, b, {"main.rego": "garbage ((("}), 422, "policy_invalid")
    assert make_bundle(c, b, EMPTY_REGO) == 1


def test_bundle_too_large(c, uniq):
    big = TLS_REGO + "\n# " + ("x" * (1024 * 1024 + 10)) + "\n"
    r = create_bundle(c, uniq("bundle"), {"main.rego": big})
    assert_error(r, 413, "too_large")


# ---------------------------------------------------------------- bindings


def test_create_binding_defaults(c, uniq, tenant):
    b = uniq("bundle")
    make_bundle(c, b, EMPTY_REGO)
    r = create_binding(c, b, 1, {"env": "prod", "tenant": tenant}, priority=100)
    assert r.status == 201, r
    assert "binding_id" in r.json
    assert r.json["bundle"] == {"name": b, "version": 1}
    assert r.json["selector"] == {"env": "prod", "tenant": tenant}
    assert r.json["graph_keys"] == ["env", "tenant"]
    assert r.json["priority"] == 100


def test_create_binding_explicit_graph_keys(c, uniq, tenant):
    b = uniq("bundle")
    make_bundle(c, b, EMPTY_REGO)
    r = create_binding(c, b, 1, {"tenant": tenant}, graph_keys=["tenant"], priority=5)
    assert r.status == 201, r
    assert r.json["graph_keys"] == ["tenant"]
    assert r.json["priority"] == 5


def test_binding_distinct_ids(c, uniq, tenant):
    b = uniq("bundle")
    make_bundle(c, b, EMPTY_REGO)
    r1 = bind(c, b, 1, {"tenant": tenant}, priority=1)
    r2 = bind(c, b, 1, {"tenant": tenant}, priority=2)
    assert r1["binding_id"] != r2["binding_id"]


def test_binding_missing_bundle(c, uniq, tenant):
    r = create_binding(c, uniq("nope"), 1, {"tenant": tenant}, priority=1)
    assert_error(r, 404, "policy_not_found")


def test_binding_missing_bundle_version(c, uniq, tenant):
    b = uniq("bundle")
    make_bundle(c, b, EMPTY_REGO)
    assert_error(create_binding(c, b, 2, {"tenant": tenant}, priority=1), 404,
                 "policy_not_found")


@pytest.mark.parametrize("selector", [{}, None, [], "env=prod", {"env": ["prod"]}])
def test_binding_invalid_selector(c, uniq, selector):
    b = uniq("bundle")
    make_bundle(c, b, EMPTY_REGO)
    body = {"bundle": {"name": b, "version": 1}, "priority": 1}
    if selector is not None:
        body["selector"] = selector
    assert_error(c.post("/v1/policies/bindings", body), 400, "invalid_input")


def test_binding_duplicate_conflict(c, uniq, tenant):
    b = uniq("bundle")
    make_bundle(c, b, EMPTY_REGO)
    sel = {"env": "prod", "tenant": tenant}
    bind(c, b, 1, sel, priority=10)
    assert_error(create_binding(c, b, 1, dict(sel), priority=10), 409, "policy_conflict")


# ------------------------------------------------------------------- stack


def test_stack_empty_when_no_bindings(c, uniq, scope):
    r = stack(c, uniq(), scope)
    assert r.status == 200, r
    assert stack_list(r.json) == []


def test_stack_sorted_by_priority_name_version(c, uniq, tenant, scope):
    a, z = uniq("a"), uniq("z")
    make_bundle(c, a, EMPTY_REGO)
    make_bundle(c, a, EMPTY_REGO)
    make_bundle(c, z, EMPTY_REGO)
    bind(c, z, 1, {"tenant": tenant}, priority=50)
    bind(c, a, 2, {"tenant": tenant}, priority=50)
    bind(c, a, 1, {"env": "prod", "tenant": tenant}, priority=50)
    bind(c, z, 1, {"env": "prod", "tenant": tenant}, priority=200)
    r = stack(c, uniq(), scope)
    assert r.status == 200, r
    got = [(e["bundle"]["name"], e["bundle"]["version"], e["priority"])
           for e in stack_list(r.json)]
    assert got == [(z, 1, 200), (a, 1, 50), (a, 2, 50), (z, 1, 50)]
    first = stack_list(r.json)[0]
    assert first["selector"] == {"env": "prod", "tenant": tenant}
    assert first["graph_keys"] == ["env", "tenant"]


def test_stack_exact_match_selectors(c, uniq, tenant):
    b = uniq("bundle")
    make_bundle(c, b, EMPTY_REGO)
    bind(c, b, 1, {"env": "prod", "tenant": tenant}, priority=1)
    hit = stack(c, uniq(), {"env": "prod", "tenant": tenant, "region": "eu"})
    assert [e["bundle"]["name"] for e in stack_list(hit.json)] == [b]
    for miss_scope in ({"env": "dev", "tenant": tenant},
                       {"tenant": tenant},
                       {"env": "production", "tenant": tenant},
                       {"env": "prod", "tenant": tenant + "x"}):
        miss = stack(c, uniq(), miss_scope)
        assert miss.status == 200, miss
        assert stack_list(miss.json) == [], miss_scope


# ---------------------------------------------------------------- evaluate


def test_evaluate_no_bindings_is_empty(c, uniq, scope):
    name = uniq()
    setup_active(c, name, scope, {"db": {"tls": False}})
    r = evaluate(c, name, scope)
    assert r.status == 200, r
    assert r.json["policy_stack"] == []
    assert r.json["violations"] == []
    assert r.json["tally"] == {"errors": 0, "warnings": 0}


def test_evaluate_reports_error_violation(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    # activate first: once bound, the guardrail would (correctly) block publishing
    setup_active(c, name, scope, {"db": {"tls": False, "pool": 8}})
    bind(c, b, 1, {"env": "prod", "tenant": tenant}, priority=100)
    r = evaluate(c, name, scope)
    assert r.status == 200, r
    res = r.json
    assert_result_shape(res)
    assert [(e["bundle"], e["priority"]) for e in res["policy_stack"]] == \
        [({"name": b, "version": 1}, 100)]
    assert len(res["violations"]) == 1
    v = res["violations"][0]
    assert v["policy"] == {"name": b, "version": 1}
    assert v["target"] == {"name": name, "scope": scope, "version_used": 1}
    assert v["rule_id"] == "db_tls_required"
    assert v["severity"] == "error"
    assert v["path"] == "/db/tls"
    assert v["message"] == "prod must set db.tls=true"
    assert v["evidence"]["actual"] is False
    assert res["tally"] == {"errors": 1, "warnings": 0}
    check_sorted_keys(r.raw)
    assert r.raw.endswith(b"\n")


def test_evaluate_passing_config(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    setup_active(c, name, scope, {"db": {"tls": True, "pool": 8}})
    r = evaluate(c, name, scope)
    assert r.status == 200, r
    assert len(r.json["policy_stack"]) == 1
    assert r.json["violations"] == []
    assert r.json["tally"] == {"errors": 0, "warnings": 0}


def test_evaluate_warning_and_error(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    # activate first: once bound, the guardrail would (correctly) block publishing
    setup_active(c, name, scope, {"db": {"tls": False, "pool": 2}})
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    r = evaluate(c, name, scope)
    assert r.status == 200, r
    got = [(v["rule_id"], v["severity"], v["path"]) for v in r.json["violations"]]
    assert got == [("db_pool_low", "warn", "/db/pool"), ("db_tls_required", "error", "/db/tls")]
    assert r.json["tally"] == {"errors": 1, "warnings": 1}


def test_evaluate_violations_sorted(c, uniq, tenant, scope):
    name, a, z = uniq(), uniq("a"), uniq("z")
    make_bundle(c, z, MULTI_WARN_REGO)
    make_bundle(c, a, MULTI_WARN_REGO)
    bind(c, z, 1, {"tenant": tenant}, priority=900)
    bind(c, a, 1, {"tenant": tenant}, priority=1)
    setup_active(c, name, scope, {"a": 1, "b": 1})
    r = evaluate(c, name, scope)
    assert r.status == 200, r
    got = [(v["policy"]["name"], v["rule_id"]) for v in r.json["violations"]]
    assert got == [(a, "alpha_rule"), (a, "zeta_rule"), (z, "alpha_rule"), (z, "zeta_rule")]
    assert [e["bundle"]["name"] for e in r.json["policy_stack"]] == [z, a]
    assert r.json["tally"] == {"errors": 0, "warnings": 4}


def test_evaluate_uses_bundle_data(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, DATA_REGO, data={"constants": {"max_pool": 10}})
    # activate first: once bound, the guardrail would (correctly) block publishing
    setup_active(c, name, scope, {"db": {"pool": 20}})
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    r = evaluate(c, name, scope)
    assert r.status == 200, r
    assert [v["rule_id"] for v in r.json["violations"]] == ["pool_too_big"]
    other = uniq("ok")
    setup_active(c, other, scope, {"db": {"pool": 5}})
    assert evaluate(c, other, scope).json["violations"] == []


def test_evaluate_specific_version(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    setup_active(c, name, scope, {"db": {"tls": True, "pool": 8}})
    d = c.create_draft(name, scope, {"db": {"tls": False, "pool": 8}})
    assert d.status == 201
    active = evaluate(c, name, scope)
    assert active.json["violations"] == []
    r = evaluate(c, name, scope, version=2)
    assert r.status == 200, r
    assert [v["rule_id"] for v in r.json["violations"]] == ["db_tls_required"]
    assert r.json["violations"][0]["target"]["version_used"] == 2


def test_evaluate_uses_resolved_config(c, uniq, tenant, scope):
    name, base, b = uniq(), uniq("base"), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    other_scope = {"env": "base", "tenant": tenant}
    setup_active(c, base, other_scope, {"db": {"tls": False}})
    r = c.create_draft(name, scope, {"db": {"pool": 8}},
                       includes=[{"name": base, "scope": other_scope, "version": 1}])
    assert r.status == 201, r
    assert c.publish(name, 1, scope).status == 200
    bind(c, b, 1, {"env": "prod", "tenant": tenant}, priority=1)
    ev = evaluate(c, name, scope)
    assert ev.status == 200, ev
    assert [v["rule_id"] for v in ev.json["violations"]] == ["db_tls_required"]


def test_evaluate_does_not_mutate(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    setup_active(c, name, scope, {"db": {"tls": True}})
    c.create_draft(name, scope, {"db": {"tls": False}})
    before = c.versions(name, scope).raw
    r1 = evaluate(c, name, scope, version=2)
    r2 = evaluate(c, name, scope, version=2)
    assert r1.status == 200 and r1.raw == r2.raw
    assert c.versions(name, scope).raw == before
    assert c.active(name, scope).json["version"] == 1


def test_evaluate_missing_config(c, uniq, scope):
    assert_error(evaluate(c, uniq("missing"), scope), 404)


def test_graph_includes_related_configs(c, uniq, tenant, scope):
    name, peer, b = uniq(), uniq("peer"), uniq("bundle")
    make_bundle(c, b, graph_rego(peer))
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    setup_active(c, name, scope, {"x": 1})
    r = evaluate(c, name, scope)
    assert r.status == 200, r
    assert r.json["violations"] == []
    setup_active(c, peer, scope, {"y": 1})
    r = evaluate(c, name, scope)
    assert r.status == 200, r
    assert [(v["rule_id"], v["target"]["name"]) for v in r.json["violations"]] == \
        [("peer_present", name)]


def test_graph_excludes_configs_outside_graph_keys(c, uniq, tenant, scope):
    name, peer, b = uniq(), uniq("peer"), uniq("bundle")
    make_bundle(c, b, graph_rego(peer))
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    setup_active(c, name, scope, {"x": 1})
    # same tenant, different env: not part of the default env+tenant graph
    setup_active(c, peer, {"env": "dev", "tenant": tenant}, {"y": 1})
    r = evaluate(c, name, scope)
    assert r.status == 200, r
    assert r.json["violations"] == []


def test_graph_keys_control_membership(c, uniq, tenant, scope):
    name, peer, b = uniq(), uniq("peer"), uniq("bundle")
    make_bundle(c, b, graph_rego(peer))
    bind(c, b, 1, {"tenant": tenant}, graph_keys=["tenant"], priority=1)
    setup_active(c, name, scope, {"x": 1})
    setup_active(c, peer, {"env": "dev", "tenant": tenant}, {"y": 1})
    r = evaluate(c, name, scope)
    assert r.status == 200, r
    assert [v["rule_id"] for v in r.json["violations"]] == ["peer_present"]


def test_graph_only_includes_active_configs(c, uniq, tenant, scope):
    name, peer, b = uniq(), uniq("peer"), uniq("bundle")
    make_bundle(c, b, graph_rego(peer))
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    setup_active(c, name, scope, {"x": 1})
    assert c.create_draft(peer, scope, {"y": 1}).status == 201  # draft only
    r = evaluate(c, name, scope)
    assert r.status == 200, r
    assert r.json["violations"] == []


# --------------------------------------------------------------- proposals


def test_propose_blocked_by_policy(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    bind(c, b, 1, {"env": "prod", "tenant": tenant}, priority=100)
    setup_active(c, name, scope, {"db": {"tls": True, "pool": 8}})
    d = c.create_draft(name, scope, {"db": {"tls": False, "pool": 8}})
    assert d.status == 201, d  # drafts may violate policies
    r = c.propose(name, 2, scope, author="alice", title="Disable TLS (bad)",
                  description="debugging")
    err = assert_error(r, 422, "policy_violation")
    det = err["details"]
    assert_result_shape(det)
    v = [x for x in det["violations"] if x["rule_id"] == "db_tls_required"]
    assert len(v) == 1
    assert v[0]["path"] == "/db/tls"
    assert v[0]["severity"] == "error"
    assert v[0]["evidence"]["actual"] is False
    assert v[0]["target"] == {"name": name, "scope": scope, "version_used": 2}
    assert det["tally"]["errors"] == 1
    # no proposal was created
    lst = list_proposals(c, name, scope)
    assert lst.status == 200
    assert all(p["draft_version"] != 2 for p in proposals_of(lst.json))


def test_propose_records_warnings(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    bind(c, b, 1, {"tenant": tenant}, priority=7)
    setup_active(c, name, scope, {"db": {"tls": True, "pool": 8}})
    assert c.create_draft(name, scope, {"db": {"tls": True, "pool": 2}}).status == 201
    r = c.propose(name, 2, scope)
    assert r.status == 201, r
    summary = r.json["policy_summary"]
    assert_result_shape(summary)
    assert [(v["rule_id"], v["severity"]) for v in summary["violations"]] == \
        [("db_pool_low", "warn")]
    assert summary["tally"] == {"errors": 0, "warnings": 1}
    assert [e["priority"] for e in summary["policy_stack"]] == [7]
    pid = r.json["proposal_id"]
    g = get_proposal(c, pid)
    assert g.status == 200
    assert g.json["policy_summary"] == summary
    lst = list_proposals(c, name, scope)
    found = [p for p in proposals_of(lst.json) if p["proposal_id"] == pid]
    assert found and found[0]["policy_summary"] == summary


def test_propose_without_bindings_has_empty_summary(c, uniq, scope):
    name = uniq()
    setup_active(c, name, scope, {"db": {"tls": False}})
    assert c.create_draft(name, scope, {"db": {"tls": False, "pool": 1}}).status == 201
    r = c.propose(name, 2, scope)
    assert r.status == 201, r
    s = r.json["policy_summary"]
    assert s["policy_stack"] == [] and s["violations"] == []
    assert s["tally"] == {"errors": 0, "warnings": 0}


def test_first_version_blocked_by_policy(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    assert c.create_draft(name, scope, {"db": {"tls": False}}).status == 201
    r = c.propose(name, 1, scope, base_version=None)
    assert_error(r, 422, "policy_violation")
    assert_error(c.active(name, scope), 404, "not_found")


def test_schema_failure_short_circuits_policies(c, uniq, tenant, scope):
    name, b, sname = uniq(), uniq("bundle"), uniq("schema")
    make_bundle(c, b, ALWAYS_DENY_REGO)
    setup_active(c, name, scope, {"db": {"tls": True}})
    assert c.create_draft(name, scope, {"db": {"tls": "yes"}}).status == 201
    s = c.post("/v1/schemas/%s" % sname, {"schema": {
        "type": "object",
        "properties": {"db": {"type": "object",
                              "properties": {"tls": {"type": "boolean"}}}}}})
    assert s.status == 201, s
    bd = c.post("/v1/configs/%s:bind" % name,
                {"scope": scope, "schema_ref": {"name": sname, "version": 1}})
    assert bd.status == 200, bd
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    r = c.propose(name, 2, scope)
    err = assert_error(r, 422)
    assert err["code"] != "policy_violation"
    assert err["code"] == "validation_failed"


# ------------------------------------------------------------------- merge


def test_merge_blocked_when_policy_added_after_proposal(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    setup_active(c, name, scope, {"db": {"tls": True}})
    assert c.create_draft(name, scope, {"db": {"tls": False}}).status == 201
    pid, rv = c.approved_proposal(name, 2, scope)
    assert pid is not None, rv
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    m = c.merge(pid)
    err = assert_error(m, 409, "not_mergeable")
    det = err["details"]
    assert_result_shape(det)
    assert [v["rule_id"] for v in det["violations"]] == ["db_tls_required"]
    assert c.active(name, scope).json["version"] == 1


def test_merge_passes_with_warnings_only(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    setup_active(c, name, scope, {"db": {"tls": True, "pool": 8}})
    assert c.create_draft(name, scope, {"db": {"tls": True, "pool": 1}}).status == 201
    m = c.publish(name, 2, scope)
    assert m.status == 200, m
    assert c.active(name, scope).json["version"] == 2


def test_merge_blocked_by_graph_change(c, uniq, tenant, scope):
    name, peer, b = uniq(), uniq("peer"), uniq("bundle")
    make_bundle(c, b, graph_rego(peer))
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    setup_active(c, name, scope, {"x": 1})
    assert c.create_draft(name, scope, {"x": 2}).status == 201
    pid, rv = c.approved_proposal(name, 2, scope)
    assert pid is not None, rv
    setup_active(c, peer, scope, {"y": 1})  # graph changes after the proposal
    m = c.merge(pid)
    err = assert_error(m, 409, "not_mergeable")
    assert [v["rule_id"] for v in err["details"]["violations"]] == ["peer_present"]


def test_activate_endpoint_enforces_policies(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    setup_active(c, name, scope, {"db": {"tls": True}})
    assert c.create_draft(name, scope, {"db": {"tls": False}}).status == 201
    pid, rv = c.approved_proposal(name, 2, scope)
    assert pid is not None, rv
    bind(c, b, 1, {"tenant": tenant}, priority=1)
    r = c.post("/v1/configs/%s/2:activate" % name, {"scope": scope, "proposal_id": pid})
    err = assert_error(r, 409, "not_mergeable")
    assert [v["rule_id"] for v in err["details"]["violations"]] == ["db_tls_required"]
    assert c.active(name, scope).json["version"] == 1


# ----------------------------------------------------------------- explain


def test_explain_returns_lines(c, uniq, tenant, scope):
    name, b = uniq(), uniq("bundle")
    make_bundle(c, b, TLS_REGO)
    # activate first: once bound, the guardrail would (correctly) block publishing
    setup_active(c, name, scope, {"db": {"tls": False, "pool": 8}})
    bind(c, b, 1, {"env": "prod", "tenant": tenant}, priority=1)
    body = {"violation": {"policy": {"name": b, "version": 1},
                          "target": {"name": name, "scope": scope},
                          "rule_id": "db_tls_required", "path": "/db/tls"}}
    before = c.versions(name, scope).raw
    r1 = c.post("/v1/policies/explain", body)
    assert r1.status == 200, r1
    lines = r1.json["explain"]
    assert isinstance(lines, list) and lines
    assert all(isinstance(x, str) and x for x in lines)
    r2 = c.post("/v1/policies/explain", body)
    assert r2.raw == r1.raw
    assert c.versions(name, scope).raw == before
