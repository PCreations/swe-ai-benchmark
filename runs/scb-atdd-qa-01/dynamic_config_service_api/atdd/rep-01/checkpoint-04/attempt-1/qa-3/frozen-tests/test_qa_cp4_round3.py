"""QA round 3 (checkpoint 4) regressions.

Rounds 1-2 ruled out draft-only targets and the ``:create`` suffix, yet every
QA policy step still gets ``404 not_found "config not found"`` for billing,
auth-service and frontend alike: none of QA's config versions was ever stored.

QA's URLs follow the collection style this checkpoint uses for bundles
(``POST /v1/policies/bundles/{name}/versions`` creates a version) and that QA
already used for activation/proposals in checkpoint 3
(``/v1/configs/{name}/versions/{version}:activate|:propose``).  Creating a config
version the same way, ``POST /v1/configs/{name}/versions``, is answered with
``400 invalid_input`` ("version must be a positive integer") because the path is
parsed as ``/{name}/{version}`` with version ``"versions"``, so nothing is stored
and every later evaluate / explain / propose / review / merge step fails.

These tests pin that ``POST /v1/configs/{name}/versions`` creates a new version
exactly like ``POST /v1/configs/{name}`` and replay QA's policy scenario
(TestCore 06-10, TestFunctionality 16-31) on configs created that way.
"""

from conftest import assert_error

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


def _ok(client, path, body, status):
    r = client.post(path, body)
    assert r.status == status, (path, r.status, r.raw)
    return r.json


def _create(client, name, scope, config):
    return _ok(client, "/v1/configs/%s/versions" % name,
               {"scope": scope, "config": config}, 201)


def _policies(client, uid, scope):
    bundle = uid + "_org"
    _ok(client, "/v1/policies/bundles/%s/versions" % bundle,
        {"rego_modules": {"main.rego": REGO},
         "metadata": {"version_label": "2025-09-12"}}, 201)
    _ok(client, "/v1/policies/bindings",
        {"bundle": {"name": bundle, "version": 1}, "selector": scope,
         "graph_keys": ["env", "tenant"], "priority": 100}, 201)
    return bundle


# ---------------------------------------------------------------------------
# Collection-style version creation
# ---------------------------------------------------------------------------

def test_create_version_via_versions_collection(client, uid):
    scope = {"env": "prod", "tenant": uid}
    v1 = _create(client, uid, scope, {"db": {"tls": False, "pool": 8}})
    assert v1["name"] == uid and v1["scope"] == scope and v1["version"] == 1
    v2 = _create(client, uid, scope, {"db": {"tls": True, "pool": 8}})
    assert v2["version"] == 2
    got = _ok(client, "/v1/configs/%s/1" % uid, {"scope": scope}, 200)
    assert got["config"] == {"db": {"tls": False, "pool": 8}}
    listed = _ok(client, "/v1/configs/%s:versions" % uid, {"scope": scope}, 200)
    assert [v["version"] for v in listed["versions"]] == [1, 2]


def test_versions_collection_and_plain_create_share_identity(client, uid):
    scope = {"env": "prod", "tenant": uid}
    _ok(client, "/v1/configs/%s" % uid, {"scope": scope, "config": {"a": 1}}, 201)
    v2 = _create(client, uid, scope, {"a": 2})
    assert v2["version"] == 2


def test_versions_collection_create_validates_input(client, uid):
    r = client.post("/v1/configs/%s/versions" % uid, {"config": {"a": 1}})
    assert_error(r, 400, "invalid_input")


# ---------------------------------------------------------------------------
# QA policy steps on configs created through /versions
# ---------------------------------------------------------------------------

def test_evaluate_config_created_via_versions(client, uid):
    scope = {"env": "prod", "tenant": uid + "_acme"}
    _policies(client, uid, scope)
    name = "billing_" + uid
    _create(client, name, scope, {"db": {"tls": False, "pool": 8}})
    ev = _ok(client, "/v1/policies/evaluate", {"name": name, "scope": scope}, 200)
    assert [v["rule_id"] for v in ev["violations"]] == ["db_tls_required"]
    assert ev["violations"][0]["evidence"]["actual"] is False
    assert ev["tally"] == {"errors": 1, "warnings": 0}


def test_evaluate_no_bindings_config_created_via_versions(client, uid):
    scope = {"env": "dev", "tenant": uid + "_test-corp"}
    name = "frontend_" + uid
    _create(client, name, scope, {"ui": {"theme": "dark"}})
    ev = _ok(client, "/v1/policies/evaluate", {"name": name, "scope": scope}, 200)
    assert ev["policy_stack"] == [] and ev["violations"] == []
    assert ev["tally"] == {"errors": 0, "warnings": 0}


def test_qa_policy_scenario_with_versions_collection(client, uid):
    scope = {"env": "prod", "tenant": uid + "_acme"}
    bundle = _policies(client, uid, scope)
    name = "billing_" + uid

    _create(client, name, scope, {"db": {"tls": False, "pool": 8}})

    # TestCore 07: propose v1 blocked
    r = client.post("/v1/configs/%s/versions/1:propose" % name,
                    {"scope": scope, "author": "alice", "title": "Disable TLS (bad)",
                     "description": "debugging", "base_version": 0})
    err = assert_error(r, 422, "policy_violation")
    assert [v["rule_id"] for v in err["details"]["violations"]] == ["db_tls_required"]

    # TestCore 08: explain
    ex = _ok(client, "/v1/policies/explain", {"violation": {
        "policy": {"name": bundle, "version": 1},
        "target": {"name": name, "scope": scope},
        "rule_id": "db_tls_required", "path": "/db/tls"}}, 200)
    assert ex["explain"][-1] == "Decision: DENY (error)"

    # TestCore 09/10 + TestFunctionality 19: v2 clean
    _create(client, name, scope, {"db": {"tls": True, "pool": 8}})
    ev = _ok(client, "/v1/policies/evaluate",
             {"name": name, "scope": scope, "version": 2}, 200)
    assert ev["violations"] == [] and ev["tally"] == {"errors": 0, "warnings": 0}

    # TestFunctionality 22, 26, 27: propose v2, approve twice, merge
    p2 = _ok(client, "/v1/configs/%s/versions/2:propose" % name,
             {"scope": scope, "author": "alice", "base_version": 0}, 201)
    for actor in ("bob", "carol"):
        _ok(client, "/v1/proposals/%s:review" % p2["proposal_id"],
            {"actor": actor, "decision": "approve"}, 200)
    _ok(client, "/v1/proposals/%s:merge" % p2["proposal_id"], {}, 200)

    # TestFunctionality 23, 28-31: v3 with warnings proposes, merges, keeps summary
    _create(client, name, scope, {"db": {"tls": True, "pool": 2}})
    p3 = _ok(client, "/v1/configs/%s/versions/3:propose" % name,
             {"scope": scope, "author": "bob", "base_version": 2}, 201)
    assert [v["rule_id"] for v in p3["policy_summary"]["violations"]] == ["db_pool_low"]
    for actor in ("alice", "carol"):
        _ok(client, "/v1/proposals/%s:review" % p3["proposal_id"],
            {"actor": actor, "decision": "approve"}, 200)
    m = _ok(client, "/v1/proposals/%s:merge" % p3["proposal_id"], {}, 200)
    assert m["activated_version"] == 3
    got = _ok(client, "/v1/proposals/%s:get" % p3["proposal_id"], {}, 200)
    assert got["policy_summary"]["tally"] == {"errors": 0, "warnings": 1}
