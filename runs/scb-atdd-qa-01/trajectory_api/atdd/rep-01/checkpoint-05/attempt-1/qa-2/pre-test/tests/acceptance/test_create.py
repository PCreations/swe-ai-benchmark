import json

import pytest

from helpers import (TS_RE, UUID4_RE, assert_error, asst, clone, create, doc,
                     example_doc, step)


def test_create_example(client):
    d = example_doc("create_example")
    r = client.post("/trajectories", d)
    assert r.status == 201
    assert r.content_type.replace(" ", "").lower() == "application/json;charset=utf-8"
    b = r.json
    assert UUID4_RE.match(b["id"])
    assert TS_RE.match(b["created_at"])
    expected = {
        "id": b["id"], "created_at": b["created_at"],
        "date": "2025-10-12T00:00:00Z", "task": "create_example",
        "environment": "local-sim", "model": "gpt-x-pro", "framework": "my-agent-v2",
        "metrics": {"pass": True, "score": 0.87, "notes": "ok"},
        "steps": 5, "final_output_tokens": 28, "final_cost": 0.0039,
    }
    # checkpoint 2 may add status/rev to the create response
    extra = {k: b.pop(k) for k in ("status", "rev") if k in b}
    assert extra.get("status", "finalized") == "finalized"
    assert extra.get("rev", 1) == 1
    # checkpoint 4: environment_version is always present (null: no grammar
    # for "local-sim"); tool_call_count may be added as a convenience field
    assert b.pop("environment_version") is None
    assert b.pop("tool_call_count", 0) == 0
    assert b == expected
    assert b["metrics"]["pass"] is True


def test_ids_unique(client):
    a = create(client, doc("ids_unique"))
    b = create(client, doc("ids_unique"))
    assert a["id"] != b["id"]


def test_no_assistant_steps_finals_zero(client):
    # in_progress record (no-assistant trajectories are also valid when finalized)
    d = doc("no_asst", trajectory=[step("user", "hi"), step("environment", "ok")])
    d["status"] = "in_progress"
    b = create(client, d)
    assert b["steps"] == 2
    assert b["final_output_tokens"] == 0
    assert b["final_cost"] == 0


def test_metrics_echo_exact(client):
    m = {"i": 3, "f": 1.5, "t": True, "fa": False, "s": "str", "zero": 0}
    b = create(client, doc("metrics_echo", metrics=m))
    assert b["metrics"] == m
    assert b["metrics"]["t"] is True and b["metrics"]["fa"] is False
    assert isinstance(b["metrics"]["i"], int) and not isinstance(b["metrics"]["i"], bool)


def test_charset_content_type_accepted(client):
    r = client.post("/trajectories", doc("charset_ct"),
                    headers={"Content-Type": "application/json; charset=utf-8"})
    assert r.status == 201


def test_equal_running_totals_allowed(client):
    # cp4 QA round 2: a user step must precede the first assistant step
    d = doc("eq_totals", trajectory=[step("user", "q"), asst(10, 0.1), asst(10, 0.1)])
    b = create(client, d)
    assert b["final_output_tokens"] == 10 and b["final_cost"] == 0.1


def test_example_2_invalid_running_totals(client):
    d = doc("bad_totals", trajectory=[
        asst(10, 0.001, 5, "Step 1"), asst(9, 0.0009, 2, "Step 2")])
    r = client.post("/trajectories", d)
    assert_error(r, 400, "INVALID_INPUT", "trajectory[1].output_tokens")
    assert r.content_type.replace(" ", "").lower() == "application/json;charset=utf-8"


def test_decreasing_cost(client):
    d = doc("bad_cost", trajectory=[asst(10, 0.5), step("user", "u"), asst(12, 0.4)])
    assert_error(client.post("/trajectories", d), 400, "INVALID_INPUT", "trajectory[2].cost")


def _mut(fn):
    d = doc("invalid_case")
    fn(d)
    return d


INVALID = [
    ("missing_date", lambda d: d.pop("date"), "date"),
    ("date_no_z", lambda d: d.update(date="2025-10-12T00:00:00"), "date"),
    ("date_offset", lambda d: d.update(date="2025-10-12T00:00:00+00:00"), "date"),
    ("date_garbage", lambda d: d.update(date="yesterday"), "date"),
    ("date_future", lambda d: d.update(date="2999-01-01T00:00:00Z"), "date"),
    ("date_number", lambda d: d.update(date=12345), "date"),
    ("task_empty", lambda d: d.update(task=""), "task"),
    ("task_missing", lambda d: d.pop("task"), "task"),
    ("task_too_long", lambda d: d.update(task="a" * 201), "task"),
    ("env_number", lambda d: d.update(environment=5), "environment"),
    ("model_null", lambda d: d.update(model=None), "model"),
    ("framework_empty", lambda d: d.update(framework=""), "framework"),
    ("metrics_list", lambda d: d.update(metrics=[1]), "metrics"),
    ("metrics_nested", lambda d: d.update(metrics={"a": {"b": 1}}), "metrics.a"),
    ("metrics_array_val", lambda d: d.update(metrics={"a": [1]}), "metrics.a"),
    ("metrics_null_val", lambda d: d.update(metrics={"a": None}), "metrics.a"),
    ("metrics_too_many", lambda d: d.update(metrics={f"k{i}": i for i in range(51)}), "__any__"),
    ("metrics_key_empty", lambda d: d.update(metrics={"": 1}), "__any__"),
    ("metrics_key_long", lambda d: d.update(metrics={"k" * 65: 1}), "__any__"),
    ("traj_empty", lambda d: d.update(trajectory=[]), "trajectory"),
    ("traj_not_list", lambda d: d.update(trajectory={}), "trajectory"),
    ("traj_missing", lambda d: d.pop("trajectory"), "trajectory"),
    ("role_bad", lambda d: d["trajectory"][0].update(role="User"), "trajectory[0].role"),
    ("role_unknown", lambda d: d["trajectory"][0].update(role="tool"), "trajectory[0].role"),
    ("content_empty", lambda d: d["trajectory"][0].update(content=""), "trajectory[0].content"),
    ("content_number", lambda d: d["trajectory"][0].update(content=3), "trajectory[0].content"),
    ("content_too_long", lambda d: d["trajectory"][0].update(content="a" * 50001), "trajectory[0].content"),
    ("user_tokens_set", lambda d: d["trajectory"][0].update(input_tokens=1), "trajectory[0].input_tokens"),
    ("user_output_set", lambda d: d["trajectory"][0].update(output_tokens=0), "trajectory[0].output_tokens"),
    ("user_cost_set", lambda d: d["trajectory"][0].update(cost=0.0), "trajectory[0].cost"),
    ("asst_input_null", lambda d: d["trajectory"][1].update(input_tokens=None), "trajectory[1].input_tokens"),
    ("asst_output_null", lambda d: d["trajectory"][1].update(output_tokens=None), "trajectory[1].output_tokens"),
    ("asst_cost_null", lambda d: d["trajectory"][1].update(cost=None), "trajectory[1].cost"),
    ("asst_input_neg", lambda d: d["trajectory"][1].update(input_tokens=-1), "trajectory[1].input_tokens"),
    ("asst_output_float", lambda d: d["trajectory"][1].update(output_tokens=1.5), "trajectory[1].output_tokens"),
    ("asst_output_str", lambda d: d["trajectory"][1].update(output_tokens="10"), "trajectory[1].output_tokens"),
    ("asst_output_bool", lambda d: d["trajectory"][1].update(output_tokens=True), "trajectory[1].output_tokens"),
    ("asst_cost_neg", lambda d: d["trajectory"][1].update(cost=-0.1), "trajectory[1].cost"),
    ("asst_cost_str", lambda d: d["trajectory"][1].update(cost="0.1"), "trajectory[1].cost"),
    ("step_not_object", lambda d: d["trajectory"].__setitem__(0, "hi"), "trajectory[0]"),
]


@pytest.mark.parametrize("name,mutate,path", INVALID, ids=[c[0] for c in INVALID])
def test_invalid_input(client, name, mutate, path):
    r = client.post("/trajectories", _mut(mutate))
    assert_error(r, 400, "INVALID_INPUT", path)


def test_body_not_object(client):
    assert_error(client.post("/trajectories", [1, 2]), 400, "INVALID_INPUT")


def test_malformed_json(client):
    r = client.post("/trajectories", raw=b"{not json",
                    headers={"Content-Type": "application/json"})
    assert_error(r, 400, "INVALID_INPUT")


def test_unsupported_media_type(client):
    r = client.post("/trajectories", raw=json.dumps(doc("ct")).encode(),
                    headers={"Content-Type": "text/plain"})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE", None)


def test_missing_content_type(client):
    r = client.post("/trajectories", raw=json.dumps(doc("ct")).encode(), headers={})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE", None)


def test_payload_too_large(client):
    d = doc("too_large", metrics={"big": "a" * (5 * 1024 * 1024 + 100)})
    r = client.post("/trajectories", d)
    assert_error(r, 413, "PAYLOAD_TOO_LARGE", None)


def test_invalid_not_stored(client):
    client.post("/trajectories", doc("never_stored", date="2999-01-01T00:00:00Z"))
    r = client.get("/trajectories?task=never_stored")
    assert r.status == 200 and r.json["items"] == []
