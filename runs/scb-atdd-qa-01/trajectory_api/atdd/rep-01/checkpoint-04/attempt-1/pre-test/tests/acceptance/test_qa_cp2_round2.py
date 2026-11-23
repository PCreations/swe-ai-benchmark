"""Checkpoint 2, QA round 2.

- [cp1 regression] "create requires assistant before end": QA got 201, expected 400.
- [cp2] "finalize_rejects_assistant_at_end": QA got 200, expected 422.

Corrected again in checkpoint 3 QA round 2: these two scenarios still fail when
only a lone [assistant] is rejected (cp3 QA round 1) and also when trajectories
without any assistant step are rejected (cp3 QA round 2 shows the reference
accepts those). The rejected shape is therefore a trajectory whose assistant
step appears only at the final position ([user, assistant], [assistant], ...).
Creating an in-progress record with these shapes is still allowed.
"""
import pytest

from helpers import assert_error, asst, create, doc, step

# Corrected in cp3 QA round 3: create_finalized_trajectory_default,
# finalize_metrics_exactly_50_entries and regression_fork_append_finalize_sequence
# show [user, assistant]-like trajectories must be accepted when finalized; only
# the lone [assistant] trajectory remains invalid when finalized.
ENDS_WITH_ONLY_ASSISTANT = {
    "only_assistant": [asst(7, 0.001, 2, "a")],
}
NAMES = sorted(ENDS_WITH_ONLY_ASSISTANT)


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


def get_state(client, tid):
    g = client.get(f"/trajectories/{tid}")
    assert g.status == 200, (g.status, g.json)
    return g.json["status"], g.json["rev"]


@pytest.mark.parametrize("name", NAMES)
def test_create_rejects_assistant_only_at_end(client, name):
    task = f"cp2qa2_create_end_{name}"
    r = client.post("/trajectories", doc(task, trajectory=ENDS_WITH_ONLY_ASSISTANT[name]))
    assert_error(r, 400, "INVALID_INPUT", "trajectory")
    d = doc(task, trajectory=ENDS_WITH_ONLY_ASSISTANT[name])
    d["status"] = "finalized"
    r = client.post("/trajectories", d)
    assert_error(r, 400, "INVALID_INPUT", "trajectory")
    listed = client.get(f"/trajectories?task={task}")
    assert listed.json == {"items": [], "next_cursor": None}


@pytest.mark.parametrize("name", NAMES)
def test_create_in_progress_allows_assistant_at_end(client, name):
    d = doc(f"cp2qa2_create_ip_{name}", trajectory=ENDS_WITH_ONLY_ASSISTANT[name])
    d["status"] = "in_progress"
    c = create(client, d)
    assert get_state(client, c["id"]) == ("in_progress", 1)


@pytest.mark.parametrize("name", NAMES)
def test_finalize_rejects_assistant_at_end(client, name):
    d = doc(f"cp2qa2_fin_end_{name}", trajectory=ENDS_WITH_ONLY_ASSISTANT[name])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]
    r = client.post(f"/trajectories/{tid}/finalize", {"metrics": {"pass": True}},
                    headers=ifm(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    g = client.get(f"/trajectories/{tid}")
    assert g.json["status"] == "in_progress" and g.json["rev"] == 1
    assert g.json["record"]["metrics"] == {}
    # after a step follows the assistant step, finalize succeeds
    r = client.post(f"/trajectories/{tid}/steps",
                    {"steps": [step("environment", "graded")]}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    r = client.post(f"/trajectories/{tid}/finalize", {}, headers=ifm(2))
    assert r.status == 200, (r.status, r.json)
    assert r.json["status"] == "finalized" and r.json["rev"] == 3
