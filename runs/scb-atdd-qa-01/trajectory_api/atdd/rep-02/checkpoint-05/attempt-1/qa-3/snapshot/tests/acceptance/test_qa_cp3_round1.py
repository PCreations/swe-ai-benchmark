"""Checkpoint 3, QA round 1.

QA failures:
- [cp3] search_parent_id_invalid_format: GET /trajectories?parent_id=<not a
  uuid> returned 200, expected 400.
- [cp1 regression] create requires assistant before end: 201, expected 400.
- [cp2 regression] finalize_rejects_assistant_at_end: 200, expected 422.

Rule ("If any assistant steps exist, at least one assistant step must appear
before the end of the trajectory"), read literally: some assistant step must
sit at an index strictly before the last step. [user, assistant] violates it
(its only assistant step IS the end); the spec example shape
[system, user, assistant, environment, assistant] satisfies it even though it
ends with an assistant step, and trajectories without assistant steps are
unaffected. This is the only reading consistent with all QA rounds so far:
earlier rounds rejected spec-example-shaped fixtures (ending with assistant)
and the relaxed round-3 rule accepted [user, assistant].

Corrected in checkpoint 3 QA round 2: QA's basic scenarios again expect
[user, assistant] (and [system, user, assistant]) to be valid. This matches
checkpoint 2 QA round 3, so the strict reading above has been dropped. See
test_qa_cp3_round2.py.
"""
import pytest

from conftest import BASE_DOC, asst, make_doc, null_step


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


def assert_error(r, status, code):
    assert r.status == status, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    assert r.json["error"]["code"] == code


# Corrected in checkpoint 3 QA round 2: QA's basic fixtures ([user, assistant]
# and similar, where steps precede the only, final assistant step) are valid
# on create, finalize and fork (test_qa_cp3_round2.py). Only a lone assistant
# step stays a rejection case here.
ONLY_ASSISTANT_IS_LAST = [
    [asst("4", 10, 15, 0.002)],
]


# ------------------------------------------------------------ parent_id format

@pytest.mark.parametrize("bad", ["not-a-uuid", "123", "zzzzzzzz-2222-3333-4444-555555555555"])
def test_search_parent_id_invalid_format(server, bad):
    server.create(make_doc())
    r = server.get("/trajectories", params={"parent_id": bad})
    assert_error(r, 400, "INVALID_QUERY")


def test_search_parent_id_valid_format_ok(server):
    p = server.create(make_doc())
    r = server.get("/trajectories", params={"parent_id": p["id"]})
    assert r.status == 200, (r.status, r.raw)
    assert r.json["items"] == []


# -------------------------------------------------- assistant before the end

@pytest.mark.parametrize("traj", ONLY_ASSISTANT_IS_LAST)
def test_create_requires_assistant_before_end(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert_error(r, 400, "INVALID_INPUT")
    assert server.get("/trajectories").json["items"] == []


@pytest.mark.parametrize("traj", ONLY_ASSISTANT_IS_LAST)
def test_create_explicit_finalized_requires_assistant_before_end(server, traj):
    r = server.post("/trajectories", make_doc(status="finalized", trajectory=traj))
    assert_error(r, 400, "INVALID_INPUT")


@pytest.mark.parametrize("traj", ONLY_ASSISTANT_IS_LAST)
def test_finalize_rejects_assistant_at_end(server, traj):
    c = server.create(make_doc(status="in_progress", trajectory=traj))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    g = server.get(f"/trajectories/{rid}").json
    rec = g.get("record") or {}
    assert g.get("status", rec.get("status")) == "in_progress"
    assert g.get("rev", rec.get("rev")) == 1


def test_finalize_rejects_after_append_of_only_assistant(server):
    c = server.create(make_doc(status="in_progress",
                               trajectory=[null_step("user", "hi")]))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/steps",
                    {"steps": [asst("hello", 1, 5, 0.001)]}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    # Corrected in checkpoint 5 QA round 3: QA's cp2 regression
    # finalize_rejects_assistant_at_end still expected 422. The QA scenarios
    # cited before (regression_fork_append_finalize_sequence,
    # finalize_metrics_exactly_50_entries) only cover trajectories whose
    # final assistant step came with creation (create, or a fork's `append`).
    # A lone assistant step appended via POST /steps as the last step means
    # no assistant step appears before the end, so finalize rejects it.
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(2))
    assert r.status == 422, (r.status, r.raw)
    assert r.json["error"]["code"] == "VALIDATION_FAILED"
    # Once a step follows it, the trajectory is finalizable.
    r = server.post(f"/trajectories/{rid}/steps",
                    {"steps": [null_step("environment", "done")]}, headers=im(2))
    assert r.status == 200, (r.status, r.raw)
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(3))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["rev"] == 4


def test_spec_example_shape_ending_with_assistant_is_valid(server):
    # [system, user, assistant, environment, assistant]: an assistant step
    # appears before the end, so it is valid on create and on finalize.
    r = server.post("/trajectories", make_doc())
    assert r.status == 201, (r.status, r.raw)
    c = server.create(make_doc(status="in_progress"))
    r = server.post(f"/trajectories/{c['id']}/finalize",
                    {"metrics": {f"m{i}": i for i in range(50)}}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["rev"] == 2


def test_fork_finalized_requires_assistant_before_end(server):
    p = server.create(make_doc())
    # Corrected in checkpoint 3 QA round 2: a finalized fork with prefix
    # [system, user, assistant] is valid (QA fork_status_finalized_empty_append),
    # so the rejection assertion that was here has been removed.
    # Full prefix (spec example shape) is fine.
    r = server.post(f"/trajectories/{p['id']}/fork",
                    {"up_to_step": len(BASE_DOC["trajectory"]) - 1,
                     "status": "finalized"}, headers=im(1))
    assert r.status == 201, (r.status, r.raw)
