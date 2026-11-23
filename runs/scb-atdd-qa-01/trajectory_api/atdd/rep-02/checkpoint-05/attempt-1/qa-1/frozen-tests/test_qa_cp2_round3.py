"""Checkpoint 2, QA round 3.

QA failures (all got 400 on create / 422 on finalize, expected success):
- create_finalized_trajectory_default, get_finalized_trajectory,
  hidden_create_finalized, search_status_finalized_only: create -> 400.
- finalize_metrics_exactly_50_entries: finalize -> 422.

The round-2 change rejected trajectories whose only assistant step is the
final step (e.g. [user, assistant]). QA's basic fixtures use exactly that
shape and expect it to be valid, so a trajectory such as [user, assistant]
satisfies "at least one assistant step must appear before the end of the
trajectory" both on create and at finalization.

Corrected in checkpoint 3 QA round 1: QA's regression scenarios "create
requires assistant before end" (201, expected 400) and
"finalize_rejects_assistant_at_end" (200, expected 422) show [user, assistant]
is INVALID. The round-3 failures were caused by fixtures that END with an
assistant step but also have an earlier assistant step (the spec example
shape); those are valid. Fixtures below were changed to that shape; see
test_qa_cp3_round1.py for the rejection cases.
"""
import pytest

from conftest import asst, make_doc, null_step


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


ENDS_WITH_ASSISTANT = [
    [null_step("user", "What is 2+2?"), asst("Thinking", 5, 10, 0.001),
     asst("The answer is 4.", 10, 15, 0.002)],
    [null_step("system", "You are helpful."), null_step("user", "q"),
     asst("Thinking...", 12, 20, 0.0025), null_step("environment", "ok"),
     asst("Final", 3, 28, 0.0039)],
]


def status_rev(body):
    rec = body.get("record") or {}
    return body.get("status", rec.get("status")), body.get("rev", rec.get("rev"))


@pytest.mark.parametrize("traj", ENDS_WITH_ASSISTANT)
def test_create_finalized_default_ending_with_assistant(server, traj):
    r = server.post("/trajectories", make_doc(trajectory=traj))
    assert r.status == 201, (r.status, r.raw)
    g = server.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200
    assert status_rev(g.json) == ("finalized", 1)


@pytest.mark.parametrize("traj", ENDS_WITH_ASSISTANT)
def test_create_explicit_finalized_ending_with_assistant(server, traj):
    r = server.post("/trajectories", make_doc(status="finalized", trajectory=traj))
    assert r.status == 201, (r.status, r.raw)
    g = server.get(f"/trajectories/{r.json['id']}")
    assert status_rev(g.json) == ("finalized", 1)


def test_get_finalized_trajectory_ending_with_assistant(server):
    r = server.post("/trajectories", make_doc(trajectory=ENDS_WITH_ASSISTANT[0]))
    assert r.status == 201, (r.status, r.raw)
    g = server.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200
    assert g.json["derived"] == {"steps": 3, "final_output_tokens": 15,
                                 "final_cost": 0.002, "tool_calls": [], "tool_call_count": 0,
        # Part 5: derived includes wd and exec_log.
        "wd": {"step_states": [], "active_toolpack_version": None}, "exec_log": []}
    assert status_rev(g.json) == ("finalized", 1)


def test_search_status_finalized_only(server):
    r = server.post("/trajectories", make_doc(trajectory=ENDS_WITH_ASSISTANT[0]))
    assert r.status == 201, (r.status, r.raw)
    fin_id = r.json["id"]
    ip = server.create(make_doc(status="in_progress",
                                trajectory=ENDS_WITH_ASSISTANT[1]))
    res = server.get("/trajectories", params={"status": "finalized"})
    assert res.status == 200, (res.status, res.raw)
    items = res.json["items"]
    assert [it["id"] for it in items] == [fin_id]
    assert items[0]["status"] == "finalized"
    assert items[0]["rev"] == 1
    res = server.get("/trajectories", params={"status": "in_progress"})
    assert [it["id"] for it in res.json["items"]] == [ip["id"]]


@pytest.mark.parametrize("traj", ENDS_WITH_ASSISTANT)
def test_finalize_metrics_exactly_50_entries_ending_with_assistant(server, traj):
    c = server.create(make_doc(status="in_progress", trajectory=traj))
    m = {f"metric_{i}": i * 0.5 for i in range(50)}
    r = server.post(f"/trajectories/{c['id']}/finalize", {"metrics": m},
                    headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["rev"] == 2
    assert r.json["metrics"] == m


def test_finalize_after_append_ending_with_assistant(server):
    c = server.create(make_doc(status="in_progress",
                               trajectory=[null_step("user", "hi")]))
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/steps",
                    {"steps": [asst("hi", 1, 2, 0.0005),
                               asst("hello", 1, 5, 0.001)]}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    r = server.post(f"/trajectories/{rid}/finalize",
                    {"metrics": {"pass": True}}, headers=im(2))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["rev"] == 3
