"""Checkpoint 2, QA round 3.

Failing QA scenarios: create_finalized_trajectory_default, get_finalized_trajectory,
hidden_create_finalized, search_status_finalized_only (all got 400, expected 201)
and finalize_metrics_exactly_50_entries (got 422, expected 200).

The QA fixtures are ordinary trajectories whose only assistant step is the last
step (e.g. [user, assistant]). The current code rejects that shape at finalized
creation (400) and at finalize (422). QA round 3 shows the reference accepts it,
so tests from the earlier rounds that rejected this shape were corrected
(see test_qa_cp2_round2.py and test_qa_round1.py).
"""
import pytest

from helpers import asst, create, doc, qs, step

ENDS_WITH_ONLY_ASSISTANT = {
    "user_assistant": [step("user", "What is 2+2?"), asst(10, 0.002, 5, "4")],
    "system_user_assistant": [step("system", "Be helpful."), step("user", "q"),
                              asst(10, 0.002, 5, "a")],
    "system_user_env_assistant": [step("system", "s"), step("user", "q"),
                                  step("environment", "e"), asst(10, 0.002, 5, "a")],
}
NAMES = sorted(ENDS_WITH_ONLY_ASSISTANT)


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


@pytest.mark.parametrize("name", NAMES)
def test_create_finalized_trajectory_default(client, name):
    traj = ENDS_WITH_ONLY_ASSISTANT[name]
    r = client.post("/trajectories", doc(f"cp2qa3_default_{name}", trajectory=traj))
    assert r.status == 201, (r.status, r.json)
    g = client.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200, (g.status, g.json)
    assert g.json["status"] == "finalized" and g.json["rev"] == 1
    assert g.json["derived"] == {"steps": len(traj), "final_output_tokens": 10,
                                 "final_cost": 0.002}


@pytest.mark.parametrize("name", NAMES)
def test_create_explicit_finalized(client, name):
    d = doc(f"cp2qa3_explicit_{name}", trajectory=ENDS_WITH_ONLY_ASSISTANT[name])
    d["status"] = "finalized"
    r = client.post("/trajectories", d)
    assert r.status == 201, (r.status, r.json)
    g = client.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200
    assert g.json["status"] == "finalized" and g.json["rev"] == 1


def test_search_status_finalized_only(client):
    task = "cp2qa3_search_status"
    traj = ENDS_WITH_ONLY_ASSISTANT["user_assistant"]
    fin = create(client, doc(task, trajectory=traj))
    ip_doc = doc(task, trajectory=traj)
    ip_doc["status"] = "in_progress"
    ip = create(client, ip_doc)
    r = client.get("/trajectories?" + qs(task=task, status="finalized"))
    assert r.status == 200
    assert [it["id"] for it in r.json["items"]] == [fin["id"]]
    assert r.json["items"][0]["status"] == "finalized"
    assert r.json["items"][0]["rev"] == 1
    r = client.get("/trajectories?" + qs(task=task, status="in_progress"))
    assert [it["id"] for it in r.json["items"]] == [ip["id"]]


@pytest.mark.parametrize("name", NAMES)
def test_finalize_metrics_exactly_50_entries(client, name):
    traj = ENDS_WITH_ONLY_ASSISTANT[name]
    d = doc(f"cp2qa3_fin50_{name}", trajectory=traj)
    d["status"] = "in_progress"
    c = create(client, d)
    m = {f"metric_{i:02d}": (i if i % 3 == 0 else (f"v{i}" if i % 3 == 1 else True))
         for i in range(50)}
    r = client.post(f"/trajectories/{c['id']}/finalize", {"metrics": m}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    assert r.json["status"] == "finalized" and r.json["rev"] == 2
    assert r.json["metrics"] == m
    assert r.json["steps"] == len(traj)
    assert r.json["final_output_tokens"] == 10 and r.json["final_cost"] == 0.002
    g = client.get(f"/trajectories/{c['id']}")
    assert g.json["status"] == "finalized" and g.json["rev"] == 2


def test_finalize_after_appending_assistant_at_end(client):
    d = doc("cp2qa3_fin_append", trajectory=[step("user", "q")])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]
    r = client.post(f"/trajectories/{tid}/steps",
                    {"steps": [asst(10, 0.002, 5, "a")]}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    r = client.post(f"/trajectories/{tid}/finalize", {}, headers=ifm(2))
    assert r.status == 200, (r.status, r.json)
    assert r.json["status"] == "finalized" and r.json["rev"] == 3
