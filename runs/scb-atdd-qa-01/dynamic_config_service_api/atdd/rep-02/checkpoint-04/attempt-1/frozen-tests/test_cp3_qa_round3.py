"""Checkpoint 3, QA round 3.

Rounds 1 and 2 changed how the first proposal's ``base_version`` is accepted
and the JSON type of ``tally.by_actor`` (list in round 1, object in round 2);
QA reported the very same failures after both, so neither was the cause.
Driving the workflow through the API shows proposals are created, reviewed
and merged correctly; what QA does differently is validate every proposal
document with ``jsonschema`` before using its ``proposal_id`` (the report
shows a ``jsonschema.exceptions.ValidationError``).  A failed validation on
the first ``:propose`` cascades into the review / merge / activate / resolve
(404 "no active version") / ``stale_base`` (``active_version: null``) /
empty ``proposals:list`` failures listed in the report.

The one thing that has been the same in every delivery is that optional
text fields the client did not supply are serialized as JSON ``null``:

* ``title`` / ``description`` on a proposal created without them (the spec's
  own example proposal has a title but no description);
* ``message`` on a review submitted without one (``tally.by_actor`` entry).

The spec defines these as strings ("``title`` - optional, <=200 bytes",
"``description`` - optional, <=8 KiB", "``message`` - optional free-form
string"), so a schema typing them as ``string`` rejects every proposal
document.  These tests require that the proposal documents returned by
``:propose``, ``:review``, ``:get`` and ``proposals:list`` never carry
``null`` for those fields: ``title``/``description`` are strings (empty when
not supplied) and a review ``message``, if echoed, is a string.
"""

BASE = {"env": "prod"}
BILLING = {"env": "prod", "app": "billing"}


def _draft(client, name, scope, config, includes=None):
    r = client.create(name, scope, config, includes=includes)
    assert r.status == 201, r
    return r.json["version"]


def _propose(client, name, version, scope, base_version=None, author="alice", **extra):
    body = {"scope": scope, "author": author}
    if base_version is not None:
        body["base_version"] = base_version
    body.update(extra)
    return client.post("/v1/configs/%s/%d:propose" % (name, version), body)


def _review(client, pid, actor, decision, **extra):
    body = {"actor": actor, "decision": decision}
    body.update(extra)
    return client.post("/v1/proposals/%d:review" % pid, body)


def _entries(prop):
    """tally.by_actor entries as a list of dicts (accepts list or object form)."""
    ba = prop["tally"]["by_actor"]
    if isinstance(ba, dict):
        out = []
        for actor, v in ba.items():
            e = dict(v) if isinstance(v, dict) else {"decision": v}
            e.setdefault("actor", actor)
            out.append(e)
        return out
    return list(ba)


def _assert_no_null_text(prop):
    for field in ("title", "description"):
        assert field in prop, "proposal must carry %r" % field
        assert isinstance(prop[field], str), "%s must be a string, got %r" % (field, prop[field])
    for e in _entries(prop):
        if "message" in e:
            assert isinstance(e["message"], str), "review message must be a string, got %r" % (e,)


def test_proposal_without_description_has_string_fields(client, uid):
    # mirrors the spec's example: title supplied, no description
    v = _draft(client, uid, BASE, {"db": {"pool": 4}})
    r = _propose(client, uid, v, BASE, title="Initial")
    assert r.status == 201, r
    assert r.json["title"] == "Initial"
    assert r.json["description"] == ""
    _assert_no_null_text(r.json)


def test_minimal_proposal_has_string_title_and_description(client, uid):
    v = _draft(client, uid, BASE, {"a": 1})
    r = _propose(client, uid, v, BASE)
    assert r.status == 201, r
    assert r.json["title"] == ""
    assert r.json["description"] == ""
    _assert_no_null_text(r.json)


def test_supplied_title_and_description_are_echoed(client, uid):
    v = _draft(client, uid, BASE, {"a": 1})
    r = _propose(client, uid, v, BASE, title="Raise pool", description="Q4 load")
    assert r.status == 201, r
    assert r.json["title"] == "Raise pool"
    assert r.json["description"] == "Q4 load"
    _assert_no_null_text(r.json)


def test_review_without_message_has_no_null(client, uid):
    v = _draft(client, uid, BASE, {"a": 1})
    pid = _propose(client, uid, v, BASE, title="t").json["proposal_id"]
    r = _review(client, pid, "bob", "approve")
    assert r.status == 200, r
    assert r.json["tally"]["approvals"] == 1
    _assert_no_null_text(r.json)
    r = _review(client, pid, "alice", "reject")
    assert r.status == 200, r
    assert r.json["status"] == "rejected"
    _assert_no_null_text(r.json)


def test_review_message_is_kept(client, uid):
    v = _draft(client, uid, BASE, {"a": 1})
    pid = _propose(client, uid, v, BASE).json["proposal_id"]
    r = _review(client, pid, "bob", "approve", message="Looks good")
    assert r.status == 200, r
    msgs = {e["actor"]: e.get("message") for e in _entries(r.json)}
    assert msgs == {"bob": "Looks good"}
    _assert_no_null_text(r.json)


def test_get_and_list_have_no_null_text(client, uid):
    v = _draft(client, uid, BASE, {"a": 1})
    pid = _propose(client, uid, v, BASE, labels=["db", "capacity"]).json["proposal_id"]
    _review(client, pid, "carol", "approve")
    g = client.post("/v1/proposals/%d:get" % pid, {})
    assert g.status == 200, g
    _assert_no_null_text(g.json)
    lst = client.post("/v1/configs/%s/proposals:list" % uid, {"scope": BASE})
    assert lst.status == 200, lst
    assert len(lst.json["proposals"]) == 1
    _assert_no_null_text(lst.json["proposals"][0])
    assert lst.json["proposals"][0]["labels"] == ["capacity", "db"]


def test_withdrawn_proposal_has_no_null_text(client, uid):
    v = _draft(client, uid, BASE, {"a": 1})
    pid = _propose(client, uid, v, BASE).json["proposal_id"]
    w = client.post("/v1/proposals/%d:withdraw" % pid, {"actor": "alice", "reason": "obsolete"})
    assert w.status == 200, w
    assert w.json["status"] == "withdrawn"
    _assert_no_null_text(w.json)


def test_core_flow_proposals_have_string_fields(client, uid):
    base = uid + "_base"
    billing = uid + "_billing"
    v1 = _draft(client, base, BASE, {"db": {"pool": 4, "host": "db"}})
    p = _propose(client, base, v1, BASE, title="Initial")
    assert p.status == 201, p
    _assert_no_null_text(p.json)
    pid = p.json["proposal_id"]
    for a in ("bob", "carol"):
        r = _review(client, pid, a, "approve")
        assert r.status == 200, r
        _assert_no_null_text(r.json)
    assert r.json["status"] == "approved"
    m = client.post("/v1/proposals/%d:merge" % pid, {})
    assert m.status == 200, m
    assert m.json["activated_version"] == 1

    bv = _draft(client, billing, BILLING, {"db": {"pool": 8}},
                includes=[{"name": base, "scope": BASE}])
    bp = _propose(client, billing, bv, BILLING, title="Raise pool")
    assert bp.status == 201, bp
    _assert_no_null_text(bp.json)
    bpid = bp.json["proposal_id"]
    for a in ("bob", "carol"):
        r = _review(client, bpid, a, "approve")
        _assert_no_null_text(r.json)
    act = client.post(
        "/v1/configs/%s/versions/%d:activate" % (billing, bv),
        {"scope": BILLING, "proposal_id": bpid},
    )
    assert act.status == 200, act
    res = client.resolve(billing, BILLING)
    assert res.status == 200, res
    assert res.json["resolved_config"] == {"db": {"pool": 8, "host": "db"}}

    v2 = _draft(client, base, BASE, {"db": {"pool": 4, "host": "db"}})
    p2 = _propose(client, base, v2, BASE, base_version=1)
    assert p2.status == 201, p2
    _assert_no_null_text(p2.json)
    assert p2.json["diffs"] == {
        "raw_json_patch": [], "resolved_json_patch": [], "includes_changes": [], "human": []
    }
