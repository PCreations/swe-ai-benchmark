"""Checkpoint 2, QA round 2.

QA failures:
- [cp2] finalize_rejects_assistant_at_end: finalize returned 200, expected 422.
- [cp1 regression] create requires assistant before end: 201, expected 400.

Corrected in checkpoint 2 QA round 3: QA's round-3 scenarios create and
finalize [user, assistant] trajectories successfully (see
test_qa_cp2_round3.py), so the rejection cases here only use a trajectory
made of a lone assistant step (no step precedes it). The former
"append assistant then finalize -> 422" test was replaced by
test_qa_cp2_round3.py::test_finalize_after_append_ending_with_assistant.
For in-progress trajectories the rule is enforced only at finalization.
"""
import pytest

from conftest import asst, make_doc, null_step


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


ENDS_WITH_ONLY_ASSISTANT = [
    [asst("4", 10, 15, 0.002)],
]


def assert_error(r, status, code):
    assert r.status == status, (r.status, r.raw)
    assert r.json["error"]["code"] == code


@pytest.mark.parametrize("traj", ENDS_WITH_ONLY_ASSISTANT)
def test_create_finalized_rejects_assistant_only_at_end(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert_error(r, 400, "INVALID_INPUT")
    assert server.get("/trajectories").json["items"] == []


@pytest.mark.parametrize("traj", ENDS_WITH_ONLY_ASSISTANT)
def test_create_in_progress_allows_assistant_only_at_end(server, traj):
    r = server.post("/trajectories", make_doc(status="in_progress", trajectory=traj))
    assert r.status == 201, (r.status, r.raw)


@pytest.mark.parametrize("traj", ENDS_WITH_ONLY_ASSISTANT)
def test_finalize_rejects_assistant_at_end(server, traj):
    c = server.create(make_doc(status="in_progress", trajectory=traj))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    g = server.get(f"/trajectories/{rid}").json
    rec = g.get("record") or {}
    assert g.get("status", rec.get("status")) == "in_progress"
    assert g.get("rev", rec.get("rev")) == 1
    # Once a step follows the assistant step, finalization succeeds.
    r = server.post(f"/trajectories/{rid}/steps",
                    {"steps": [null_step("environment", "graded")]}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(2))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["rev"] == 3
