"""Checkpoint 3, QA round 1.

- [cp3] search_parent_id_invalid_format: GET /trajectories?parent_id=<not a uuid>
  returned 200, expected 400 (INVALID_QUERY).
- [cp1 regression] "create requires assistant before end": got 201, expected 400.
- [cp2 regression] finalize_rejects_assistant_at_end: got 200, expected 422.

Corrected in cp3 QA round 2: rejecting finalized trajectories without assistant
steps was wrong (create_no_assistant_steps etc. expect 201). The rejected shape
is a trajectory whose only assistant step is its last step (see
test_qa_cp2_round2.py); the no-assistant tests below now expect success.
"""
import pytest

from helpers import assert_error, asst, create, doc, qs, step

NO_ASSISTANT = {
    "user_env": [step("user", "q"), step("environment", "e")],
    "user_only": [step("user", "q")],
    "system_user": [step("system", "s"), step("user", "q")],
}
NAMES = sorted(NO_ASSISTANT)


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


@pytest.mark.parametrize("bad", [
    "not-a-uuid", "123", "00000000-0000-4000-8000-00000000000",
    "zzzzzzzz-zzzz-4zzz-8zzz-zzzzzzzzzzzz",
])
def test_search_parent_id_invalid_format(client, bad):
    r = client.get("/trajectories?" + qs(parent_id=bad))
    assert_error(r, 400, "INVALID_QUERY", "parent_id")


def test_search_parent_id_valid_format_still_ok(client):
    r = client.get("/trajectories?" + qs(parent_id="00000000-0000-4000-8000-000000000000"))
    assert r.status == 200
    assert r.json["items"] == []


@pytest.mark.parametrize("name", NAMES)
def test_create_finalized_without_assistant_allowed(client, name):
    # Corrected in cp3 QA round 2: create_no_assistant_steps / create_defaults_to_finalized
    # show finalized trajectories without assistant steps are accepted.
    task = f"cp3qa1_create_noasst_{name}"
    c = create(client, doc(task, trajectory=NO_ASSISTANT[name]))
    assert c["final_output_tokens"] == 0 and c["final_cost"] == 0
    d = doc(task, trajectory=NO_ASSISTANT[name])
    d["status"] = "finalized"
    create(client, d)
    assert len(client.get("/trajectories?" + qs(task=task)).json["items"]) == 2


@pytest.mark.parametrize("name", NAMES)
def test_create_in_progress_without_assistant_allowed(client, name):
    d = doc(f"cp3qa1_ip_noasst_{name}", trajectory=NO_ASSISTANT[name])
    d["status"] = "in_progress"
    c = create(client, d)
    assert c["final_output_tokens"] == 0 and c["final_cost"] == 0


@pytest.mark.parametrize("name", NAMES)
def test_finalize_without_assistant_allowed(client, name):
    # Corrected in cp3 QA round 2 (finalize_with_empty_metrics): finalizing a
    # trajectory without assistant steps succeeds.
    d = doc(f"cp3qa1_fin_noasst_{name}", trajectory=NO_ASSISTANT[name])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]
    r = client.post(f"/trajectories/{tid}/finalize", {"metrics": {}}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    assert r.json["status"] == "finalized" and r.json["rev"] == 2
    assert r.json["metrics"] == {} and r.json["final_output_tokens"] == 0
