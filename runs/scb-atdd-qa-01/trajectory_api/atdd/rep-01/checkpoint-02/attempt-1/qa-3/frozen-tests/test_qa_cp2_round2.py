"""Checkpoint 2, QA round 2.

- [cp1 regression] "create requires assistant before end": QA got 201, expected 400.
- [cp2] "finalize_rejects_assistant_at_end": QA got 200, expected 422.

Corrected in QA round 3: this file originally asserted that a trajectory whose
only assistant step is the last step after other steps (e.g. [user, assistant])
is rejected. QA round 3 contradicts that: the reference returns 201 for finalized
creates of that shape and 200 when finalizing it (see test_qa_cp2_round3.py).
The rejection asserted here is now limited to a trajectory with no step before
its assistant step ([assistant]). Creating an in-progress record with
assistant-at-end shapes is still allowed.
"""
import pytest

from helpers import assert_error, asst, create, doc, step

ENDS_WITH_ONLY_ASSISTANT = {
    "user_assistant": [step("user", "What is 2+2?"), asst(10, 0.002, 5, "4")],
    "system_user_assistant": [step("system", "Be helpful."), step("user", "q"),
                              asst(10, 0.002, 5, "a")],
    "only_assistant": [asst(7, 0.001, 2, "a")],
}


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


def get_state(client, tid):
    g = client.get(f"/trajectories/{tid}")
    assert g.status == 200, (g.status, g.json)
    return g.json["status"], g.json["rev"]


def test_create_default_status_rejects_lone_assistant(client):
    task = "cp2qa2_create_default_lone"
    r = client.post("/trajectories", doc(task, trajectory=[asst(7, 0.001, 2, "a")]))
    assert_error(r, 400, "INVALID_INPUT")
    listed = client.get(f"/trajectories?task={task}")
    assert listed.json == {"items": [], "next_cursor": None}


@pytest.mark.parametrize("name", sorted(ENDS_WITH_ONLY_ASSISTANT))
def test_create_in_progress_allows_assistant_at_end(client, name):
    d = doc(f"cp2qa2_create_ip_{name}", trajectory=ENDS_WITH_ONLY_ASSISTANT[name])
    d["status"] = "in_progress"
    c = create(client, d)
    assert get_state(client, c["id"]) == ("in_progress", 1)


def test_finalize_rejects_lone_assistant(client):
    d = doc("cp2qa2_fin_lone", trajectory=[asst(7, 0.001, 2, "a")])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]
    r = client.post(f"/trajectories/{tid}/finalize", {"metrics": {"pass": True}},
                    headers=ifm(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    g = client.get(f"/trajectories/{tid}")
    assert g.json["status"] == "in_progress" and g.json["rev"] == 1
    assert g.json["record"]["metrics"] == {}
