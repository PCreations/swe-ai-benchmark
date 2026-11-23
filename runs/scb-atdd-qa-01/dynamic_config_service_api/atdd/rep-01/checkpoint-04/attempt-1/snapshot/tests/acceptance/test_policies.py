"""Checkpoint 4: policy bundles, bindings, stacks, evaluation and enforcement.

Bindings are global service state, so this module runs against its own server
instance.  Every test additionally uses a unique ``env`` value (derived from the
test name) for its scopes/selectors so tests never observe each other's
bindings or graph members.
"""

import base64
import io
import json
import tarfile

import pytest

from conftest import _start_server, _stop, assert_error

REVIEWERS = ("bob", "carol")

TLS_BUNDLE = """package guardrails

prod_target {
  input.target.scope.tier == "prod"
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
    "message": "db.pool < 4",
    "path": "/db/pool",
    "target": input.target.name
  }
}
"""

# Simple bundle: deny when db.tls is false, warn when db.pool < 4.
SIMPLE_BUNDLE = """package guardrails

deny[v] {
  input.target.resolved_config.db.tls == false
  v := {
    "id": "db_tls_required",
    "message": "db.tls must be true",
    "path": "/db/tls",
    "target": input.target.name,
    "evidence": {"actual": false, "expected": true}
  }
}

warn[v] {
  input.target.resolved_config.db.pool < 4
  v := {
    "id": "db_pool_low",
    "message": "db.pool < 4",
    "path": "/db/pool",
    "target": input.target.name
  }
}
"""

WARN_ONLY_BUNDLE = """package guardrails

deny[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}

warn[v] {
  input.target.resolved_config.db.pool < 4
  v := {
    "id": "db_pool_low",
    "message": "db.pool < 4",
    "path": "/db/pool",
    "target": input.target.name
  }
}
"""

# Two deny rules with different ids/paths (to check violation ordering).
MULTI_BUNDLE = """package guardrails

deny[v] {
  input.target.resolved_config.a == 1
  v := {"id": "zeta_rule", "message": "a must not be 1", "path": "/a", "target": input.target.name}
}

deny[v] {
  input.target.resolved_config.b == 1
  v := {"id": "alpha_rule", "message": "b must not be 1", "path": "/b", "target": input.target.name}
}

warn[v] {
  input.target.resolved_config.c == 1
  v := {"id": "mid_rule", "message": "c is 1", "path": "/c", "target": input.target.name}
}
"""

# Uses only the graph (by_name keys), independent of the value shape.
GRAPH_BUNDLE = """package guardrails

deny[v] {
  count(input.graph.by_name) > 1
  v := {
    "id": "graph_too_big",
    "message": "more than one config in graph",
    "path": "",
    "target": input.target.name
  }
}

warn[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}
"""

DATA_BUNDLE = """package guardrails

deny[v] {
  input.target.resolved_config.db.pool < data.constants.min_pool
  v := {
    "id": "pool_below_min",
    "message": "db.pool below minimum",
    "path": "/db/pool",
    "target": input.target.name
  }
}

warn[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}
"""


@pytest.fixture(scope="module")
def pc():
    proc, c = _start_server()
    yield c
    _stop(proc)


@pytest.fixture()
def env(uid):
    return "e_" + uid


# ---------------------------------------------------------------- helpers

def create_bundle(c, name, modules, data=None, metadata=None):
    body = {"rego_modules": modules}
    if data is not None:
        body["data"] = data
    if metadata is not None:
        body["metadata"] = metadata
    r = c.post("/v1/policies/bundles/%s/versions" % name, body)
    assert r.status == 201, (r.status, r.raw)
    return r.json


def bind(c, bundle, version, selector, priority=100, graph_keys=None):
    body = {"bundle": {"name": bundle, "version": version}, "selector": selector,
            "priority": priority}
    if graph_keys is not None:
        body["graph_keys"] = graph_keys
    r = c.post("/v1/policies/bindings", body)
    assert r.status == 201, (r.status, r.raw)
    return r.json


def create_cfg(c, name, scope, config):
    r = c.post("/v1/configs/%s" % name, {"scope": scope, "config": config})
    assert r.status == 201, (r.status, r.raw)
    return r.json["version"]


def active_version(c, name, scope):
    r = c.post("/v1/configs/%s:active" % name, {"scope": scope})
    if r.status == 200:
        return r.json["version"]
    assert r.status == 404, (r.status, r.raw)
    return None


def propose(c, name, scope, version, author="alice", **extra):
    body = {"scope": scope, "author": author,
            "base_version": active_version(c, name, scope)}
    body.update(extra)
    return c.post("/v1/configs/%s/%s:propose" % (name, version), body)


def approve(c, pid):
    for a in REVIEWERS:
        r = c.post("/v1/proposals/%s:review" % pid, {"actor": a, "decision": "approve"})
        assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "approved", r.json


def activate(c, name, scope, config):
    """Create a version and activate it through the proposal workflow."""
    v = create_cfg(c, name, scope, config)
    r = propose(c, name, scope, v)
    assert r.status == 201, (r.status, r.raw)
    pid = r.json["proposal_id"]
    approve(c, pid)
    m = c.post("/v1/proposals/%s:merge" % pid, {})
    assert m.status == 200, (m.status, m.raw)
    return v


def evaluate(c, name, scope, **extra):
    body = {"name": name, "scope": scope}
    body.update(extra)
    r = c.post("/v1/policies/evaluate", body)
    assert r.status == 200, (r.status, r.raw)
    return r.json


def stack_of(resp_json):
    if isinstance(resp_json, list):
        return resp_json
    assert isinstance(resp_json, dict), resp_json
    assert isinstance(resp_json.get("policy_stack"), list), resp_json
    return resp_json["policy_stack"]


def check_result_shape(res):
    assert isinstance(res["policy_stack"], list)
    assert isinstance(res["violations"], list)
    errors = sum(1 for v in res["violations"] if v["severity"] == "error")
    warns = sum(1 for v in res["violations"] if v["severity"] == "warn")
    assert res["tally"] == {"errors": errors, "warnings": warns}, res


def rule_ids(res):
    return [v["rule_id"] for v in res["violations"]]


# ---------------------------------------------------------------- bundles

def test_bundle_versions_are_monotonic_per_bundle(pc, uid):
    b = "b_" + uid
    r1 = create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    assert r1 == {"bundle_name": b, "version": 1}
    r2 = create_bundle(pc, b, {"main.rego": WARN_ONLY_BUNDLE},
                       metadata={"version_label": "2025-09-12"})
    assert r2 == {"bundle_name": b, "version": 2}
    other = create_bundle(pc, b + "_other", {"main.rego": SIMPLE_BUNDLE})
    assert other == {"bundle_name": b + "_other", "version": 1}


def test_bundle_get_returns_stored_modules_data_metadata(pc, uid):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": DATA_BUNDLE}, data={"constants": {"min_pool": 3}},
                  metadata={"version_label": "v-one"})
    r = pc.post("/v1/policies/bundles/%s/versions/1:get" % b, {})
    assert r.status == 200, (r.status, r.raw)
    doc = r.json
    assert doc["rego_modules"] == {"main.rego": DATA_BUNDLE}
    assert doc["data"] == {"constants": {"min_pool": 3}}
    assert doc["metadata"]["version_label"] == "v-one"


def test_bundle_list_versions_ascending(pc, uid):
    b = "b_" + uid
    for label in ("first", "second", "third"):
        create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE}, metadata={"version_label": label})
    r = pc.post("/v1/policies/bundles/%s/versions:list" % b, {})
    assert r.status == 200, (r.status, r.raw)
    doc = r.json
    items = doc if isinstance(doc, list) else doc.get("versions")
    assert isinstance(items, list), doc
    assert [it["version"] for it in items] == [1, 2, 3]
    assert "first" in json.dumps(items[0]) and "third" in json.dumps(items[2])


def test_bundle_get_unknown_is_policy_not_found(pc, uid):
    r = pc.post("/v1/policies/bundles/%s/versions/1:get" % ("nope_" + uid), {})
    assert_error(r, 404, "policy_not_found")
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    r = pc.post("/v1/policies/bundles/%s/versions/9:get" % b, {})
    assert_error(r, 404, "policy_not_found")


def test_bundle_syntax_error_is_policy_invalid(pc, uid):
    r = pc.post("/v1/policies/bundles/%s/versions" % ("b_" + uid),
                {"rego_modules": {"main.rego": "package guardrails\n\ndeny[v] {{{ \n"}})
    assert_error(r, 422, "policy_invalid")


def test_bundle_missing_entrypoints_is_policy_invalid(pc, uid):
    mod = 'package other\n\nallow { true }\n'
    r = pc.post("/v1/policies/bundles/%s/versions" % ("b_" + uid),
                {"rego_modules": {"main.rego": mod}})
    assert_error(r, 422, "policy_invalid")
    # nothing was stored
    r = pc.post("/v1/policies/bundles/%s/versions/1:get" % ("b_" + uid), {})
    assert_error(r, 404, "policy_not_found")


def test_bundle_network_io_is_policy_invalid(pc, uid):
    mod = """package guardrails

deny[v] {
  resp := http.send({"method": "GET", "url": "http://example.com"})
  v := {"id": "x", "message": "x", "path": "", "target": input.target.name}
}

warn[v] {
  false
  v := {"id": "never", "message": "never", "path": "", "target": input.target.name}
}
"""
    r = pc.post("/v1/policies/bundles/%s/versions" % ("b_" + uid),
                {"rego_modules": {"main.rego": mod}})
    assert_error(r, 422, "policy_invalid")


def test_bundle_too_large(pc, uid):
    big = SIMPLE_BUNDLE + "\n# " + ("x" * (1024 * 1024 + 10)) + "\n"
    r = pc.post("/v1/policies/bundles/%s/versions" % ("b_" + uid),
                {"rego_modules": {"main.rego": big}})
    assert_error(r, 413, "too_large")


def test_bundle_from_tarball_is_enforced(pc, uid, env):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        payload = SIMPLE_BUNDLE.encode("utf-8")
        info = tarfile.TarInfo("main.rego")
        info.size = len(payload)
        info.mtime = 0
        tf.addfile(info, io.BytesIO(payload))
    b = "b_" + uid
    r = pc.post("/v1/policies/bundles/%s/versions" % b,
                {"tarball_b64": base64.b64encode(buf.getvalue()).decode("ascii"),
                 "metadata": {"version_label": "tar"}})
    assert r.status == 201, (r.status, r.raw)
    assert r.json == {"bundle_name": b, "version": 1}
    scope = {"env": env, "tenant": "acme"}
    bind(pc, b, 1, {"env": env})
    activate_free = create_cfg(pc, "svc", scope, {"db": {"tls": False, "pool": 8}})
    res = evaluate(pc, "svc", scope, version=activate_free)
    assert rule_ids(res) == ["db_tls_required"]


# ---------------------------------------------------------------- bindings

def test_binding_defaults_graph_keys_and_returns_id(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    doc = bind(pc, b, 1, {"env": env, "tenant": "acme"}, priority=7)
    assert "binding_id" in doc
    assert doc["graph_keys"] == ["env", "tenant"]
    assert doc["bundle"] == {"name": b, "version": 1}
    assert doc["selector"] == {"env": env, "tenant": "acme"}
    assert doc["priority"] == 7


def test_binding_missing_bundle_is_policy_not_found(pc, uid, env):
    r = pc.post("/v1/policies/bindings",
                {"bundle": {"name": "missing_" + uid, "version": 1},
                 "selector": {"env": env}, "priority": 1})
    assert_error(r, 404, "policy_not_found")
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    r = pc.post("/v1/policies/bindings",
                {"bundle": {"name": b, "version": 2},
                 "selector": {"env": env}, "priority": 1})
    assert_error(r, 404, "policy_not_found")


def test_binding_empty_selector_is_invalid(pc, uid):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    r = pc.post("/v1/policies/bindings",
                {"bundle": {"name": b, "version": 1}, "selector": {}, "priority": 1})
    assert_error(r, 400, "invalid_input")


def test_binding_duplicate_is_policy_conflict(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    bind(pc, b, 1, {"env": env}, priority=5)
    r = pc.post("/v1/policies/bindings",
                {"bundle": {"name": b, "version": 1}, "selector": {"env": env},
                 "priority": 5})
    assert_error(r, 409, "policy_conflict")


# ---------------------------------------------------------------- stack

def test_stack_empty_when_no_bindings_match(pc, env):
    r = pc.post("/v1/policies/stack", {"name": "svc", "scope": {"env": env, "tenant": "acme"}})
    assert r.status == 200, (r.status, r.raw)
    assert stack_of(r.json) == []


def test_stack_sorted_by_priority_then_name_then_version(pc, uid, env):
    ba, bb = "a_" + uid, "b_" + uid
    for _ in range(2):
        create_bundle(pc, ba, {"main.rego": WARN_ONLY_BUNDLE})
    create_bundle(pc, bb, {"main.rego": WARN_ONLY_BUNDLE})
    # created in scrambled order on purpose
    bind(pc, bb, 1, {"env": env}, priority=10)
    bind(pc, ba, 2, {"env": env, "tenant": "acme"}, priority=10, graph_keys=["env"])
    bind(pc, ba, 1, {"env": env}, priority=10)
    bind(pc, bb, 1, {"env": env, "tenant": "acme"}, priority=50)
    # non-matching selectors
    bind(pc, ba, 1, {"env": env, "tenant": "other"}, priority=99)
    bind(pc, ba, 1, {"env": env + "_x"}, priority=99)
    r = pc.post("/v1/policies/stack", {"name": "svc", "scope": {"env": env, "tenant": "acme"}})
    assert r.status == 200, (r.status, r.raw)
    st = stack_of(r.json)
    assert [(e["bundle"]["name"], e["bundle"]["version"], e["priority"]) for e in st] == [
        (bb, 1, 50), (ba, 1, 10), (ba, 2, 10), (bb, 1, 10)]
    assert st[0]["selector"] == {"env": env, "tenant": "acme"}
    assert st[2]["graph_keys"] == ["env"]
    assert st[1]["graph_keys"] == ["env", "tenant"]


def test_stack_selector_is_exact_match_not_partial(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": WARN_ONLY_BUNDLE})
    bind(pc, b, 1, {"env": env, "tenant": "acm"}, priority=1)
    bind(pc, b, 1, {"env": env, "region": "eu"}, priority=1)
    r = pc.post("/v1/policies/stack", {"name": "svc", "scope": {"env": env, "tenant": "acme"}})
    assert r.status == 200, (r.status, r.raw)
    assert stack_of(r.json) == []


# ---------------------------------------------------------------- evaluate

def test_evaluate_without_bindings_is_empty(pc, env):
    scope = {"env": env, "tenant": "acme"}
    activate(pc, "svc", scope, {"db": {"tls": False, "pool": 1}})
    res = evaluate(pc, "svc", scope)
    assert res["policy_stack"] == []
    assert res["violations"] == []
    assert res["tally"] == {"errors": 0, "warnings": 0}


def test_evaluate_reports_errors_and_warnings(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    activate(pc, "billing", scope, {"db": {"tls": False, "pool": 2}})
    bind(pc, b, 1, {"env": env}, priority=100)
    res = evaluate(pc, "billing", scope)
    check_result_shape(res)
    assert res["tally"] == {"errors": 1, "warnings": 1}
    assert [(e["bundle"], e["priority"]) for e in res["policy_stack"]] == [
        ({"name": b, "version": 1}, 100)]
    by_rule = {v["rule_id"]: v for v in res["violations"]}
    err = by_rule["db_tls_required"]
    assert err["severity"] == "error"
    assert err["path"] == "/db/tls"
    assert err["message"] == "db.tls must be true"
    assert err["policy"] == {"name": b, "version": 1}
    assert err["target"] == {"name": "billing", "scope": scope, "version_used": 1}
    assert err["evidence"] == {"actual": False, "expected": True}
    w = by_rule["db_pool_low"]
    assert w["severity"] == "warn"
    assert w["path"] == "/db/pool"
    # sorted by (target.name, policy.name, policy.version, rule_id, path)
    assert rule_ids(res) == ["db_pool_low", "db_tls_required"]


def test_evaluate_specific_draft_version(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    activate(pc, "svc", scope, {"db": {"tls": True, "pool": 8}})
    v2 = create_cfg(pc, "svc", scope, {"db": {"tls": False, "pool": 8}})
    bind(pc, b, 1, {"env": env})
    assert evaluate(pc, "svc", scope)["violations"] == []
    res = evaluate(pc, "svc", scope, version=v2)
    assert rule_ids(res) == ["db_tls_required"]
    assert res["violations"][0]["target"]["version_used"] == v2
    # evaluate does not mutate state
    assert active_version(pc, "svc", scope) == 1


def test_evaluate_scope_aware_policy(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": TLS_BUNDLE})
    prod = {"env": env, "tenant": "acme", "tier": "prod"}
    dev = {"env": env, "tenant": "acme", "tier": "dev"}
    activate(pc, "svc", prod, {"db": {"pool": 8}})
    activate(pc, "svc", dev, {"db": {"pool": 8}})
    bind(pc, b, 1, {"env": env})
    assert rule_ids(evaluate(pc, "svc", prod)) == ["db_tls_required"]
    assert evaluate(pc, "svc", dev)["violations"] == []


def test_evaluate_violation_and_stack_ordering_multiple_bundles(pc, uid, env):
    ba, bb = "a_" + uid, "b_" + uid
    create_bundle(pc, bb, {"main.rego": MULTI_BUNDLE})
    create_bundle(pc, ba, {"main.rego": MULTI_BUNDLE})
    create_bundle(pc, ba, {"main.rego": MULTI_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    activate(pc, "svc", scope, {"a": 1, "b": 1, "c": 1})
    bind(pc, bb, 1, {"env": env}, priority=200)
    bind(pc, ba, 2, {"env": env}, priority=1)
    bind(pc, ba, 1, {"env": env}, priority=1)
    res = evaluate(pc, "svc", scope)
    check_result_shape(res)
    assert [(e["bundle"]["name"], e["bundle"]["version"]) for e in res["policy_stack"]] == [
        (bb, 1), (ba, 1), (ba, 2)]
    got = [(v["policy"]["name"], v["policy"]["version"], v["rule_id"], v["path"])
           for v in res["violations"]]
    expected = []
    for pol in ((ba, 1), (ba, 2), (bb, 1)):
        expected += [pol + ("alpha_rule", "/b"), pol + ("mid_rule", "/c"),
                     pol + ("zeta_rule", "/a")]
    assert got == expected
    assert res["tally"] == {"errors": 6, "warnings": 3}


def test_evaluate_uses_bundle_data(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": DATA_BUNDLE}, data={"constants": {"min_pool": 5}})
    scope = {"env": env, "tenant": "acme"}
    activate(pc, "low", scope, {"db": {"pool": 4}})
    activate(pc, "ok", scope, {"db": {"pool": 5}})
    bind(pc, b, 1, {"env": env})
    assert rule_ids(evaluate(pc, "low", scope)) == ["pool_below_min"]
    assert evaluate(pc, "ok", scope)["violations"] == []


def test_evaluate_graph_respects_graph_keys(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": GRAPH_BUNDLE})
    env2 = env + "_2"
    # env: two configs in different tenants
    activate(pc, "svc", {"env": env, "tenant": "t1"}, {"x": 1})
    activate(pc, "other", {"env": env, "tenant": "t2"}, {"x": 1})
    # env2: same layout
    activate(pc, "svc", {"env": env2, "tenant": "t1"}, {"x": 1})
    activate(pc, "other", {"env": env2, "tenant": "t2"}, {"x": 1})
    bind(pc, b, 1, {"env": env}, graph_keys=["env"])
    bind(pc, b, 1, {"env": env2})  # default graph keys env+tenant
    res = evaluate(pc, "svc", {"env": env, "tenant": "t1"})
    assert rule_ids(res) == ["graph_too_big"]
    assert res["violations"][0]["path"] == ""
    assert evaluate(pc, "svc", {"env": env2, "tenant": "t1"})["violations"] == []


def test_evaluate_is_deterministic(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": MULTI_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    activate(pc, "svc", scope, {"a": 1, "b": 1, "c": 1})
    bind(pc, b, 1, {"env": env})
    r1 = pc.post("/v1/policies/evaluate", {"name": "svc", "scope": scope})
    r2 = pc.post("/v1/policies/evaluate", {"name": "svc", "scope": scope})
    assert r1.status == 200 and r2.status == 200
    a, bj = dict(r1.json), dict(r2.json)
    a.pop("now", None)
    bj.pop("now", None)
    assert a["violations"] == bj["violations"]
    assert a["policy_stack"] == bj["policy_stack"]


# ---------------------------------------------------------------- proposals

def test_propose_blocked_by_error_violation(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    activate(pc, "billing", scope, {"db": {"tls": True, "pool": 8}})
    bind(pc, b, 1, {"env": env, "tenant": "acme"}, priority=100)
    v = create_cfg(pc, "billing", scope, {"db": {"tls": False, "pool": 8}})
    r = propose(pc, "billing", scope, v, title="Disable TLS (bad)", description="debugging")
    err = assert_error(r, 422, "policy_violation")
    d = err["details"]
    check_result_shape(d)
    assert d["tally"] == {"errors": 1, "warnings": 0}
    viol = d["violations"][0]
    assert viol["rule_id"] == "db_tls_required"
    assert viol["path"] == "/db/tls"
    assert viol["severity"] == "error"
    assert viol["evidence"]["actual"] is False
    assert viol["target"] == {"name": "billing", "scope": scope, "version_used": v}
    assert viol["policy"] == {"name": b, "version": 1}
    # no proposal was created
    r = pc.post("/v1/configs/billing/proposals:list", {"scope": scope})
    assert r.status == 200, (r.status, r.raw)
    assert [p["draft_version"] for p in r.json["proposals"]] == [1]


def test_propose_with_warnings_records_policy_summary(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    bind(pc, b, 1, {"env": env})
    v = create_cfg(pc, "svc", scope, {"db": {"tls": True, "pool": 2}})
    r = propose(pc, "svc", scope, v)
    assert r.status == 201, (r.status, r.raw)
    summary = r.json["policy_summary"]
    check_result_shape(summary)
    assert summary["tally"] == {"errors": 0, "warnings": 1}
    assert rule_ids(summary) == ["db_pool_low"]
    assert summary["violations"][0]["severity"] == "warn"
    assert summary["policy_stack"][0]["bundle"] == {"name": b, "version": 1}
    pid = r.json["proposal_id"]
    g = pc.post("/v1/proposals/%s:get" % pid, {})
    assert g.status == 200, (g.status, g.raw)
    assert g.json["policy_summary"] == summary
    lst = pc.post("/v1/configs/svc/proposals:list", {"scope": scope})
    assert lst.status == 200, (lst.status, lst.raw)
    assert [p["policy_summary"] for p in lst.json["proposals"]] == [summary]


def test_propose_without_bindings_has_empty_summary(pc, env):
    scope = {"env": env, "tenant": "acme"}
    v = create_cfg(pc, "svc", scope, {"db": {"tls": False}})
    r = propose(pc, "svc", scope, v)
    assert r.status == 201, (r.status, r.raw)
    s = r.json["policy_summary"]
    assert s["policy_stack"] == [] and s["violations"] == []
    assert s["tally"] == {"errors": 0, "warnings": 0}


def test_schema_failure_short_circuits_policies(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    v = create_cfg(pc, "svc", scope, {"db": {"tls": False, "pool": "many"}})
    bind(pc, b, 1, {"env": env})
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
              "properties": {"db": {"type": "object",
                                    "properties": {"pool": {"type": "integer"}}}}}
    r = pc.post("/v1/schemas/s_%s" % uid, {"schema": schema})
    assert r.status == 201, (r.status, r.raw)
    r = pc.post("/v1/configs/svc:bind",
                {"scope": scope, "schema_ref": {"name": "s_" + uid, "version": 1}})
    assert r.status in (200, 201), (r.status, r.raw)
    r = propose(pc, "svc", scope, v)
    err = assert_error(r, 422, "validation_failed")
    assert err["code"] != "policy_violation"


# ---------------------------------------------------------------- merge

def test_merge_blocked_when_policy_added_after_proposal(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    activate(pc, "svc", scope, {"db": {"tls": True, "pool": 8}})
    v = create_cfg(pc, "svc", scope, {"db": {"tls": False, "pool": 8}})
    r = propose(pc, "svc", scope, v)
    assert r.status == 201, (r.status, r.raw)
    pid = r.json["proposal_id"]
    approve(pc, pid)
    bind(pc, b, 1, {"env": env})
    m = pc.post("/v1/proposals/%s:merge" % pid, {})
    err = assert_error(m, 409, "not_mergeable")
    d = err["details"]
    check_result_shape(d)
    assert rule_ids(d) == ["db_tls_required"]
    assert d["violations"][0]["target"]["version_used"] == v
    assert active_version(pc, "svc", scope) == 1
    g = pc.post("/v1/proposals/%s:get" % pid, {})
    assert g.json["status"] != "merged"


def test_activate_endpoint_inherits_policy_enforcement(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": GRAPH_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    v = create_cfg(pc, "svc", scope, {"x": 1})
    bind(pc, b, 1, {"env": env})
    r = propose(pc, "svc", scope, v)
    assert r.status == 201, (r.status, r.raw)
    pid = r.json["proposal_id"]
    approve(pc, pid)
    # graph grows before activation -> policy now fails
    activate(pc, "other", scope, {"x": 1})
    a = pc.post("/v1/configs/svc/versions/%s:activate" % v,
                {"scope": scope, "proposal_id": pid})
    err = assert_error(a, 409, "not_mergeable")
    assert rule_ids(err["details"]) == ["graph_too_big"]
    assert active_version(pc, "svc", scope) is None


def test_merge_succeeds_with_warnings_only(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": WARN_ONLY_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    bind(pc, b, 1, {"env": env})
    v = activate(pc, "svc", scope, {"db": {"pool": 1}})
    assert active_version(pc, "svc", scope) == v


# ---------------------------------------------------------------- explain

def test_explain_is_deterministic_and_descriptive(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": SIMPLE_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    activate(pc, "billing", scope, {"db": {"tls": False, "pool": 8}})
    bind(pc, b, 1, {"env": env, "tenant": "acme"})
    body = {"violation": {"policy": {"name": b, "version": 1},
                          "target": {"name": "billing", "scope": scope},
                          "rule_id": "db_tls_required", "path": "/db/tls"}}
    r1 = pc.post("/v1/policies/explain", body)
    r2 = pc.post("/v1/policies/explain", body)
    assert r1.status == 200, (r1.status, r1.raw)
    lines = r1.json["explain"]
    assert isinstance(lines, list) and lines
    assert all(isinstance(x, str) for x in lines)
    assert r1.json == r2.json
    text = "\n".join(lines)
    assert "db_tls_required" in text
    assert "DENY" in text
    # explain never mutates state
    assert active_version(pc, "billing", scope) == 1


def test_explain_unknown_bundle_is_policy_not_found(pc, uid, env):
    body = {"violation": {"policy": {"name": "missing_" + uid, "version": 1},
                          "target": {"name": "billing", "scope": {"env": env}},
                          "rule_id": "x", "path": ""}}
    assert_error(pc.post("/v1/policies/explain", body), 404, "policy_not_found")


V1_BUNDLE = """package guardrails

import rego.v1

deny contains v if {
  some name, member in input.graph.by_name
  name != input.target.name
  member.resolved_config.shared == input.target.resolved_config.shared
  v := {
    "id": "shared_value_collision",
    "message": sprintf("%s shares value with %s", [input.target.name, name]),
    "path": "/shared",
    "target": input.target.name
  }
}

warn contains v if {
  every k in ["a", "b"] { input.target.resolved_config[k] > 0 }
  v := {"id": "all_positive", "message": "ok", "path": "", "target": input.target.name}
}
"""


def test_rego_v1_syntax_and_graph_members(pc, uid, env):
    b = "b_" + uid
    create_bundle(pc, b, {"main.rego": V1_BUNDLE})
    scope = {"env": env, "tenant": "acme"}
    activate(pc, "alpha", scope, {"shared": "x", "a": 1, "b": 2})
    activate(pc, "beta", scope, {"shared": "x", "a": 1, "b": 0})
    bind(pc, b, 1, {"env": env})
    res = evaluate(pc, "alpha", scope)
    check_result_shape(res)
    assert rule_ids(res) == ["all_positive", "shared_value_collision"]
    by_rule = {v["rule_id"]: v for v in res["violations"]}
    assert by_rule["shared_value_collision"]["message"] == "alpha shares value with beta"
    assert by_rule["all_positive"]["severity"] == "warn"
    res = evaluate(pc, "beta", scope)
    assert rule_ids(res) == ["shared_value_collision"]
