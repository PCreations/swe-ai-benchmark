"""QA round 1 (guardrails checkpoint) regressions.

QA's guardrail scenarios ("evaluate billing v1 violation", "evaluate billing v2
clean", "evaluate auth config all pass", "evaluate no matching bindings",
"evaluate bulk truncation", the propose/review/merge chain, ...) all failed
with ``404 not_found`` / ``"config not found"`` on ``/v1/policies/evaluate``.
That message is only produced when the (name, scope) pair was never stored,
so QA's create-version requests were rejected. The delivered server answers
``400 invalid_input`` ("unknown fields in body") for any create body field it
does not know, and QA's create bodies are known to carry extra fields (see
``test_qa_round2_raw_ingestion.py``). Extra, informational fields on a create
body must be ignored rather than rejecting the whole version.

Second, QA's scenarios evaluate a config whose only versions are still drafts
(v1 is evaluated before it is proposed, v2 after v1 was blocked) without
passing ``version``. With nothing active, evaluation has to fall back to the
latest version so the draft can be checked. The delivered server answers
``404`` ("config has no active version") instead.
"""

import pytest

from test_cp4_guardrails import (
    approve_all,
    bname,
    bind,
    create_bundle,
    evaluate,
    propose,
    scope_for,
)

EXTRA_FIELDS = [
    {"author": "alice"},
    {"title": "billing v1", "description": "initial billing config"},
    {"metadata": {"ticket": "OPS-1"}},
    {"labels": ["billing"]},
    {"created_by": "alice", "comment": "initial"},
]


def _setup_tls_policy(client, uid, selector=None):
    b = bname(uid)
    r = create_bundle(client, b)
    assert r.status == 201, r
    r = bind(client, b, r.json["version"], selector or {"env": "prod", "tenant": uid})
    assert r.status == 201, r
    return b


def _create(client, name, scope, config, **extra):
    r = client.create(name, scope, config, **extra)
    assert r.status == 201, r
    return r.json["version"]


@pytest.mark.parametrize("extra", EXTRA_FIELDS, ids=lambda e: "-".join(sorted(e)))
def test_create_accepts_extra_informational_fields(client, uid, extra):
    sc = scope_for(uid)
    _setup_tls_policy(client, uid)
    v = _create(client, uid, sc, {"db": {"tls": False, "pool": 10}}, **extra)
    assert v == 1
    r = evaluate(client, uid, sc, version=1)
    assert r.status == 200, r
    rules = [(x["rule_id"], x["severity"]) for x in r.json["violations"]]
    assert ("db_tls_required", "error") in rules, r


def test_evaluate_draft_only_config_without_version(client, uid):
    """QA 'test 06 evaluate billing v1 violation'."""
    sc = scope_for(uid)
    b = _setup_tls_policy(client, uid)
    _create(client, uid, sc, {"db": {"tls": False, "pool": 10}})
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    j = r.json
    assert j["tally"] == {"errors": 1, "warnings": 0}, r
    tls = j["violations"][0]
    assert tls["rule_id"] == "db_tls_required"
    assert tls["path"] == "/db/tls"
    assert tls["policy"]["name"] == b
    assert tls["target"] == {"name": uid, "scope": sc, "version_used": 1}
    assert tls["evidence"]["actual"] is False


def test_evaluate_defaults_to_latest_draft_when_nothing_active(client, uid):
    """QA 'test 10 evaluate billing v2 clean': v1 was blocked, v2 is clean."""
    sc = scope_for(uid)
    _setup_tls_policy(client, uid)
    _create(client, uid, sc, {"db": {"tls": False, "pool": 10}})
    r = propose(client, uid, 1, sc)
    assert r.status == 422, r
    assert r.json["error"]["code"] == "policy_violation", r
    _create(client, uid, sc, {"db": {"tls": True, "pool": 10}})
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    assert r.json["violations"] == [], r
    assert r.json["tally"] == {"errors": 0, "warnings": 0}, r


def test_evaluate_draft_only_config_no_matching_bindings(client, uid):
    """QA 'test 18 evaluate no matching bindings'."""
    sc = scope_for(uid, env="dev")
    _create(client, uid, sc, {"ui": {"theme": "dark"}}, author="alice")
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    assert r.json["policy_stack"] == [], r
    assert r.json["violations"] == [], r
    assert r.json["tally"] == {"errors": 0, "warnings": 0}, r


def test_full_flow_with_extra_create_fields(client, uid):
    """QA 'test 07 propose blocked' .. 'test 31 get proposal with policy summary'."""
    sc = scope_for(uid)
    _setup_tls_policy(client, uid)
    meta = {"author": "alice", "description": "billing config"}
    v1 = _create(client, uid, sc, {"db": {"tls": False, "pool": 10}}, **meta)
    r = propose(client, uid, v1, sc, title="Disable TLS (bad)", description="debugging")
    assert r.status == 422, r
    assert r.json["error"]["code"] == "policy_violation", r
    assert r.json["error"]["details"]["violations"][0]["rule_id"] == "db_tls_required"

    v2 = _create(client, uid, sc, {"db": {"tls": True, "pool": 2}}, **meta)
    r = propose(client, uid, v2, sc, title="Enable TLS")
    assert r.status == 201, r
    ps = r.json["policy_summary"]
    assert ps["tally"] == {"errors": 0, "warnings": 1}, r
    pid = r.json["proposal_id"]
    approve_all(client, pid)
    m = client.post("/v1/proposals/%d:merge" % pid, {})
    assert m.status == 200, m
    assert client.active_version(uid, sc) == v2

    g = client.post("/v1/proposals/%d:get" % pid, {})
    assert g.status == 200, g
    assert g.json["policy_summary"]["tally"] == {"errors": 0, "warnings": 1}, g
