"""Acceptance tests for checkpoint 3: drafts, proposals, reviews, quorum,
merge, supersede/withdraw, and deterministic diffs."""

import json

import pytest

SCOPE = {"env": "prod", "app": "billing"}
PROD = {"env": "prod"}


def assert_error(resp, status, code):
    assert resp.status == status, resp
    assert resp.json is not None and "error" in resp.json, resp
    err = resp.json["error"]
    if isinstance(code, (tuple, list)):
        assert err["code"] in code, resp
    else:
        assert err["code"] == code, resp
    assert isinstance(err.get("message"), str)
    assert isinstance(err.get("details"), dict)
    return err


def check_sorted_keys(raw):
    def hook(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), "keys not sorted: %r" % keys
        return dict(pairs)

    json.loads(raw.decode("utf-8"), object_pairs_hook=hook)


def propose(client, name, version, scope=SCOPE, author="alice", base_version=None, **extra):
    body = {"scope": scope, "author": author, "base_version": base_version}
    body.update(extra)
    return client.post("/v1/configs/%s/%d:propose" % (name, version), body)


def review(client, pid, actor, decision, **extra):
    body = {"actor": actor, "decision": decision}
    body.update(extra)
    return client.post("/v1/proposals/%d:review" % pid, body)


def get_proposal(client, pid):
    return client.post("/v1/proposals/%d:get" % pid, {})


def merge(client, pid):
    return client.post("/v1/proposals/%d:merge" % pid, {})


def set_policy(client, name, scope=SCOPE, **fields):
    body = {"scope": scope}
    body.update(fields)
    return client.post("/v1/configs/%s:policy" % name, body)


def by_actor(prop):
    """Normalize tally.by_actor (list of entries or mapping) to {actor: decision}."""
    ba = prop["tally"]["by_actor"]
    if isinstance(ba, dict):
        return {k: (v["decision"] if isinstance(v, dict) else v) for k, v in ba.items()}
    return {e["actor"]: e["decision"] for e in ba}


def by_actor_order(prop):
    ba = prop["tally"]["by_actor"]
    if isinstance(ba, dict):
        return list(ba.keys())
    return [e["actor"] for e in ba]


def draft(client, name, config, scope=SCOPE, includes=None):
    r = client.create(name, scope, config, includes=includes)
    assert r.status == 201, r
    return r.json["version"]


def open_proposal(client, name, config, scope=SCOPE, **extra):
    v = draft(client, name, config, scope=scope)
    base = client.active_version(name, scope)
    r = propose(client, name, v, scope=scope, base_version=base, **extra)
    assert r.status == 201, r
    return v, r.json


# ------------------------------------------------------------------ policy


def test_policy_defaults(client, uid):
    r = set_policy(client, uid)
    assert r.status == 200, r
    assert r.json["required_approvals"] == 2
    assert r.json["allow_author_approval"] is False
    assert r.json["allowed_reviewers"] is None


def test_policy_set_and_get(client, uid):
    r = set_policy(
        client, uid, required_approvals=3, allow_author_approval=True,
        allowed_reviewers=["carol", "alice", "bob"],
    )
    assert r.status == 200, r
    assert r.json["required_approvals"] == 3
    assert r.json["allow_author_approval"] is True
    assert sorted(r.json["allowed_reviewers"]) == ["alice", "bob", "carol"]
    g = set_policy(client, uid)
    assert g.status == 200, g
    assert g.json["required_approvals"] == 3
    assert g.json["allow_author_approval"] is True
    assert sorted(g.json["allowed_reviewers"]) == ["alice", "bob", "carol"]
    # policy is per scope
    other = set_policy(client, uid, scope={"env": "dev"})
    assert other.json["required_approvals"] == 2
    assert other.json["allowed_reviewers"] is None


@pytest.mark.parametrize("value", [0, 11, -1, "2", 2.5])
def test_policy_required_approvals_out_of_range(client, uid, value):
    r = set_policy(client, uid, required_approvals=value)
    assert_error(r, 422, "policy_violation")
    g = set_policy(client, uid)
    assert g.json["required_approvals"] == 2


@pytest.mark.parametrize("value", [1, 10])
def test_policy_required_approvals_bounds_ok(client, uid, value):
    r = set_policy(client, uid, required_approvals=value)
    assert r.status == 200, r
    assert r.json["required_approvals"] == value


# ------------------------------------------------------------------ drafts


def test_created_versions_are_drafts(client, uid):
    r = client.create(uid, SCOPE, {"a": 1})
    assert r.status == 201, r
    assert r.json == {"name": uid, "scope": SCOPE, "version": 1, "status": "draft", "active": False}
    r = client.create(uid, SCOPE, {"a": 2})
    assert r.json["version"] == 2 and r.json["status"] == "draft" and r.json["active"] is False
    assert client.post("/v1/configs/%s:active" % uid, {"scope": SCOPE}).status == 404


# ------------------------------------------------------------------ propose


def test_first_proposal_document(client, uid):
    v = draft(client, uid, {"db": {"pool": 8}})
    r = propose(
        client, uid, v, title="Raise pool", description="More DB pool",
        labels=["db", "capacity", "a.b-c_d"],
    )
    assert r.status == 201, r
    check_sorted_keys(r.raw)
    p = r.json
    assert isinstance(p["proposal_id"], int) and p["proposal_id"] >= 1
    assert p["status"] == "open"
    assert p["name"] == uid
    assert p["scope"] == SCOPE
    assert p["draft_version"] == v
    assert p["base_version"] is None
    assert p["author"] == "alice"
    assert p["title"] == "Raise pool"
    assert p["description"] == "More DB pool"
    assert p["labels"] == ["a.b-c_d", "capacity", "db"]
    assert p["quorum"] == {
        "required_approvals": 2,
        "allow_author_approval": False,
        "allowed_reviewers": None,
    }
    assert p["tally"]["approvals"] == 0
    assert p["tally"]["rejections"] == 0
    assert by_actor(p) == {}
    for key in ("raw_json_patch", "resolved_json_patch", "includes_changes", "human"):
        assert isinstance(p["diffs"][key], list), key
    g = get_proposal(client, p["proposal_id"])
    assert g.status == 200, g
    assert g.json == p


def test_proposal_ids_are_monotonic(client, uid):
    _, p1 = open_proposal(client, uid + "_a", {"a": 1})
    _, p2 = open_proposal(client, uid + "_b", {"a": 1}, scope={"x": "y"})
    _, p3 = open_proposal(client, uid + "_a", {"a": 2})
    assert p2["proposal_id"] == p1["proposal_id"] + 1
    assert p3["proposal_id"] == p2["proposal_id"] + 1


def test_propose_stale_base(client, uid):
    client.publish(uid, SCOPE, {"a": 1})
    v = draft(client, uid, {"a": 2})
    assert_error(propose(client, uid, v, base_version=None), 409, "stale_base")
    assert_error(propose(client, uid, v, base_version=5), 409, "stale_base")
    r = propose(client, uid, v, base_version=1)
    assert r.status == 201, r
    assert r.json["base_version"] == 1


def test_propose_non_draft_or_missing_version_conflict(client, uid):
    client.publish(uid, SCOPE, {"a": 1})
    # version 1 is now active, not a draft
    assert_error(propose(client, uid, 1, base_version=1), 409, "conflict")
    # version 9 does not exist
    assert_error(propose(client, uid, 9, base_version=1), 409, "conflict")
    # version exists in another scope only
    draft(client, uid, {"a": 1}, scope={"env": "dev"})
    draft(client, uid, {"a": 1}, scope={"env": "dev"})
    assert_error(propose(client, uid, 2, base_version=1), 409, "conflict")


def test_propose_validates_stored_config_against_bound_schema(client, uid):
    sname = uid + "_s"
    schema = {"type": "object", "properties": {"pool": {"type": "integer"}}}
    assert client.post("/v1/schemas/%s" % sname, {"schema": schema}).status == 201
    v = draft(client, uid, {"pool": "8"})
    r = client.post("/v1/configs/%s:bind" % uid,
                    {"scope": SCOPE, "schema_ref": {"name": sname, "version": 1}})
    assert r.status == 200, r
    err = assert_error(propose(client, uid, v), 422, "validation_failed")
    assert err["details"]["path"] == "/pool"


def test_propose_validates_resolved_config(client, uid):
    sname, base = uid + "_s", uid + "_base"
    schema = {"type": "object", "properties": {"pool": {"type": "integer"}}}
    assert client.post("/v1/schemas/%s" % sname, {"schema": schema}).status == 201
    client.publish(base, PROD, {"pool": "bad"})
    r = client.post("/v1/configs/%s:bind" % uid,
                    {"scope": SCOPE, "schema_ref": {"name": sname, "version": 1}})
    assert r.status == 200, r
    r = client.create(uid, SCOPE, {"other": 1}, includes=[{"name": base, "scope": PROD}])
    assert r.status == 201, r
    err = assert_error(propose(client, uid, r.json["version"]), 422, "validation_failed")
    assert err["details"]["path"] == "/pool"


@pytest.mark.parametrize(
    "extra",
    [
        {"title": "x" * 201},
        {"description": "x" * (8 * 1024 + 1)},
        {"labels": ["UPPER"]},
        {"labels": ["has space"]},
        {"labels": ["x" * 33]},
        {"labels": ["l%d" % i for i in range(33)]},
        {"author": ""},
        {"author": "a" * 129},
    ],
)
def test_propose_metadata_limits(client, uid, extra):
    v = draft(client, uid, {"a": 1})
    r = propose(client, uid, v, **extra)
    assert r.status in (400, 409, 413, 422), r
    assert r.json["error"]["code"] in ("invalid_input", "unprocessable", "policy_violation", "too_large")
    lst = client.post("/v1/configs/%s/proposals:list" % uid, {"scope": SCOPE})
    assert lst.status == 200, lst
    assert lst.json["proposals"] == []


def test_propose_metadata_limits_exact_ok(client, uid):
    v = draft(client, uid, {"a": 1})
    r = propose(
        client, uid, v, author="a" * 128, title="é" * 100, description="d" * 8192,
        labels=["l%02d" % i for i in range(32)],
    )
    assert r.status == 201, r
    assert len(r.json["labels"]) == 32


# ------------------------------------------------------------------ reviews & quorum


def test_quorum_default_two_distinct_approvals(client, uid):
    _, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    r = review(client, pid, "bob", "approve", message="Looks good")
    assert r.status == 200, r
    assert r.json["status"] == "open"
    assert r.json["tally"]["approvals"] == 1
    # same actor again does not count twice
    r = review(client, pid, "bob", "approve")
    assert r.json["status"] == "open"
    assert r.json["tally"]["approvals"] == 1
    r = review(client, pid, "carol", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "approved"
    assert r.json["tally"]["approvals"] == 2
    assert r.json["tally"]["rejections"] == 0
    assert by_actor(r.json) == {"bob": "approve", "carol": "approve"}
    assert get_proposal(client, pid).json["status"] == "approved"


def test_rejection_blocks_and_clearing_recomputes(client, uid):
    _, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    review(client, pid, "bob", "approve")
    r = review(client, pid, "carol", "reject")
    assert r.json["status"] == "rejected"
    assert r.json["tally"]["approvals"] == 1
    assert r.json["tally"]["rejections"] == 1
    r = review(client, pid, "dave", "approve")
    assert r.json["status"] == "rejected"
    # carol changes her mind -> rejection removed -> quorum met
    r = review(client, pid, "carol", "approve")
    assert r.json["status"] == "approved"
    assert r.json["tally"] == {**r.json["tally"], "approvals": 3, "rejections": 0}
    r = review(client, pid, "dave", "reject")
    assert r.json["status"] == "rejected"
    r = review(client, pid, "dave", "approve")
    assert r.json["status"] == "approved"


def test_clearing_rejection_back_to_open(client, uid):
    _, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    assert review(client, pid, "bob", "reject").json["status"] == "rejected"
    r = review(client, pid, "bob", "approve")
    assert r.json["status"] == "open"
    assert r.json["tally"]["approvals"] == 1
    assert r.json["tally"]["rejections"] == 0


def test_by_actor_sorted(client, uid):
    _, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    for actor in ("zed", "Bob", "amy", "mike"):
        r = review(client, pid, actor, "reject")
    assert r.status == 200
    assert by_actor_order(r.json) == ["Bob", "amy", "mike", "zed"]
    check_sorted_keys(r.raw)


def test_review_idempotent(client, uid):
    _, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    r1 = review(client, pid, "bob", "approve", message="lgtm")
    r2 = review(client, pid, "bob", "approve", message="lgtm")
    assert r1.status == r2.status == 200
    assert r1.raw == r2.raw


def test_actor_is_case_sensitive(client, uid):
    _, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    review(client, pid, "bob", "approve")
    r = review(client, pid, "Bob", "approve")
    assert r.json["status"] == "approved"
    assert r.json["tally"]["approvals"] == 2


def test_author_cannot_self_approve_by_default(client, uid):
    _, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    assert_error(review(client, pid, "alice", "approve"), 422, "policy_violation")
    g = get_proposal(client, pid).json
    assert g["tally"]["approvals"] == 0 and g["status"] == "open"
    # rejection by the author is allowed
    r = review(client, pid, "alice", "reject")
    assert r.status == 200, r
    assert r.json["status"] == "rejected"


def test_author_approval_allowed_by_policy(client, uid):
    set_policy(client, uid, required_approvals=1, allow_author_approval=True)
    _, p = open_proposal(client, uid, {"a": 1})
    assert p["quorum"] == {"required_approvals": 1, "allow_author_approval": True,
                           "allowed_reviewers": None}
    r = review(client, p["proposal_id"], "alice", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "approved"


def test_allowed_reviewers_enforced(client, uid):
    set_policy(client, uid, required_approvals=1, allowed_reviewers=["bob", "carol"])
    _, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    assert_error(review(client, pid, "mallory", "approve"), 422, "policy_violation")
    assert_error(review(client, pid, "mallory", "reject"), 422, "policy_violation")
    assert_error(review(client, pid, "BOB", "approve"), 422, "policy_violation")
    assert get_proposal(client, pid).json["status"] == "open"
    r = review(client, pid, "carol", "approve")
    assert r.json["status"] == "approved"


def test_policy_snapshot_is_captured_on_proposal(client, uid):
    set_policy(client, uid, required_approvals=1)
    _, p = open_proposal(client, uid, {"a": 1})
    set_policy(client, uid, required_approvals=5)
    r = review(client, p["proposal_id"], "bob", "approve")
    assert r.json["quorum"]["required_approvals"] == 1
    assert r.json["status"] == "approved"


@pytest.mark.parametrize(
    "body",
    [
        {"actor": "bob", "decision": "maybe"},
        {"actor": "", "decision": "approve"},
        {"actor": "b" * 129, "decision": "approve"},
        {"decision": "approve"},
        {"actor": "bob"},
    ],
)
def test_review_invalid_payload(client, uid, body):
    _, p = open_proposal(client, uid, {"a": 1})
    r = client.post("/v1/proposals/%d:review" % p["proposal_id"], body)
    assert r.status in (400, 422), r
    assert get_proposal(client, p["proposal_id"]).json["tally"]["approvals"] == 0


def test_unknown_proposal_404(client):
    assert_error(get_proposal(client, 999999999), 404, "not_found")
    assert_error(review(client, 999999999, "bob", "approve"), 404, "not_found")
    assert_error(merge(client, 999999999), 404, "not_found")


# ------------------------------------------------------------------ merge


def approve(client, pid, actors=("bob", "carol")):
    for a in actors:
        r = review(client, pid, a, "approve")
        assert r.status == 200, r
    return r


def test_merge_flow(client, uid):
    client.publish(uid, SCOPE, {"db": {"pool": 4}})
    v, p = open_proposal(client, uid, {"db": {"pool": 8}})
    pid = p["proposal_id"]
    assert p["base_version"] == 1
    approve(client, pid)
    m = merge(client, pid)
    assert m.status == 200, m
    assert m.json["activated_version"] == v
    assert m.json["previous_active"] == 1
    assert m.json["proposal_id"] == pid
    check_sorted_keys(m.raw)
    # idempotent
    m2 = merge(client, pid)
    assert m2.status == 200 and m2.raw == m.raw
    assert get_proposal(client, pid).json["status"] == "merged"
    a = client.post("/v1/configs/%s:active" % uid, {"scope": SCOPE})
    assert a.json["version"] == v and a.json["config"] == {"db": {"pool": 8}}
    r = client.resolve(uid, SCOPE)
    assert r.json["version_used"] == v
    assert r.json["resolved_config"] == {"db": {"pool": 8}}
    # merged proposals are closed: reviews do not change them
    before = get_proposal(client, pid).raw
    r = review(client, pid, "dave", "reject")
    assert r.status == 200, r
    assert r.json["status"] == "merged"
    assert get_proposal(client, pid).raw == before


def test_first_merge_previous_active_null(client, uid):
    v, p = open_proposal(client, uid, {"a": 1})
    approve(client, p["proposal_id"])
    m = merge(client, p["proposal_id"])
    assert m.status == 200, m
    assert m.json["activated_version"] == v
    assert m.json["previous_active"] is None


@pytest.mark.parametrize("decisions", [[], [("bob", "approve")], [("bob", "approve"), ("carol", "reject")]])
def test_merge_requires_approved(client, uid, decisions):
    _, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    for actor, d in decisions:
        review(client, pid, actor, d)
    r = merge(client, pid)
    assert r.status == 409, r
    assert r.json["error"]["code"] in ("approval_required", "conflict")
    assert client.post("/v1/configs/%s:active" % uid, {"scope": SCOPE}).status == 404


def test_merge_not_mergeable_when_schema_rejects(client, uid):
    sname = uid + "_s"
    assert client.post("/v1/schemas/%s" % sname, {"schema": {"type": "object"}}).status == 201
    strict = {"type": "object", "required": ["must"]}
    assert client.post("/v1/schemas/%s" % sname, {"schema": strict}).status == 201
    client.post("/v1/configs/%s:bind" % uid, {"scope": SCOPE, "schema_ref": {"name": sname, "version": 1}})
    _, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    approve(client, pid)
    client.post("/v1/configs/%s:bind" % uid, {"scope": SCOPE, "schema_ref": {"name": sname, "version": 2}})
    assert_error(merge(client, pid), 409, "not_mergeable")
    assert client.post("/v1/configs/%s:active" % uid, {"scope": SCOPE}).status == 404
    assert get_proposal(client, pid).json["status"] == "approved"


def test_merge_supersedes_other_open_proposals(client, uid):
    _, p1 = open_proposal(client, uid, {"a": 1})
    _, p2 = open_proposal(client, uid, {"a": 2})
    _, other_scope = open_proposal(client, uid, {"a": 3}, scope={"env": "dev"})
    approve(client, p1["proposal_id"])
    assert merge(client, p1["proposal_id"]).status == 200
    g2 = get_proposal(client, p2["proposal_id"]).json
    assert g2["status"] == "superseded"
    assert get_proposal(client, other_scope["proposal_id"]).json["status"] == "open"
    # superseded proposals are read-only
    before = get_proposal(client, p2["proposal_id"]).raw
    for r in (
        review(client, p2["proposal_id"], "bob", "approve"),
        client.post("/v1/proposals/%d:withdraw" % p2["proposal_id"], {"actor": "alice"}),
        merge(client, p2["proposal_id"]),
    ):
        assert r.json.get("status") != "merged"
    after = get_proposal(client, p2["proposal_id"])
    assert after.raw == before
    assert client.active_version(uid, SCOPE) == 1


def test_new_proposal_for_same_draft_supersedes(client, uid):
    v, p1 = open_proposal(client, uid, {"a": 1})
    review(client, p1["proposal_id"], "bob", "approve")
    p2 = propose(client, uid, v, author="dave")
    assert p2.status == 201, p2
    g1 = get_proposal(client, p1["proposal_id"])
    assert g1.json["status"] == "superseded"
    r = review(client, p1["proposal_id"], "carol", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "superseded"
    assert r.json["tally"]["approvals"] == 1
    assert get_proposal(client, p2.json["proposal_id"]).json["status"] == "open"


# ------------------------------------------------------------------ withdraw


def test_withdraw(client, uid):
    _, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    review(client, pid, "bob", "approve")
    r = client.post("/v1/proposals/%d:withdraw" % pid, {"actor": "bob", "reason": "x"})
    assert_error(r, 422, "policy_violation")
    assert get_proposal(client, pid).json["status"] == "open"
    r = client.post("/v1/proposals/%d:withdraw" % pid, {"actor": "alice", "reason": "obsolete"})
    assert r.status == 200, r
    assert r.json["status"] == "withdrawn"
    before = get_proposal(client, pid).raw
    r = review(client, pid, "carol", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "withdrawn"
    assert r.json["tally"]["approvals"] == 1
    m = merge(client, pid)
    assert m.json.get("status", None) != "merged"
    assert get_proposal(client, pid).raw == before
    assert client.post("/v1/configs/%s:active" % uid, {"scope": SCOPE}).status == 404


# ------------------------------------------------------------------ list


def test_list_proposals_with_status_filter(client, uid):
    _, p1 = open_proposal(client, uid, {"a": 1})
    _, p2 = open_proposal(client, uid, {"a": 2})
    _, p3 = open_proposal(client, uid, {"a": 3})
    open_proposal(client, uid + "_other", {"a": 1})
    review(client, p2["proposal_id"], "bob", "reject")
    approve(client, p3["proposal_id"])
    ids = [p1["proposal_id"], p2["proposal_id"], p3["proposal_id"]]

    def listing(status=None):
        body = {"scope": SCOPE}
        if status is not None:
            body["status"] = status
        r = client.post("/v1/configs/%s/proposals:list" % uid, body)
        assert r.status == 200, r
        check_sorted_keys(r.raw)
        return [x["proposal_id"] for x in r.json["proposals"]]

    assert listing() == ids
    assert listing("any") == ids
    assert listing("open") == [ids[0]]
    assert listing("rejected") == [ids[1]]
    assert listing("approved") == [ids[2]]
    assert listing("merged") == []
    assert merge(client, ids[2]).status == 200
    assert listing("merged") == [ids[2]]
    assert listing("superseded") == [ids[0], ids[1]] or listing("superseded") == [ids[0]]
    assert listing() == ids


# ------------------------------------------------------------------ activate / rollback


def test_activate_requires_proposal(client, uid):
    v = draft(client, uid, {"a": 1})
    path = "/v1/configs/%s/versions/%d:activate" % (uid, v)
    assert_error(client.post(path, {"scope": SCOPE}), 409, "approval_required")
    assert_error(client.post(path, {"scope": SCOPE, "proposal_id": 999999999}), 409, "approval_required")
    _, p = (v, propose(client, uid, v).json)
    # proposal exists but is not approved
    assert_error(client.post(path, {"scope": SCOPE, "proposal_id": p["proposal_id"]}), 409,
                 "approval_required")
    assert client.post("/v1/configs/%s:active" % uid, {"scope": SCOPE}).status == 404


def test_activate_with_approved_proposal_equals_merge(client, uid):
    client.publish(uid, SCOPE, {"a": 0})
    v, p = open_proposal(client, uid, {"a": 1})
    pid = p["proposal_id"]
    approve(client, pid)
    path = "/v1/configs/%s/versions/%d:activate" % (uid, v)
    r = client.post(path, {"scope": SCOPE, "proposal_id": pid})
    assert r.status == 200, r
    assert r.json["activated_version"] == v
    assert r.json["previous_active"] == 1
    assert r.json["proposal_id"] == pid
    assert merge(client, pid).raw == r.raw
    assert get_proposal(client, pid).json["status"] == "merged"
    assert client.active_version(uid, SCOPE) == v


def test_activate_with_proposal_for_other_version(client, uid):
    v1, p = open_proposal(client, uid, {"a": 1})
    v2 = draft(client, uid, {"a": 2})
    approve(client, p["proposal_id"])
    r = client.post("/v1/configs/%s/versions/%d:activate" % (uid, v2),
                    {"scope": SCOPE, "proposal_id": p["proposal_id"]})
    assert r.status == 409, r
    assert r.json["error"]["code"] in ("approval_required", "conflict")
    assert client.post("/v1/configs/%s:active" % uid, {"scope": SCOPE}).status == 404


def test_rollback_requires_proposal(client, uid):
    client.publish(uid, SCOPE, {"a": 1})
    client.publish(uid, SCOPE, {"a": 2})
    r = client.post("/v1/configs/%s:rollback" % uid, {"scope": SCOPE, "to_version": 1})
    assert_error(r, 409, "approval_required")
    assert client.active_version(uid, SCOPE) == 2


# ------------------------------------------------------------------ diffs


def test_diffs_raw_and_human(client, uid):
    client.publish(uid, SCOPE, {"a": 1, "b": {"c": 2}, "gone": True, "same": [1, 2]})
    v, p = open_proposal(
        client, uid, {"a": 2, "b": {"e": 3}, "new": {"k": "v"}, "x/y": 1, "t~": 0, "same": [1, 2]}
    )
    d = p["diffs"]
    expected_patch = [
        {"op": "replace", "path": "/a", "value": 2},
        {"op": "remove", "path": "/b/c"},
        {"op": "add", "path": "/b/e", "value": 3},
        {"op": "remove", "path": "/gone"},
        {"op": "add", "path": "/new", "value": {"k": "v"}},
        {"op": "add", "path": "/t~0", "value": 0},
        {"op": "add", "path": "/x~1y", "value": 1},
    ]
    assert d["raw_json_patch"] == expected_patch
    assert d["resolved_json_patch"] == expected_patch
    assert d["includes_changes"] == []
    assert d["human"] == [
        "DELETE /b/c",
        "DELETE /gone",
        "REPLACE /a: 1 -> 2",
        "SET /b/e: 3",
        'SET /new: {"k":"v"}',
        "SET /t~0: 0",
        "SET /x~1y: 1",
    ]


def test_diffs_empty_when_identical(client, uid):
    client.publish(uid, SCOPE, {"a": 1})
    _, p = open_proposal(client, uid, {"a": 1})
    assert p["diffs"]["raw_json_patch"] == []
    assert p["diffs"]["resolved_json_patch"] == []
    assert p["diffs"]["includes_changes"] == []
    assert p["diffs"]["human"] == []


def test_diffs_human_replace_values_canonical(client, uid):
    client.publish(uid, SCOPE, {"k": {"z": 1, "a": [1, 2]}, "s": "old"})
    _, p = open_proposal(client, uid, {"k": "flat", "s": "new"})
    assert p["diffs"]["raw_json_patch"] == [
        {"op": "replace", "path": "/k", "value": "flat"},
        {"op": "replace", "path": "/s", "value": "new"},
    ]
    assert p["diffs"]["human"] == [
        'REPLACE /k: {"a":[1,2],"z":1} -> "flat"',
        'REPLACE /s: "old" -> "new"',
    ]


def test_diffs_includes_changes(client, uid):
    a, b, c = uid + "_a", uid + "_b", uid + "_c"
    client.publish(a, {}, {"x": 1})
    client.publish(a, {}, {"x": 2})
    client.publish(b, {"e": "p"}, {"y": 1})
    client.publish(c, {}, {"z": 1})
    client.publish(uid, SCOPE, {"own": 1}, includes=[
        {"name": a, "scope": {}, "version": 1},
        {"name": c, "scope": {}},
    ])
    r = client.create(uid, SCOPE, {"own": 1}, includes=[
        {"name": a, "scope": {}, "version": 2},
        {"name": c, "scope": {}},
        {"name": b, "scope": {"e": "p"}, "version": None},
    ])
    assert r.status == 201, r
    p = propose(client, uid, r.json["version"], base_version=1)
    assert p.status == 201, p
    d = p.json["diffs"]
    ch = d["includes_changes"]
    assert [(x["op"], x["index"]) for x in ch] == [("update", 0), ("add", 2)]
    assert ch[0]["from_version"] == 1 and ch[0]["to_version"] == 2
    assert ch[1]["ref"]["name"] == b and ch[1]["ref"]["scope"] == {"e": "p"}
    assert ch[1]["ref"].get("version") is None
    assert d["raw_json_patch"] == []
    assert d["resolved_json_patch"] == [
        {"op": "replace", "path": "/x", "value": 2},
        {"op": "add", "path": "/y", "value": 1},
    ]
    include_lines = [
        "INCLUDE_UPDATE [0] %s@{}: 1 -> 2" % a,
        'INCLUDE_ADD [2] %s@{"e":"p"} v=null' % b,
    ]
    # human lines may describe stored or resolved value changes; includes come last
    assert d["human"] in (include_lines, ["REPLACE /x: 1 -> 2", "SET /y: 1"] + include_lines)


def test_diffs_include_removed(client, uid):
    a, c = uid + "_a", uid + "_c"
    client.publish(a, {}, {"x": 1})
    client.publish(c, {"k": "v"}, {"z": 1})
    client.publish(uid, SCOPE, {"own": 1}, includes=[
        {"name": a, "scope": {}, "version": 1},
        {"name": c, "scope": {"k": "v"}, "version": 1},
    ])
    r = client.create(uid, SCOPE, {"own": 1}, includes=[{"name": a, "scope": {}, "version": 1}])
    p = propose(client, uid, r.json["version"], base_version=1)
    assert p.status == 201, p
    d = p.json["diffs"]
    ch = d["includes_changes"]
    assert len(ch) == 1
    assert ch[0]["op"] == "remove" and ch[0]["index"] == 1
    assert ch[0]["ref"]["name"] == c and ch[0]["ref"]["scope"] == {"k": "v"}
    assert d["resolved_json_patch"] == [{"op": "remove", "path": "/z"}]
    assert d["human"] == [
        "DELETE /z",
        'INCLUDE_REMOVE [1] %s@{"k":"v"} v=1' % c,
    ] or d["human"] == ['INCLUDE_REMOVE [1] %s@{"k":"v"} v=1' % c]


def test_proposal_output_deterministic(client, uid):
    client.publish(uid, SCOPE, {"b": 1, "a": {"y": 1.0, "x": 2}})
    _, p = open_proposal(client, uid, {"a": {"x": 3}, "c": 10}, labels=["z", "a"])
    pid = p["proposal_id"]
    g1 = get_proposal(client, pid)
    g2 = get_proposal(client, pid)
    assert g1.raw == g2.raw
    check_sorted_keys(g1.raw)
    assert g1.headers["content-type"].replace(" ", "").lower() == "application/json;charset=utf-8"
    assert g1.json["labels"] == ["a", "z"]
    paths = [op["path"] for op in g1.json["diffs"]["raw_json_patch"]]
    assert paths == sorted(paths)
