"""QA round 1 (checkpoint 3) regressions.

QA's scenarios open the very first proposal of a config identity (no active
version yet) with ``"base_version": 0`` -- versions are 1-based, so 0 denotes
"no active version".  The service rejected that with 400, so nothing ever got
merged and every later step failed (stale_base with active_version null,
404 "no active version" on resolve, empty proposal listings, ...).
"""

from conftest import assert_error

REVIEWERS = ("bob", "carol")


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
    return client.post("/v1/configs/%s/%s:propose" % (name, version), body)


def propose_ok(client, name, scope, version, base_version, **kw):
    r = propose(client, name, scope, version, base_version, **kw)
    assert r.status == 201, (r.status, r.raw)
    return r.json


def review(client, pid, actor, decision, message=None):
    body = {"actor": actor, "decision": decision}
    if message is not None:
        body["message"] = message
    return client.post("/v1/proposals/%s:review" % pid, body)


def approve_all(client, pid):
    for a in REVIEWERS:
        r = review(client, pid, a, "approve")
        assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "approved", r.json
    return r.json


def merge(client, pid):
    return client.post("/v1/proposals/%s:merge" % pid, {})


def first_active(client, name, scope, config, includes=None):
    """Create v1 and activate it via a proposal anchored at base_version 0."""
    v = create(client, name, scope, config, includes)
    prop = propose_ok(client, name, scope, v, 0)
    approve_all(client, prop["proposal_id"])
    m = merge(client, prop["proposal_id"])
    assert m.status == 200, (m.status, m.raw)
    return v


def test_propose_first_draft_with_base_version_zero(client, uid):
    scope = {"env": "prod"}
    v = create(client, uid, scope, {"db": {"pool": 4}})
    r = propose(client, uid, scope, v, 0, title="initial base")
    assert r.status == 201, (r.status, r.raw)
    doc = r.json
    assert isinstance(doc["proposal_id"], int) and doc["proposal_id"] >= 1
    assert doc["status"] == "open"
    assert doc["draft_version"] == v
    for k in ("raw_json_patch", "resolved_json_patch", "includes_changes", "human"):
        assert isinstance(doc["diffs"][k], list)


def test_review_approve_and_merge_first_proposal(client, uid):
    scope = {"env": "prod"}
    v = create(client, uid, scope, {"db": {"pool": 4}})
    pid = propose_ok(client, uid, scope, v, 0)["proposal_id"]
    doc = approve_all(client, pid)
    assert doc["tally"]["approvals"] == 2
    m = merge(client, pid)
    assert m.status == 200, (m.status, m.raw)
    assert m.json["activated_version"] == v
    assert m.json["previous_active"] is None
    assert m.json["proposal_id"] == pid
    a = client.post("/v1/configs/%s:active" % uid, {"scope": scope})
    assert a.status == 200, (a.status, a.raw)
    assert a.json["version"] == v


def test_get_and_list_first_proposal(client, uid):
    scope = {"env": "prod"}
    v = create(client, uid, scope, {"x": 1})
    pid = propose_ok(client, uid, scope, v, 0)["proposal_id"]
    g = client.post("/v1/proposals/%s:get" % pid, {})
    assert g.status == 200, (g.status, g.raw)
    assert g.json["proposal_id"] == pid
    lst = client.post("/v1/configs/%s/proposals:list" % uid, {"scope": scope})
    assert lst.status == 200, (lst.status, lst.raw)
    assert [p["proposal_id"] for p in lst.json["proposals"]] == [pid]


def test_billing_with_include_activate_with_proposal_then_resolve(client, uid):
    base = uid + "_base"
    billing = uid + "_billing"
    first_active(client, base, {"env": "prod"}, {"db": {"host": "h", "pool": 4}})
    bscope = {"env": "prod", "app": "billing"}
    v = create(client, billing, bscope, {"db": {"pool": 8}},
               includes=[{"name": base, "scope": {"env": "prod"}}])
    prop = propose_ok(client, billing, bscope, v, 0, title="Raise pool")
    approve_all(client, prop["proposal_id"])
    act = client.post("/v1/configs/%s/versions/%s:activate" % (billing, v),
                      {"scope": bscope, "proposal_id": prop["proposal_id"]})
    assert act.status == 200, (act.status, act.raw)
    assert act.json["activated_version"] == v
    res = client.post("/v1/configs/%s:resolve" % billing, {"scope": bscope})
    assert res.status == 200, (res.status, res.raw)
    assert res.json["resolved_config"] == {"db": {"host": "h", "pool": 8}}


def test_second_version_proposal_withdraw_reject_reapprove_merge(client, uid):
    scope = {"env": "prod"}
    v1 = first_active(client, uid, scope, {"a": 1})
    v2 = create(client, uid, scope, {"a": 2})
    p1 = propose_ok(client, uid, scope, v2, v1)
    w = client.post("/v1/proposals/%s:withdraw" % p1["proposal_id"],
                    {"actor": "alice", "reason": "obsolete"})
    assert w.status == 200, (w.status, w.raw)
    assert w.json["status"] == "withdrawn"
    p2 = propose_ok(client, uid, scope, v2, v1)
    pid = p2["proposal_id"]
    assert pid > p1["proposal_id"]
    r = review(client, pid, "bob", "reject")
    assert r.json["status"] == "rejected"
    review(client, pid, "carol", "approve")
    r = review(client, pid, "bob", "approve")
    assert r.json["status"] == "approved", r.json
    m = merge(client, pid)
    assert m.status == 200, (m.status, m.raw)
    assert m.json["activated_version"] == v2 and m.json["previous_active"] == v1


def test_proposal_with_empty_diffs(client, uid):
    scope = {"env": "prod"}
    v1 = first_active(client, uid, scope, {"a": {"b": 1}})
    v2 = create(client, uid, scope, {"a": {"b": 1}})
    doc = propose_ok(client, uid, scope, v2, v1)
    assert doc["diffs"] == {"raw_json_patch": [], "resolved_json_patch": [],
                            "includes_changes": [], "human": []}


def test_author_can_reject_self(client, uid):
    scope = {"env": "prod"}
    v = create(client, uid, scope, {"a": 1})
    pid = propose_ok(client, uid, scope, v, 0)["proposal_id"]
    r = review(client, pid, "alice", "approve")
    assert_error(r, 422, "policy_violation")
    r = review(client, pid, "alice", "reject")
    assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "rejected"


def test_idempotent_review(client, uid):
    scope = {"env": "prod"}
    v = create(client, uid, scope, {"a": 1})
    pid = propose_ok(client, uid, scope, v, 0)["proposal_id"]
    r1 = review(client, pid, "bob", "approve", "Looks good")
    r2 = review(client, pid, "bob", "approve", "Looks good")
    assert r1.status == r2.status == 200, (r1.raw, r2.raw)
    assert r1.raw == r2.raw
    assert r2.json["tally"]["approvals"] == 1


def test_tally_by_actor_sorted(client, uid):
    scope = {"env": "prod"}
    v = create(client, uid, scope, {"a": 1})
    pid = propose_ok(client, uid, scope, v, 0)["proposal_id"]
    for a in ("zed", "bob", "mia"):
        assert review(client, pid, a, "approve").status == 200
    doc = client.post("/v1/proposals/%s:get" % pid, {}).json
    assert [e["actor"] for e in doc["tally"]["by_actor"]] == ["bob", "mia", "zed"]


def test_supersede_on_merge(client, uid):
    scope = {"env": "prod"}
    v1 = create(client, uid, scope, {"a": 1})
    v2 = create(client, uid, scope, {"a": 2})
    pa = propose_ok(client, uid, scope, v1, 0)["proposal_id"]
    pb = propose_ok(client, uid, scope, v2, 0)["proposal_id"]
    approve_all(client, pa)
    assert merge(client, pa).status == 200
    doc = client.post("/v1/proposals/%s:get" % pb, {}).json
    assert doc["status"] == "superseded"


def test_labels_sorted(client, uid):
    scope = {"env": "prod"}
    v = create(client, uid, scope, {"a": 1})
    doc = propose_ok(client, uid, scope, v, 0, labels=["db", "capacity", "a.b-c_1"])
    assert doc["labels"] == ["a.b-c_1", "capacity", "db"]
