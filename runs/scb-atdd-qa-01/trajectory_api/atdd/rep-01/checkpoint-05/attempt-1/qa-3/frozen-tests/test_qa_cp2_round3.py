"""Checkpoint 2, QA round 3.

Failing QA scenarios: create_finalized_trajectory_default, get_finalized_trajectory,
hidden_create_finalized, search_status_finalized_only (all got 400, expected 201)
and finalize_metrics_exactly_50_entries (got 422, expected 200).

Corrected in checkpoint 3 QA round 2: this file originally assumed the QA
fixtures were [user, assistant]-like trajectories. The code of that round
rejected both those and trajectories with no assistant step; cp3 QA round 2
shows that [user, assistant] must be rejected ("create requires assistant before
end") while trajectories without any assistant step must be accepted. So the
fixtures here are trajectories without assistant steps (totals 0).
"""
import pytest

from helpers import base_derived
from helpers import create, doc, qs, step

NO_ASSISTANT = {
    "user_only": [step("user", "What is 2+2?")],
    "system_user": [step("system", "Be helpful."), step("user", "q")],
    "system_user_env": [step("system", "s"), step("user", "q"),
                        step("environment", "e")],
}
NAMES = sorted(NO_ASSISTANT)


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


@pytest.mark.parametrize("name", NAMES)
def test_create_finalized_trajectory_default(client, name):
    traj = NO_ASSISTANT[name]
    r = client.post("/trajectories", doc(f"cp2qa3_default_{name}", trajectory=traj))
    assert r.status == 201, (r.status, r.json)
    g = client.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200, (g.status, g.json)
    assert g.json["status"] == "finalized" and g.json["rev"] == 1
    assert base_derived(g.json["derived"]) == {"steps": len(traj), "final_output_tokens": 0,
                                 "final_cost": 0}


@pytest.mark.parametrize("name", NAMES)
def test_create_explicit_finalized(client, name):
    d = doc(f"cp2qa3_explicit_{name}", trajectory=NO_ASSISTANT[name])
    d["status"] = "finalized"
    r = client.post("/trajectories", d)
    assert r.status == 201, (r.status, r.json)
    g = client.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200
    assert g.json["status"] == "finalized" and g.json["rev"] == 1


def test_search_status_finalized_only(client):
    task = "cp2qa3_search_status"
    traj = NO_ASSISTANT["user_only"]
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
    traj = NO_ASSISTANT[name]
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
    assert r.json["final_output_tokens"] == 0 and r.json["final_cost"] == 0
    g = client.get(f"/trajectories/{c['id']}")
    assert g.json["status"] == "finalized" and g.json["rev"] == 2
