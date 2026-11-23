"""Checkpoint 3, QA round 1.

- [cp3] search_parent_id_invalid_format: GET /trajectories?parent_id=<not a uuid>
  returned 200, expected 400 (INVALID_QUERY).
- [cp1 regression] "create requires assistant before end": got 201, expected 400.
- [cp2 regression] finalize_rejects_assistant_at_end: got 200, expected 422.

The current code only rejects a lone [assistant] trajectory. QA cp2 round 3
showed that [user, assistant] must be accepted, and round 2's stricter code (which
QA accepted for these two scenarios) also rejected trajectories with no assistant
step at all. The shape still accepted wrongly is therefore a finalized trajectory
without any assistant step. Tests that previously asserted it is valid were
corrected (test_create, test_get_totals, test_reports, test_mutable,
test_qa_round1): they now use in_progress records or expect rejection.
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
def test_create_finalized_requires_assistant(client, name):
    task = f"cp3qa1_create_noasst_{name}"
    r = client.post("/trajectories", doc(task, trajectory=NO_ASSISTANT[name]))
    assert_error(r, 400, "INVALID_INPUT", "trajectory")
    d = doc(task, trajectory=NO_ASSISTANT[name])
    d["status"] = "finalized"
    r = client.post("/trajectories", d)
    assert_error(r, 400, "INVALID_INPUT", "trajectory")
    assert client.get("/trajectories?" + qs(task=task)).json == \
        {"items": [], "next_cursor": None}


@pytest.mark.parametrize("name", NAMES)
def test_create_in_progress_without_assistant_allowed(client, name):
    d = doc(f"cp3qa1_ip_noasst_{name}", trajectory=NO_ASSISTANT[name])
    d["status"] = "in_progress"
    c = create(client, d)
    assert c["final_output_tokens"] == 0 and c["final_cost"] == 0


@pytest.mark.parametrize("name", NAMES)
def test_finalize_rejects_without_assistant(client, name):
    d = doc(f"cp3qa1_fin_noasst_{name}", trajectory=NO_ASSISTANT[name])
    d["status"] = "in_progress"
    tid = create(client, d)["id"]
    r = client.post(f"/trajectories/{tid}/finalize", {"metrics": {"pass": True}},
                    headers=ifm(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    g = client.get(f"/trajectories/{tid}")
    assert g.json["status"] == "in_progress" and g.json["rev"] == 1
    assert g.json["record"]["metrics"] == {}
    # once an assistant step is appended, finalize succeeds
    r = client.post(f"/trajectories/{tid}/steps",
                    {"steps": [asst(10, 0.002, 5, "a")]}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    r = client.post(f"/trajectories/{tid}/finalize", {}, headers=ifm(2))
    assert r.status == 200, (r.status, r.json)
    assert r.json["status"] == "finalized" and r.json["rev"] == 3
