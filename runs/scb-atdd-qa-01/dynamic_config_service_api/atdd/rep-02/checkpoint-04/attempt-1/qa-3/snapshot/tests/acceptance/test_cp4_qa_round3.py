"""QA round 3 (guardrails checkpoint) regressions.

After rounds 1 and 2 QA still sees ``404 not_found`` / ``"config not found"``
from ``/v1/policies/evaluate`` for every config its guardrail scenarios use
(billing, auth-service, frontend, bulk-service), and every propose / review /
merge scenario built on those configs fails too. Every QA scenario that does
not need a stored config (bundles, bindings, stack, explain) passes. So QA's
config-creation requests still store nothing.

Rounds 1 and 2 made the create body tolerant (extra fields, explicit
``null``s, ``raw_format`` next to ``config``). Those bodies are accepted now,
so the remaining difference must be the request path. This checkpoint
addresses config versions as a collection under ``/versions``
(``/v1/configs/{name}/versions/{version}:activate``), and it creates policy
bundle versions with ``POST /v1/policies/bundles/{name}/versions``. A client
modeled on that creates config versions with
``POST /v1/configs/{name}/versions``, or with a trailing slash on the
collection path (``POST /v1/configs/{name}/``). The delivered server answers
both with ``400 invalid_input`` ("version must be a positive integer") and
stores nothing. These paths must create a version exactly like
``POST /v1/configs/{name}``.
"""

import pytest

from test_cp4_guardrails import bind, bname, create_bundle, evaluate, propose, scope_for

PATHS = ["/v1/configs/%s/versions", "/v1/configs/%s/"]


def _ids(p):
    return "versions" if p.endswith("versions") else "trailing_slash"


def _create(client, path, name, scope, config):
    r = client.post(path % name, {"scope": scope, "config": config})
    assert r.status == 201, r
    return r


def _policy(client, uid):
    b = bname(uid)
    r = create_bundle(client, b)
    assert r.status == 201, r
    v = r.json["version"]
    r = bind(client, b, v, {"env": "prod", "tenant": uid})
    assert r.status == 201, r
    return b, v


@pytest.mark.parametrize("path", PATHS, ids=_ids)
def test_create_version_via_collection_path(client, uid, path):
    sc = scope_for(uid)
    r = _create(client, path, uid, sc, {"db": {"tls": True, "pool": 10}})
    assert r.json["name"] == uid, r
    assert r.json["scope"] == sc, r
    assert r.json["version"] == 1, r
    r = _create(client, path, uid, sc, {"db": {"tls": True, "pool": 12}})
    assert r.json["version"] == 2, r
    r = client.post("/v1/configs/%s/1" % uid, {"scope": sc})
    assert r.status == 200, r
    assert r.json["config"] == {"db": {"tls": True, "pool": 10}}, r


@pytest.mark.parametrize("path", PATHS, ids=_ids)
def test_evaluate_violation_after_collection_create(client, uid, path):
    """QA 'test 06 evaluate billing v1 violation'."""
    sc = scope_for(uid)
    b, bv = _policy(client, uid)
    _create(client, path, uid, sc, {"db": {"tls": False, "pool": 10}})
    r = evaluate(client, uid, sc, version=1)
    assert r.status == 200, r
    assert r.json["tally"] == {"errors": 1, "warnings": 0}, r
    viol = r.json["violations"][0]
    assert viol["rule_id"] == "db_tls_required", r
    assert viol["path"] == "/db/tls", r
    assert viol["policy"] == {"name": b, "version": bv}, r


@pytest.mark.parametrize("path", PATHS, ids=_ids)
def test_evaluate_no_bindings_after_collection_create(client, uid, path):
    """QA 'test 18 evaluate no matching bindings'."""
    sc = scope_for(uid, env="dev")
    _create(client, path, uid, sc, {"ui": {"theme": "dark"}})
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    assert r.json["policy_stack"] == [], r
    assert r.json["violations"] == [], r
    assert r.json["tally"] == {"errors": 0, "warnings": 0}, r


@pytest.mark.parametrize("path", PATHS, ids=_ids)
def test_propose_blocked_after_collection_create(client, uid, path):
    """QA 'test 07 propose billing v1 blocked policy violation'."""
    sc = scope_for(uid)
    _policy(client, uid)
    _create(client, path, uid, sc, {"db": {"tls": False, "pool": 10}})
    r = propose(client, uid, 1, sc, title="Disable TLS (bad)", description="debugging")
    assert r.status == 422, r
    err = r.json["error"]
    assert err["code"] == "policy_violation", r
    assert "db_tls_required" in [v["rule_id"] for v in err["details"]["violations"]], r


@pytest.mark.parametrize("path", PATHS, ids=_ids)
def test_propose_review_merge_after_collection_create(client, uid, path):
    """QA 'propose billing v2' / reviews / 'merge billing v3' / 'get proposal
    with policy summary'."""
    sc = scope_for(uid)
    _policy(client, uid)
    _create(client, path, uid, sc, {"db": {"tls": True, "pool": 10}})
    r = propose(client, uid, 1, sc, title="enable TLS", description="fix")
    assert r.status == 201, r
    pid = r.json["proposal_id"]
    assert r.json["policy_summary"]["tally"]["errors"] == 0, r
    for actor in ("bob", "carol"):
        r = client.post("/v1/proposals/%d:review" % pid, {"actor": actor, "decision": "approve"})
        assert r.status == 200, r
    r = client.post("/v1/proposals/%d:merge" % pid, {})
    assert r.status == 200, r
    r = client.post("/v1/proposals/%d:get" % pid, {})
    assert r.status == 200, r
    assert r.json["status"] == "merged", r
    assert "policy_summary" in r.json, r
    r = client.resolve(uid, sc)
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"db": {"tls": True, "pool": 10}}, r
