"""QA round 2 (guardrails checkpoint) regressions.

After round 1 the same QA scenarios still fail with ``404 not_found`` /
``"config not found"`` from ``/v1/policies/evaluate`` for *every* config QA
uses (billing, auth-service, frontend, bulk-service), and the whole
propose / review / merge chain built on them fails as a result. That message
is only produced when the ``(name, scope)`` pair was never stored, so QA's
create-version requests are still being rejected.

When driven in-process, the evaluate / propose / merge path works for
well-formed create bodies. The create bodies the server still refuses are
those where a generic client helper sends its optional fields with an explicit
JSON ``null`` (``"activate": null``, ``"inherits_active": null``,
``"raw_config": null, "raw_format": null`` next to a structured ``config``),
or tags a structured ``config`` with ``"raw_format": "json"``. The server
answers ``400 invalid_input`` ("activate must be a boolean", "config and
raw_config are mutually exclusive", ...). An explicit ``null`` for an optional
field means "not supplied", and ``raw_format`` without ``raw_config`` carries
no raw content to conflict with ``config``. Such versions must be stored, so
evaluation, proposals and merges can see them.
"""

import pytest

from test_cp4_guardrails import bind, bname, create_bundle, evaluate, propose, scope_for

VARIANTS = [
    {"activate": None},
    {"inherits_active": None},
    {"raw_config": None, "raw_format": None},
    {"raw_format": "json"},
    {
        "activate": None,
        "inherits_active": None,
        "includes": None,
        "schema_ref": None,
        "raw_config": None,
        "raw_format": None,
    },
]


def _ids(extra):
    return "-".join("%s=%s" % (k, extra[k]) for k in sorted(extra))


def _policy(client, uid):
    b = bname(uid)
    r = create_bundle(client, b)
    assert r.status == 201, r
    v = r.json["version"]
    r = bind(client, b, v, {"env": "prod", "tenant": uid})
    assert r.status == 201, r
    return b, v


def _create(client, name, scope, config, extra):
    r = client.create(name, scope, config, **extra)
    assert r.status == 201, r
    return r.json["version"]


@pytest.mark.parametrize("extra", VARIANTS, ids=_ids)
def test_create_with_null_optional_fields_is_stored(client, uid, extra):
    sc = scope_for(uid)
    v = _create(client, uid, sc, {"db": {"tls": True, "pool": 10}}, extra)
    assert v == 1
    r = client.post("/v1/configs/%s/1" % uid, {"scope": sc})
    assert r.status == 200, r
    assert r.json["config"] == {"db": {"tls": True, "pool": 10}}, r


@pytest.mark.parametrize("extra", VARIANTS, ids=_ids)
def test_evaluate_violation_after_null_field_create(client, uid, extra):
    """QA 'test 06 evaluate billing v1 violation'."""
    sc = scope_for(uid)
    b, bv = _policy(client, uid)
    _create(client, uid, sc, {"db": {"tls": False, "pool": 10}}, extra)
    r = evaluate(client, uid, sc, version=1)
    assert r.status == 200, r
    assert r.json["tally"] == {"errors": 1, "warnings": 0}, r
    viol = r.json["violations"][0]
    assert viol["rule_id"] == "db_tls_required", r
    assert viol["path"] == "/db/tls", r
    assert viol["policy"] == {"name": b, "version": bv}, r


@pytest.mark.parametrize("extra", VARIANTS, ids=_ids)
def test_evaluate_no_bindings_after_null_field_create(client, uid, extra):
    """QA 'test 18 evaluate no matching bindings'."""
    sc = scope_for(uid, env="dev")
    _create(client, uid, sc, {"ui": {"theme": "dark"}}, extra)
    r = evaluate(client, uid, sc)
    assert r.status == 200, r
    assert r.json["policy_stack"] == [], r
    assert r.json["violations"] == [], r
    assert r.json["tally"] == {"errors": 0, "warnings": 0}, r


@pytest.mark.parametrize("extra", VARIANTS, ids=_ids)
def test_propose_blocked_after_null_field_create(client, uid, extra):
    """QA 'test 07 propose billing v1 blocked policy violation'."""
    sc = scope_for(uid)
    _policy(client, uid)
    _create(client, uid, sc, {"db": {"tls": False, "pool": 10}}, extra)
    r = propose(client, uid, 1, sc, title="Disable TLS (bad)", description="debugging")
    assert r.status == 422, r
    err = r.json["error"]
    assert err["code"] == "policy_violation", r
    rules = [v["rule_id"] for v in err["details"]["violations"]]
    assert "db_tls_required" in rules, r


@pytest.mark.parametrize("extra", VARIANTS, ids=_ids)
def test_propose_review_merge_after_null_field_create(client, uid, extra):
    """QA 'propose billing v2' / reviews / 'merge billing v3' / 'get proposal
    with policy summary'."""
    sc = scope_for(uid)
    _policy(client, uid)
    _create(client, uid, sc, {"db": {"tls": True, "pool": 10}}, extra)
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
