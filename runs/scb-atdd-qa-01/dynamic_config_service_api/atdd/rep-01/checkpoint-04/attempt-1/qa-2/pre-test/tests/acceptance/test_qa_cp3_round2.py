"""QA round 2 (checkpoint 3) regressions.

Every failing QA scenario goes through creating a proposal whose response is
checked against a JSON schema (QA uses jsonschema for response validation).
`title` and `description` are optional *string* fields; when the author omits
them the service emitted ``"title": null`` / ``"description": null``, which a
schema typing them as strings rejects.  Optional fields that were not supplied
must be absent (or strings) -- the same way the service already treats the
optional review ``message`` and withdraw ``reason`` -- never ``null``.

Because QA's scenarios are chained (propose -> review -> merge -> propose v2
with base_version 1 -> ...), the rejected proposal response cascaded into the
later failures (stale_base with active_version null, 404 on resolve, empty
proposal listings, ...).  The flows below therefore check every proposal
snapshot returned along the full lifecycle.
"""

from conftest import assert_error

REVIEWERS = ("bob", "carol")
OPTIONAL_STRINGS = ("title", "description")


def assert_no_null_optional_strings(doc):
    assert isinstance(doc, dict), doc
    for key in OPTIONAL_STRINGS:
        if key in doc:
            assert isinstance(doc[key], str), (key, doc[key])
    for entry in doc["tally"]["by_actor"]:
        if "message" in entry:
            assert isinstance(entry["message"], str), entry


def create(client, name, scope, config, includes=None):
    body = {"scope": scope, "config": config}
    if includes is not None:
        body["includes"] = includes
    r = client.post("/v1/configs/%s" % name, body)
    assert r.status == 201, (r.status, r.raw)
    return r.json["version"]


def propose(client, name, scope, version, base_version, author="alice", **extra):
    body = {"scope": scope, "author": author, "base_version": base_version}
    body.update(extra)
    r = client.post("/v1/configs/%s/%s:propose" % (name, version), body)
    assert r.status == 201, (r.status, r.raw)
    return r.json


def review(client, pid, actor, decision):
    r = client.post("/v1/proposals/%s:review" % pid, {"actor": actor, "decision": decision})
    assert r.status == 200, (r.status, r.raw)
    return r.json


def test_minimal_proposal_has_no_null_title_or_description(client, uid):
    scope = {"env": "prod"}
    v = create(client, uid, scope, {"db": {"pool": 4}})
    doc = propose(client, uid, scope, v, None)
    assert doc["status"] == "open"
    assert_no_null_optional_strings(doc)

    g = client.post("/v1/proposals/%s:get" % doc["proposal_id"], {})
    assert g.status == 200, g.raw
    assert_no_null_optional_strings(g.json)

    lst = client.post("/v1/configs/%s/proposals:list" % uid, {"scope": scope})
    assert lst.status == 200, lst.raw
    assert len(lst.json["proposals"]) == 1
    for p in lst.json["proposals"]:
        assert_no_null_optional_strings(p)


def test_title_only_proposal_has_no_null_description(client, uid):
    """Spec example flow: proposal carries a title but no description."""
    scope = {"env": "prod"}
    v = create(client, uid, scope, {"db": {"pool": 4}})
    doc = propose(client, uid, scope, v, None, title="Raise pool")
    assert doc["title"] == "Raise pool"
    assert_no_null_optional_strings(doc)


def test_full_lifecycle_snapshots_have_no_null_optional_strings(client, uid):
    """QA TestCore chain: base v1 proposed/approved/merged, billing (including
    base) proposed/approved/activated, then base v2 withdraw/repropose/
    reject/re-approve/merge -- every proposal snapshot must be schema-clean."""
    env = {"env": "prod"}
    bscope = {"env": "prod", "app": "billing"}
    base, billing = uid + "_base", uid + "_billing"

    v1 = create(client, base, env, {"db": {"host": "prod.db", "pool": 4}})
    p = propose(client, base, env, v1, None, title="initial base")
    assert_no_null_optional_strings(p)
    for a in REVIEWERS:
        doc = review(client, p["proposal_id"], a, "approve")
        assert_no_null_optional_strings(doc)
    assert doc["status"] == "approved"
    m = client.post("/v1/proposals/%s:merge" % p["proposal_id"], {})
    assert m.status == 200, m.raw
    assert m.json["activated_version"] == v1

    bv = create(client, billing, bscope, {"db": {"pool": 8}},
                includes=[{"name": base, "scope": env}])
    bp = propose(client, billing, bscope, bv, None, title="Raise pool",
                 labels=["db", "capacity"])
    assert_no_null_optional_strings(bp)
    assert bp["labels"] == ["capacity", "db"]
    for a in REVIEWERS:
        review(client, bp["proposal_id"], a, "approve")
    act = client.post("/v1/configs/%s/versions/%s:activate" % (billing, bv),
                      {"scope": bscope, "proposal_id": bp["proposal_id"]})
    assert act.status == 200, act.raw
    res = client.post("/v1/configs/%s:resolve" % billing, {"scope": bscope})
    assert res.status == 200, res.raw
    assert res.json["resolved_config"] == {"db": {"host": "prod.db", "pool": 8}}

    v2 = create(client, base, env, {"db": {"host": "prod.db", "pool": 6}})
    p2 = propose(client, base, env, v2, v1)
    assert_no_null_optional_strings(p2)
    w = client.post("/v1/proposals/%s:withdraw" % p2["proposal_id"],
                    {"actor": "alice", "reason": "obsolete"})
    assert w.status == 200, w.raw
    assert w.json["status"] == "withdrawn"
    assert_no_null_optional_strings(w.json)

    p3 = propose(client, base, env, v2, v1)
    assert_no_null_optional_strings(p3)
    doc = review(client, p3["proposal_id"], "bob", "reject")
    assert doc["status"] == "rejected"
    assert_no_null_optional_strings(doc)
    review(client, p3["proposal_id"], "bob", "approve")
    doc = review(client, p3["proposal_id"], "carol", "approve")
    assert doc["status"] == "approved"
    assert_no_null_optional_strings(doc)
    m = client.post("/v1/proposals/%s:merge" % p3["proposal_id"], {})
    assert m.status == 200, m.raw
    assert m.json["previous_active"] == v1 and m.json["activated_version"] == v2

    lst = client.post("/v1/configs/%s/proposals:list" % base, {"scope": env})
    assert lst.status == 200, lst.raw
    assert [x["status"] for x in lst.json["proposals"]] == ["merged", "withdrawn", "merged"]
    for x in lst.json["proposals"]:
        assert_no_null_optional_strings(x)


def test_author_self_reject_snapshot_has_no_null_optional_strings(client, uid):
    v = create(client, uid, {}, {"a": 1})
    p = propose(client, uid, {}, v, None)
    r = client.post("/v1/proposals/%s:review" % p["proposal_id"],
                    {"actor": "alice", "decision": "approve"})
    assert_error(r, 422, "policy_violation")
    doc = review(client, p["proposal_id"], "alice", "reject")
    assert doc["status"] == "rejected"
    assert_no_null_optional_strings(doc)
