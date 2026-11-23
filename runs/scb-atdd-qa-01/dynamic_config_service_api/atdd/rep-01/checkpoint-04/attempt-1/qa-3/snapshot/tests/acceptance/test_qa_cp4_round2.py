"""QA round 2 (checkpoint 4) regressions.

Round 1 assumed QA's configs existed only as drafts; the service now evaluates
drafts, yet QA still gets ``404 not_found "config not found"`` for the exact
(name, scope) it evaluates/explains/proposes, right after its creation steps
reported success.  The store never deletes identities, so the configs were
stored under a *different* identity.  The config route swallows any unknown
``:verb`` suffix into the config name (``POST /v1/configs/billing:create``
answers 201 and stores a config literally named ``billing:create``), so a
"successful" creation leaves ``billing`` missing and every later policy step
fails with 404 / no proposal.

The first group pins that unknown config actions must never silently create
a differently-named identity.  The second group replays QA's whole policy
scenario (TestCore 06-10, TestFunctionality 16-31) end to end on a single
identity so the chained steps are covered together.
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


# ---------------------------------------------------------------------------
# Unknown action suffixes must not create a config under a mangled name
# ---------------------------------------------------------------------------

def test_unknown_config_action_does_not_create_mangled_identity(client, uid):
    scope = {"env": "prod", "tenant": uid}
    name = uid + "_billing"
    r = client.post("/v1/configs/%s:create" % name,
                    {"scope": scope, "config": {"db": {"tls": False}}})
    # whatever the answer, it must not be a config named "<name>:create"
    if r.status == 201:
        assert r.json["name"] == name, r.json
    else:
        assert_error(r, 404)
    mangled = client.post("/v1/configs/%s:create/1" % name, {"scope": scope})
    assert mangled.status != 200, "config stored under name %r: %r" % (
        name + ":create", mangled.raw)


def test_unknown_config_action_is_rejected_as_route_not_found(client, uid):
    scope = {"env": "prod", "tenant": uid}
    r = client.post("/v1/configs/%s:bogus" % uid, {"scope": scope, "config": {"a": 1}})
    assert_error(r, 404)
    r = client.post("/v1/configs/%s:bogus/1" % uid, {"scope": scope})
    assert_error(r, 404)


# ---------------------------------------------------------------------------
# Full QA policy scenario on one identity
# ---------------------------------------------------------------------------

def _post_ok(client, path, body, status):
    r = client.post(path, body)
    assert r.status == status, (path, r.status, r.raw)
    return r.json


def test_qa_policy_scenario_end_to_end(client, uid):
    bundle = uid + "_org"
    scope = {"env": "prod", "tenant": uid + "_acme"}
    name = "billing_" + uid
    _post_ok(client, "/v1/policies/bundles/%s/versions" % bundle,
             {"rego_modules": {"main.rego": REGO},
              "metadata": {"version_label": "2025-09-12"}}, 201)
    _post_ok(client, "/v1/policies/bindings",
             {"bundle": {"name": bundle, "version": 1}, "selector": scope,
              "graph_keys": ["env", "tenant"], "priority": 100}, 201)

    # v1: tls disabled
    v1 = _post_ok(client, "/v1/configs/%s" % name,
                  {"scope": scope, "config": {"db": {"tls": False, "pool": 8}}}, 201)
    assert v1["name"] == name and v1["version"] == 1

    # TestCore 06: evaluate v1
    ev = _post_ok(client, "/v1/policies/evaluate", {"name": name, "scope": scope}, 200)
    hits = [v for v in ev["violations"] if v["rule_id"] == "db_tls_required"]
    assert len(hits) == 1, ev
    assert hits[0]["path"] == "/db/tls" and hits[0]["severity"] == "error"
    assert hits[0]["evidence"]["actual"] is False
    assert ev["tally"] == {"errors": 1, "warnings": 0}

    # TestCore 07: propose v1 blocked
    r = client.post("/v1/configs/%s/1:propose" % name,
                    {"scope": scope, "author": "alice", "title": "Disable TLS (bad)",
                     "description": "debugging", "base_version": 0})
    err = assert_error(r, 422, "policy_violation")
    assert [v["rule_id"] for v in err["details"]["violations"]] == ["db_tls_required"]

    # TestCore 08: explain
    ex = _post_ok(client, "/v1/policies/explain", {"violation": {
        "policy": {"name": bundle, "version": 1},
        "target": {"name": name, "scope": scope},
        "rule_id": "db_tls_required", "path": "/db/tls"}}, 200)
    assert ex["explain"][-1] == "Decision: DENY (error)"

    # TestCore 09/10: v2 clean
    _post_ok(client, "/v1/configs/%s" % name,
             {"scope": scope, "config": {"db": {"tls": True, "pool": 8}}}, 201)
    ev = _post_ok(client, "/v1/policies/evaluate",
                  {"name": name, "scope": scope, "version": 2}, 200)
    assert ev["violations"] == [] and ev["tally"] == {"errors": 0, "warnings": 0}

    # TestFunctionality 22, 26, 27: propose v2, approve, merge
    p2 = _post_ok(client, "/v1/configs/%s/2:propose" % name,
                  {"scope": scope, "author": "alice", "base_version": 0}, 201)
    for actor in ("bob", "carol"):
        _post_ok(client, "/v1/proposals/%s:review" % p2["proposal_id"],
                 {"actor": actor, "decision": "approve"}, 200)
    _post_ok(client, "/v1/proposals/%s:merge" % p2["proposal_id"], {}, 200)

    # TestFunctionality 23, 28-31: v3 with warnings proposes, merges, keeps summary
    _post_ok(client, "/v1/configs/%s" % name,
             {"scope": scope, "config": {"db": {"tls": True, "pool": 2}}}, 201)
    p3 = _post_ok(client, "/v1/configs/%s/3:propose" % name,
                  {"scope": scope, "author": "bob", "base_version": 2}, 201)
    summary = p3["policy_summary"]
    assert [v["rule_id"] for v in summary["violations"]] == ["db_pool_low"]
    assert summary["tally"] == {"errors": 0, "warnings": 1}
    for actor in ("alice", "carol"):
        _post_ok(client, "/v1/proposals/%s:review" % p3["proposal_id"],
                 {"actor": actor, "decision": "approve"}, 200)
    m = _post_ok(client, "/v1/proposals/%s:merge" % p3["proposal_id"], {}, 200)
    assert m["activated_version"] == 3
    got = _post_ok(client, "/v1/proposals/%s:get" % p3["proposal_id"], {}, 200)
    assert got["policy_summary"]["tally"] == {"errors": 0, "warnings": 1}
