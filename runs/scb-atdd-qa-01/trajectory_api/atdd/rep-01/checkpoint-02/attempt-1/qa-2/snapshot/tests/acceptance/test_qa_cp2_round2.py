"""Checkpoint 2, QA round 2.

- [cp1 regression] "create requires assistant before end": QA got 201, expected 400.
- [cp2] "finalize_rejects_assistant_at_end": QA got 200, expected 422.

The current code only rejects a trajectory made of a single assistant step, so the
failing shape is a longer trajectory whose only assistant step is the last step.
"""
import pytest

from helpers import assert_error, asst, create, doc, step

ENDS_WITH_ONLY_ASSISTANT = {
    "user_assistant": [step("user", "What is 2+2?"), asst(10, 0.002, 5, "4")],
    "system_user_assistant": [step("system", "Be helpful."), step("user", "q"),
                              asst(10, 0.002, 5, "a")],
    "user_env_assistant": [step("user", "q"), step("environment", "e"),
                           asst(7, 0.001, 2, "a")],
}


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


def get_state(client, tid):
    g = client.get(f"/trajectories/{tid}")
    assert g.status == 200, (g.status, g.json)
    return g.json["status"], g.json["rev"]


@pytest.mark.parametrize("name", sorted(ENDS_WITH_ONLY_ASSISTANT))
def test_create_default_status_rejects_assistant_at_end(client, name):
    task = f"cp2qa2_create_default_{name}"
    r = client.post("/trajectories", doc(task, trajectory=ENDS_WITH_ONLY_ASSISTANT[name]))
    assert_error(r, 400, "INVALID_INPUT")
    listed = client.get(f"/trajectories?task={task}")
    assert listed.json == {"items": [], "next_cursor": None}


@pytest.mark.parametrize("name", sorted(ENDS_WITH_ONLY_ASSISTANT))
def test_create_explicit_finalized_rejects_assistant_at_end(client, name):
    task = f"cp2qa2_create_explicit_{name}"
    d = doc(task, trajectory=ENDS_WITH_ONLY_ASSISTANT[name])
    d["status"] = "finalized"
    r = client.post("/trajectories", d)
    assert_error(r, 400, "INVALID_INPUT")


@pytest.mark.parametrize("name", sorted(ENDS_WITH_ONLY_ASSISTANT))
def test_create_in_progress_allows_assistant_at_end(client, name):
    d = doc(f"cp2qa2_create_ip_{name}", trajectory=ENDS_WITH_ONLY_ASSISTANT[name])
    d["status"] = "in_progress"
    c = create(client, d)
    assert get_state(client, c["id"]) == ("in_progress", 1)


@pytest.mark.parametrize("name", sorted(ENDS_WITH_ONLY_ASSISTANT))
def test_finalize_rejects_assistant_at_end(client, name):
    d = doc(f"cp2qa2_fin_{name}", trajectory=ENDS_WITH_ONLY_ASSISTANT[name])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]

    r = client.post(f"/trajectories/{tid}/finalize", {}, headers=ifm(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    assert get_state(client, tid) == ("in_progress", 1)

    # With metrics in the body: still rejected, and metrics are not replaced.
    r = client.post(f"/trajectories/{tid}/finalize", {"metrics": {"pass": True}},
                    headers=ifm(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    g = client.get(f"/trajectories/{tid}")
    assert g.json["status"] == "in_progress" and g.json["rev"] == 1
    # GET returns the stored document (incl. metrics) under "record".
    assert g.json["record"]["metrics"] == {}


def test_finalize_rejects_after_appending_assistant_at_end(client):
    d = doc("cp2qa2_fin_append", trajectory=[step("user", "q")])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]
    r = client.post(f"/trajectories/{tid}/steps",
                    {"steps": [asst(10, 0.002, 5, "a")]}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    assert r.json["rev"] == 2

    r = client.post(f"/trajectories/{tid}/finalize", {}, headers=ifm(2))
    assert_error(r, 422, "VALIDATION_FAILED")
    assert get_state(client, tid) == ("in_progress", 2)

    # Appending a non-assistant step after the assistant makes it finalizable.
    r = client.post(f"/trajectories/{tid}/steps",
                    {"steps": [step("environment", "graded")]}, headers=ifm(2))
    assert r.status == 200, (r.status, r.json)
    r = client.post(f"/trajectories/{tid}/finalize", {}, headers=ifm(3))
    assert r.status == 200, (r.status, r.json)
    assert r.json["status"] == "finalized" and r.json["rev"] == 4
