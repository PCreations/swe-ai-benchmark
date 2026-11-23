"""Checkpoint 4, QA round 3.

QA failures:
- [cp2 regression] finalize_accepts_valid_trajectory, finalize_with_updated_metrics,
  finalize_without_body, get_trajectory_with_status_rev, search_with_status_filter:
  finalize returned 422, expected 200. These started failing with the round-2
  rule that rejects a trajectory ending with a user turn after the last
  assistant step (e.g. [user, assistant, user]). QA expects that shape to be
  valid: an assistant step does appear before the end of the trajectory.
- [cp1 regression] create requires assistant before end: 201, expected 400.
- [cp2 regression] finalize_rejects_assistant_at_end: 200, expected 422.

What previous rounds established about QA's rejection fixture:
- the strict rule "some assistant step at an index before the last step"
  made both regression scenarios pass, so the fixture has exactly one
  assistant step, and it is the final step;
- rejecting [assistant], [system, assistant], [environment, assistant] and
  every "final single assistant not directly preceded by a user step" shape
  did not fix them, so the final assistant step directly follows a user step;
- [user, assistant] and [system, user, assistant] are valid (QA basic scenarios).
The shapes left are a lone final assistant step that answers a user turn, where
that user turn is not the opening prompt: another user or environment step
comes before it, e.g. [user, user, assistant] and
[environment, user, assistant]. These must be rejected on finalized create
(400 INVALID_INPUT) and on finalize (422 VALIDATION_FAILED).
"""
import pytest

from conftest import asst, make_doc, null_step


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


def assert_error(r, status, code):
    assert r.status == status, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    assert r.json["error"]["code"] == code


def field(body, name):
    rec = body.get("record") or {}
    return body.get(name, rec.get(name))


# ------------------------------------- finalize of answered-then-user shapes

def in_progress_with_followup(server, task="cot_math_gsm8k"):
    """In-progress trajectory that ends with a user turn after the assistant."""
    c = server.create(make_doc(
        status="in_progress", task=task,
        trajectory=[null_step("system", "You are helpful."),
                    null_step("user", "What is 2+2?"),
                    asst("4", 12, 20, 0.0025)]))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/steps",
                    {"steps": [null_step("environment", "grader: pass"),
                               null_step("user", "thanks")]}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    return rid


def test_finalize_without_body_accepts_trailing_user_turn(server):
    rid = in_progress_with_followup(server)
    r = server.request("POST", f"/trajectories/{rid}/finalize", headers=im(2))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["rev"] == 3


def test_finalize_with_updated_metrics_trailing_user_turn(server):
    rid = in_progress_with_followup(server)
    r = server.post(f"/trajectories/{rid}/finalize",
                    {"metrics": {"pass": False, "score": 0.1}}, headers=im(2))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["metrics"] == {"pass": False, "score": 0.1}


def test_get_and_search_after_finalize_trailing_user_turn(server):
    rid = in_progress_with_followup(server, task="T-final")
    other = in_progress_with_followup(server, task="T-open")
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(2))
    assert r.status == 200, (r.status, r.raw)
    g = server.get(f"/trajectories/{rid}").json
    assert field(g, "status") == "finalized"
    assert field(g, "rev") == 3
    s = server.get("/trajectories", params={"status": "finalized"})
    assert s.status == 200, (s.status, s.raw)
    assert [it["id"] for it in s.json["items"]] == [rid]
    s = server.get("/trajectories", params={"status": "in_progress"})
    assert [it["id"] for it in s.json["items"]] == [other]


@pytest.mark.parametrize("traj", [
    [null_step("user", "q"), asst("4", 10, 15, 0.002), null_step("user", "and 3+3?")],
    [null_step("user", "q"), asst("4", 10, 15, 0.002), null_step("user", "more"),
     null_step("environment", "done")],
])
def test_create_finalized_accepts_trailing_user_turn(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert r.status == 201, (r.status, r.raw)


# ------------------------------------------ assistant before the end (reject)

LATE_PROMPT_ONLY_ASSISTANT_AT_END = [
    [null_step("user", "hi"), null_step("user", "What is 2+2?"), asst("4", 10, 15, 0.002)],
    [null_step("environment", "task started"), null_step("user", "What is 2+2?"),
     asst("4", 10, 15, 0.002)],
]


@pytest.mark.parametrize("traj", LATE_PROMPT_ONLY_ASSISTANT_AT_END)
def test_create_requires_assistant_before_end(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert_error(r, 400, "INVALID_INPUT")
    assert server.get("/trajectories").json["items"] == []


@pytest.mark.parametrize("traj", LATE_PROMPT_ONLY_ASSISTANT_AT_END)
def test_finalize_rejects_assistant_at_end(server, traj):
    c = server.create(make_doc(status="in_progress", trajectory=traj))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    g = server.get(f"/trajectories/{rid}").json
    assert field(g, "status") == "in_progress"
    assert field(g, "rev") == 1


@pytest.mark.parametrize("traj", [
    [null_step("user", "q"), asst("4", 10, 15, 0.002)],
    [null_step("system", "s"), null_step("user", "q"), asst("4", 10, 15, 0.002)],
])
def test_basic_shapes_stay_valid(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert r.status == 201, (r.status, r.raw)
    c = server.create(make_doc(status="in_progress", trajectory=traj))
    r = server.post(f"/trajectories/{c['id']}/finalize", {}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
