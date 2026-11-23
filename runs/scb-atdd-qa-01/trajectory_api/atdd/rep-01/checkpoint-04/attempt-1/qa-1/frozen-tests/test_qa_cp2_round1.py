"""Checkpoint 2, QA round 1: plain finalized creates (default and explicit status)
and finalize with exactly 50 valid metrics must succeed.

Corrected in QA round 2: these trajectories used to end with their only assistant
step. QA round 2 shows the reference rejects that shape ("create requires
assistant before end" -> 400, "finalize_rejects_assistant_at_end" -> 422), so
they now end with a non-assistant step and only check what round 1 was about.
"""
import pytest

from helpers import base_derived
from helpers import asst, create, doc, qs, step

TRAJS = {
    "user_assistant": [step("user", "What is 2+2?"), asst(10, 0.002, 5, "4"),
                       step("environment", "graded: correct")],
    "system_user_assistant": [step("system", "Be helpful."), step("user", "q"),
                              asst(10, 0.002, 5, "a"), step("environment", "ok")],
}


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


@pytest.mark.parametrize("name", sorted(TRAJS))
def test_create_finalized_trajectory_default(client, name):
    r = client.post("/trajectories", doc(f"cp2qa_default_{name}", trajectory=TRAJS[name]))
    assert r.status == 201, (r.status, r.json)
    g = client.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200
    assert g.json["status"] == "finalized" and g.json["rev"] == 1


@pytest.mark.parametrize("name", sorted(TRAJS))
def test_create_explicit_finalized(client, name):
    d = doc(f"cp2qa_explicit_{name}", trajectory=TRAJS[name])
    d["status"] = "finalized"
    r = client.post("/trajectories", d)
    assert r.status == 201, (r.status, r.json)
    g = client.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200
    assert g.json["status"] == "finalized" and g.json["rev"] == 1
    assert base_derived(g.json["derived"]) == {"steps": len(TRAJS[name]),
                                 "final_output_tokens": 10, "final_cost": 0.002}


def test_search_status_finalized_only(client):
    task = "cp2qa_search_status"
    fin = create(client, doc(task, trajectory=TRAJS["user_assistant"]))
    ip_doc = doc(task, trajectory=TRAJS["user_assistant"])
    ip_doc["status"] = "in_progress"
    ip = create(client, ip_doc)
    r = client.get("/trajectories?" + qs(task=task, status="finalized"))
    assert r.status == 200
    ids = [it["id"] for it in r.json["items"]]
    assert ids == [fin["id"]]
    assert r.json["items"][0]["status"] == "finalized"
    assert r.json["items"][0]["rev"] == 1
    r = client.get("/trajectories?" + qs(task=task, status="in_progress"))
    assert [it["id"] for it in r.json["items"]] == [ip["id"]]


@pytest.mark.parametrize("name", sorted(TRAJS))
def test_finalize_metrics_exactly_50_entries(client, name):
    d = doc(f"cp2qa_fin50_{name}", trajectory=TRAJS[name])
    d["status"] = "in_progress"
    c = create(client, d)
    m = {f"metric_{i:02d}": (i if i % 3 == 0 else (f"v{i}" if i % 3 == 1 else True))
         for i in range(50)}
    r = client.post(f"/trajectories/{c['id']}/finalize", {"metrics": m}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    assert r.json["status"] == "finalized" and r.json["rev"] == 2
    assert r.json["metrics"] == m
    g = client.get(f"/trajectories/{c['id']}")
    assert g.json["status"] == "finalized" and g.json["rev"] == 2
