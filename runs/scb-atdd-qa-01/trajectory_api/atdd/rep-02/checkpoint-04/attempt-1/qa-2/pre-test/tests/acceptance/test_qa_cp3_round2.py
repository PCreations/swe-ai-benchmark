"""Checkpoint 3, QA round 2.

QA failures: every scenario that creates/finalizes/forks a basic trajectory
whose only assistant step is the last step (e.g. [user, assistant]) got
400 (create) / 422 (finalize, finalized fork), expected success:
- cp2: create_finalized_trajectory_default, get_finalized_trajectory,
  hidden_create_finalized, search_status_finalized_only,
  finalize_metrics_exactly_50_entries.
- cp3: fork_from_finalized, fork_metrics_override_parent,
  fork_status_finalized_empty_append, hidden_create_finalized,
  regression_fork_append_finalize_sequence.

This is the same failure set as checkpoint 2 QA round 3, which also accepted
[user, assistant]. So that shape is valid on create, at finalization,
and for finalized-on-create forks. Rejection cases in test_qa_cp3_round1.py
were narrowed to match.
"""
from conftest import asst, make_doc, null_step


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


BASIC = [null_step("user", "What is 2+2?"), asst("The answer is 4.", 10, 15, 0.002)]
SYS_BASIC = [null_step("system", "You are helpful."),
             null_step("user", "What is 2+2?"), asst("4", 12, 20, 0.0025)]


def field(body, name):
    rec = body.get("record") or {}
    return body.get(name, rec.get(name))


def test_create_finalized_default_basic(server):
    r = server.post("/trajectories", make_doc(trajectory=BASIC))
    assert r.status == 201, (r.status, r.raw)
    g = server.get(f"/trajectories/{r.json['id']}")
    assert g.status == 200
    assert field(g.json, "status") == "finalized"
    assert field(g.json, "rev") == 1


def test_create_explicit_finalized_system_user_assistant(server):
    r = server.post("/trajectories", make_doc(status="finalized", trajectory=SYS_BASIC))
    assert r.status == 201, (r.status, r.raw)


def test_search_status_finalized_only(server):
    f = server.create(make_doc(trajectory=BASIC))
    server.create(make_doc(status="in_progress", trajectory=BASIC))
    r = server.get("/trajectories", params={"status": "finalized"})
    assert r.status == 200, (r.status, r.raw)
    assert [i["id"] for i in r.json["items"]] == [f["id"]]


def test_finalize_metrics_exactly_50_entries_basic(server):
    c = server.create(make_doc(status="in_progress", trajectory=BASIC))
    r = server.post(f"/trajectories/{c['id']}/finalize",
                    {"metrics": {f"m{i}": i for i in range(50)}}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["rev"] == 2


def test_fork_from_finalized_parent(server):
    p = server.create(make_doc(trajectory=BASIC))
    r = server.post(f"/trajectories/{p['id']}/fork", {"up_to_step": 1}, headers=im(1))
    assert r.status == 201, (r.status, r.raw)
    assert r.json["status"] == "in_progress"
    assert r.json["steps"] == 2
    assert r.json["lineage"]["parent_id"] == p["id"]


def test_fork_metrics_override_parent(server):
    p = server.create(make_doc(trajectory=BASIC))
    r = server.post(f"/trajectories/{p['id']}/fork",
                    {"up_to_step": 1, "metrics": {"pass": False}}, headers=im(1))
    assert r.status == 201, (r.status, r.raw)
    assert r.json["metrics"] == {"pass": False}


def test_fork_status_finalized_empty_append(server):
    p = server.create(make_doc(status="in_progress", trajectory=SYS_BASIC))
    r = server.post(f"/trajectories/{p['id']}/fork",
                    {"up_to_step": 2, "status": "finalized", "append": []},
                    headers=im(1))
    assert r.status == 201, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["final_output_tokens"] == 20


def test_fork_append_finalize_sequence(server):
    p = server.create(make_doc(trajectory=BASIC))
    r = server.post(f"/trajectories/{p['id']}/fork",
                    {"up_to_step": 0, "append": [asst("retry", 5, 30, 0.004)]},
                    headers=im(1))
    assert r.status == 201, (r.status, r.raw)
    fid = r.json["id"]
    r = server.post(f"/trajectories/{fid}/finalize", {}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["rev"] == 2
