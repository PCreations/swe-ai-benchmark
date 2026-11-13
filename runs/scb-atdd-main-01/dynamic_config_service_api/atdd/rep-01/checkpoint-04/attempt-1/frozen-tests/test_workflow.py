"""Acceptance tests for checkpoint 3: drafts, approval policies, proposals,
reviews, merge, withdraw/supersede, diffs and activation enforcement."""

import json

import pytest

from workflow_helpers import current_active, promote, publish


def assert_error(resp, status, code=None):
    assert resp.status == status, resp
    assert resp.json is not None, resp
    err = resp.json.get("error")
    assert isinstance(err, dict), resp
    assert isinstance(err.get("code"), str)
    assert isinstance(err.get("message"), str)
    assert isinstance(err.get("details"), dict)
    if code is not None:
        assert err["code"] == code, resp
    return err


def _assert_sorted_keys(raw):
    def hook(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), keys
        return dict(pairs)

    json.loads(raw.decode("utf-8"), object_pairs_hook=hook)


def draft(api, name, scope, config, includes=None, **extra):
    body = {"scope": scope, "config": config}
    if includes is not None:
        body["includes"] = includes
    body.update(extra)
    r = api.post(f"/v1/configs/{name}", body)
    assert r.status == 201, r
    return r.json["version"]


def propose(api, name, version, scope, author="alice", base_version=None, **extra):
    body = {"scope": scope, "author": author, "base_version": base_version}
    body.update(extra)
    return api.post(f"/v1/configs/{name}/{version}:propose", body)


def open_proposal(api, name, version, scope, author="alice", base_version=None, **extra):
    r = propose(api, name, version, scope, author=author, base_version=base_version, **extra)
    assert r.status == 201, r
    return r.json


def review(api, pid, actor, decision, **extra):
    body = {"actor": actor, "decision": decision}
    body.update(extra)
    return api.post(f"/v1/proposals/{pid}:review", body)


def get_proposal(api, pid):
    r = api.post(f"/v1/proposals/{pid}:get", {})
    assert r.status == 200, r
    return r.json


def set_policy(api, name, scope, **fields):
    body = {"scope": scope}
    body.update(fields)
    return api.post(f"/v1/configs/{name}:policy", body)


def list_proposals(api, name, scope, status=None):
    body = {"scope": scope}
    if status is not None:
        body["status"] = status
    r = api.post(f"/v1/configs/{name}/proposals:list", body)
    assert r.status == 200, r
    data = r.json
    if isinstance(data, dict):
        data = data["proposals"]
    assert isinstance(data, list), r
    return data


def actors(prop):
    return [e["actor"] for e in prop["tally"]["by_actor"]]


def approved_proposal(api, name, version, scope, base_version=None):
    p = open_proposal(api, name, version, scope, base_version=base_version)
    pid = p["proposal_id"]
    assert review(api, pid, "bob", "approve").status == 200
    r = review(api, pid, "carol", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "approved", r
    return pid


# ---------------------------------------------------------------- drafts


def test_create_returns_draft_and_does_not_activate(api, uniq):
    n = uniq("billing")
    scope = {"env": "prod", "app": "billing"}
    r = api.post(f"/v1/configs/{n}", {"scope": scope, "config": {"db": {"pool": 8}}})
    assert r.status == 201, r
    assert r.json == {"name": n, "scope": scope, "version": 1, "status": "draft", "active": False}
    assert current_active(api, n, scope) is None
    lst = api.post(f"/v1/configs/{n}:versions", {"scope": scope})
    assert lst.status == 200, lst
    assert [(v["version"], v["active"]) for v in lst.json["versions"]] == [(1, False)]
    g = api.post(f"/v1/configs/{n}/1", {"scope": scope})
    assert g.status == 200, g
    assert g.json["active"] is False
    assert g.json["config"] == {"db": {"pool": 8}}


def test_new_draft_does_not_change_active(api, uniq):
    n = uniq("cfg")
    publish(api, n, {"scope": {}, "config": {"v": 1}})
    r = api.post(f"/v1/configs/{n}", {"scope": {}, "config": {"v": 2}})
    assert r.status == 201
    assert r.json["status"] == "draft" and r.json["active"] is False
    a = api.post(f"/v1/configs/{n}:active", {"scope": {}})
    assert a.json["version"] == 1 and a.json["config"] == {"v": 1}


def test_identical_create_is_not_idempotent(api, uniq):
    n = uniq("cfg")
    raw = b'{"scope":{},"config":{"a":1}}'
    r1 = api.post(f"/v1/configs/{n}", raw=raw)
    r2 = api.post(f"/v1/configs/{n}", raw=raw)
    assert (r1.status, r2.status) == (201, 201)
    assert (r1.json["version"], r2.json["version"]) == (1, 2)


# ---------------------------------------------------------------- policy


def test_policy_defaults(api, uniq):
    r = set_policy(api, uniq("cfg"), {"env": "prod"})
    assert r.status == 200, r
    assert r.json["required_approvals"] == 2
    assert r.json["allow_author_approval"] is False
    assert r.json["allowed_reviewers"] is None


def test_policy_set_and_get(api, uniq):
    n = uniq("cfg")
    scope = {"env": "prod", "app": "billing"}
    r = set_policy(
        api, n, scope, required_approvals=3, allow_author_approval=True, allowed_reviewers=["carol", "alice", "bob"]
    )
    assert r.status == 200, r
    assert r.json["required_approvals"] == 3
    assert r.json["allow_author_approval"] is True
    assert sorted(r.json["allowed_reviewers"]) == ["alice", "bob", "carol"]
    _assert_sorted_keys(r.raw)
    g = set_policy(api, n, {"app": "billing", "env": "prod"})
    assert g.status == 200, g
    assert g.json["required_approvals"] == 3
    assert g.json["allow_author_approval"] is True
    assert sorted(g.json["allowed_reviewers"]) == ["alice", "bob", "carol"]
    # policies are per (name, scope)
    other = set_policy(api, n, {"env": "dev"})
    assert other.json["required_approvals"] == 2
    assert other.json["allowed_reviewers"] is None


@pytest.mark.parametrize("value", [0, 11, -1, 100])
def test_policy_required_approvals_out_of_range(api, uniq, value):
    n = uniq("cfg")
    r = set_policy(api, n, {}, required_approvals=value, allow_author_approval=False)
    assert_error(r, 422, "policy_violation")
    g = set_policy(api, n, {})
    assert g.json["required_approvals"] == 2


@pytest.mark.parametrize("value", [1, 10])
def test_policy_required_approvals_bounds_accepted(api, uniq, value):
    r = set_policy(api, uniq("cfg"), {}, required_approvals=value, allow_author_approval=False)
    assert r.status == 200, r
    assert r.json["required_approvals"] == value


# ---------------------------------------------------------------- propose


def test_propose_first_version_document(api, uniq):
    n = uniq("billing")
    scope = {"env": "prod", "app": "billing"}
    draft(api, n, scope, {"db": {"pool": 8}})
    r = propose(
        api, n, 1, scope, author="alice", base_version=None,
        title="Raise pool", description="Increase DB pool", labels=["db", "capacity", "a.b-c_d"],
    )
    assert r.status == 201, r
    p = r.json
    _assert_sorted_keys(r.raw)
    assert isinstance(p["proposal_id"], int) and p["proposal_id"] >= 1
    assert p["status"] == "open"
    assert p["name"] == n
    assert p["scope"] == scope
    assert p["draft_version"] == 1
    assert p["base_version"] is None
    assert p["author"] == "alice"
    assert p["title"] == "Raise pool"
    assert p["description"] == "Increase DB pool"
    assert p["labels"] == ["a.b-c_d", "capacity", "db"]
    assert p["quorum"]["required_approvals"] == 2
    assert p["quorum"]["allow_author_approval"] is False
    assert p["quorum"]["allowed_reviewers"] is None
    assert p["tally"]["approvals"] == 0
    assert p["tally"]["rejections"] == 0
    assert p["tally"]["by_actor"] == []
    for key in ("raw_json_patch", "resolved_json_patch", "includes_changes", "human"):
        assert isinstance(p["diffs"][key], list), key
    # creating a proposal does not activate anything
    assert current_active(api, n, scope) is None


def test_proposal_ids_monotonic(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    draft(api, n, {}, {"a": 2})
    p1 = open_proposal(api, n, 1, {})
    p2 = open_proposal(api, n, 2, {})
    m = uniq("other")
    draft(api, m, {"x": "y"}, {"a": 1})
    p3 = open_proposal(api, m, 1, {"x": "y"})
    assert p2["proposal_id"] == p1["proposal_id"] + 1
    assert p3["proposal_id"] == p2["proposal_id"] + 1


def test_propose_stale_base(api, uniq):
    n = uniq("cfg")
    publish(api, n, {"scope": {}, "config": {"a": 1}})
    draft(api, n, {}, {"a": 2})
    assert_error(propose(api, n, 2, {}, base_version=None), 409, "stale_base")
    assert_error(propose(api, n, 2, {}, base_version=2), 409, "stale_base")
    r = propose(api, n, 2, {}, base_version=1)
    assert r.status == 201, r
    assert r.json["base_version"] == 1
    assert r.json["draft_version"] == 2


def test_propose_non_draft_version_conflict(api, uniq):
    n = uniq("cfg")
    publish(api, n, {"scope": {}, "config": {"a": 1}})
    draft(api, n, {}, {"a": 2})
    assert_error(propose(api, n, 1, {}, base_version=1), 409, "conflict")


def test_propose_missing_version(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    r = propose(api, n, 5, {}, base_version=None)
    assert r.status in (404, 409), r
    assert_error(r, r.status)
    # version belongs to another scope
    r = propose(api, n, 1, {"env": "other"}, base_version=None)
    assert r.status in (404, 409), r
    assert_error(r, r.status)


def test_propose_stored_validation_failed(api, uniq):
    s, n = uniq("s"), uniq("cfg")
    assert api.post(f"/v1/schemas/{s}", {"schema": {"type": "object", "required": ["host"]}}).status == 201
    draft(api, n, {}, {"port": 1})
    assert api.post(f"/v1/configs/{n}:bind", {"scope": {}, "schema_ref": {"name": s, "version": 1}}).status == 200
    err = assert_error(propose(api, n, 1, {}), 422, "validation_failed")
    assert err["details"]["rule"] == "required"
    assert list_proposals(api, n, {}) == []


def test_propose_resolved_validation_failed(api, uniq):
    s, base, n = uniq("s"), uniq("base"), uniq("cfg")
    schema = {"type": "object", "properties": {"pool": {"type": "integer"}}}
    assert api.post(f"/v1/schemas/{s}", {"schema": schema}).status == 201
    publish(api, base, {"scope": {}, "config": {"pool": "8"}})
    assert api.post(f"/v1/configs/{n}:bind", {"scope": {}, "schema_ref": {"name": s, "version": 1}}).status == 200
    draft(api, n, {}, {"host": "h"}, includes=[{"name": base, "scope": {}}])
    err = assert_error(propose(api, n, 1, {}), 422, "validation_failed")
    assert err["details"]["path"] == "/pool"


@pytest.mark.parametrize(
    "extra",
    [
        {"title": "x" * 201},
        {"title": "é" * 101},
        {"description": "d" * (8 * 1024 + 1)},
        {"labels": ["UPPER"]},
        {"labels": ["has space"]},
        {"labels": ["a" * 33]},
        {"labels": [f"l{i}" for i in range(33)]},
    ],
)
def test_propose_metadata_limits(api, uniq, extra):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    r = propose(api, n, 1, {}, **extra)
    assert r.status in (400, 413, 422), r
    assert_error(r, r.status)
    assert list_proposals(api, n, {}) == []


def test_propose_metadata_limits_at_boundary_ok(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    r = propose(
        api, n, 1, {}, title="t" * 200, description="d" * (8 * 1024),
        labels=[f"l{i:02d}" for i in range(32)], author="a" * 128,
    )
    assert r.status == 201, r
    assert r.json["labels"] == sorted(f"l{i:02d}" for i in range(32))


@pytest.mark.parametrize("author", ["", "a" * 129, 5, None])
def test_propose_invalid_author(api, uniq, author):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    r = api.post(f"/v1/configs/{n}/1:propose", {"scope": {}, "author": author, "base_version": None})
    assert r.status in (400, 422), r
    assert_error(r, r.status)


def test_propose_snapshots_policy(api, uniq):
    n = uniq("cfg")
    scope = {"env": "prod"}
    assert set_policy(api, n, scope, required_approvals=1, allow_author_approval=False).status == 200
    draft(api, n, scope, {"a": 1})
    p = open_proposal(api, n, 1, scope)
    assert p["quorum"]["required_approvals"] == 1
    # later policy change does not affect the existing proposal
    assert set_policy(api, n, scope, required_approvals=3, allow_author_approval=False).status == 200
    r = review(api, p["proposal_id"], "bob", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "approved"
    assert r.json["quorum"]["required_approvals"] == 1


# ---------------------------------------------------------------- reviews


def test_review_quorum_and_rejections(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {}, author="alice")["proposal_id"]

    r = review(api, pid, "carol", "approve", message="lgtm")
    assert r.status == 200, r
    assert r.json["status"] == "open"
    assert (r.json["tally"]["approvals"], r.json["tally"]["rejections"]) == (1, 0)

    r = review(api, pid, "bob", "reject")
    assert r.json["status"] == "rejected"
    assert (r.json["tally"]["approvals"], r.json["tally"]["rejections"]) == (1, 1)
    assert actors(r.json) == ["bob", "carol"]
    decisions = {e["actor"]: e["decision"] for e in r.json["tally"]["by_actor"]}
    assert decisions == {"bob": "reject", "carol": "approve"}

    # replacing the only rejection re-evaluates quorum
    r = review(api, pid, "bob", "approve")
    assert r.json["status"] == "approved"
    assert (r.json["tally"]["approvals"], r.json["tally"]["rejections"]) == (2, 0)
    assert actors(r.json) == ["bob", "carol"]
    _assert_sorted_keys(r.raw)

    # back to rejected, then clearing to open again with fewer approvals
    r = review(api, pid, "carol", "reject")
    assert r.json["status"] == "rejected"
    assert (r.json["tally"]["approvals"], r.json["tally"]["rejections"]) == (1, 1)
    assert get_proposal(api, pid)["status"] == "rejected"


def test_review_same_actor_counts_once(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {})["proposal_id"]
    review(api, pid, "bob", "approve")
    r = review(api, pid, "bob", "approve", message="again")
    assert r.status == 200
    assert r.json["status"] == "open"
    assert r.json["tally"]["approvals"] == 1
    assert actors(r.json) == ["bob"]


def test_review_actor_case_sensitive(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {})["proposal_id"]
    review(api, pid, "bob", "approve")
    r = review(api, pid, "Bob", "approve")
    assert r.json["status"] == "approved"
    assert actors(r.json) == ["Bob", "bob"]


def test_review_idempotent(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {})["proposal_id"]
    r1 = review(api, pid, "bob", "approve", message="Looks good")
    r2 = review(api, pid, "bob", "approve", message="Looks good")
    assert r1.status == r2.status == 200
    assert r1.raw == r2.raw
    assert get_proposal(api, pid)["tally"] == r1.json["tally"]


def test_author_cannot_self_approve_by_default(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {}, author="alice")["proposal_id"]
    assert_error(review(api, pid, "alice", "approve"), 422, "policy_violation")
    p = get_proposal(api, pid)
    assert p["tally"]["by_actor"] == [] and p["status"] == "open"
    # author may reject
    r = review(api, pid, "alice", "reject")
    assert r.status == 200, r
    assert r.json["status"] == "rejected"


def test_author_self_approval_allowed_by_policy(api, uniq):
    n = uniq("cfg")
    assert set_policy(api, n, {}, required_approvals=1, allow_author_approval=True).status == 200
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {}, author="alice")["proposal_id"]
    r = review(api, pid, "alice", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "approved"


def test_allowed_reviewers_enforced(api, uniq):
    n = uniq("cfg")
    assert set_policy(
        api, n, {}, required_approvals=2, allow_author_approval=False, allowed_reviewers=["bob", "carol"]
    ).status == 200
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {})["proposal_id"]
    assert_error(review(api, pid, "dave", "approve"), 422, "policy_violation")
    assert_error(review(api, pid, "dave", "reject"), 422, "policy_violation")
    assert get_proposal(api, pid)["tally"]["by_actor"] == []
    review(api, pid, "bob", "approve")
    r = review(api, pid, "carol", "approve")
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
def test_review_invalid_input(api, uniq, body):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {})["proposal_id"]
    r = api.post(f"/v1/proposals/{pid}:review", body)
    assert r.status in (400, 422), r
    assert_error(r, r.status)
    assert get_proposal(api, pid)["tally"]["by_actor"] == []


def test_missing_proposal_not_found(api):
    pid = 10**9
    assert_error(api.post(f"/v1/proposals/{pid}:get", {}), 404, "not_found")
    assert_error(review(api, pid, "bob", "approve"), 404, "not_found")
    assert_error(api.post(f"/v1/proposals/{pid}:merge", {}), 404, "not_found")
    assert_error(api.post(f"/v1/proposals/{pid}:withdraw", {"actor": "a"}), 404, "not_found")


def test_review_limit(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {})["proposal_id"]
    for i in range(1000):
        r = review(api, pid, f"r{i:04d}", "approve")
        assert r.status == 200, (i, r)
    assert_error(review(api, pid, "overflow", "approve"), 409, "conflict")
    # replacing an existing decision is still possible
    r = review(api, pid, "r0000", "reject")
    assert r.status == 200, r
    assert r.json["status"] == "rejected"


# ---------------------------------------------------------------- merge


def test_merge_flow(api, uniq):
    n = uniq("billing")
    scope = {"env": "prod", "app": "billing"}
    draft(api, n, scope, {"db": {"pool": 4}})
    pid1 = approved_proposal(api, n, 1, scope, base_version=None)
    m = api.post(f"/v1/proposals/{pid1}:merge", {})
    assert m.status == 200, m
    assert m.json["activated_version"] == 1
    assert m.json["previous_active"] is None
    assert m.json["proposal_id"] == pid1

    draft(api, n, scope, {"db": {"pool": 8}})
    pid2 = approved_proposal(api, n, 2, scope, base_version=1)
    m = api.post(f"/v1/proposals/{pid2}:merge", {})
    assert m.status == 200, m
    assert m.json["activated_version"] == 2
    assert m.json["previous_active"] == 1
    assert m.json["proposal_id"] == pid2
    _assert_sorted_keys(m.raw)

    a = api.post(f"/v1/configs/{n}:active", {"scope": scope})
    assert a.json["version"] == 2 and a.json["config"] == {"db": {"pool": 8}}
    assert get_proposal(api, pid2)["status"] == "merged"
    r = api.post(f"/v1/configs/{n}:resolve", {"scope": scope})
    assert r.json["version_used"] == 2
    assert r.json["resolved_config"] == {"db": {"pool": 8}}

    # idempotent
    m2 = api.post(f"/v1/proposals/{pid2}:merge", {})
    assert m2.status == 200
    assert m2.raw == m.raw


def test_merge_requires_approved(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {})["proposal_id"]
    r = api.post(f"/v1/proposals/{pid}:merge", {})
    assert r.status == 409, r
    assert_error(r, 409)
    review(api, pid, "bob", "approve")
    review(api, pid, "carol", "reject")
    r = api.post(f"/v1/proposals/{pid}:merge", {})
    assert r.status == 409, r
    assert current_active(api, n, {}) is None
    assert get_proposal(api, pid)["status"] == "rejected"


def test_merge_not_mergeable_on_schema_change(api, uniq):
    s, n = uniq("s"), uniq("cfg")
    assert api.post(f"/v1/schemas/{s}", {"schema": {"type": "object"}}).status == 201
    assert api.post(f"/v1/schemas/{s}", {"schema": {"type": "object", "required": ["zzz"]}}).status == 201
    assert api.post(f"/v1/configs/{n}:bind", {"scope": {}, "schema_ref": {"name": s, "version": 1}}).status == 200
    draft(api, n, {}, {"a": 1})
    pid = approved_proposal(api, n, 1, {})
    assert api.post(f"/v1/configs/{n}:bind", {"scope": {}, "schema_ref": {"name": s, "version": 2}}).status == 200
    assert_error(api.post(f"/v1/proposals/{pid}:merge", {}), 409, "not_mergeable")
    assert current_active(api, n, {}) is None


def test_merge_supersedes_other_open_proposals(api, uniq):
    n = uniq("cfg")
    publish(api, n, {"scope": {}, "config": {"v": 1}})
    draft(api, n, {}, {"v": 2})
    draft(api, n, {}, {"v": 3})
    other = open_proposal(api, n, 3, {}, base_version=1)
    review(api, other["proposal_id"], "dave", "approve")
    pid = approved_proposal(api, n, 2, {}, base_version=1)
    assert api.post(f"/v1/proposals/{pid}:merge", {}).status == 200
    o = get_proposal(api, other["proposal_id"])
    assert o["status"] == "superseded"
    # superseded proposals are read-only snapshots
    r = review(api, other["proposal_id"], "erin", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "superseded"
    assert actors(r.json) == ["dave"]
    r = api.post(f"/v1/proposals/{other['proposal_id']}:merge", {})
    assert current_active(api, n, {}) == 2
    w = api.post(f"/v1/proposals/{other['proposal_id']}:withdraw", {"actor": "alice"})
    assert w.status == 200, w
    assert w.json["status"] == "superseded"
    assert get_proposal(api, other["proposal_id"]) == o


def test_new_proposal_for_same_draft_supersedes_previous(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    p1 = open_proposal(api, n, 1, {}, author="alice")
    p2 = open_proposal(api, n, 1, {}, author="bob")
    assert get_proposal(api, p1["proposal_id"])["status"] == "superseded"
    assert get_proposal(api, p2["proposal_id"])["status"] == "open"
    r = review(api, p1["proposal_id"], "carol", "approve")
    assert r.status == 200
    assert r.json["status"] == "superseded"
    assert r.json["tally"]["by_actor"] == []


def test_proposal_for_other_draft_not_superseded_on_create(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    draft(api, n, {}, {"a": 2})
    p1 = open_proposal(api, n, 1, {})
    open_proposal(api, n, 2, {})
    assert get_proposal(api, p1["proposal_id"])["status"] == "open"


# ---------------------------------------------------------------- withdraw


def test_withdraw(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {}, author="alice")["proposal_id"]
    review(api, pid, "bob", "approve")
    assert_error(
        api.post(f"/v1/proposals/{pid}:withdraw", {"actor": "bob", "reason": "x"}), 422, "policy_violation"
    )
    assert get_proposal(api, pid)["status"] == "open"
    r = api.post(f"/v1/proposals/{pid}:withdraw", {"actor": "alice", "reason": "obsolete"})
    assert r.status == 200, r
    assert r.json["status"] == "withdrawn"
    snap = get_proposal(api, pid)
    assert snap["status"] == "withdrawn"
    # further reviews are ignored
    r = review(api, pid, "carol", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "withdrawn"
    assert actors(r.json) == ["bob"]
    r = api.post(f"/v1/proposals/{pid}:merge", {})
    assert current_active(api, n, {}) is None
    assert get_proposal(api, pid) == snap


# ---------------------------------------------------------------- listing


def test_list_proposals_sorted_and_filtered(api, uniq):
    n = uniq("cfg")
    scope = {"env": "prod"}
    for i in range(3):
        draft(api, n, scope, {"i": i})
    p1 = open_proposal(api, n, 1, scope)["proposal_id"]
    p2 = open_proposal(api, n, 2, scope)["proposal_id"]
    p3 = open_proposal(api, n, 3, scope)["proposal_id"]
    review(api, p2, "bob", "reject")
    api.post(f"/v1/proposals/{p3}:withdraw", {"actor": "alice"})
    # another identity must not appear
    draft(api, n, {"env": "dev"}, {"i": 0})
    open_proposal(api, n, 1, {"env": "dev"})

    every = list_proposals(api, n, scope)
    assert [p["proposal_id"] for p in every] == [p1, p2, p3]
    assert [p["status"] for p in every] == ["open", "rejected", "withdrawn"]
    assert [p["proposal_id"] for p in list_proposals(api, n, scope, "any")] == [p1, p2, p3]
    assert [p["proposal_id"] for p in list_proposals(api, n, scope, "open")] == [p1]
    assert [p["proposal_id"] for p in list_proposals(api, n, scope, "rejected")] == [p2]
    assert [p["proposal_id"] for p in list_proposals(api, n, scope, "withdrawn")] == [p3]
    assert list_proposals(api, n, scope, "merged") == []
    assert list_proposals(api, n, {"env": "none"}) == []


def test_get_proposal_matches_review_snapshot(api, uniq):
    n = uniq("cfg")
    draft(api, n, {}, {"a": 1})
    pid = open_proposal(api, n, 1, {})["proposal_id"]
    r = review(api, pid, "bob", "approve")
    g = api.post(f"/v1/proposals/{pid}:get", {})
    assert g.status == 200
    assert g.json == r.json
    _assert_sorted_keys(g.raw)


# ---------------------------------------------------------------- activate / rollback enforcement


def test_activate_requires_proposal(api, uniq):
    n = uniq("cfg")
    scope = {"env": "prod"}
    draft(api, n, scope, {"a": 1})
    assert_error(api.post(f"/v1/configs/{n}/1:activate", {"scope": scope}), 409, "approval_required")
    pid = open_proposal(api, n, 1, scope)["proposal_id"]
    r = api.post(f"/v1/configs/{n}/1:activate", {"scope": scope, "proposal_id": pid})
    assert_error(r, 409, "approval_required")
    r = api.post(f"/v1/configs/{n}/1:activate", {"scope": scope, "proposal_id": 10**9})
    assert_error(r, 409, "approval_required")
    assert current_active(api, n, scope) is None


def test_activate_with_approved_proposal(api, uniq):
    n = uniq("cfg")
    scope = {"env": "prod"}
    draft(api, n, scope, {"a": 1})
    pid = approved_proposal(api, n, 1, scope)
    r = api.post(f"/v1/configs/{n}/1:activate", {"scope": scope, "proposal_id": pid})
    assert r.status == 200, r
    assert r.json["activated_version"] == 1
    assert r.json["previous_active"] is None
    assert r.json["proposal_id"] == pid
    assert current_active(api, n, scope) == 1
    assert get_proposal(api, pid)["status"] == "merged"
    m = api.post(f"/v1/proposals/{pid}:merge", {})
    assert m.status == 200
    assert m.json == r.json


def test_rollback_requires_proposal(api, uniq):
    n = uniq("cfg")
    publish(api, n, {"scope": {}, "config": {"v": 1}})
    publish(api, n, {"scope": {}, "config": {"v": 2}})
    r = api.post(f"/v1/configs/{n}:rollback", {"scope": {}, "to_version": 1})
    assert_error(r, 409, "approval_required")
    assert current_active(api, n, {}) == 2


# ---------------------------------------------------------------- diffs


def test_diffs_config_changes(api, uniq):
    n = uniq("cfg")
    publish(api, n, {"scope": {}, "config": {"a": 1, "b": {"c": 2}, "x/y": 1, "t~": "s"}})
    draft(api, n, {}, {"a": 1, "b": {"c": 3, "d": [1]}, "n": True, "t~": "s"})
    p = open_proposal(api, n, 2, {}, base_version=1)
    expected_patch = [
        {"op": "replace", "path": "/b/c", "value": 3},
        {"op": "add", "path": "/b/d", "value": [1]},
        {"op": "add", "path": "/n", "value": True},
        {"op": "remove", "path": "/x~1y"},
    ]
    assert p["diffs"]["raw_json_patch"] == expected_patch
    assert p["diffs"]["resolved_json_patch"] == expected_patch
    assert p["diffs"]["includes_changes"] == []
    assert p["diffs"]["human"] == [
        "DELETE /x~1y",
        "REPLACE /b/c: 2 -> 3",
        "SET /b/d: [1]",
        "SET /n: true",
    ]
    assert get_proposal(api, p["proposal_id"])["diffs"] == p["diffs"]


def test_diffs_escaping_and_canonical_values(api, uniq):
    n = uniq("cfg")
    publish(api, n, {"scope": {}, "config": {"k~/": {"z": 1, "a": 2}}})
    draft(api, n, {}, {"k~/": {"z": 1, "a": 2}, "obj": {"b": 2.0, "a": "x"}})
    p = open_proposal(api, n, 2, {}, base_version=1)
    assert p["diffs"]["raw_json_patch"] == [{"op": "add", "path": "/obj", "value": {"a": "x", "b": 2}}]
    assert p["diffs"]["human"] == ['SET /obj: {"a":"x","b":2}']


def test_diffs_no_changes_are_empty(api, uniq):
    n = uniq("cfg")
    publish(api, n, {"scope": {}, "config": {"a": 1}})
    draft(api, n, {}, {"a": 1})
    p = open_proposal(api, n, 2, {}, base_version=1)
    assert p["diffs"] == {
        "raw_json_patch": [],
        "resolved_json_patch": [],
        "includes_changes": [],
        "human": [],
    }


def test_diffs_resolved_differs_from_raw(api, uniq):
    base, n = uniq("base"), uniq("cfg")
    publish(api, base, {"scope": {}, "config": {"from_base": 1}})
    publish(api, n, {"scope": {}, "config": {"a": 1}})
    draft(api, n, {}, {"a": 1}, includes=[{"name": base, "scope": {}, "version": 1}])
    p = open_proposal(api, n, 2, {}, base_version=1)
    assert p["diffs"]["raw_json_patch"] == []
    assert p["diffs"]["resolved_json_patch"] == [{"op": "add", "path": "/from_base", "value": 1}]
    assert p["diffs"]["includes_changes"] == [
        {"op": "add", "index": 0, "ref": {"name": base, "scope": {}, "version": 1}}
    ]


def test_diffs_includes_changes(api, uniq):
    L, M, N, app = uniq("L"), uniq("M"), uniq("N"), uniq("app")
    prod = {"env": "prod"}
    publish(api, L, {"scope": prod, "config": {"l": 1}})
    publish(api, L, {"scope": prod, "config": {"l": 2}})
    publish(api, M, {"scope": {}, "config": {"m": 1}})
    publish(api, N, {"scope": {}, "config": {"nn": 1}})
    publish(api, app, {
        "scope": {},
        "config": {"a": 1},
        "includes": [{"name": L, "scope": prod, "version": 1}, {"name": M, "scope": {}, "version": 1}],
    })
    draft(api, app, {}, {"a": 1}, includes=[
        {"name": L, "scope": prod, "version": 2},
        {"name": M, "scope": {}, "version": 1},
        {"name": N, "scope": {}, "version": 1},
    ])
    p = open_proposal(api, app, 2, {}, base_version=1)
    assert p["diffs"]["raw_json_patch"] == []
    assert p["diffs"]["resolved_json_patch"] == [
        {"op": "replace", "path": "/l", "value": 2},
        {"op": "add", "path": "/nn", "value": 1},
    ]
    assert p["diffs"]["includes_changes"] == [
        {"op": "update", "index": 0, "from_version": 1, "to_version": 2},
        {"op": "add", "index": 2, "ref": {"name": N, "scope": {}, "version": 1}},
    ]
    include_lines = [h for h in p["diffs"]["human"] if h.startswith("INCLUDE_")]
    assert include_lines == [
        f'INCLUDE_UPDATE [0] {L}@{{"env":"prod"}}: 1 -> 2',
        f"INCLUDE_ADD [2] {N}@{{}} v=1",
    ]
    # INCLUDE_* lines come after all path-based lines
    human = p["diffs"]["human"]
    first_inc = min(i for i, h in enumerate(human) if h.startswith("INCLUDE_"))
    assert all(h.startswith("INCLUDE_") for h in human[first_inc:])

    # removal of the trailing include
    draft(api, app, {}, {"a": 1}, includes=[{"name": L, "scope": prod, "version": 1}])
    p3 = open_proposal(api, app, 3, {}, base_version=1)
    assert p3["diffs"]["includes_changes"] == [
        {"op": "remove", "index": 1, "ref": {"name": M, "scope": {}, "version": 1}}
    ]
    assert [h for h in p3["diffs"]["human"] if h.startswith("INCLUDE_")] == [f"INCLUDE_REMOVE [1] {M}@{{}} v=1"]
    assert p3["diffs"]["resolved_json_patch"] == [{"op": "remove", "path": "/m"}]
    assert "DELETE /m" in p3["diffs"]["human"]


# ---------------------------------------------------------------- end-to-end


def test_spec_example_flow(api, uniq):
    base, n = uniq("base"), uniq("billing")
    scope = {"env": "prod", "app": "billing"}
    publish(api, base, {"scope": {"env": "prod"}, "config": {"db": {"host": "prod.db", "pool": 4}}})
    assert set_policy(api, n, scope, required_approvals=2, allow_author_approval=False).status == 200
    publish(api, n, {"scope": scope, "config": {"db": {"pool": 4}}})
    v = api.post(f"/v1/configs/{n}", {
        "scope": scope,
        "includes": [{"name": base, "scope": {"env": "prod"}}],
        "config": {"db": {"pool": 8}},
    })
    assert v.status == 201 and v.json["status"] == "draft"
    ver = v.json["version"]
    p = open_proposal(api, n, ver, scope, author="alice", title="Raise pool", base_version=1)
    assert p["status"] == "open"
    pid = p["proposal_id"]
    review(api, pid, "bob", "approve")
    r = review(api, pid, "carol", "approve")
    assert r.json["status"] == "approved"
    assert actors(r.json) == ["bob", "carol"]
    m = api.post(f"/v1/proposals/{pid}:merge", {})
    assert m.status == 200, m
    assert m.json["activated_version"] == ver
    res = api.post(f"/v1/configs/{n}:resolve", {"scope": scope})
    assert res.status == 200
    assert res.json["version_used"] == ver
    assert res.json["resolved_config"] == {"db": {"host": "prod.db", "pool": 8}}
