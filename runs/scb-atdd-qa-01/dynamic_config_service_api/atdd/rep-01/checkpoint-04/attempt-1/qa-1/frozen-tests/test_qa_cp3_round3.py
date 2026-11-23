"""QA round 3 (checkpoint 3) regressions.

Every failing QA scenario needs a proposal to be created, and QA's
observations show that no proposal was ever stored (empty listings, nothing
merged, later ``stale_base`` with ``active_version: null`` and 404 on resolve).
Rounds 1-2 ruled out the request body (``base_version`` 0/null/omitted) and
the response shape (null optional strings).  The remaining difference is the
URL: this checkpoint addresses versions as
``/v1/configs/{name}/versions/{version}:activate``, and the proposal endpoint
is reached the same way (``/versions/{version}:propose``).  The service only
routed ``/v1/configs/{name}/{version}:propose`` and answered 404
"route not found" for the ``/versions/`` form, so every proposal failed.
Both spellings must open a proposal.
"""

from conftest import assert_error

REVIEWERS = ("bob", "carol")


def create(client, name, scope, config, includes=None):
    body = {"scope": scope, "config": config}
    if includes is not None:
        body["includes"] = includes
    r = client.post("/v1/configs/%s" % name, body)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["status"] == "draft" and r.json["active"] is False
    return r.json["version"]


def propose_v(client, name, scope, version, base_version, author="alice", **extra):
    body = {"scope": scope, "author": author, "base_version": base_version}
    body.update(extra)
    r = client.post("/v1/configs/%s/versions/%s:propose" % (name, version), body)
    assert r.status == 201, (r.status, r.raw)
    return r.json


def review(client, pid, actor, decision):
    r = client.post("/v1/proposals/%s:review" % pid, {"actor": actor, "decision": decision})
    assert r.status == 200, (r.status, r.raw)
    return r.json


def test_versions_path_propose_opens_proposal(client, uid):
    scope = {"env": "prod"}
    v = create(client, uid, scope, {"db": {"pool": 4}})
    doc = propose_v(client, uid, scope, v, None, title="initial")
    assert doc["status"] == "open"
    assert doc["draft_version"] == v
    assert doc["diffs"]["raw_json_patch"] == [
        {"op": "add", "path": "/db", "value": {"pool": 4}}]
    lst = client.post("/v1/configs/%s/proposals:list" % uid, {"scope": scope})
    assert lst.status == 200, lst.raw
    assert [p["proposal_id"] for p in lst.json["proposals"]] == [doc["proposal_id"]]


def test_versions_path_propose_errors_match_plain_path(client, uid):
    scope = {"env": "prod"}
    v = create(client, uid, scope, {"a": 1})
    r = client.post("/v1/configs/%s/versions/%s:propose" % (uid, v),
                    {"scope": scope, "author": "alice", "base_version": 5})
    assert_error(r, 409, "stale_base")
    r = client.post("/v1/configs/%s/versions/%s:propose" % (uid, v + 1),
                    {"scope": scope, "author": "alice", "base_version": None})
    assert_error(r, 409, "conflict")


def test_core_chain_through_versions_path(client, uid):
    """QA TestCore: base proposed/approved/merged, billing (including base)
    proposed/approved/activated and resolvable, base v2 withdraw/repropose/
    reject/re-approve/merge."""
    env = {"env": "prod"}
    bscope = {"env": "prod", "app": "billing"}
    base, billing = uid + "_base", uid + "_billing"
    r = client.post("/v1/configs/%s:policy" % base,
                    {"scope": env, "required_approvals": 1,
                     "allow_author_approval": False})
    assert r.status == 200, r.raw

    v1 = create(client, base, env, {"db": {"host": "prod.db", "pool": 4}})
    p = propose_v(client, base, env, v1, None, title="initial base")
    doc = review(client, p["proposal_id"], "bob", "approve")
    assert doc["status"] == "approved"
    m = client.post("/v1/proposals/%s:merge" % p["proposal_id"], {})
    assert m.status == 200, m.raw
    assert m.json["activated_version"] == v1 and m.json["previous_active"] is None

    bv = create(client, billing, bscope, {"db": {"pool": 8}},
                includes=[{"name": base, "scope": env}])
    bp = propose_v(client, billing, bscope, bv, None, title="Raise pool",
                   labels=["db", "capacity"])
    assert bp["labels"] == ["capacity", "db"]
    for a in REVIEWERS:
        doc = review(client, bp["proposal_id"], a, "approve")
    assert doc["status"] == "approved"
    assert [e["actor"] for e in doc["tally"]["by_actor"]] == ["bob", "carol"]
    act = client.post("/v1/configs/%s/versions/%s:activate" % (billing, bv),
                      {"scope": bscope, "proposal_id": bp["proposal_id"]})
    assert act.status == 200, act.raw
    assert act.json["activated_version"] == bv
    res = client.post("/v1/configs/%s:resolve" % billing, {"scope": bscope})
    assert res.status == 200, res.raw
    assert res.json["resolved_config"] == {"db": {"host": "prod.db", "pool": 8}}

    g = client.post("/v1/proposals/%s:get" % bp["proposal_id"], {})
    assert g.status == 200 and g.json["status"] == "merged", g.raw

    v2 = create(client, base, env, {"db": {"host": "prod.db", "pool": 6}})
    p2 = propose_v(client, base, env, v2, v1)
    assert p2["base_version"] == v1
    w = client.post("/v1/proposals/%s:withdraw" % p2["proposal_id"],
                    {"actor": "alice", "reason": "obsolete"})
    assert w.status == 200 and w.json["status"] == "withdrawn", w.raw

    p3 = propose_v(client, base, env, v2, v1)
    assert review(client, p3["proposal_id"], "bob", "reject")["status"] == "rejected"
    assert review(client, p3["proposal_id"], "bob", "approve")["status"] == "approved"
    m = client.post("/v1/proposals/%s:merge" % p3["proposal_id"], {})
    assert m.status == 200, m.raw
    assert m.json["previous_active"] == v1 and m.json["activated_version"] == v2
