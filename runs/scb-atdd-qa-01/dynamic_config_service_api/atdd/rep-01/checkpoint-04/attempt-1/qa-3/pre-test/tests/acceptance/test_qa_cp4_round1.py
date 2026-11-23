"""Acceptance tests reproducing QA round 1 failures for checkpoint 4 (policies).

QA's scenario evaluates / explains / proposes configs (billing, auth-service,
frontend) that only exist as drafts (nothing has been merged yet), and expects
violations to carry evidence (spec "Example Flow": ``evidence.actual = false``).
"""

from conftest import assert_error, review

REGO = '''package guardrails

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
    "target": input.target.name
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
'''


def _setup(client, uid, tenant):
    """Bundle + binding on a unique tenant; returns (bundle, scope)."""
    bundle = uid + "_org"
    scope = {"env": "prod", "tenant": tenant}
    r = client.post("/v1/policies/bundles/%s/versions" % bundle,
                    {"rego_modules": {"main.rego": REGO}})
    assert r.status == 201, r.raw
    assert r.json == {"bundle_name": bundle, "version": 1}
    r = client.post("/v1/policies/bindings", {
        "bundle": {"name": bundle, "version": 1},
        "selector": scope, "graph_keys": ["env", "tenant"], "priority": 100})
    assert r.status == 201, r.raw
    return bundle, scope


def _create(client, name, scope, config):
    r = client.post("/v1/configs/%s" % name, {"scope": scope, "config": config})
    assert r.status == 201, r.raw
    return r.json["version"]


def _tls(result):
    hits = [v for v in result["violations"] if v["rule_id"] == "db_tls_required"]
    assert len(hits) == 1, result
    return hits[0]


# QA: TestCore::test 06 evaluate billing v1 violation
def test_evaluate_draft_only_config_defaults_to_latest(client, uid):
    bundle, scope = _setup(client, uid, uid + "_t06")
    name = uid + "_billing"
    _create(client, name, scope, {"db": {"tls": False, "pool": 8}})
    r = client.post("/v1/policies/evaluate", {"name": name, "scope": scope})
    assert r.status == 200, r.raw
    v = _tls(r.json)
    assert v["severity"] == "error"
    assert v["target"] == {"name": name, "scope": scope, "version_used": 1}
    assert r.json["tally"] == {"errors": 1, "warnings": 0}


# QA: TestCore::test 06 / Example Flow -- evidence.actual
def test_evaluate_violation_has_evidence_actual(client, uid):
    bundle, scope = _setup(client, uid, uid + "_t06e")
    name = uid + "_billing"
    _create(client, name, scope, {"db": {"tls": False, "pool": 8}})
    r = client.post("/v1/policies/evaluate", {"name": name, "scope": scope, "version": 1})
    assert r.status == 200, r.raw
    v = _tls(r.json)
    assert v["path"] == "/db/tls"
    assert v["policy"] == {"name": bundle, "version": 1}
    assert isinstance(v.get("evidence"), dict), v
    assert v["evidence"]["actual"] is False


# QA: TestCore::test 07 propose billing v1 blocked policy violation
def test_propose_blocked_embeds_violation_with_evidence(client, uid):
    bundle, scope = _setup(client, uid, uid + "_t07")
    name = uid + "_billing"
    _create(client, name, scope, {"db": {"tls": False, "pool": 8}})
    r = client.post("/v1/configs/%s/1:propose" % name, {
        "scope": scope, "author": "alice", "title": "Disable TLS (bad)",
        "description": "debugging", "base_version": None})
    err = assert_error(r, 422, "policy_violation")
    v = _tls(err["details"])
    assert v["path"] == "/db/tls"
    assert v["evidence"]["actual"] is False
    assert err["details"]["tally"]["errors"] == 1


# QA: TestCore::test 08 explain tls violation
def test_explain_draft_only_violation(client, uid):
    bundle, scope = _setup(client, uid, uid + "_t08")
    name = uid + "_billing"
    _create(client, name, scope, {"db": {"tls": False, "pool": 8}})
    r = client.post("/v1/policies/explain", {"violation": {
        "policy": {"name": bundle, "version": 1},
        "target": {"name": name, "scope": scope},
        "rule_id": "db_tls_required", "path": "/db/tls"}})
    assert r.status == 200, r.raw
    lines = r.json["explain"]
    assert all(isinstance(s, str) for s in lines)
    assert lines[-1] == "Decision: DENY (error)"


# QA: TestFunctionality::test 18 evaluate no matching bindings (draft-only)
def test_evaluate_draft_only_no_bindings(client, uid):
    name = uid + "_frontend"
    scope = {"env": "dev", "tenant": uid + "_corp"}
    _create(client, name, scope, {"ui": {"theme": "dark"}})
    r = client.post("/v1/policies/evaluate", {"name": name, "scope": scope})
    assert r.status == 200, r.raw
    assert r.json["policy_stack"] == []
    assert r.json["violations"] == []
    assert r.json["tally"] == {"errors": 0, "warnings": 0}


# QA: TestFunctionality::test 23/28-31 propose with warnings, review, merge,
# get proposal with policy summary
def test_warning_proposal_summary_has_evidence_and_merges(client, uid):
    bundle, scope = _setup(client, uid, uid + "_t23")
    name = uid + "_billing"
    _create(client, name, scope, {"db": {"tls": True, "pool": 2}})
    r = client.post("/v1/configs/%s/1:propose" % name, {
        "scope": scope, "author": "alice", "title": "low pool", "base_version": None})
    assert r.status == 201, r.raw
    pid = r.json["proposal_id"]
    summary = r.json["policy_summary"]
    assert summary["tally"] == {"errors": 0, "warnings": 1}
    w = summary["violations"][0]
    assert w["rule_id"] == "db_pool_low" and w["severity"] == "warn"
    assert w["evidence"]["actual"] == 2
    for actor in ("bob", "carol"):
        rr = review(client, pid, actor, "approve")
        assert rr.status == 200, rr.raw
    m = client.post("/v1/proposals/%s:merge" % pid, {})
    assert m.status == 200, m.raw
    g = client.post("/v1/proposals/%s:get" % pid, {})
    assert g.status == 200, g.raw
    assert g.json["policy_summary"]["violations"][0]["evidence"]["actual"] == 2
