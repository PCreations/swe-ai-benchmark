"""Checkpoint 3: change-management workflow (drafts, proposals, reviews, merges, diffs)."""
import json

PROD = {"env": "prod"}
APP = {"env": "prod", "app": "billing"}


def assert_error(resp, status, code=None):
    assert resp.status == status, resp
    assert resp.json is not None, resp
    err = resp.json.get("error")
    assert isinstance(err, dict), resp
    assert isinstance(err.get("code"), str)
    assert isinstance(err.get("message"), str)
    if code is not None:
        if isinstance(code, (tuple, list)):
            assert err["code"] in code, resp
        else:
            assert err["code"] == code, resp
    return err


def policy(c, name, scope, **fields):
    body = {"scope": scope}
    body.update(fields)
    return c.post("/v1/configs/%s:policy" % name, body)


def get_proposal(c, pid):
    return c.post("/v1/proposals/%s:get" % pid, {})


def list_proposals(c, name, scope, status=None):
    body = {"scope": scope}
    if status is not None:
        body["status"] = status
    return c.post("/v1/configs/%s/proposals:list" % name, body)


def withdraw(c, pid, actor, reason="obsolete"):
    return c.post("/v1/proposals/%s:withdraw" % pid, {"actor": actor, "reason": reason})


def proposals_of(resp_json):
    if isinstance(resp_json, list):
        return resp_json
    return resp_json["proposals"]


def by_actor_names(tally):
    ba = tally["by_actor"]
    if isinstance(ba, dict):
        return list(ba.keys())
    return [entry["actor"] for entry in ba]


def by_actor_decision(tally, actor):
    ba = tally["by_actor"]
    if isinstance(ba, dict):
        v = ba[actor]
        return v["decision"] if isinstance(v, dict) else v
    for entry in ba:
        if entry["actor"] == actor:
            return entry["decision"]
    raise AssertionError("actor %r not in tally" % actor)


def check_sorted_keys(raw):
    def hook(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), keys
        return dict(pairs)

    return json.loads(raw.decode("utf-8"), object_pairs_hook=hook)


def setup_active(c, name, scope, config, includes=None):
    """Create v1 and make it active through the workflow."""
    r = c.create_draft(name, scope, config, includes=includes)
    assert r.status == 201, r
    m = c.publish(name, r.json["version"], scope)
    assert m.status == 200, m
    return r.json["version"]


# ------------------------------------------------------------------ drafts


def test_created_version_is_draft_and_not_active(c, uniq):
    name = uniq()
    r = c.create_draft(name, APP, {"db": {"pool": 8}})
    assert r.status == 201, r
    assert r.json == {"name": name, "scope": APP, "version": 1, "status": "draft", "active": False}
    assert_error(c.active(name, APP), 404, "not_found")
    vs = c.versions(name, APP)
    assert vs.status == 200
    assert [v["active"] for v in vs.json["versions"]] == [False]


def test_new_draft_does_not_change_active(c, uniq):
    name = uniq()
    setup_active(c, name, PROD, {"v": 1})
    r = c.create_draft(name, PROD, {"v": 2})
    assert r.json["version"] == 2 and r.json["status"] == "draft" and r.json["active"] is False
    a = c.active(name, PROD)
    assert a.json["version"] == 1 and a.json["config"] == {"v": 1}


# ------------------------------------------------------------------ policy


def test_policy_defaults(c, uniq):
    r = policy(c, uniq(), APP)
    assert r.status == 200, r
    assert r.json["required_approvals"] == 2
    assert r.json["allow_author_approval"] is False
    assert r.json["allowed_reviewers"] is None


def test_policy_set_and_get(c, uniq):
    name = uniq()
    r = policy(c, name, APP, required_approvals=3, allow_author_approval=True,
               allowed_reviewers=["carol", "alice", "bob"])
    assert r.status == 200, r
    assert r.json["required_approvals"] == 3
    assert r.json["allow_author_approval"] is True
    assert sorted(r.json["allowed_reviewers"]) == ["alice", "bob", "carol"]
    g = policy(c, name, APP)
    assert g.status == 200
    assert g.json["required_approvals"] == 3
    assert g.json["allow_author_approval"] is True
    assert sorted(g.json["allowed_reviewers"]) == ["alice", "bob", "carol"]
    # other scope unaffected
    assert policy(c, name, PROD).json["required_approvals"] == 2


def test_policy_required_approvals_out_of_range(c, uniq):
    name = uniq()
    for bad in (0, 11, -1, "2", 1.5):
        r = policy(c, name, APP, required_approvals=bad, allow_author_approval=False)
        assert_error(r, 422, "policy_violation")
    assert policy(c, name, APP).json["required_approvals"] == 2
    for ok in (1, 10):
        r = policy(c, name, APP, required_approvals=ok, allow_author_approval=False)
        assert r.status == 200, r
        assert r.json["required_approvals"] == ok


# ------------------------------------------------------------------ propose


def test_propose_returns_full_document(c, uniq):
    name = uniq()
    setup_active(c, name, APP, {"db": {"pool": 4}})
    c.create_draft(name, APP, {"db": {"pool": 8}})
    r = c.propose(name, 2, APP, author="alice", base_version=1, title="Raise pool",
                  description="Increase DB pool", labels=["db", "capacity"])
    assert r.status == 201, r
    check_sorted_keys(r.raw)
    p = r.json
    assert isinstance(p["proposal_id"], int) and p["proposal_id"] >= 1
    assert p["status"] == "open"
    assert p["author"] == "alice"
    assert p["base_version"] == 1
    assert p["draft_version"] == 2
    assert p["title"] == "Raise pool"
    assert p["labels"] == ["capacity", "db"]
    assert p["quorum"]["required_approvals"] == 2
    assert p["quorum"]["allow_author_approval"] is False
    assert p["quorum"]["allowed_reviewers"] is None
    assert p["tally"]["approvals"] == 0
    assert p["tally"]["rejections"] == 0
    assert len(p["tally"]["by_actor"]) == 0
    for key in ("raw_json_patch", "resolved_json_patch", "includes_changes", "human"):
        assert isinstance(p["diffs"][key], list)
    # proposal does not activate anything
    assert c.active(name, APP).json["version"] == 1


def test_first_proposal_without_active_version(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    r = c.propose(name, 1, PROD, base_version=None)
    assert r.status == 201, r
    assert r.json["base_version"] is None
    assert r.json["draft_version"] == 1


def test_proposal_ids_globally_monotonic(c, uniq):
    a, b = uniq("a"), uniq("b")
    c.create_draft(a, PROD, {"x": 1})
    c.create_draft(b, APP, {"x": 1})
    p1 = c.propose(a, 1, PROD).json["proposal_id"]
    p2 = c.propose(b, 1, APP).json["proposal_id"]
    p3 = c.propose(a, 1, PROD).json["proposal_id"]
    assert p1 < p2 < p3


def test_propose_stale_base(c, uniq):
    name = uniq()
    setup_active(c, name, PROD, {"v": 1})
    c.create_draft(name, PROD, {"v": 2})
    assert_error(c.propose(name, 2, PROD, base_version=7), 409, "stale_base")
    assert_error(c.propose(name, 2, PROD, base_version=None), 409, "stale_base")


def test_propose_non_draft_version_conflict(c, uniq):
    name = uniq()
    setup_active(c, name, PROD, {"v": 1})
    assert_error(c.propose(name, 1, PROD, base_version=1), 409, "conflict")


def test_propose_missing_version(c, uniq):
    name = uniq()
    setup_active(c, name, PROD, {"v": 1})
    r = c.propose(name, 9, PROD, base_version=1)
    assert r.status in (404, 409), r
    assert_error(r, r.status, ("not_found", "conflict"))


def test_propose_schema_validation_failed(c, uniq):
    s = uniq("schema")
    name = uniq()
    schema = {"type": "object", "properties": {"pool": {"type": "integer"}}}
    assert c.post("/v1/schemas/%s" % s, {"schema": schema}).status == 201
    c.create_draft(name, PROD, {"pool": "eight"})
    assert c.post("/v1/configs/%s:bind" % name,
                  {"scope": PROD, "schema_ref": {"name": s, "version": 1}}).status == 200
    assert_error(c.propose(name, 1, PROD, base_version=None), 422, "validation_failed")
    assert list_proposals(c, name, PROD).json is not None
    assert proposals_of(list_proposals(c, name, PROD).json) == []


def test_propose_resolved_schema_validation_failed(c, uniq):
    s = uniq("schema")
    base = uniq("base")
    name = uniq()
    schema = {"type": "object", "properties": {
        "db": {"type": "object", "properties": {"pool": {"type": "integer"}}}}}
    assert c.post("/v1/schemas/%s" % s, {"schema": schema}).status == 201
    setup_active(c, base, PROD, {"db": {"pool": "8"}})
    assert c.post("/v1/configs/%s:bind" % name,
                  {"scope": APP, "schema_ref": {"name": s, "version": 1}}).status == 200
    r = c.create_draft(name, APP, {"db": {"host": "h"}}, includes=[{"name": base, "scope": PROD}])
    assert r.status == 201, r
    assert_error(c.propose(name, 1, APP, base_version=None), 422, "validation_failed")


def test_propose_metadata_limits(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    bad_bodies = [
        {"title": "x" * 201},
        {"description": "d" * (8 * 1024 + 1)},
        {"labels": ["Upper"]},
        {"labels": ["has space"]},
        {"labels": ["l%d" % i for i in range(33)]},
        {"labels": ["a" * 33]},
        {"author": ""},
        {"author": "a" * 129},
    ]
    for extra in bad_bodies:
        r = c.propose(name, 1, PROD, base_version=None, **extra)
        assert 400 <= r.status < 500 and r.status != 404, (extra, r)
        assert_error(r, r.status)
    assert proposals_of(list_proposals(c, name, PROD).json) == []
    ok = c.propose(name, 1, PROD, base_version=None, title="t" * 200,
                   labels=["a.b_c-1", "z9"], description="d" * 8192)
    assert ok.status == 201, ok


# ------------------------------------------------------------------ reviews / quorum


def test_review_quorum_transitions(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    r = c.review(pid, "bob", "approve", message="Looks good")
    assert r.status == 200, r
    assert r.json["status"] == "open"
    assert r.json["tally"]["approvals"] == 1
    r = c.review(pid, "carol", "approve")
    assert r.status == 200
    assert r.json["status"] == "approved"
    assert r.json["tally"]["approvals"] == 2
    assert r.json["tally"]["rejections"] == 0
    assert by_actor_names(r.json["tally"]) == ["bob", "carol"]
    g = get_proposal(c, pid)
    assert g.status == 200
    assert g.json["status"] == "approved"
    assert g.json["proposal_id"] == pid


def test_same_actor_counts_once(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    c.review(pid, "bob", "approve")
    r = c.review(pid, "bob", "approve", message="again")
    assert r.json["status"] == "open"
    assert r.json["tally"]["approvals"] == 1
    assert by_actor_names(r.json["tally"]) == ["bob"]


def test_actor_case_sensitive(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    c.review(pid, "bob", "approve")
    r = c.review(pid, "Bob", "approve")
    assert r.json["status"] == "approved"
    assert by_actor_names(r.json["tally"]) == ["Bob", "bob"]


def test_rejection_blocks_and_clearing_reevaluates(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    c.review(pid, "bob", "approve")
    c.review(pid, "carol", "approve")
    r = c.review(pid, "dave", "reject", message="no")
    assert r.json["status"] == "rejected"
    assert r.json["tally"]["approvals"] == 2
    assert r.json["tally"]["rejections"] == 1
    assert by_actor_decision(r.json["tally"], "dave") == "reject"
    r = c.review(pid, "dave", "approve")
    assert r.json["status"] == "approved"
    assert r.json["tally"]["rejections"] == 0
    assert r.json["tally"]["approvals"] == 3
    # an approver changing their mind to reject
    r = c.review(pid, "bob", "reject")
    assert r.json["status"] == "rejected"
    r = c.review(pid, "bob", "approve")
    assert r.json["status"] == "approved"


def test_rejection_clear_back_to_open(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    assert c.review(pid, "bob", "reject").json["status"] == "rejected"
    r = c.review(pid, "bob", "approve")
    assert r.json["status"] == "open"
    assert r.json["tally"] ["approvals"] == 1


def test_author_cannot_self_approve_by_default(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    assert_error(c.review(pid, "alice", "approve"), 422, "policy_violation")
    assert get_proposal(c, pid).json["tally"]["approvals"] == 0
    r = c.review(pid, "alice", "reject")
    assert r.status == 200, r
    assert r.json["status"] == "rejected"


def test_author_self_approval_allowed_by_policy(c, uniq):
    name = uniq()
    assert policy(c, name, PROD, required_approvals=1, allow_author_approval=True).status == 200
    c.create_draft(name, PROD, {"a": 1})
    p = c.propose(name, 1, PROD, author="alice", base_version=None).json
    assert p["quorum"]["required_approvals"] == 1
    assert p["quorum"]["allow_author_approval"] is True
    r = c.review(p["proposal_id"], "alice", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "approved"


def test_allowed_reviewers_enforced(c, uniq):
    name = uniq()
    assert policy(c, name, PROD, required_approvals=2, allow_author_approval=False,
                  allowed_reviewers=["bob", "carol"]).status == 200
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    assert_error(c.review(pid, "mallory", "approve"), 422, "policy_violation")
    assert_error(c.review(pid, "mallory", "reject"), 422, "policy_violation")
    assert_error(c.review(pid, "BOB", "approve"), 422, "policy_violation")
    c.review(pid, "bob", "approve")
    r = c.review(pid, "carol", "approve")
    assert r.json["status"] == "approved"


def test_policy_snapshot_taken_at_proposal_time(c, uniq):
    name = uniq()
    assert policy(c, name, PROD, required_approvals=1, allow_author_approval=False).status == 200
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    assert policy(c, name, PROD, required_approvals=3, allow_author_approval=False).status == 200
    r = c.review(pid, "bob", "approve")
    assert r.json["quorum"]["required_approvals"] == 1
    assert r.json["status"] == "approved"


def test_review_idempotent(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    r1 = c.review(pid, "bob", "approve", message="lgtm")
    r2 = c.review(pid, "bob", "approve", message="lgtm")
    assert r1.status == r2.status == 200
    assert r1.raw == r2.raw


def test_review_invalid_input(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    for body in ({"actor": "bob", "decision": "maybe"}, {"actor": "", "decision": "approve"},
                 {"decision": "approve"}, {"actor": "bob"}, {"actor": "b" * 129, "decision": "approve"}):
        r = c.post("/v1/proposals/%s:review" % pid, body)
        assert 400 <= r.status < 500 and r.status != 404, (body, r)
        assert_error(r, r.status)
    assert get_proposal(c, pid).json["tally"]["approvals"] == 0


def test_review_missing_proposal(c):
    r = c.review(10 ** 9, "bob", "approve")
    assert_error(r, 404, "not_found")
    assert_error(get_proposal(c, 10 ** 9), 404, "not_found")


# ------------------------------------------------------------------ merge


def test_merge_approved_proposal(c, uniq):
    name = uniq()
    setup_active(c, name, APP, {"db": {"pool": 4}})
    c.create_draft(name, APP, {"db": {"pool": 8}})
    pid = c.propose(name, 2, APP, author="alice", base_version=1).json["proposal_id"]
    c.review(pid, "bob", "approve")
    c.review(pid, "carol", "approve")
    r = c.merge(pid)
    assert r.status == 200, r
    assert r.json["activated_version"] == 2
    assert r.json["previous_active"] == 1
    assert r.json["proposal_id"] == pid
    a = c.active(name, APP)
    assert a.json["version"] == 2 and a.json["config"] == {"db": {"pool": 8}}
    assert c.resolve(name, APP).json["resolved_config"] == {"db": {"pool": 8}}
    assert get_proposal(c, pid).json["status"] == "merged"
    # idempotent
    r2 = c.merge(pid)
    assert r2.status == 200
    assert r2.raw == r.raw


def test_merge_not_approved(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    c.review(pid, "bob", "approve")
    r = c.merge(pid)
    assert r.status == 409, r
    assert_error(r, 409, ("approval_required", "conflict"))
    assert_error(c.active(name, PROD), 404, "not_found")
    c.review(pid, "carol", "reject")
    assert c.merge(pid).status == 409
    assert_error(c.active(name, PROD), 404, "not_found")


def test_merge_missing_proposal(c):
    assert_error(c.merge(10 ** 9), 404, "not_found")


def test_merge_supersedes_other_open_proposals(c, uniq):
    name = uniq()
    setup_active(c, name, PROD, {"v": 1})
    c.create_draft(name, PROD, {"v": 2})
    c.create_draft(name, PROD, {"v": 3})
    p2 = c.propose(name, 2, PROD, author="alice", base_version=1).json["proposal_id"]
    p3 = c.propose(name, 3, PROD, author="alice", base_version=1).json["proposal_id"]
    c.review(p2, "bob", "approve")
    c.review(p2, "carol", "approve")
    assert c.merge(p2).status == 200
    s3 = get_proposal(c, p3).json
    assert s3["status"] == "superseded"
    # closed proposals are read-only
    r = c.review(p3, "bob", "approve")
    assert r.status == 200, r
    assert r.json["status"] == "superseded"
    r = c.merge(p3)
    assert r.status in (200, 409), r
    assert get_proposal(c, p3).json["status"] == "superseded"
    assert c.active(name, PROD).json["version"] == 2


def test_merge_stale_base(c, uniq):
    name = uniq()
    setup_active(c, name, PROD, {"v": 1})
    c.create_draft(name, PROD, {"v": 2})
    c.create_draft(name, PROD, {"v": 3})
    p2 = c.propose(name, 2, PROD, author="alice", base_version=1).json["proposal_id"]
    p3 = c.propose(name, 3, PROD, author="alice", base_version=1).json["proposal_id"]
    for pid in (p2, p3):
        c.review(pid, "bob", "approve")
        c.review(pid, "carol", "approve")
    assert c.merge(p2).status == 200
    r = c.merge(p3)
    if r.status == 409:
        assert_error(r, 409, "stale_base")
    else:
        assert r.status == 200 and r.json.get("status") == "superseded", r
    assert c.active(name, PROD).json["version"] == 2


def test_merge_revalidates_against_schema(c, uniq):
    s = uniq("schema")
    name = uniq()
    schema = {"type": "object", "properties": {"pool": {"type": "integer"}}}
    assert c.post("/v1/schemas/%s" % s, {"schema": schema}).status == 201
    c.create_draft(name, PROD, {"pool": "eight"})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    c.review(pid, "bob", "approve")
    c.review(pid, "carol", "approve")
    assert c.post("/v1/configs/%s:bind" % name,
                  {"scope": PROD, "schema_ref": {"name": s, "version": 1}}).status == 200
    assert_error(c.merge(pid), 409, "not_mergeable")
    assert_error(c.active(name, PROD), 404, "not_found")


def test_new_proposal_for_same_draft_supersedes_previous(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    p1 = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    p2 = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    assert p2 > p1
    assert get_proposal(c, p1).json["status"] == "superseded"
    assert get_proposal(c, p2).json["status"] == "open"


# ------------------------------------------------------------------ withdraw


def test_withdraw(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    c.review(pid, "bob", "approve")
    assert_error(withdraw(c, pid, "bob"), 422, "policy_violation")
    assert get_proposal(c, pid).json["status"] == "open"
    r = withdraw(c, pid, "alice")
    assert r.status == 200, r
    assert r.json["status"] == "withdrawn"
    snap = get_proposal(c, pid).raw
    r = c.review(pid, "carol", "approve")
    assert r.status == 200
    assert r.json["status"] == "withdrawn"
    assert r.json["tally"]["approvals"] == 1
    assert get_proposal(c, pid).raw == snap
    r = c.merge(pid)
    assert get_proposal(c, pid).json["status"] == "withdrawn"
    assert_error(c.active(name, PROD), 404, "not_found")
    r = withdraw(c, pid, "alice")
    assert r.status == 200 and r.json["status"] == "withdrawn"


# ------------------------------------------------------------------ list


def test_list_proposals_sorted_and_filtered(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    c.create_draft(name, PROD, {"a": 2})
    c.create_draft(name, PROD, {"a": 3})
    p1 = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    p2 = c.propose(name, 2, PROD, author="alice", base_version=None).json["proposal_id"]
    p3 = c.propose(name, 3, PROD, author="alice", base_version=None).json["proposal_id"]
    c.review(p2, "bob", "reject")
    withdraw(c, p3, "alice")
    r = list_proposals(c, name, PROD)
    assert r.status == 200, r
    items = proposals_of(r.json)
    assert [p["proposal_id"] for p in items] == [p1, p2, p3]
    assert [p["status"] for p in items] == ["open", "rejected", "withdrawn"]
    any_items = proposals_of(list_proposals(c, name, PROD, "any").json)
    assert [p["proposal_id"] for p in any_items] == [p1, p2, p3]
    assert [p["proposal_id"] for p in proposals_of(list_proposals(c, name, PROD, "open").json)] == [p1]
    assert [p["proposal_id"] for p in proposals_of(
        list_proposals(c, name, PROD, "rejected").json)] == [p2]
    assert proposals_of(list_proposals(c, name, PROD, "merged").json) == []
    # other scope is separate
    other = list_proposals(c, name, APP)
    assert other.status in (200, 404)
    if other.status == 200:
        assert proposals_of(other.json) == []


def test_list_proposals_invalid_status(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    r = list_proposals(c, name, PROD, "bogus")
    assert r.status in (400, 422), r
    assert_error(r, r.status)


# ------------------------------------------------------------------ activation / rollback


def test_activate_requires_proposal(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"a": 1})
    r = c.post("/v1/configs/%s/1:activate" % name, {"scope": PROD})
    assert_error(r, 409, "approval_required")
    pid = c.propose(name, 1, PROD, author="alice", base_version=None).json["proposal_id"]
    c.review(pid, "bob", "approve")
    r = c.post("/v1/configs/%s/1:activate" % name, {"scope": PROD, "proposal_id": pid})
    assert_error(r, 409, "approval_required")
    r = c.post("/v1/configs/%s/1:activate" % name, {"scope": PROD, "proposal_id": 10 ** 9})
    assert_error(r, 409, "approval_required")
    assert_error(c.active(name, PROD), 404, "not_found")


def test_activate_with_approved_proposal_equals_merge(c, uniq):
    name = uniq()
    setup_active(c, name, PROD, {"a": 1})
    c.create_draft(name, PROD, {"a": 2})
    pid = c.propose(name, 2, PROD, author="alice", base_version=1).json["proposal_id"]
    c.review(pid, "bob", "approve")
    c.review(pid, "carol", "approve")
    r = c.post("/v1/configs/%s/2:activate" % name, {"scope": PROD, "proposal_id": pid})
    assert r.status == 200, r
    assert r.json["activated_version"] == 2
    assert r.json["previous_active"] == 1
    assert r.json["proposal_id"] == pid
    assert c.merge(pid).raw == r.raw
    assert get_proposal(c, pid).json["status"] == "merged"
    assert c.active(name, PROD).json["version"] == 2


def test_rollback_requires_proposal(c, uniq):
    name = uniq()
    setup_active(c, name, PROD, {"a": 1})
    c.create_draft(name, PROD, {"a": 2})
    pid = c.propose(name, 2, PROD, base_version=1).json["proposal_id"]
    c.review(pid, "reviewer-a", "approve")
    c.review(pid, "reviewer-b", "approve")
    assert c.merge(pid).status == 200
    assert_error(c.rollback(name, PROD, 1), 409, "approval_required")
    # a proposal referencing another version does not authorise the rollback
    assert_error(c.rollback(name, PROD, 1, proposal_id=pid), 409, "approval_required")
    assert c.active(name, PROD).json["version"] == 2


# ------------------------------------------------------------------ diffs


def test_diffs_config_changes(c, uniq):
    name = uniq()
    setup_active(c, name, PROD, {"db": {"pool": 4, "host": "h"}, "old": 1})
    c.create_draft(name, PROD, {"db": {"pool": 8, "host": "h"}, "new": True})
    r = c.propose(name, 2, PROD, base_version=1)
    assert r.status == 201, r
    d = r.json["diffs"]
    expected = [
        {"op": "replace", "path": "/db/pool", "value": 8},
        {"op": "add", "path": "/new", "value": True},
        {"op": "remove", "path": "/old"},
    ]
    assert d["raw_json_patch"] == expected
    assert d["resolved_json_patch"] == expected
    assert d["includes_changes"] == []
    assert d["human"] == ["DELETE /old", "REPLACE /db/pool: 4 -> 8", "SET /new: true"]


def test_diffs_canonical_values_and_pointer_escaping(c, uniq):
    name = uniq()
    setup_active(c, name, PROD, {"a/b": 1, "obj": {"z": 1, "a": [1, 2]}})
    c.create_draft(name, PROD, {"a/b": 2, "m~n": {"y": "s", "b": None}, "obj": {"z": 1, "a": [3]}})
    r = c.propose(name, 2, PROD, base_version=1)
    assert r.status == 201, r
    d = r.json["diffs"]
    paths = [op["path"] for op in d["raw_json_patch"]]
    assert paths == sorted(paths)
    assert {"op": "replace", "path": "/a~1b", "value": 2} in d["raw_json_patch"]
    assert {"op": "add", "path": "/m~0n", "value": {"b": None, "y": "s"}} in d["raw_json_patch"]
    assert "SET /m~0n: {\"b\":null,\"y\":\"s\"}" in d["human"]
    assert "REPLACE /a~1b: 1 -> 2" in d["human"]
    # array change touches /obj/a only
    assert all(op["path"].startswith(("/a~1b", "/m~0n", "/obj/a")) for op in d["raw_json_patch"])


def test_diffs_empty_when_identical(c, uniq):
    name = uniq()
    setup_active(c, name, PROD, {"a": 1})
    c.create_draft(name, PROD, {"a": 1})
    r = c.propose(name, 2, PROD, base_version=1)
    assert r.status == 201, r
    assert r.json["diffs"] == {
        "raw_json_patch": [], "resolved_json_patch": [], "includes_changes": [], "human": []}


def test_diffs_first_proposal_against_empty_base(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"b": 2, "a": 1})
    r = c.propose(name, 1, PROD, base_version=None)
    assert r.status == 201, r
    d = r.json["diffs"]
    assert d["raw_json_patch"] == [
        {"op": "add", "path": "/a", "value": 1},
        {"op": "add", "path": "/b", "value": 2},
    ]
    assert d["human"] == ["SET /a: 1", "SET /b: 2"]


def test_diffs_includes_changes(c, uniq):
    inc_a = uniq("a")
    inc_b = uniq("b")
    app = uniq("app")
    setup_active(c, inc_a, PROD, {"x": 1})
    c.create_draft(inc_a, PROD, {"x": 2})  # pinned version 2 (draft)
    setup_active(c, inc_b, {}, {"y": 1})
    setup_active(c, app, APP, {}, includes=[{"name": inc_a, "scope": PROD, "version": 1}])
    c.create_draft(app, APP, {}, includes=[
        {"name": inc_a, "scope": PROD, "version": 2},
        {"name": inc_b, "scope": {}, "version": None},
    ])
    r = c.propose(app, 2, APP, base_version=1)
    assert r.status == 201, r
    d = r.json["diffs"]
    changes = d["includes_changes"]
    assert [ch["index"] for ch in changes] == [0, 1]
    assert changes[0] == {"op": "update", "index": 0, "from_version": 1, "to_version": 2}
    assert changes[1]["op"] == "add" and changes[1]["index"] == 1
    assert changes[1]["ref"]["name"] == inc_b
    assert changes[1]["ref"]["scope"] == {}
    assert d["raw_json_patch"] == []
    assert d["resolved_json_patch"] == [
        {"op": "replace", "path": "/x", "value": 2},
        {"op": "add", "path": "/y", "value": 1},
    ]
    assert d["human"][:2] == ["REPLACE /x: 1 -> 2", "SET /y: 1"]
    assert sorted(d["human"][2:]) == sorted([
        "INCLUDE_UPDATE [0] %s@{\"env\":\"prod\"}: 1 -> 2" % inc_a,
        "INCLUDE_ADD [1] %s@{} v=null" % inc_b,
    ])


def test_diffs_include_removed(c, uniq):
    inc = uniq("inc")
    app = uniq("app")
    setup_active(c, inc, PROD, {"x": 1})
    setup_active(c, app, APP, {"y": 1}, includes=[{"name": inc, "scope": PROD, "version": 1}])
    c.create_draft(app, APP, {"y": 1})
    r = c.propose(app, 2, APP, base_version=1)
    assert r.status == 201, r
    d = r.json["diffs"]
    assert len(d["includes_changes"]) == 1
    ch = d["includes_changes"][0]
    assert ch["op"] == "remove" and ch["index"] == 0
    assert ch["ref"]["name"] == inc and ch["ref"]["scope"] == PROD
    assert d["resolved_json_patch"] == [{"op": "remove", "path": "/x"}]
    assert d["human"] == [
        "DELETE /x",
        "INCLUDE_REMOVE [0] %s@{\"env\":\"prod\"} v=1" % inc,
    ]


def test_example_flow_end_to_end(c, uniq):
    base = uniq("base")
    app = uniq("billing")
    setup_active(c, base, PROD, {"db": {"host": "prod.db", "pool": 4}})
    assert policy(c, app, APP, required_approvals=2, allow_author_approval=False).status == 200
    setup_active(c, app, APP, {"db": {"pool": 6}}, includes=[{"name": base, "scope": PROD}])
    r = c.create_draft(app, APP, {"db": {"pool": 8}}, includes=[{"name": base, "scope": PROD}])
    assert r.json["version"] == 2 and r.json["status"] == "draft"
    p = c.propose(app, 2, APP, author="alice", title="Raise pool", base_version=1)
    assert p.status == 201, p
    pid = p.json["proposal_id"]
    assert p.json["status"] == "open"
    assert p.json["diffs"]["resolved_json_patch"] == [
        {"op": "replace", "path": "/db/pool", "value": 8}]
    c.review(pid, "bob", "approve")
    assert c.review(pid, "carol", "approve").json["status"] == "approved"
    m = c.merge(pid)
    assert m.status == 200, m
    assert m.json["activated_version"] == 2
    res = c.resolve(app, APP)
    assert res.json["version_used"] == 2
    assert res.json["resolved_config"] == {"db": {"host": "prod.db", "pool": 8}}
