"""Acceptance tests for checkpoint 3: drafts, proposals, reviews, quorum,
merge, supersede/withdraw, activation enforcement and diff artifacts."""

import json

import pytest

from conftest import assert_error, promote, propose, review, active_version


# ---------- helpers ----------

def create(client, name, scope, config, includes=None, **extra):
    body = {"scope": scope, "config": config}
    if includes is not None:
        body["includes"] = includes
    body.update(extra)
    r = client.post("/v1/configs/%s" % name, body)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["status"] == "draft" and r.json["active"] is False, r.json
    return r.json["version"]


def proposed(client, name, scope, version, **kw):
    r = propose(client, name, scope, version, **kw)
    assert r.status == 201, (r.status, r.raw)
    return r.json


def set_policy(client, name, scope, **kw):
    body = {"scope": scope}
    body.update(kw)
    return client.post("/v1/configs/%s:policy" % name, body)


def get_proposal(client, pid):
    r = client.post("/v1/proposals/%s:get" % pid, {})
    assert r.status == 200, (r.status, r.raw)
    return r


def merge(client, pid):
    return client.post("/v1/proposals/%s:merge" % pid, {})


def withdraw(client, pid, actor, reason=None):
    body = {"actor": actor}
    if reason is not None:
        body["reason"] = reason
    return client.post("/v1/proposals/%s:withdraw" % pid, body)


def list_proposals(client, name, scope, status=None):
    body = {"scope": scope}
    if status is not None:
        body["status"] = status
    r = client.post("/v1/configs/%s/proposals:list" % name, body)
    assert r.status == 200, (r.status, r.raw)
    items = r.json["proposals"] if isinstance(r.json, dict) else r.json
    assert isinstance(items, list), r.json
    return items


def decisions(prop):
    """Map actor -> decision from tally.by_actor (list or object form)."""
    by = prop["tally"]["by_actor"]
    out = {}
    if isinstance(by, dict):
        for actor, v in by.items():
            out[actor] = v["decision"] if isinstance(v, dict) else v
    else:
        for e in by:
            out[e["actor"]] = e["decision"]
    return out


def actors_order(prop):
    by = prop["tally"]["by_actor"]
    if isinstance(by, dict):
        return list(by.keys())
    return [e["actor"] for e in by]


def _keys_sorted(raw):
    problems = []

    def hook(pairs):
        keys = [k for k, _ in pairs]
        if keys != sorted(keys):
            problems.append(keys)
        return dict(pairs)

    json.loads(raw.decode("utf-8"), object_pairs_hook=hook)
    return problems


def setup_active(client, name, scope, config, includes=None):
    v = create(client, name, scope, config, includes)
    promote(client, name, scope, v)
    return v


# ---------- policy ----------

def test_policy_defaults_when_unset(client, uid):
    r = set_policy(client, uid, {"env": "prod"})
    assert r.status == 200, r.raw
    assert r.json["required_approvals"] == 2
    assert r.json["allow_author_approval"] is False
    assert r.json["allowed_reviewers"] is None


def test_policy_set_and_get(client, uid):
    scope = {"env": "prod", "app": "billing"}
    r = set_policy(client, uid, scope, required_approvals=3, allow_author_approval=True,
                   allowed_reviewers=["carol", "alice", "bob"])
    assert r.status == 200, r.raw
    assert r.json["required_approvals"] == 3
    assert r.json["allow_author_approval"] is True
    assert sorted(r.json["allowed_reviewers"]) == ["alice", "bob", "carol"]
    assert _keys_sorted(r.raw) == []
    g = set_policy(client, uid, {"app": "billing", "env": "prod"})
    assert g.status == 200
    assert g.json["required_approvals"] == 3
    assert g.json["allow_author_approval"] is True
    assert sorted(g.json["allowed_reviewers"]) == ["alice", "bob", "carol"]
    # other scope unaffected
    o = set_policy(client, uid, {"env": "prod"})
    assert o.json["required_approvals"] == 2 and o.json["allowed_reviewers"] is None


@pytest.mark.parametrize("value", [0, 11, -1])
def test_policy_required_approvals_out_of_range(client, uid, value):
    r = set_policy(client, uid, {}, required_approvals=value, allow_author_approval=False)
    assert_error(r, 422, "policy_violation")
    g = set_policy(client, uid, {})
    assert g.json["required_approvals"] == 2


@pytest.mark.parametrize("value", [1, 10])
def test_policy_required_approvals_bounds_ok(client, uid, value):
    r = set_policy(client, uid, {}, required_approvals=value, allow_author_approval=False)
    assert r.status == 200, r.raw
    assert r.json["required_approvals"] == value


# ---------- drafts ----------

def test_create_never_changes_active(client, uid):
    scope = {"env": "prod"}
    setup_active(client, uid, scope, {"v": 1})
    for i in (2, 3):
        r = client.post("/v1/configs/%s" % uid, {"scope": scope, "config": {"v": i}})
        assert r.status == 201
        assert r.json == {"name": uid, "scope": scope, "version": i,
                          "status": "draft", "active": False}
    assert active_version(client, uid, scope) == 1


# ---------- propose ----------

def test_propose_returns_full_document(client, uid):
    scope = {"env": "prod", "app": "billing"}
    setup_active(client, uid, scope, {"db": {"pool": 4}})
    v = create(client, uid, scope, {"db": {"pool": 8}})
    r = propose(client, uid, scope, v, author="alice", base_version=1,
                title="Raise pool", description="Increase DB pool for Q4 load",
                labels=["db", "capacity"])
    assert r.status == 201, r.raw
    p = r.json
    assert isinstance(p["proposal_id"], int) and p["proposal_id"] >= 1
    assert p["name"] == uid
    assert p["scope"] == scope
    assert p["draft_version"] == 2
    assert p["base_version"] == 1
    assert p["author"] == "alice"
    assert p["title"] == "Raise pool"
    assert p["description"] == "Increase DB pool for Q4 load"
    assert p["labels"] == ["capacity", "db"]
    assert p["status"] == "open"
    assert p["quorum"] == {"required_approvals": 2, "allow_author_approval": False,
                           "allowed_reviewers": None}
    assert p["tally"]["approvals"] == 0
    assert p["tally"]["rejections"] == 0
    assert len(p["tally"]["by_actor"]) == 0
    for k in ("raw_json_patch", "resolved_json_patch", "includes_changes", "human"):
        assert isinstance(p["diffs"][k], list), k
    assert _keys_sorted(r.raw) == []
    assert r.raw.endswith(b"\n")
    # draft is still not active
    assert active_version(client, uid, scope) == 1


def test_get_proposal_matches_created(client, uid):
    setup_active(client, uid, {}, {"a": 1})
    v = create(client, uid, {}, {"a": 2})
    r = propose(client, uid, {}, v)
    g = get_proposal(client, r.json["proposal_id"])
    assert g.json == r.json


def test_get_unknown_proposal_404(client):
    r = client.post("/v1/proposals/999999999:get", {})
    assert_error(r, 404, "not_found")


def test_proposal_ids_are_global_and_monotonic(client, uid):
    a, b = uid + "_a", uid + "_b"
    setup_active(client, a, {}, {"x": 1})
    setup_active(client, b, {"e": "1"}, {"x": 1})
    va = create(client, a, {}, {"x": 2})
    vb = create(client, b, {"e": "1"}, {"x": 2})
    p1 = proposed(client, a, {}, va)["proposal_id"]
    p2 = proposed(client, b, {"e": "1"}, vb)["proposal_id"]
    p3 = proposed(client, a, {}, va)["proposal_id"]
    assert p2 == p1 + 1 and p3 == p2 + 1


def test_first_version_proposal_has_null_base(client, uid):
    v = create(client, uid, {}, {"a": 1})
    p = proposed(client, uid, {}, v, base_version=None)
    assert p["base_version"] is None
    review(client, p["proposal_id"], "r1", "approve")
    review(client, p["proposal_id"], "r2", "approve")
    m = merge(client, p["proposal_id"])
    assert m.status == 200, m.raw
    assert m.json["activated_version"] == 1
    assert m.json["previous_active"] is None
    assert active_version(client, uid, {}) == 1


def test_propose_stale_base(client, uid):
    setup_active(client, uid, {}, {"a": 1})
    setup_active(client, uid, {}, {"a": 2})
    v = create(client, uid, {}, {"a": 3})
    r = propose(client, uid, {}, v, base_version=1)
    assert_error(r, 409, "stale_base")


def test_propose_non_draft_version_conflict(client, uid):
    setup_active(client, uid, {}, {"a": 1})
    r = propose(client, uid, {}, 1)
    assert_error(r, 409, "conflict")


def test_propose_merged_draft_conflict(client, uid):
    setup_active(client, uid, {}, {"a": 1})
    setup_active(client, uid, {}, {"a": 2})
    # version 1 was active once; no longer a draft
    r = propose(client, uid, {}, 1)
    assert_error(r, 409, "conflict")


def test_propose_missing_version(client, uid):
    setup_active(client, uid, {}, {"a": 1})
    r = propose(client, uid, {}, 42)
    assert r.status in (404, 409)
    assert_error(r, r.status)


def test_propose_version_of_other_scope(client, uid):
    create(client, uid, {"env": "dev"}, {"a": 1})
    create(client, uid, {"env": "dev"}, {"a": 2})
    setup_active(client, uid, {"env": "prod"}, {"a": 1})
    r = propose(client, uid, {"env": "prod"}, 2)
    assert r.status in (404, 409)
    assert_error(r, r.status)


def test_propose_validates_stored_against_schema(client, uid):
    sname = uid + "_s"
    r = client.post("/v1/schemas/%s" % sname, {"schema": {
        "type": "object", "properties": {"pool": {"type": "integer"}}}})
    assert r.status == 201
    setup_active(client, uid, {}, {"pool": 1})
    v = create(client, uid, {}, {"pool": "8"})
    r = client.post("/v1/configs/%s:bind" % uid,
                    {"scope": {}, "schema_ref": {"name": sname, "version": 1}})
    assert r.status == 200
    r = propose(client, uid, {}, v)
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["path"] == "/pool"


def test_propose_validates_resolved_against_schema(client, uid):
    base, app, sname = uid + "_base", uid + "_app", uid + "_s"
    r = client.post("/v1/schemas/%s" % sname, {"schema": {
        "type": "object", "properties": {"pool": {"type": "integer"}}}})
    assert r.status == 201
    setup_active(client, base, {}, {"pool": "bad"})
    v = create(client, app, {}, {"other": 1}, [{"name": base, "scope": {}}])
    r = client.post("/v1/configs/%s:bind" % app,
                    {"scope": {}, "schema_ref": {"name": sname, "version": 1}})
    assert r.status == 200
    r = propose(client, app, {}, v)
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["path"] == "/pool"


@pytest.mark.parametrize("extra", [
    {"title": "x" * 201},
    {"description": "d" * (8 * 1024 + 1)},
    {"labels": ["Bad"]},
    {"labels": ["has space"]},
    {"labels": ["a" * 33]},
    {"labels": ["l%d" % i for i in range(33)]},
    {"author": ""},
    {"author": "a" * 129},
])
def test_propose_invalid_metadata(client, uid, extra):
    setup_active(client, uid, {}, {"a": 1})
    v = create(client, uid, {}, {"a": 2})
    r = propose(client, uid, {}, v, **extra)
    assert r.status in (400, 422), (r.status, r.raw)
    assert_error(r, r.status)
    assert all(p["draft_version"] != v for p in list_proposals(client, uid, {}))


def test_propose_metadata_limits_ok(client, uid):
    setup_active(client, uid, {}, {"a": 1})
    v = create(client, uid, {}, {"a": 2})
    labels = ["l.%02d_x-y" % i for i in range(32)]
    p = proposed(client, uid, {}, v, title="t" * 200, description="d" * 8192,
                 labels=list(reversed(labels)), author="a" * 128)
    assert p["labels"] == sorted(labels)
    assert p["author"] == "a" * 128


# ---------- reviews & quorum ----------

def _open(client, uid, scope=None, author="alice", **policy):
    scope = {} if scope is None else scope
    setup_active(client, uid, scope, {"v": 1})
    if policy:
        r = set_policy(client, uid, scope, **policy)
        assert r.status == 200, r.raw
    v = create(client, uid, scope, {"v": 2})
    return proposed(client, uid, scope, v, author=author)


def test_quorum_default_two_distinct_approvals(client, uid):
    p = _open(client, uid)
    pid = p["proposal_id"]
    r = review(client, pid, "bob", "approve", "Looks good")
    assert r.status == 200, r.raw
    assert r.json["status"] == "open"
    assert r.json["tally"]["approvals"] == 1
    # same actor again does not count twice
    r = review(client, pid, "bob", "approve")
    assert r.json["status"] == "open"
    assert r.json["tally"]["approvals"] == 1
    r = review(client, pid, "carol", "approve")
    assert r.json["status"] == "approved"
    assert r.json["tally"]["approvals"] == 2
    assert r.json["tally"]["rejections"] == 0
    assert decisions(r.json) == {"bob": "approve", "carol": "approve"}


def test_rejection_blocks_and_clearing_recomputes(client, uid):
    p = _open(client, uid)
    pid = p["proposal_id"]
    review(client, pid, "bob", "approve")
    review(client, pid, "carol", "approve")
    r = review(client, pid, "dave", "reject", "no")
    assert r.json["status"] == "rejected"
    assert r.json["tally"] == {**r.json["tally"], "approvals": 2, "rejections": 1}
    m = merge(client, pid)
    assert m.status == 409
    assert active_version(client, uid, {}) == 1
    r = review(client, pid, "dave", "approve")
    assert r.json["status"] == "approved"
    assert r.json["tally"]["approvals"] == 3 and r.json["tally"]["rejections"] == 0
    r = review(client, pid, "carol", "reject")
    assert r.json["status"] == "rejected"
    r = review(client, pid, "bob", "reject")
    r = review(client, pid, "carol", "approve")
    assert r.json["status"] == "rejected"
    r = review(client, pid, "bob", "approve")
    assert r.json["status"] == "approved"


def test_rejection_then_approval_below_quorum_is_open(client, uid):
    p = _open(client, uid)
    pid = p["proposal_id"]
    assert review(client, pid, "bob", "reject").json["status"] == "rejected"
    assert review(client, pid, "bob", "approve").json["status"] == "open"


def test_by_actor_sorted_and_case_sensitive(client, uid):
    p = _open(client, uid, required_approvals=5, allow_author_approval=False)
    pid = p["proposal_id"]
    for a in ["zed", "Bob", "bob", "amy"]:
        r = review(client, pid, a, "approve")
        assert r.status == 200
    assert actors_order(r.json) == sorted(["zed", "Bob", "bob", "amy"])
    assert r.json["tally"]["approvals"] == 4
    assert r.json["status"] == "open"
    assert _keys_sorted(r.raw) == []


def test_review_idempotent(client, uid):
    p = _open(client, uid)
    pid = p["proposal_id"]
    r1 = review(client, pid, "bob", "approve", "LGTM")
    r2 = review(client, pid, "bob", "approve", "LGTM")
    assert r1.status == r2.status == 200
    assert r1.raw == r2.raw
    assert get_proposal(client, pid).raw == r1.raw


def test_author_cannot_self_approve_by_default(client, uid):
    p = _open(client, uid, author="alice")
    pid = p["proposal_id"]
    r = review(client, pid, "alice", "approve")
    assert_error(r, 422, "policy_violation")
    g = get_proposal(client, pid)
    assert g.json["tally"]["approvals"] == 0
    # rejection by author is allowed
    r = review(client, pid, "alice", "reject")
    assert r.status == 200, r.raw
    assert r.json["status"] == "rejected"


def test_author_self_approval_when_allowed(client, uid):
    p = _open(client, uid, author="alice", required_approvals=1, allow_author_approval=True)
    assert p["quorum"] == {"required_approvals": 1, "allow_author_approval": True,
                           "allowed_reviewers": None}
    r = review(client, p["proposal_id"], "alice", "approve")
    assert r.status == 200, r.raw
    assert r.json["status"] == "approved"


def test_allowed_reviewers_enforced(client, uid):
    p = _open(client, uid, required_approvals=1, allow_author_approval=False,
              allowed_reviewers=["bob", "carol"])
    pid = p["proposal_id"]
    r = review(client, pid, "mallory", "approve")
    assert_error(r, 422, "policy_violation")
    r = review(client, pid, "Bob", "reject")
    assert_error(r, 422, "policy_violation")
    g = get_proposal(client, pid)
    assert g.json["status"] == "open" and len(g.json["tally"]["by_actor"]) == 0
    r = review(client, pid, "bob", "approve")
    assert r.status == 200 and r.json["status"] == "approved"


def test_quorum_snapshot_not_affected_by_later_policy_change(client, uid):
    p = _open(client, uid, required_approvals=1, allow_author_approval=False)
    pid = p["proposal_id"]
    r = set_policy(client, uid, {}, required_approvals=3, allow_author_approval=False,
                   allowed_reviewers=["zed"])
    assert r.status == 200
    r = review(client, pid, "bob", "approve")
    assert r.status == 200, r.raw
    assert r.json["status"] == "approved"
    assert r.json["quorum"]["required_approvals"] == 1


@pytest.mark.parametrize("body", [
    {"actor": "bob", "decision": "maybe"},
    {"actor": "", "decision": "approve"},
    {"actor": "b" * 129, "decision": "approve"},
    {"decision": "approve"},
    {"actor": "bob"},
])
def test_review_invalid_input(client, uid, body):
    p = _open(client, uid)
    r = client.post("/v1/proposals/%s:review" % p["proposal_id"], body)
    assert r.status in (400, 422), (r.status, r.raw)
    assert_error(r, r.status)


def test_review_unknown_proposal_404(client):
    r = review(client, 999999998, "bob", "approve")
    assert_error(r, 404, "not_found")


# ---------- merge ----------

def test_merge_open_proposal_rejected(client, uid):
    p = _open(client, uid)
    pid = p["proposal_id"]
    review(client, pid, "bob", "approve")
    r = merge(client, pid)
    assert_error(r, 409)
    assert active_version(client, uid, {}) == 1
    assert get_proposal(client, pid).json["status"] == "open"


def test_merge_success_and_idempotent(client, uid):
    scope = {"env": "prod", "app": "billing"}
    p = _open(client, uid, scope=scope)
    pid = p["proposal_id"]
    review(client, pid, "bob", "approve")
    review(client, pid, "carol", "approve")
    m1 = merge(client, pid)
    assert m1.status == 200, m1.raw
    assert m1.json["activated_version"] == 2
    assert m1.json["previous_active"] == 1
    assert m1.json["proposal_id"] == pid
    assert _keys_sorted(m1.raw) == []
    m2 = merge(client, pid)
    assert m2.status == 200
    assert m2.raw == m1.raw
    g = get_proposal(client, pid)
    assert g.json["status"] == "merged"
    a = client.post("/v1/configs/%s:active" % uid, {"scope": scope})
    assert a.json["version"] == 2 and a.json["config"] == {"v": 2}
    rr = client.post("/v1/configs/%s:resolve" % uid, {"scope": scope})
    assert rr.status == 200
    assert rr.json["version_used"] == 2 and rr.json["resolved_config"] == {"v": 2}


def test_closed_merged_proposal_ignores_review_and_withdraw(client, uid):
    p = _open(client, uid)
    pid = p["proposal_id"]
    review(client, pid, "bob", "approve")
    review(client, pid, "carol", "approve")
    assert merge(client, pid).status == 200
    before = get_proposal(client, pid)
    r = review(client, pid, "dave", "reject")
    assert r.status == 200, r.raw
    assert r.json["status"] == "merged"
    assert r.json == before.json
    r = withdraw(client, pid, "alice")
    assert r.status == 200, r.raw
    assert r.json["status"] == "merged"
    assert get_proposal(client, pid).raw == before.raw


def test_merge_supersedes_other_open_proposals(client, uid):
    scope = {"env": "prod"}
    setup_active(client, uid, scope, {"v": 1})
    v2 = create(client, uid, scope, {"v": 2})
    v3 = create(client, uid, scope, {"v": 3})
    p2 = proposed(client, uid, scope, v2)["proposal_id"]
    p3 = proposed(client, uid, scope, v3)["proposal_id"]
    review(client, p3, "bob", "approve")
    setup_active(client, uid, {"env": "dev"}, {"v": 1})
    vd = create(client, uid, {"env": "dev"}, {"v": 2})
    pd = proposed(client, uid, {"env": "dev"}, vd)["proposal_id"]
    review(client, p2, "bob", "approve")
    review(client, p2, "carol", "approve")
    assert merge(client, p2).status == 200
    assert get_proposal(client, p3).json["status"] == "superseded"
    assert get_proposal(client, pd).json["status"] == "open"
    # superseded proposals are read-only
    before = get_proposal(client, p3)
    r = review(client, p3, "carol", "approve")
    assert r.status == 200 and r.json["status"] == "superseded"
    r = merge(client, p3)
    assert r.status in (200, 409), r.raw
    assert get_proposal(client, p3).raw == before.raw
    assert active_version(client, uid, scope) == 2


def test_new_proposal_for_same_draft_supersedes_previous(client, uid):
    setup_active(client, uid, {}, {"v": 1})
    v = create(client, uid, {}, {"v": 2})
    p1 = proposed(client, uid, {}, v, author="alice")["proposal_id"]
    review(client, p1, "bob", "approve")
    p2 = proposed(client, uid, {}, v, author="alice")["proposal_id"]
    assert p2 > p1
    assert get_proposal(client, p1).json["status"] == "superseded"
    g = get_proposal(client, p2).json
    assert g["status"] == "open" and g["tally"]["approvals"] == 0


def test_merge_not_mergeable_when_schema_rejects(client, uid):
    sname = uid + "_s"
    r = client.post("/v1/schemas/%s" % sname, {"schema": {"type": "object", "required": ["x"]}})
    assert r.status == 201
    p = _open(client, uid)
    pid = p["proposal_id"]
    review(client, pid, "bob", "approve")
    review(client, pid, "carol", "approve")
    r = client.post("/v1/configs/%s:bind" % uid,
                    {"scope": {}, "schema_ref": {"name": sname, "version": 1}})
    assert r.status == 200
    r = merge(client, pid)
    assert_error(r, 409, "not_mergeable")
    assert active_version(client, uid, {}) == 1


def test_merge_unknown_proposal_404(client):
    assert_error(merge(client, 999999997), 404, "not_found")


# ---------- withdraw ----------

def test_withdraw_by_author(client, uid):
    p = _open(client, uid, author="alice")
    pid = p["proposal_id"]
    review(client, pid, "bob", "approve")
    r = withdraw(client, pid, "bob", "nope")
    assert_error(r, 422, "policy_violation")
    assert get_proposal(client, pid).json["status"] == "open"
    r = withdraw(client, pid, "alice", "obsolete")
    assert r.status == 200, r.raw
    assert r.json["status"] == "withdrawn"
    before = get_proposal(client, pid)
    r = review(client, pid, "carol", "approve")
    assert r.status == 200
    assert r.json["status"] == "withdrawn"
    assert r.json["tally"]["approvals"] == 1
    r = merge(client, pid)
    assert r.status in (200, 409)
    assert get_proposal(client, pid).raw == before.raw
    assert active_version(client, uid, {}) == 1


# ---------- listing ----------

def test_list_proposals_sorted_and_filtered(client, uid):
    scope = {"env": "prod"}
    setup_active(client, uid, scope, {"v": 1})
    v2 = create(client, uid, scope, {"v": 2})
    v3 = create(client, uid, scope, {"v": 3})
    v4 = create(client, uid, scope, {"v": 4})
    a = proposed(client, uid, scope, v2, author="alice")["proposal_id"]
    b = proposed(client, uid, scope, v3, author="alice")["proposal_id"]
    c = proposed(client, uid, scope, v4, author="alice")["proposal_id"]
    review(client, b, "bob", "reject")
    withdraw(client, c, "alice")
    allp = list_proposals(client, uid, scope)
    # the promote() of v1 created one merged proposal before these
    ids = [p["proposal_id"] for p in allp]
    assert ids == sorted(ids)
    assert ids[-3:] == [a, b, c]
    assert [p["status"] for p in allp][-3:] == ["open", "rejected", "withdrawn"]
    assert [p["proposal_id"] for p in list_proposals(client, uid, scope, "any")] == ids
    assert [p["proposal_id"] for p in list_proposals(client, uid, scope, "open")] == [a]
    assert [p["proposal_id"] for p in list_proposals(client, uid, scope, "rejected")] == [b]
    assert [p["proposal_id"] for p in list_proposals(client, uid, scope, "withdrawn")] == [c]
    assert len(list_proposals(client, uid, scope, "merged")) == 1
    assert list_proposals(client, uid, scope, "superseded") == []
    assert list_proposals(client, uid, {"env": "other"}, "any") == []


def test_list_proposals_invalid_status(client, uid):
    r = client.post("/v1/configs/%s/proposals:list" % uid, {"scope": {}, "status": "bogus"})
    assert r.status in (400, 422)
    assert_error(r, r.status)


# ---------- activation / rollback enforcement ----------

def test_activate_requires_proposal(client, uid):
    setup_active(client, uid, {}, {"v": 1})
    create(client, uid, {}, {"v": 2})
    r = client.post("/v1/configs/%s/2:activate" % uid, {"scope": {}})
    assert_error(r, 409, "approval_required")
    assert active_version(client, uid, {}) == 1


def test_activate_with_proposal_for_other_version_requires_approval(client, uid):
    p = _open(client, uid)
    pid = p["proposal_id"]
    review(client, pid, "bob", "approve")
    review(client, pid, "carol", "approve")
    create(client, uid, {}, {"v": 3})
    r = client.post("/v1/configs/%s/3:activate" % uid, {"scope": {}, "proposal_id": pid})
    assert_error(r, 409, "approval_required")
    assert active_version(client, uid, {}) == 1


def test_rollback_requires_proposal(client, uid):
    setup_active(client, uid, {}, {"v": 1})
    setup_active(client, uid, {}, {"v": 2})
    r = client.post("/v1/configs/%s:rollback" % uid, {"scope": {}, "to_version": 1})
    assert_error(r, 409, "approval_required")
    assert active_version(client, uid, {}) == 2


# ---------- diffs ----------

def test_diffs_raw_and_human(client, uid):
    base_cfg = {"db": {"pool": 4, "host": "x"}, "a/b": 1, "t~": 2, "keep": [1, 2]}
    new_cfg = {"db": {"pool": 8}, "new": {"k": [1, "s"]}, "keep": [1, 2]}
    setup_active(client, uid, {}, base_cfg)
    v = create(client, uid, {}, new_cfg)
    p = proposed(client, uid, {}, v)
    expected_patch = [
        {"op": "remove", "path": "/a~1b"},
        {"op": "remove", "path": "/db/host"},
        {"op": "replace", "path": "/db/pool", "value": 8},
        {"op": "add", "path": "/new", "value": {"k": [1, "s"]}},
        {"op": "remove", "path": "/t~0"},
    ]
    assert p["diffs"]["raw_json_patch"] == expected_patch
    assert p["diffs"]["resolved_json_patch"] == expected_patch
    assert p["diffs"]["includes_changes"] == []
    assert p["diffs"]["human"] == [
        "DELETE /a~1b",
        "DELETE /db/host",
        "DELETE /t~0",
        "REPLACE /db/pool: 4 -> 8",
        'SET /new: {"k":[1,"s"]}',
    ]


def test_diffs_empty_when_identical(client, uid):
    setup_active(client, uid, {}, {"a": {"b": 1}})
    v = create(client, uid, {}, {"a": {"b": 1}})
    p = proposed(client, uid, {}, v)
    assert p["diffs"] == {"raw_json_patch": [], "resolved_json_patch": [],
                          "includes_changes": [], "human": []}


def test_diffs_canonical_values(client, uid):
    setup_active(client, uid, {}, {"x": 1, "o": {"z": 1}})
    v = create(client, uid, {}, {"x": 2.0, "o": {"z": {"b": True, "a": None}}})
    r = propose(client, uid, {}, v)
    assert r.status == 201
    p = r.json
    assert p["diffs"]["raw_json_patch"] == [
        {"op": "replace", "path": "/o/z", "value": {"a": None, "b": True}},
        {"op": "replace", "path": "/x", "value": 2},
    ]
    assert p["diffs"]["human"] == [
        'REPLACE /o/z: 1 -> {"a":null,"b":true}',
        "REPLACE /x: 1 -> 2",
    ]
    assert b"2.0" not in r.raw


def test_diffs_includes_and_resolved(client, uid):
    a, b, c = uid + "_a", uid + "_b", uid + "_c"
    es = {"e": "x"}
    setup_active(client, a, es, {"a": 1})
    setup_active(client, b, {}, {"b": 1})
    setup_active(client, b, {}, {"b": 2})
    setup_active(client, c, {}, {"c": 1})
    setup_active(client, uid, {}, {"own": 1, "gone": True},
                 [{"name": a, "scope": es}, {"name": b, "scope": {}, "version": 1}])
    v = create(client, uid, {}, {"own": 2},
               [{"name": a, "scope": es}, {"name": b, "scope": {}, "version": 2},
                {"name": c, "scope": {}}])
    p = proposed(client, uid, {}, v)
    d = p["diffs"]
    assert d["raw_json_patch"] == [
        {"op": "remove", "path": "/gone"},
        {"op": "replace", "path": "/own", "value": 2},
    ]
    assert d["resolved_json_patch"] == [
        {"op": "replace", "path": "/b", "value": 2},
        {"op": "add", "path": "/c", "value": 1},
        {"op": "remove", "path": "/gone"},
        {"op": "replace", "path": "/own", "value": 2},
    ]
    ic = d["includes_changes"]
    assert len(ic) == 2
    assert ic[0] == {"op": "update", "index": 1, "from_version": 1, "to_version": 2}
    assert ic[1]["op"] == "add" and ic[1]["index"] == 2
    assert ic[1]["ref"]["name"] == c and ic[1]["ref"]["scope"] == {}
    assert ic[1]["ref"].get("version") is None
    inc_lines = [ln for ln in d["human"] if ln.startswith("INCLUDE_")]
    assert inc_lines == [
        "INCLUDE_UPDATE [1] %s@{}: 1 -> 2" % b,
        "INCLUDE_ADD [2] %s@{} v=null" % c,
    ]
    # INCLUDE_* lines come after all path-based lines
    first_inc = d["human"].index(inc_lines[0])
    assert all(ln.startswith("INCLUDE_") for ln in d["human"][first_inc:])
    assert "DELETE /gone" in d["human"][:first_inc]


def test_diffs_include_removed(client, uid):
    a, b = uid + "_a", uid + "_b"
    sc = {"z": "1", "a": "2"}
    setup_active(client, a, {}, {"a": 1})
    setup_active(client, b, sc, {"b": 1})
    setup_active(client, uid, {}, {}, [{"name": a, "scope": {}},
                                       {"name": b, "scope": sc, "version": 1}])
    v = create(client, uid, {}, {}, [{"name": a, "scope": {}}])
    d = proposed(client, uid, {}, v)["diffs"]
    assert d["raw_json_patch"] == []
    assert d["resolved_json_patch"] == [{"op": "remove", "path": "/b"}]
    assert len(d["includes_changes"]) == 1
    ch = d["includes_changes"][0]
    assert ch["op"] == "remove" and ch["index"] == 1
    assert ch["ref"]["name"] == b and ch["ref"]["scope"] == sc and ch["ref"]["version"] == 1
    assert [ln for ln in d["human"] if ln.startswith("INCLUDE_")] == [
        'INCLUDE_REMOVE [1] %s@{"a":"2","z":"1"} v=1' % b]
