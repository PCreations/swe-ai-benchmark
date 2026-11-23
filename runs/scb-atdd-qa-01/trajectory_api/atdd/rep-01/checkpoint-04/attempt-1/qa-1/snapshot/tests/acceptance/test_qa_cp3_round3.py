"""Checkpoint 3, QA round 3.

Failing QA scenarios (all finalized-status flows):
- cp2: create_finalized_trajectory_default, get_finalized_trajectory,
  hidden_create_finalized, search_status_finalized_only (400, expected 201),
  finalize_metrics_exactly_50_entries (422, expected 200).
- cp3: fork_from_finalized, fork_metrics_override_parent (400 creating the
  finalized parent, expected 201), fork_status_finalized_empty_append (422,
  expected 201), regression_fork_append_finalize_sequence (finalize 422,
  expected 200).

Common cause: the delivered code rejects finalized trajectories whose only
assistant step is the last step (e.g. [user, assistant], or a fork prefix
[system, user] + appended assistant reply). Those natural conversation shapes
must be accepted when finalized (on create, on fork, and via finalize).
"""
import pytest

from helpers import base_derived
from helpers import asst, create, doc, qs, step

SHAPES = {
    "user_assistant": [step("user", "What is 2+2?"), asst(10, 0.002, 5, "4")],
    "system_user_assistant": [step("system", "Be helpful."), step("user", "q"),
                              asst(10, 0.002, 5, "a")],
}
NAMES = sorted(SHAPES)


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


def get(client, tid):
    g = client.get(f"/trajectories/{tid}")
    assert g.status == 200, (g.status, g.json)
    return g.json


@pytest.mark.parametrize("name", NAMES)
def test_create_finalized_default_status(client, name):
    r = client.post("/trajectories", doc(f"cp3qa3_def_{name}", trajectory=SHAPES[name]))
    assert r.status == 201, (r.status, r.json)
    g = get(client, r.json["id"])
    assert g["status"] == "finalized" and g["rev"] == 1
    assert base_derived(g["derived"]) == {"steps": len(SHAPES[name]), "final_output_tokens": 10,
                            "final_cost": 0.002}


@pytest.mark.parametrize("name", NAMES)
def test_create_explicit_finalized(client, name):
    d = doc(f"cp3qa3_exp_{name}", trajectory=SHAPES[name])
    d["status"] = "finalized"
    r = client.post("/trajectories", d)
    assert r.status == 201, (r.status, r.json)
    assert get(client, r.json["id"])["status"] == "finalized"


def test_search_status_finalized_only(client):
    task = "cp3qa3_search_status"
    fin = create(client, doc(task, trajectory=SHAPES["user_assistant"]))
    ip_doc = doc(task, trajectory=SHAPES["user_assistant"])
    ip_doc["status"] = "in_progress"
    ip = create(client, ip_doc)
    r = client.get("/trajectories?" + qs(task=task, status="finalized"))
    assert r.status == 200
    assert [it["id"] for it in r.json["items"]] == [fin["id"]]
    r = client.get("/trajectories?" + qs(task=task, status="in_progress"))
    assert [it["id"] for it in r.json["items"]] == [ip["id"]]


@pytest.mark.parametrize("name", NAMES)
def test_finalize_metrics_exactly_50_entries(client, name):
    d = doc(f"cp3qa3_fin50_{name}", trajectory=SHAPES[name])
    d["status"] = "in_progress"
    c = create(client, d)
    m = {f"metric_{i:02d}": i for i in range(50)}
    r = client.post(f"/trajectories/{c['id']}/finalize", {"metrics": m}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    assert r.json["status"] == "finalized" and r.json["rev"] == 2
    assert r.json["metrics"] == m
    assert r.json["final_output_tokens"] == 10


def test_fork_from_finalized_parent(client):
    p = create(client, doc("cp3qa3_fork_fin", trajectory=SHAPES["system_user_assistant"]))
    r = client.post(f"/trajectories/{p['id']}/fork", {"up_to_step": 1}, headers=ifm(1))
    assert r.status == 201, (r.status, r.json)
    assert r.json["status"] == "in_progress" and r.json["steps"] == 2
    assert r.json["lineage"]["parent_id"] == p["id"]


def test_fork_metrics_override_parent(client):
    p = create(client, doc("cp3qa3_fork_metrics", metrics={"pass": False, "score": 1},
                           trajectory=SHAPES["user_assistant"]))
    r = client.post(f"/trajectories/{p['id']}/fork",
                    {"up_to_step": 1, "metrics": {"pass": True}}, headers=ifm(1))
    assert r.status == 201, (r.status, r.json)
    assert r.json["metrics"] == {"pass": True}
    assert get(client, p["id"])["record"]["metrics"] == {"pass": False, "score": 1}


@pytest.mark.parametrize("name", NAMES)
def test_fork_status_finalized_empty_append(client, name):
    d = doc(f"cp3qa3_fork_fin_empty_{name}",
            trajectory=SHAPES[name] + [step("environment", "graded")])
    d["status"] = "in_progress"
    p = create(client, d)
    up_to = len(SHAPES[name]) - 1  # the (only) assistant step
    r = client.post(f"/trajectories/{p['id']}/fork",
                    {"up_to_step": up_to, "status": "finalized", "append": []},
                    headers=ifm(1))
    assert r.status == 201, (r.status, r.json)
    assert r.json["status"] == "finalized" and r.json["rev"] == 1
    assert r.json["steps"] == up_to + 1 and r.json["final_output_tokens"] == 10


def test_fork_append_finalize_sequence(client):
    d = doc("cp3qa3_fork_seq", trajectory=SHAPES["system_user_assistant"])
    p = create(client, d)
    r = client.post(f"/trajectories/{p['id']}/fork",
                    {"up_to_step": 1, "append": [asst(30, 0.01, 4, "retry")]},
                    headers=ifm(1))
    assert r.status == 201, (r.status, r.json)
    fid = r.json["id"]
    assert r.json["steps"] == 3 and r.json["final_output_tokens"] == 30
    r = client.post(f"/trajectories/{fid}/finalize", {"metrics": {"pass": True}},
                    headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    assert r.json["status"] == "finalized" and r.json["rev"] == 2
    assert r.json["steps"] == 3 and r.json["final_output_tokens"] == 30
