"""Checkpoint 3, QA round 2.

After round 1 the first proposal for an identity is accepted, yet QA still
reports every proposal-centric scenario failing, including standalone ones
that need no merged base ("author can reject self", "labels are sorted",
"idempotent review", "tally by actor is sorted").  The common element of all
of them is the proposal document returned by ``:propose`` / ``:review`` /
``:get`` / ``proposals:list``; QA validates it against a JSON schema before
storing the ``proposal_id`` for subsequent steps, so a shape mismatch in the
very first ``:propose`` cascades into the reviews, merge, activation,
``resolve`` (404 "no active version") and ``stale_base`` on ``base v2``
failures listed in the report.

The spec describes the tally as ``tally (approvals, rejections, by_actor)``
where each actor has *at most one* decision and ``tally.by_actor`` is
"sorted by actor name ascending" - i.e. a mapping keyed by actor (canonical
JSON sorts object keys).  The server currently emits ``by_actor`` as an
array of entries (``[]`` when empty), which fails ``type: object``.

These tests pin ``tally.by_actor`` as a JSON object keyed by actor whose
value carries the decision (either the decision string itself or an object
with a ``decision`` field), on every endpoint returning a proposal.
"""

import json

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
    return r.json["version"]


def _decision(value):
    if isinstance(value, dict):
        return value.get("decision")
    return value


def _assert_by_actor(prop, expected):
    """`expected` is {actor: decision}; by_actor must be a sorted JSON object."""
    ba = prop["tally"]["by_actor"]
    assert isinstance(ba, dict), "tally.by_actor must be a JSON object, got %r" % (ba,)
    assert list(ba.keys()) == sorted(expected.keys())
    assert {k: _decision(v) for k, v in ba.items()} == expected


def _raw_by_actor_order(raw):
    """Key order of tally.by_actor as serialized on the wire."""
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=lambda pairs: pairs)
    tally = dict(doc)["tally"]
    ba = dict(tally)["by_actor"]
    assert isinstance(ba, list)
    return [k for k, _ in ba]


def test_create_proposal_by_actor_is_empty_object(client, uid):
    v = _draft(client, uid, BASE, {"db": {"pool": 4}})
    r = _propose(client, uid, v, BASE, None, title="Initial")
    assert r.status == 201, r
    assert r.json["status"] == "open"
    assert r.json["tally"]["approvals"] == 0
    assert r.json["tally"]["rejections"] == 0
    _assert_by_actor(r.json, {})


def test_review_approve_by_actor_is_object(client, uid):
    v = _draft(client, uid, BASE, {"db": {"pool": 4}})
    pid = _propose(client, uid, v, BASE, None).json["proposal_id"]
    r = _review(client, pid, "bob", "approve", message="Looks good")
    assert r.status == 200, r
    assert r.json["status"] == "open"
    assert r.json["tally"]["approvals"] == 1
    _assert_by_actor(r.json, {"bob": "approve"})


def test_get_and_list_by_actor_is_object(client, uid):
    v = _draft(client, uid, BASE, {"a": 1})
    pid = _propose(client, uid, v, BASE, None).json["proposal_id"]
    _review(client, pid, "carol", "approve")
    g = client.post("/v1/proposals/%d:get" % pid, {})
    assert g.status == 200, g
    _assert_by_actor(g.json, {"carol": "approve"})
    lst = client.post("/v1/configs/%s/proposals:list" % uid, {"scope": BASE})
    assert lst.status == 200, lst
    assert len(lst.json["proposals"]) == 1
    _assert_by_actor(lst.json["proposals"][0], {"carol": "approve"})


def test_author_can_reject_self_by_actor_object(client, uid):
    v = _draft(client, uid, BASE, {"a": 1})
    pid = _propose(client, uid, v, BASE, None).json["proposal_id"]
    r = _review(client, pid, "alice", "reject")
    assert r.status == 200, r
    assert r.json["status"] == "rejected"
    _assert_by_actor(r.json, {"alice": "reject"})


def test_resubmitted_review_replaces_entry_in_object(client, uid):
    v = _draft(client, uid, BASE, {"a": 1})
    pid = _propose(client, uid, v, BASE, None).json["proposal_id"]
    r = _review(client, pid, "bob", "reject")
    _assert_by_actor(r.json, {"bob": "reject"})
    r1 = _review(client, pid, "bob", "approve", message="ok")
    r2 = _review(client, pid, "bob", "approve", message="ok")
    assert r1.raw == r2.raw
    assert r2.json["status"] == "open"
    _assert_by_actor(r2.json, {"bob": "approve"})


def test_by_actor_object_keys_sorted_on_wire(client, uid):
    v = _draft(client, uid, BASE, {"a": 1})
    pid = _propose(client, uid, v, BASE, None).json["proposal_id"]
    for a in ("zed", "bob", "mike"):
        r = _review(client, pid, a, "approve")
        assert r.status == 200, r
    _assert_by_actor(r.json, {"bob": "approve", "mike": "approve", "zed": "approve"})
    assert _raw_by_actor_order(r.raw) == ["bob", "mike", "zed"]


def test_labels_sorted_proposal_shape(client, uid):
    v = _draft(client, uid, BASE, {"a": 1})
    r = _propose(client, uid, v, BASE, None, labels=["db", "capacity"])
    assert r.status == 201, r
    assert r.json["labels"] == ["capacity", "db"]
    _assert_by_actor(r.json, {})


def test_core_flow_with_object_tally(client, uid):
    base = uid + "_base"
    billing = uid + "_billing"
    pol = client.post(
        "/v1/configs/%s:policy" % base,
        {"scope": BASE, "required_approvals": 1, "allow_author_approval": False},
    )
    assert pol.status == 200, pol
    v1 = _draft(client, base, BASE, {"db": {"pool": 4, "host": "db"}})
    p = _propose(client, base, v1, BASE, None, title="Initial")
    assert p.status == 201, p
    _assert_by_actor(p.json, {})
    pid = p.json["proposal_id"]
    r = _review(client, pid, "bob", "approve")
    assert r.json["status"] == "approved", r
    _assert_by_actor(r.json, {"bob": "approve"})
    m = client.post("/v1/proposals/%d:merge" % pid, {})
    assert m.status == 200, m
    assert m.json["activated_version"] == 1

    bv = _draft(client, billing, BILLING, {"db": {"pool": 8}},
                includes=[{"name": base, "scope": BASE}])
    bp = _propose(client, billing, bv, BILLING, None)
    assert bp.status == 201, bp
    _assert_by_actor(bp.json, {})
    bpid = bp.json["proposal_id"]
    for a in ("bob", "carol"):
        r = _review(client, bpid, a, "approve")
    assert r.json["status"] == "approved", r
    _assert_by_actor(r.json, {"bob": "approve", "carol": "approve"})
    act = client.post(
        "/v1/configs/%s/versions/%d:activate" % (billing, bv),
        {"scope": BILLING, "proposal_id": bpid},
    )
    assert act.status == 200, act
    res = client.resolve(billing, BILLING)
    assert res.status == 200, res
    assert res.json["resolved_config"] == {"db": {"pool": 8, "host": "db"}}
