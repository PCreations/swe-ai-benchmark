"""Checkpoint 2, QA round 2.

QA failures:
- [cp2] finalize_rejects_assistant_at_end: finalize returned 200, expected 422.
- [cp1 regression] create requires assistant before end: 201, expected 400.

Spec: "If any assistant steps exist, at least one assistant step must appear
before the end of the trajectory." A trajectory whose only assistant step(s)
sit at the final position (e.g. [user, assistant]) violates it. For
in-progress trajectories the rule is enforced only at finalization.
"""
import pytest

from conftest import asst, make_doc, null_step


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


ENDS_WITH_ONLY_ASSISTANT = [
    [null_step("user", "What is 2+2?"), asst("4", 10, 15, 0.002)],
    [null_step("system", "You are helpful."), null_step("user", "q"),
     asst("Thinking...", 12, 20, 0.0025)],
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


def test_finalize_rejects_after_append_ending_with_assistant(server):
    c = server.create(make_doc(status="in_progress",
                               trajectory=[null_step("user", "hi")]))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/steps",
                    {"steps": [asst("hello", 1, 5, 0.001)]}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    r = server.post(f"/trajectories/{rid}/finalize",
                    {"metrics": {"pass": True}}, headers=im(2))
    assert_error(r, 422, "VALIDATION_FAILED")
