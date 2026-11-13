"""Acceptance tests for checkpoint 4: policy bundles, bindings, stacks,
on-demand evaluation, and policy enforcement on proposals and merges.

The server is shared by the whole session and bindings are global, so every
binding selector here includes a per-test unique `tenant` value.
"""

import json

import pytest

from workflow_helpers import publish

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

# Emits one warning per graph member (keyed by name).
GRAPH_REGO = """package guardrails

deny[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}

warn[v] {
  some n
  input.graph.by_name[n]
  v := {"id": "graph_member", "message": "member of graph", "path": "", "target": n}
}
"""

# Two deny rules with ids that sort differently than declaration order.
MULTI_REGO = """package guardrails

deny[v] {
  input.target.resolved_config.z == 1
  v := {"id": "zz_rule", "message": "z is 1", "path": "/z", "target": input.target.name}
}

deny[v] {
  input.target.resolved_config.a == 1
  v := {"id": "aa_rule", "message": "a is 1", "path": "/a", "target": input.target.name}
}

warn[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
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


def assert_error(resp, status, code=None):
    assert resp.status == status, resp
    assert resp.json is not None, resp
    err = resp.json.get("error")
    assert isinstance(err, dict), resp
    assert isinstance(err.get("code"), str)
    assert isinstance(err.get("message"), str)
    assert isinstance(err.get("details"), dict)
    if code is not None:
        assert err["code"] == code, resp
    return err


def _assert_sorted_keys(raw):
    def hook(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), keys
        return dict(pairs)

    json.loads(raw.decode("utf-8"), object_pairs_hook=hook)


def create_bundle(api, bname, rego=TLS_REGO, data=None, metadata=None):
    body = {"rego_modules": {"main.rego": rego}}
    if data is not None:
        body["data"] = data
    if metadata is not None:
        body["metadata"] = metadata
    r = api.post(f"/v1/policies/bundles/{bname}/versions", body)
    assert r.status == 201, r
    return r.json["version"]


def create_binding(api, bname, version, selector, priority=100, graph_keys=None):
    body = {"bundle": {"name": bname, "version": version}, "selector": selector, "priority": priority}
    if graph_keys is not None:
        body["graph_keys"] = graph_keys
    r = api.post("/v1/policies/bindings", body)
    assert r.status == 201, r
    return r.json


def draft(api, name, scope, config):
    r = api.post(f"/v1/configs/{name}", {"scope": scope, "config": config})
    assert r.status == 201, r
    return r.json["version"]


def propose(api, name, version, scope, base_version=None, author="alice", **extra):
    body = {"scope": scope, "author": author, "base_version": base_version}
    body.update(extra)
    return api.post(f"/v1/configs/{name}/{version}:propose", body)


def approve(api, pid):
    for actor in ("bob", "carol"):
        r = api.post(f"/v1/proposals/{pid}:review", {"actor": actor, "decision": "approve"})
        assert r.status == 200, r
    assert r.json["status"] == "approved", r


def active_version(api, name, scope):
    r = api.post(f"/v1/configs/{name}:active", {"scope": scope})
    return r.json["version"] if r.status == 200 else None


def evaluate(api, name, scope, **extra):
    body = {"name": name, "scope": scope}
    body.update(extra)
    return api.post("/v1/policies/evaluate", body)


def tenant(uniq):
    return uniq("tenant")


# ---------------------------------------------------------------- bundles


def test_bundle_versions_are_monotonic(api, uniq):
    b = uniq("bundle")
    r1 = api.post(f"/v1/policies/bundles/{b}/versions", {"rego_modules": {"main.rego": TLS_REGO}})
    assert r1.status == 201, r1
    assert r1.json == {"bundle_name": b, "version": 1}
    _assert_sorted_keys(r1.raw)
    r2 = api.post(
        f"/v1/policies/bundles/{b}/versions",
        {"rego_modules": {"main.rego": EMPTY_REGO}, "metadata": {"version_label": "v2"}},
    )
    assert r2.status == 201, r2
    assert r2.json == {"bundle_name": b, "version": 2}
    # other bundles have independent numbering
    r3 = api.post(f"/v1/policies/bundles/{uniq('other')}/versions", {"rego_modules": {"main.rego": TLS_REGO}})
    assert r3.status == 201 and r3.json["version"] == 1, r3


def test_bundle_list_and_get(api, uniq):
    b = uniq("bundle")
    create_bundle(api, b, TLS_REGO, data={"constants": {"prod_requires_tls": True}},
                  metadata={"version_label": "2025-09-12"})
    create_bundle(api, b, EMPTY_REGO, metadata={"version_label": "2025-09-13"})
    lst = api.post(f"/v1/policies/bundles/{b}/versions:list", {})
    assert lst.status == 200, lst
    data = lst.json
    if isinstance(data, dict):
        data = data["versions"]
    assert [v["version"] for v in data] == [1, 2]
    g = api.post(f"/v1/policies/bundles/{b}/versions/1:get", {})
    assert g.status == 200, g
    assert g.json["rego_modules"] == {"main.rego": TLS_REGO}
    assert g.json["data"] == {"constants": {"prod_requires_tls": True}}
    assert g.json["metadata"]["version_label"] == "2025-09-12"
    _assert_sorted_keys(g.raw)
    g2 = api.post(f"/v1/policies/bundles/{b}/versions/2:get", {})
    assert g2.status == 200, g2
    assert g2.json["rego_modules"] == {"main.rego": EMPTY_REGO}


def test_bundle_get_missing(api, uniq):
    b = uniq("bundle")
    assert_error(api.post(f"/v1/policies/bundles/{b}/versions/1:get", {}), 404, "policy_not_found")
    create_bundle(api, b)
    assert_error(api.post(f"/v1/policies/bundles/{b}/versions/2:get", {}), 404, "policy_not_found")


@pytest.mark.parametrize(
    "modules",
    [
        {"main.rego": "package guardrails\n\ndeny[v] {\n  this is not rego (((\n"},
        {"main.rego": "this is not even a package declaration"},
        # package does not expose data.guardrails.deny / warn
        {"main.rego": "package other\n\ndeny[v] {\n  v := {\"id\": \"x\"}\n}\n"},
    ],
)
def test_bundle_invalid(api, uniq, modules):
    b = uniq("bundle")
    r = api.post(f"/v1/policies/bundles/{b}/versions", {"rego_modules": modules})
    assert_error(r, 422, "policy_invalid")
    # nothing was stored
    assert_error(api.post(f"/v1/policies/bundles/{b}/versions/1:get", {}), 404, "policy_not_found")


def test_bundle_too_large(api, uniq):
    b = uniq("bundle")
    big = EMPTY_REGO + "\n# " + ("x" * (1024 * 1024 + 100)) + "\n"
    r = api.post(f"/v1/policies/bundles/{b}/versions", {"rego_modules": {"main.rego": big}})
    assert_error(r, 413, "too_large")


# ---------------------------------------------------------------- bindings


def test_binding_create_defaults(api, uniq):
    b = uniq("bundle")
    v = create_bundle(api, b)
    sel = {"env": "prod", "tenant": tenant(uniq)}
    r = api.post("/v1/policies/bindings", {"bundle": {"name": b, "version": v}, "selector": sel, "priority": 100})
    assert r.status == 201, r
    j = r.json
    assert "binding_id" in j
    assert j["bundle"] == {"name": b, "version": v}
    assert j["selector"] == sel
    assert j["graph_keys"] == ["env", "tenant"]
    assert j["priority"] == 100
    _assert_sorted_keys(r.raw)


def test_binding_missing_bundle(api, uniq):
    b = uniq("bundle")
    sel = {"tenant": tenant(uniq)}
    r = api.post("/v1/policies/bindings", {"bundle": {"name": b, "version": 1}, "selector": sel, "priority": 1})
    assert_error(r, 404, "policy_not_found")
    create_bundle(api, b)
    r = api.post("/v1/policies/bindings", {"bundle": {"name": b, "version": 2}, "selector": sel, "priority": 1})
    assert_error(r, 404, "policy_not_found")


def test_binding_empty_selector_rejected(api, uniq):
    b = uniq("bundle")
    v = create_bundle(api, b)
    r = api.post("/v1/policies/bindings", {"bundle": {"name": b, "version": v}, "selector": {}, "priority": 1})
    assert_error(r, 400, "invalid_input")


def test_binding_duplicate_conflict(api, uniq):
    b = uniq("bundle")
    v = create_bundle(api, b)
    sel = {"env": "prod", "tenant": tenant(uniq)}
    create_binding(api, b, v, sel, priority=50)
    r = api.post("/v1/policies/bindings", {"bundle": {"name": b, "version": v}, "selector": sel, "priority": 50})
    assert_error(r, 409, "policy_conflict")


# ---------------------------------------------------------------- stack


def test_stack_sorted_and_exact_match(api, uniq):
    t = tenant(uniq)
    ba, bb = uniq("a_bundle"), uniq("b_bundle")
    va1 = create_bundle(api, ba)
    va2 = create_bundle(api, ba, EMPTY_REGO)
    vb = create_bundle(api, bb)
    create_binding(api, bb, vb, {"env": "prod", "tenant": t}, priority=10)
    create_binding(api, ba, va2, {"env": "prod", "tenant": t}, priority=10)
    create_binding(api, ba, va1, {"tenant": t}, priority=10)
    create_binding(api, bb, vb, {"tenant": t}, priority=200, graph_keys=["tenant"])
    # does not match: different env
    create_binding(api, ba, va1, {"env": "dev", "tenant": t}, priority=999)

    r = api.post("/v1/policies/stack", {"name": uniq("billing"), "scope": {"env": "prod", "tenant": t}})
    assert r.status == 200, r
    stack = r.json["policy_stack"] if isinstance(r.json, dict) else r.json
    got = [(e["bundle"]["name"], e["bundle"]["version"], e["priority"]) for e in stack]
    assert got == [(bb, vb, 200), (ba, va1, 10), (ba, va2, 10), (bb, vb, 10)]
    assert stack[0]["graph_keys"] == ["tenant"]
    assert stack[0]["selector"] == {"tenant": t}
    assert stack[1]["graph_keys"] == ["env", "tenant"]

    # selector keys must all be present with equal values
    r = api.post("/v1/policies/stack", {"name": uniq("billing"), "scope": {"env": "prod"}})
    assert r.status == 200, r
    stack = r.json["policy_stack"] if isinstance(r.json, dict) else r.json
    assert all(e["selector"].get("tenant") != t for e in stack)


def test_stack_empty_when_no_bindings(api, uniq):
    r = api.post("/v1/policies/stack", {"name": uniq("billing"), "scope": {"tenant": tenant(uniq), "env": "qa"}})
    assert r.status == 200, r
    stack = r.json["policy_stack"] if isinstance(r.json, dict) else r.json
    assert stack == []


# ---------------------------------------------------------------- evaluate


def test_evaluate_no_bindings(api, uniq):
    n = uniq("billing")
    scope = {"env": "prod", "tenant": tenant(uniq)}
    publish(api, n, {"scope": scope, "config": {"db": {"tls": False}}})
    r = evaluate(api, n, scope)
    assert r.status == 200, r
    assert r.json["policy_stack"] == []
    assert r.json["violations"] == []
    assert r.json["tally"] == {"errors": 0, "warnings": 0}


def test_evaluate_reports_violations(api, uniq):
    n = uniq("billing")
    t = tenant(uniq)
    scope = {"env": "prod", "tenant": t}
    publish(api, n, {"scope": scope, "config": {"db": {"tls": False, "pool": 2}}})
    b = uniq("org_defaults")
    v = create_bundle(api, b)
    create_binding(api, b, v, {"env": "prod", "tenant": t}, priority=100)

    r = evaluate(api, n, scope)
    assert r.status == 200, r
    _assert_sorted_keys(r.raw)
    res = r.json
    assert res["policy_stack"] == [
        {"bundle": {"name": b, "version": v}, "selector": {"env": "prod", "tenant": t},
         "graph_keys": ["env", "tenant"], "priority": 100}
    ]
    viols = res["violations"]
    assert [(x["rule_id"], x["severity"]) for x in viols] == [("db_pool_low", "warn"), ("db_tls_required", "error")]
    tls = viols[1]
    assert tls["policy"] == {"name": b, "version": v}
    assert tls["target"] == {"name": n, "scope": scope, "version_used": 1}
    assert tls["path"] == "/db/tls"
    assert tls["message"] == "prod must set db.tls=true"
    pool = viols[0]
    assert pool["path"] == "/db/pool"
    assert pool["target"]["name"] == n
    assert res["tally"] == {"errors": 1, "warnings": 1}
    # evaluate is deterministic and does not mutate state
    r2 = evaluate(api, n, scope)
    assert r2.status == 200 and r2.raw == r.raw
    assert active_version(api, n, scope) == 1


def test_evaluate_specific_version(api, uniq):
    n = uniq("billing")
    t = tenant(uniq)
    scope = {"env": "prod", "tenant": t}
    publish(api, n, {"scope": scope, "config": {"db": {"tls": True, "pool": 8}}})
    draft(api, n, scope, {"db": {"tls": False, "pool": 8}})
    b = uniq("org_defaults")
    v = create_bundle(api, b)
    create_binding(api, b, v, {"tenant": t}, priority=1)

    active = evaluate(api, n, scope)
    assert active.status == 200, active
    assert active.json["violations"] == []
    assert active.json["tally"] == {"errors": 0, "warnings": 0}

    r = evaluate(api, n, scope, version=2)
    assert r.status == 200, r
    assert [x["rule_id"] for x in r.json["violations"]] == ["db_tls_required"]
    assert r.json["violations"][0]["target"]["version_used"] == 2
    assert r.json["tally"] == {"errors": 1, "warnings": 0}


def test_evaluate_violations_sorted(api, uniq):
    n = uniq("svc")
    t = tenant(uniq)
    scope = {"env": "dev", "tenant": t}
    publish(api, n, {"scope": scope, "config": {"a": 1, "z": 1}})
    b1, b2 = uniq("p_one"), uniq("p_two")
    v1 = create_bundle(api, b1, MULTI_REGO)
    v2 = create_bundle(api, b2, MULTI_REGO)
    # b2 runs first by priority, but violations sort by policy name
    create_binding(api, b2, v2, {"tenant": t}, priority=500)
    create_binding(api, b1, v1, {"tenant": t}, priority=5)
    r = evaluate(api, n, scope)
    assert r.status == 200, r
    got = [(x["policy"]["name"], x["rule_id"], x["path"]) for x in r.json["violations"]]
    assert got == [(b1, "aa_rule", "/a"), (b1, "zz_rule", "/z"), (b2, "aa_rule", "/a"), (b2, "zz_rule", "/z")]
    assert [e["bundle"]["name"] for e in r.json["policy_stack"]] == [b2, b1]
    assert r.json["tally"] == {"errors": 4, "warnings": 0}


def test_evaluate_graph_membership(api, uniq):
    t = tenant(uniq)
    a, b_, c, d = uniq("alpha"), uniq("bravo"), uniq("charlie"), uniq("delta")
    publish(api, a, {"scope": {"env": "prod", "tenant": t}, "config": {"x": 1}})
    publish(api, b_, {"scope": {"env": "prod", "tenant": t}, "config": {"x": 2}})
    # different env -> outside the default graph
    publish(api, c, {"scope": {"env": "dev", "tenant": t}, "config": {"x": 3}})
    # same env/tenant but never activated -> not an active config
    draft(api, d, {"env": "prod", "tenant": t}, {"x": 4})
    bundle = uniq("graph")
    v = create_bundle(api, bundle, GRAPH_REGO)
    create_binding(api, bundle, v, {"env": "prod", "tenant": t}, priority=1)

    r = evaluate(api, b_, {"env": "prod", "tenant": t})
    assert r.status == 200, r
    targets = [x["target"]["name"] for x in r.json["violations"]]
    assert targets == sorted([a, b_])
    assert all(x["severity"] == "warn" for x in r.json["violations"])
    assert r.json["tally"] == {"errors": 0, "warnings": 2}


def test_evaluate_graph_keys_subset(api, uniq):
    t = tenant(uniq)
    a, c = uniq("alpha"), uniq("charlie")
    publish(api, a, {"scope": {"env": "prod", "tenant": t}, "config": {"x": 1}})
    publish(api, c, {"scope": {"env": "dev", "tenant": t}, "config": {"x": 3}})
    bundle = uniq("graph")
    v = create_bundle(api, bundle, GRAPH_REGO)
    create_binding(api, bundle, v, {"env": "prod", "tenant": t}, priority=1, graph_keys=["tenant"])

    r = evaluate(api, a, {"env": "prod", "tenant": t})
    assert r.status == 200, r
    targets = [x["target"]["name"] for x in r.json["violations"]]
    assert targets == sorted([a, c])


# ---------------------------------------------------------------- proposals


def test_propose_blocked_by_policy(api, uniq):
    n = uniq("billing")
    t = tenant(uniq)
    scope = {"env": "prod", "tenant": t}
    publish(api, n, {"scope": scope, "config": {"db": {"tls": True, "pool": 8}}})
    ver = draft(api, n, scope, {"db": {"tls": False, "pool": 8}})
    b = uniq("org_defaults")
    bv = create_bundle(api, b)
    create_binding(api, b, bv, {"env": "prod", "tenant": t}, priority=100)

    r = propose(api, n, ver, scope, base_version=1, title="Disable TLS (bad)", description="debugging")
    err = assert_error(r, 422, "policy_violation")
    det = err["details"]
    assert [x["rule_id"] for x in det["violations"]] == ["db_tls_required"]
    viol = det["violations"][0]
    assert viol["path"] == "/db/tls"
    assert viol["severity"] == "error"
    assert viol["target"] == {"name": n, "scope": scope, "version_used": ver}
    assert det["tally"] == {"errors": 1, "warnings": 0}
    assert [e["bundle"] for e in det["policy_stack"]] == [{"name": b, "version": bv}]
    # no proposal was created for the blocked draft (the only listed proposal
    # is the merged one created by `publish` for version 1)
    lst = api.post(f"/v1/configs/{n}/proposals:list", {"scope": scope})
    assert lst.status == 200, lst
    props = lst.json["proposals"] if isinstance(lst.json, dict) else lst.json
    assert [p for p in props if p["draft_version"] == ver] == []
    assert [p["status"] for p in props] == ["merged"]


def test_propose_with_warnings_records_summary(api, uniq):
    n = uniq("billing")
    t = tenant(uniq)
    scope = {"env": "prod", "tenant": t}
    ver = draft(api, n, scope, {"db": {"tls": True, "pool": 2}})
    b = uniq("org_defaults")
    bv = create_bundle(api, b)
    create_binding(api, b, bv, {"env": "prod", "tenant": t}, priority=100)

    r = propose(api, n, ver, scope)
    assert r.status == 201, r
    summary = r.json["policy_summary"]
    assert [(x["rule_id"], x["severity"]) for x in summary["violations"]] == [("db_pool_low", "warn")]
    assert summary["tally"] == {"errors": 0, "warnings": 1}
    assert [e["bundle"] for e in summary["policy_stack"]] == [{"name": b, "version": bv}]
    pid = r.json["proposal_id"]
    g = api.post(f"/v1/proposals/{pid}:get", {})
    assert g.status == 200, g
    assert g.json["policy_summary"] == summary
    lst = api.post(f"/v1/configs/{n}/proposals:list", {"scope": scope})
    props = lst.json["proposals"] if isinstance(lst.json, dict) else lst.json
    assert [p["policy_summary"] for p in props] == [summary]


def test_propose_without_bindings_has_empty_summary(api, uniq):
    n = uniq("billing")
    scope = {"env": "prod", "tenant": tenant(uniq)}
    ver = draft(api, n, scope, {"db": {"tls": False}})
    r = propose(api, n, ver, scope)
    assert r.status == 201, r
    assert r.json["policy_summary"]["policy_stack"] == []
    assert r.json["policy_summary"]["violations"] == []
    assert r.json["policy_summary"]["tally"] == {"errors": 0, "warnings": 0}


def test_schema_failure_short_circuits_policies(api, uniq):
    n = uniq("billing")
    t = tenant(uniq)
    scope = {"env": "prod", "tenant": t}
    sname = uniq("schema")
    s = api.post(f"/v1/schemas/{sname}", {"schema": {
        "type": "object",
        "properties": {"db": {"type": "object", "required": ["host"]}},
    }})
    assert s.status == 201, s
    ver = draft(api, n, scope, {"db": {"tls": False}})
    b = uniq("org_defaults")
    bv = create_bundle(api, b)
    create_binding(api, b, bv, {"env": "prod", "tenant": t}, priority=100)
    r = propose(api, n, ver, scope, schema_ref={"name": sname, "version": s.json["version"]})
    assert_error(r, 422, "validation_failed")


# ---------------------------------------------------------------- merge


def _approved_then_bind(api, uniq, scope, t):
    """Propose a TLS-off draft while no bindings apply, approve it, then bind."""
    n = uniq("billing")
    publish(api, n, {"scope": scope, "config": {"db": {"tls": True, "pool": 8}}})
    ver = draft(api, n, scope, {"db": {"tls": False, "pool": 8}})
    r = propose(api, n, ver, scope, base_version=1)
    assert r.status == 201, r
    pid = r.json["proposal_id"]
    approve(api, pid)
    b = uniq("org_defaults")
    bv = create_bundle(api, b)
    create_binding(api, b, bv, {"env": "prod", "tenant": t}, priority=100)
    return n, ver, pid


def test_merge_blocked_by_policy(api, uniq):
    t = tenant(uniq)
    scope = {"env": "prod", "tenant": t}
    n, ver, pid = _approved_then_bind(api, uniq, scope, t)
    m = api.post(f"/v1/proposals/{pid}:merge", {})
    err = assert_error(m, 409, "not_mergeable")
    det = err["details"]
    assert [x["rule_id"] for x in det["violations"]] == ["db_tls_required"]
    assert det["violations"][0]["target"]["version_used"] == ver
    assert det["tally"]["errors"] == 1
    assert active_version(api, n, scope) == 1


def test_activate_blocked_by_policy(api, uniq):
    t = tenant(uniq)
    scope = {"env": "prod", "tenant": t}
    n, ver, pid = _approved_then_bind(api, uniq, scope, t)
    r = api.post(f"/v1/configs/{n}/{ver}:activate", {"scope": scope, "proposal_id": pid})
    err = assert_error(r, 409, "not_mergeable")
    assert [x["rule_id"] for x in err["details"]["violations"]] == ["db_tls_required"]
    assert active_version(api, n, scope) == 1


def test_merge_with_warnings_succeeds(api, uniq):
    n = uniq("billing")
    t = tenant(uniq)
    scope = {"env": "prod", "tenant": t}
    b = uniq("org_defaults")
    bv = create_bundle(api, b)
    create_binding(api, b, bv, {"env": "prod", "tenant": t}, priority=100)
    ver = draft(api, n, scope, {"db": {"tls": True, "pool": 1}})
    r = propose(api, n, ver, scope)
    assert r.status == 201, r
    pid = r.json["proposal_id"]
    approve(api, pid)
    m = api.post(f"/v1/proposals/{pid}:merge", {})
    assert m.status == 200, m
    assert m.json["activated_version"] == ver
    assert active_version(api, n, scope) == ver


# ---------------------------------------------------------------- explain


def test_explain_is_deterministic(api, uniq):
    n = uniq("billing")
    t = tenant(uniq)
    scope = {"env": "prod", "tenant": t}
    publish(api, n, {"scope": scope, "config": {"db": {"tls": False, "pool": 8}}})
    b = uniq("org_defaults")
    bv = create_bundle(api, b)
    create_binding(api, b, bv, {"env": "prod", "tenant": t}, priority=100)
    body = {"violation": {
        "policy": {"name": b, "version": bv},
        "target": {"name": n, "scope": scope},
        "rule_id": "db_tls_required",
        "path": "/db/tls",
    }}
    r1 = api.post("/v1/policies/explain", body)
    assert r1.status == 200, r1
    lines = r1.json["explain"]
    assert isinstance(lines, list) and lines
    assert all(isinstance(x, str) for x in lines)
    r2 = api.post("/v1/policies/explain", body)
    assert r2.status == 200 and r2.raw == r1.raw
    assert active_version(api, n, scope) == 1


def test_explain_unknown_bundle(api, uniq):
    body = {"violation": {
        "policy": {"name": uniq("missing"), "version": 1},
        "target": {"name": uniq("billing"), "scope": {"env": "prod", "tenant": tenant(uniq)}},
        "rule_id": "db_tls_required",
        "path": "/db/tls",
    }}
    assert_error(api.post("/v1/policies/explain", body), 404, "policy_not_found")
