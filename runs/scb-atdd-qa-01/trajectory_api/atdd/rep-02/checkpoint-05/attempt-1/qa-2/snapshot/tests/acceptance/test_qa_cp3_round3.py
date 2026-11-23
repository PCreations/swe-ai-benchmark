"""Checkpoint 3, QA round 3.

QA failures (current code accepts, QA expects rejection):
- [cp1 regression] create requires assistant before end: 201, expected 400.
- [cp2 regression] finalize_rejects_assistant_at_end: 200, expected 422.

What earlier rounds established about "If any assistant steps exist, at least
one assistant step must appear before the end of the trajectory":
- Trajectories whose only assistant step is the last step but which are
  preceded by a user turn ([user, assistant], [system, user, assistant]) are
  VALID: rejecting them made QA's basic create/finalize/fork scenarios fail
  (cp2 QA round 3, cp3 QA round 2).
- A lone assistant step ([assistant]) is already rejected by the current code,
  so QA's rejection fixtures must be something else the code still accepts:
  a trajectory that ends with its only assistant step, where nothing a user
  said came before it, e.g. [system, assistant] or [environment, assistant].
  Here no prompt comes before the end of the trajectory, only the final
  assistant step.

These tests pin that the rule rejects such trajectories on finalized create
(400 INVALID_INPUT) and on finalize (422 VALIDATION_FAILED). The basic
shapes stay valid.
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


ASSISTANT_AT_END_WITHOUT_PROMPT = [
    [null_step("system", "You are helpful."), asst("4", 10, 15, 0.002)],
    [null_step("environment", "task started"), asst("4", 10, 15, 0.002)],
]


@pytest.mark.parametrize("traj", ASSISTANT_AT_END_WITHOUT_PROMPT)
def test_create_requires_assistant_before_end(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert_error(r, 400, "INVALID_INPUT")
    assert server.get("/trajectories").json["items"] == []


@pytest.mark.parametrize("traj", ASSISTANT_AT_END_WITHOUT_PROMPT)
def test_create_explicit_finalized_requires_assistant_before_end(server, traj):
    r = server.post("/trajectories", make_doc(status="finalized", trajectory=traj))
    assert_error(r, 400, "INVALID_INPUT")


@pytest.mark.parametrize("traj", ASSISTANT_AT_END_WITHOUT_PROMPT)
def test_finalize_rejects_assistant_at_end(server, traj):
    c = server.create(make_doc(status="in_progress", trajectory=traj))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    g = server.get(f"/trajectories/{rid}").json
    assert field(g, "status") == "in_progress"
    assert field(g, "rev") == 1


def test_finalize_rejects_after_append_of_assistant_without_prompt(server):
    c = server.create(make_doc(status="in_progress",
                               trajectory=[null_step("system", "be brief")]))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/steps",
                    {"steps": [asst("hello", 1, 5, 0.001)]}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(2))
    assert_error(r, 422, "VALIDATION_FAILED")


def test_basic_user_assistant_shapes_remain_valid(server):
    for traj in ([null_step("user", "q"), asst("a", 1, 2, 0.1)],
                 [null_step("system", "s"), null_step("user", "q"), asst("a", 1, 2, 0.1)]):
        r = server.post("/trajectories", make_doc(trajectory=traj))
        assert r.status == 201, (r.status, r.raw)
