"""Checkpoint 2, QA round 1 tests.

Corrected in checkpoint 2 QA round 2: QA's report ("create requires assistant
before end" got 201, "finalize_rejects_assistant_at_end" got 200) shows that a
trajectory whose only assistant step is its last step, e.g. [user, assistant],
violates "at least one assistant step must appear before the end of the
trajectory". The fixtures below therefore have a non-assistant step after the
assistant step, and the append-then-finalize case now expects 422.

Corrected again in checkpoint 2 QA round 3: QA expects [user, assistant] to be
valid on create and at finalization (test_qa_cp2_round3.py); only a lone
assistant step violates the rule, so the append-then-finalize case uses that."""
import pytest

from conftest import asst, make_doc, null_step


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


SIMPLE_TRAJ = [
    null_step("user", "What is 2+2?"),
    asst("The answer is 4.", 10, 15, 0.002),
    null_step("environment", "grader: pass"),
]


@pytest.mark.parametrize("traj", [
    SIMPLE_TRAJ,
    [null_step("system", "You are helpful."), null_step("user", "q"),
     asst("a", 3, 7, 0.01), null_step("environment", "ok")],
])
def test_create_finalized_trajectory_default(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert r.status == 201, (r.status, r.raw)
    g = server.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200
    b = g.json
    rec = b.get("record") or {}
    assert b.get("status", rec.get("status")) == "finalized"
    assert b.get("rev", rec.get("rev")) == 1


def test_create_explicit_finalized_status(server):
    r = server.post("/trajectories", make_doc(status="finalized", trajectory=SIMPLE_TRAJ))
    assert r.status == 201, (r.status, r.raw)


def test_get_finalized_trajectory(server):
    r = server.post("/trajectories", make_doc(trajectory=SIMPLE_TRAJ))
    assert r.status == 201, (r.status, r.raw)
    g = server.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200
    d = g.json["derived"]
    assert d == {"steps": 3, "final_output_tokens": 15, "final_cost": 0.002,
                 "tool_calls": [], "tool_call_count": 0,
        # Part 5: derived includes wd and exec_log.
        "wd": {"step_states": [], "active_toolpack_version": None}, "exec_log": []}


def test_finalize_metrics_exactly_50_entries(server):
    c = server.create(make_doc(status="in_progress", trajectory=SIMPLE_TRAJ))
    m = {f"metric_{i}": i * 0.5 for i in range(50)}
    r = server.post(f"/trajectories/{c['id']}/finalize", {"metrics": m}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["rev"] == 2
    assert r.json["metrics"] == m


def test_finalize_after_append_ending_with_assistant(server):
    # Corrected in checkpoint 2 QA round 3: QA expects [user, assistant] to be
    # finalizable (see test_qa_cp2_round3.py), so the rejected case is now a
    # trajectory consisting of a lone assistant step.
    c = server.create(make_doc(status="in_progress",
                               trajectory=[asst("hello", 1, 5, 0.001)]))
    # Lone assistant step -> finalize must be rejected.
    r = server.post(f"/trajectories/{c['id']}/finalize", {}, headers=im(1))
    assert r.status == 422, (r.status, r.raw)
    assert r.json["error"]["code"] == "VALIDATION_FAILED"
    # Appending a trailing step makes it finalizable.
    r = server.post(f"/trajectories/{c['id']}/steps",
                    {"steps": [null_step("environment", "ok")]}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    r = server.post(f"/trajectories/{c['id']}/finalize", {}, headers=im(2))
    assert r.status == 200, (r.status, r.raw)


def test_search_status_finalized_only(server):
    fin = server.post("/trajectories", make_doc(trajectory=SIMPLE_TRAJ))
    assert fin.status == 201, (fin.status, fin.raw)
    ip = server.create(make_doc(status="in_progress", trajectory=SIMPLE_TRAJ))
    r = server.get("/trajectories", params={"status": "finalized"})
    assert r.status == 200
    assert [i["id"] for i in r.json["items"]] == [fin.json["id"]]
    assert r.json["items"][0]["status"] == "finalized"
    r = server.get("/trajectories", params={"status": "in_progress"})
    assert [i["id"] for i in r.json["items"]] == [ip["id"]]
