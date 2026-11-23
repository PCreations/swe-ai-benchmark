from helpers import base_derived
from helpers import UUID4_RE, assert_error, asst, create, doc, example_doc, step


def test_get_by_id(client):
    d = example_doc("get_by_id")
    c = create(client, d)
    r = client.get(f"/trajectories/{c['id']}")
    assert r.status == 200
    assert r.content_type.replace(" ", "").lower() == "application/json;charset=utf-8"
    # checkpoint 2 adds status/rev, checkpoint 3 adds lineage to the GET response
    # (location not fixed by spec); checkpoint 4 adds environment_version and
    # derived.tool_calls / derived.tool_call_count
    # cp4 QA round 2: the read also exposes the top-level "environment".
    # checkpoint 5: derived.wd / derived.exec_log
    extra = ("status", "rev", "lineage", "environment_version", "tool_calls",
             "tool_call_count", "wd", "exec_log")
    assert r.json["environment"] == d["environment"]
    body = dict(r.json)
    body.pop("environment")
    for k in extra:
        body.pop(k, None)
    body["record"] = {k: v for k, v in body["record"].items() if k not in extra}
    if isinstance(body.get("derived"), dict):
        body["derived"] = {k: v for k, v in body["derived"].items()
                           if k not in extra}
    assert body == {
        "id": c["id"],
        "record": d,
        "derived": {"steps": 5, "final_output_tokens": 28, "final_cost": 0.0039},
    }


def test_get_no_assistant(client):
    # in_progress record (no-assistant trajectories are also valid when finalized)
    d = doc("get_no_asst", trajectory=[step("user", "hi")])
    d["status"] = "in_progress"
    c = create(client, d)
    r = client.get(f"/trajectories/{c['id']}")
    assert base_derived(r.json["derived"]) == {"steps": 1, "final_output_tokens": 0, "final_cost": 0}


def test_get_not_found(client):
    r = client.get("/trajectories/00000000-0000-4000-8000-000000000000")
    assert_error(r, 404, "NOT_FOUND")


def test_get_not_found_garbage_id(client):
    r = client.get("/trajectories/not-a-uuid")
    assert r.status in (400, 404)
    assert "error" in r.json


def test_totals_example(client):
    c = create(client, example_doc("totals_example"))
    r = client.get(f"/trajectories/{c['id']}/totals")
    assert r.status == 200
    assert r.json == {
        "id": c["id"],
        "running_totals": [
            {"step_index": 0, "role": "system", "cumulative_output_tokens": 0, "cumulative_cost": 0.0},
            {"step_index": 1, "role": "user", "cumulative_output_tokens": 0, "cumulative_cost": 0.0},
            {"step_index": 2, "role": "assistant", "cumulative_output_tokens": 20, "cumulative_cost": 0.0025},
            {"step_index": 3, "role": "environment", "cumulative_output_tokens": 20, "cumulative_cost": 0.0025},
            {"step_index": 4, "role": "assistant", "cumulative_output_tokens": 28, "cumulative_cost": 0.0039},
        ],
    }
    for row in r.json["running_totals"]:
        assert isinstance(row["cumulative_output_tokens"], int)


def test_totals_not_found(client):
    r = client.get("/trajectories/00000000-0000-4000-8000-000000000000/totals")
    assert_error(r, 404, "NOT_FOUND")
