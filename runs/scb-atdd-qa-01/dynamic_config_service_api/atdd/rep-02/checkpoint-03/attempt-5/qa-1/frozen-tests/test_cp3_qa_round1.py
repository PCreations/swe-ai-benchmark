"""Checkpoint 3, QA round 1.

QA's report shows that the very first proposal for a config identity that has
no active version yet never gets created: every later step (reviews, merge,
activation, listing, proposing v2 with base_version=1, ...) cascades from
that.  Evidence in the report:

* ``proposals:list`` returns ``[]`` (no proposal was ever stored);
* proposing v2 with ``base_version: 1`` fails with ``stale_base`` and
  ``active_version: null`` (v1 was never merged);
* resolving ``billing`` after activation returns 404 "no active version".

When there is no active version the "current active version" a client
records as ``base_version`` is expressed as ``0`` (no version yet).  The
server must accept that as matching "no active version" (just as it accepts
``null``/omitted) instead of rejecting it with 400 invalid_input.

These tests replay QA's scenarios through the public HTTP interface using
``base_version: 0`` for the first proposal of an identity.
"""

BASE = {"env": "prod"}
BILLING = {"env": "prod", "app": "billing"}


def _propose(client, name, version, scope, base_version, author="alice", **extra):
    body = {"scope": scope, "author": author, "base_version": base_version}
    body.update(extra)
    return client.post("/v1/configs/%s/%d:propose" % (name, version), body)


def _review(client, pid, actor, decision, **extra):
    body = {"actor": actor, "decision": decision}
    body.update(extra)
    return client.post("/v1/proposals/%d:review" % pid, body)


def _draft(client, name, scope, config, includes=None):
    r = client.create(name, scope, config, includes=includes)
    assert r.status == 201, r
    assert r.json["status"] == "draft", r
    assert r.json["active"] is False, r
    return r.json["version"]


def _first_proposal(client, name, scope, config, author="alice", includes=None, **extra):
    v = _draft(client, name, scope, config, includes=includes)
    r = _propose(client, name, v, scope, 0, author=author, **extra)
    assert r.status == 201, r
    return v, r.json


def _approve_and_merge(client, pid, actors=("bob", "carol")):
    for a in actors:
        r = _review(client, pid, a, "approve")
        assert r.status == 200, r
    m = client.post("/v1/proposals/%d:merge" % pid, {})
    assert m.status == 200, m
    return m


def test_first_proposal_with_base_version_zero_is_created(client, uid):
    name = uid + "_base"
    v, prop = _first_proposal(client, name, BASE, {"db": {"pool": 4}}, title="Initial")
    assert v == 1
    assert isinstance(prop["proposal_id"], int) and prop["proposal_id"] >= 1
    assert prop["status"] == "open"
    assert prop["author"] == "alice"
    assert prop["draft_version"] == 1
    assert prop["tally"]["approvals"] == 0
    assert prop["tally"]["rejections"] == 0
    for k in ("raw_json_patch", "resolved_json_patch", "includes_changes", "human"):
        assert isinstance(prop["diffs"][k], list)
    # the proposal is retrievable and listed
    g = client.post("/v1/proposals/%d:get" % prop["proposal_id"], {})
    assert g.status == 200, g
    assert g.json["proposal_id"] == prop["proposal_id"]
    lst = client.post("/v1/configs/%s/proposals:list" % name, {"scope": BASE})
    assert lst.status == 200, lst
    assert [p["proposal_id"] for p in lst.json["proposals"]] == [prop["proposal_id"]]


def test_core_flow_base_then_billing_with_base_version_zero(client, uid):
    base = uid + "_base"
    billing = uid + "_billing"
    # base v1: propose against "no active version" (0), approve, merge
    _, prop = _first_proposal(client, base, BASE, {"db": {"pool": 4, "host": "db"}})
    pid = prop["proposal_id"]
    r = _review(client, pid, "bob", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "open"
    m = _approve_and_merge(client, pid, actors=("carol",))
    assert m.json["activated_version"] == 1
    assert m.json["previous_active"] is None
    assert m.json["proposal_id"] == pid
    assert client.active_version(base, BASE) == 1

    # billing v1 including base; first proposal also with base_version 0
    _, bprop = _first_proposal(
        client, billing, BILLING, {"db": {"pool": 8}},
        includes=[{"name": base, "scope": BASE}],
    )
    bpid = bprop["proposal_id"]
    assert bpid > pid
    for a in ("bob", "carol"):
        r = _review(client, bpid, a, "approve")
        assert r.status == 200, r
    assert r.json["status"] == "approved"
    act = client.post(
        "/v1/configs/%s/versions/1:activate" % billing,
        {"scope": BILLING, "proposal_id": bpid},
    )
    assert act.status == 200, act
    assert act.json["activated_version"] == 1
    res = client.resolve(billing, BILLING)
    assert res.status == 200, res
    assert res.json["resolved_config"] == {"db": {"pool": 8, "host": "db"}}, res

    # base v2 proposed against base_version 1 now succeeds
    v2 = _draft(client, base, BASE, {"db": {"pool": 6, "host": "db"}})
    p2 = _propose(client, base, v2, BASE, 1)
    assert p2.status == 201, p2
    assert p2.json["base_version"] == 1
    # withdraw it, then propose again, reject then re-approve, merge
    w = client.post(
        "/v1/proposals/%d:withdraw" % p2.json["proposal_id"],
        {"actor": "alice", "reason": "obsolete"},
    )
    assert w.status == 200, w
    assert w.json["status"] == "withdrawn"
    p3 = _propose(client, base, v2, BASE, 1)
    assert p3.status == 201, p3
    pid3 = p3.json["proposal_id"]
    r = _review(client, pid3, "bob", "reject")
    assert r.json["status"] == "rejected", r
    r = _review(client, pid3, "bob", "approve")
    assert r.json["status"] == "open", r
    m = _approve_and_merge(client, pid3, actors=("carol",))
    assert m.json["activated_version"] == 2
    assert m.json["previous_active"] == 1


def test_author_can_reject_own_first_proposal(client, uid):
    _, prop = _first_proposal(client, uid, BASE, {"a": 1})
    r = _review(client, prop["proposal_id"], "alice", "reject")
    assert r.status == 200, r
    assert r.json["status"] == "rejected"
    assert r.json["tally"]["rejections"] == 1


def test_idempotent_review_on_first_proposal(client, uid):
    _, prop = _first_proposal(client, uid, BASE, {"a": 1})
    pid = prop["proposal_id"]
    r1 = _review(client, pid, "bob", "approve", message="ok")
    r2 = _review(client, pid, "bob", "approve", message="ok")
    assert r1.status == 200 and r2.status == 200, (r1, r2)
    assert r1.raw == r2.raw
    assert r2.json["tally"]["approvals"] == 1


def test_tally_by_actor_sorted_on_first_proposal(client, uid):
    _, prop = _first_proposal(client, uid, BASE, {"a": 1})
    pid = prop["proposal_id"]
    for a in ("zed", "bob", "mike"):
        r = _review(client, pid, a, "approve")
        assert r.status == 200, r
    ba = r.json["tally"]["by_actor"]
    names = list(ba.keys()) if isinstance(ba, dict) else [e["actor"] for e in ba]
    assert names == ["bob", "mike", "zed"]


def test_labels_sorted_on_first_proposal(client, uid):
    _, prop = _first_proposal(client, uid, BASE, {"a": 1}, labels=["db", "capacity", "a.b"])
    assert prop["labels"] == ["a.b", "capacity", "db"]


def test_supersede_on_merge_from_first_proposals(client, uid):
    v1 = _draft(client, uid, BASE, {"a": 1})
    v2 = _draft(client, uid, BASE, {"a": 2})
    p1 = _propose(client, uid, v1, BASE, 0)
    p2 = _propose(client, uid, v2, BASE, 0)
    assert p1.status == 201 and p2.status == 201, (p1, p2)
    _approve_and_merge(client, p1.json["proposal_id"])
    g = client.post("/v1/proposals/%d:get" % p2.json["proposal_id"], {})
    assert g.status == 200, g
    assert g.json["status"] == "superseded"


def test_proposal_with_empty_diffs_after_first_merge(client, uid):
    _, prop = _first_proposal(client, uid, BASE, {"a": {"b": 1}})
    _approve_and_merge(client, prop["proposal_id"])
    v2 = _draft(client, uid, BASE, {"a": {"b": 1}})
    r = _propose(client, uid, v2, BASE, 1)
    assert r.status == 201, r
    assert r.json["diffs"] == {
        "raw_json_patch": [],
        "resolved_json_patch": [],
        "includes_changes": [],
        "human": [],
    }
