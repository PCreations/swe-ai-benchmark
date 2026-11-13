import re

import pytest

from conftest import Client, Server, make_doc, step

UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def assert_json(resp):
    ct = resp.content_type.lower().replace(" ", "")
    assert ct.startswith("application/json"), resp.content_type
    assert "charset=utf-8" in ct, resp.content_type


def assert_error(resp, status, code, field_path="__any__"):
    assert resp.status == status, (resp.status, resp.body)
    assert_json(resp)
    body = resp.json()
    assert set(body.keys()) == {"error"}
    err = body["error"]
    assert err["code"] == code
    assert isinstance(err["message"], str) and err["message"]
    assert "field_path" in err
    if field_path != "__any__":
        assert err["field_path"] == field_path


# ---------- startup ----------

def test_ready_line_format(server):
    assert server.ready_line == "READY agent_trajectories_api 127.0.0.1 %d" % server.port


def test_ready_line_defaults_address():
    s = Server()
    s.start(extra_args=["--port", str(s.port)])
    try:
        assert s.ready_line == "READY agent_trajectories_api 0.0.0.0 %d" % s.port
        r = Client("http://127.0.0.1:%d" % s.port).get("/trajectories")
        assert r.status == 200
    finally:
        s.stop()


# ---------- create ----------

def test_create_valid_example(client):
    doc = make_doc()
    r = client.post("/trajectories", doc)
    assert r.status == 201, r.body
    assert_json(r)
    b = r.json()
    assert UUID4.match(b["id"])
    assert b["date"] == "2025-10-12T00:00:00Z"
    assert b["task"] == "cot_math_gsm8k"
    assert b["environment"] == "local-sim"
    assert b["model"] == "gpt-x-pro"
    assert b["framework"] == "my-agent-v2"
    assert b["metrics"] == {"pass": True, "score": 0.87, "notes": "ok"}
    assert b["metrics"]["pass"] is True
    assert b["steps"] == 5
    assert b["final_output_tokens"] == 28
    assert b["final_cost"] == 0.0039
    assert TS_Z.match(b["created_at"])


def test_create_unique_ids(client):
    ids = {client.post("/trajectories", make_doc()).json()["id"] for _ in range(3)}
    assert len(ids) == 3


def test_create_no_assistant_steps_zero_totals(client):
    doc = make_doc(trajectory=[step("user", "hi"), step("environment", "env")], metrics={})
    r = client.post("/trajectories", doc)
    assert r.status == 201, r.body
    b = r.json()
    assert b["steps"] == 2
    assert b["final_output_tokens"] == 0
    assert b["final_cost"] == 0
    assert b["metrics"] == {}


def test_create_equal_running_totals_allowed(client):
    doc = make_doc(trajectory=[
        step("assistant", "a", 1, 10, 0.5),
        step("assistant", "b", 1, 10, 0.5),
    ])
    r = client.post("/trajectories", doc)
    assert r.status == 201, r.body
    assert r.json()["final_output_tokens"] == 10
    assert r.json()["final_cost"] == 0.5


def test_metrics_echoed_exactly(client):
    metrics = {"i": 3, "f": 1.5, "b": False, "s": "text", "neg": -2}
    r = client.post("/trajectories", make_doc(metrics=metrics))
    assert r.status == 201
    got = r.json()["metrics"]
    assert got == metrics
    assert got["b"] is False
    assert isinstance(got["i"], int) and not isinstance(got["i"], bool)
    assert isinstance(got["f"], float)


def test_get_returns_original_record_and_derived(client):
    doc = make_doc()
    created = client.post("/trajectories", doc).json()
    r = client.get("/trajectories/" + created["id"])
    assert r.status == 200
    assert_json(r)
    b = r.json()
    assert b["id"] == created["id"]
    # status/rev were added in a later checkpoint; the original fields must still match exactly.
    for k, v in doc.items():
        assert b["record"][k] == v
    for k, v in {"steps": 5, "final_output_tokens": 28, "final_cost": 0.0039}.items():
        assert b["derived"][k] == v


def test_get_not_found(client):
    r = client.get("/trajectories/2f6d1f7c-7a71-4d8e-a2ae-2b7a5b3d6c44")
    assert_error(r, 404, "NOT_FOUND")


def test_totals_not_found(client):
    r = client.get("/trajectories/2f6d1f7c-7a71-4d8e-a2ae-2b7a5b3d6c44/totals")
    assert_error(r, 404, "NOT_FOUND")


def test_running_totals_example(client):
    tid = client.post("/trajectories", make_doc()).json()["id"]
    r = client.get("/trajectories/%s/totals" % tid)
    assert r.status == 200
    assert_json(r)
    b = r.json()
    assert b["id"] == tid
    expected = [
        (0, "system", 0, 0.0),
        (1, "user", 0, 0.0),
        (2, "assistant", 20, 0.0025),
        (3, "environment", 20, 0.0025),
        (4, "assistant", 28, 0.0039),
    ]
    assert len(b["running_totals"]) == len(expected)
    for row, (i, role, tok, cost) in zip(b["running_totals"], expected):
        assert row["step_index"] == i
        assert row["role"] == role
        assert row["cumulative_output_tokens"] == tok
        assert row["cumulative_cost"] == cost


# ---------- validation ----------

def test_invalid_running_totals_output_tokens(client):
    doc = make_doc(metrics={}, trajectory=[
        step("assistant", "Step 1", 5, 10, 0.001),
        step("assistant", "Step 2", 2, 9, 0.0009),
    ])
    r = client.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", "trajectory[1].output_tokens")


def test_invalid_running_totals_cost(client):
    doc = make_doc(trajectory=[
        step("assistant", "Step 1", 5, 10, 0.002),
        step("user", "u"),
        step("assistant", "Step 2", 2, 12, 0.001),
    ])
    r = client.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", "trajectory[2].cost")


def _with_step(s, index=2):
    doc = make_doc()
    doc["trajectory"][index] = s
    return doc


@pytest.mark.parametrize("bad_step,path", [
    (step("assistant", "a", None, 20, 0.0025), "trajectory[2].input_tokens"),
    (step("assistant", "a", 12, None, 0.0025), "trajectory[2].output_tokens"),
    (step("assistant", "a", 12, 20, None), "trajectory[2].cost"),
    (step("assistant", "a", -1, 20, 0.0025), "trajectory[2].input_tokens"),
    (step("assistant", "a", 12, -1, 0.0025), "trajectory[2].output_tokens"),
    (step("assistant", "a", 12, 20, -0.1), "trajectory[2].cost"),
    (step("assistant", "a", 1.5, 20, 0.0025), "trajectory[2].input_tokens"),
    (step("assistant", "a", 12, 20.5, 0.0025), "trajectory[2].output_tokens"),
    (step("assistant", "a", "12", 20, 0.0025), "trajectory[2].input_tokens"),
    (step("assistant", "a", 12, 20, "0.1"), "trajectory[2].cost"),
    (step("assistant", "a", True, 20, 0.0025), "trajectory[2].input_tokens"),
    (step("assistant", "", 12, 20, 0.0025), "trajectory[2].content"),
    (step("Assistant", "a", 12, 20, 0.0025), "trajectory[2].role"),
    (step("robot", "a"), "trajectory[2].role"),
])
def test_invalid_assistant_step_fields(client, bad_step, path):
    r = client.post("/trajectories", _with_step(bad_step))
    assert_error(r, 400, "INVALID_INPUT", path)


@pytest.mark.parametrize("bad_step,path", [
    (step("user", "u", 1, None, None), "trajectory[1].input_tokens"),
    (step("user", "u", None, 0, None), "trajectory[1].output_tokens"),
    (step("user", "u", None, None, 0.0), "trajectory[1].cost"),
    (step("user", "", None, None, None), "trajectory[1].content"),
    (step("user", 5, None, None, None), "trajectory[1].content"),
])
def test_invalid_non_assistant_step_fields(client, bad_step, path):
    r = client.post("/trajectories", _with_step(bad_step, 1))
    assert_error(r, 400, "INVALID_INPUT", path)


def test_content_too_long(client):
    r = client.post("/trajectories", _with_step(step("user", "a" * 50001), 1))
    assert_error(r, 400, "INVALID_INPUT", "trajectory[1].content")


def test_content_max_length_ok(client):
    r = client.post("/trajectories", _with_step(step("user", "a" * 50000), 1))
    assert r.status == 201, r.body


def test_empty_trajectory(client):
    r = client.post("/trajectories", make_doc(trajectory=[]))
    assert_error(r, 400, "INVALID_INPUT", "trajectory")


def test_trajectory_not_array(client):
    r = client.post("/trajectories", make_doc(trajectory={"role": "user"}))
    assert_error(r, 400, "INVALID_INPUT", "trajectory")


@pytest.mark.parametrize("field", ["task", "environment", "model", "framework"])
@pytest.mark.parametrize("value", ["", None, 5, "x" * 201])
def test_invalid_string_fields(client, field, value):
    r = client.post("/trajectories", make_doc(**{field: value}))
    assert_error(r, 400, "INVALID_INPUT", field)


@pytest.mark.parametrize("field", ["task", "environment", "model", "framework", "date", "trajectory"])
def test_missing_required_field(client, field):
    doc = make_doc()
    del doc[field]
    r = client.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", field)


def test_string_field_max_length_ok(client):
    r = client.post("/trajectories", make_doc(task="t" * 200))
    assert r.status == 201, r.body


@pytest.mark.parametrize("value", [
    "2025-10-12T00:00:00",          # no Z
    "2025-10-12T00:00:00+00:00",    # offset rather than Z
    "2025-10-12",                    # date only
    "not-a-date",
    "2025-13-40T00:00:00Z",
    20251012,
    None,
    "2999-01-01T00:00:00Z",         # in the future
])
def test_invalid_date(client, value):
    r = client.post("/trajectories", make_doc(date=value))
    assert_error(r, 400, "INVALID_INPUT", "date")


@pytest.mark.parametrize("metrics", [
    {"a": [1, 2]},
    {"a": {"b": 1}},
    {"a": None},
])
def test_invalid_metric_values(client, metrics):
    r = client.post("/trajectories", make_doc(metrics=metrics))
    assert_error(r, 400, "INVALID_INPUT")
    assert r.json()["error"]["field_path"] in ("metrics.a", "metrics")


@pytest.mark.parametrize("metrics", [[], "x", None, 1])
def test_metrics_not_object(client, metrics):
    r = client.post("/trajectories", make_doc(metrics=metrics))
    assert_error(r, 400, "INVALID_INPUT", "metrics")


def test_metrics_empty_key(client):
    r = client.post("/trajectories", make_doc(metrics={"": 1}))
    assert_error(r, 400, "INVALID_INPUT")


def test_metrics_key_too_long(client):
    r = client.post("/trajectories", make_doc(metrics={"k" * 65: 1}))
    assert_error(r, 400, "INVALID_INPUT")


def test_metrics_key_max_length_ok(client):
    r = client.post("/trajectories", make_doc(metrics={"k" * 64: 1}))
    assert r.status == 201, r.body


def test_metrics_too_many_entries(client):
    r = client.post("/trajectories", make_doc(metrics={"k%d" % i: i for i in range(51)}))
    assert_error(r, 400, "INVALID_INPUT", "metrics")


def test_metrics_max_entries_ok(client):
    r = client.post("/trajectories", make_doc(metrics={"k%d" % i: i for i in range(50)}))
    assert r.status == 201, r.body


def test_step_not_object(client):
    doc = make_doc()
    doc["trajectory"][1] = "hello"
    r = client.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", "trajectory[1]")


def test_invalid_json_body(client):
    r = client.post("/trajectories", raw=b"{not json", headers={"Content-Type": "application/json"})
    assert_error(r, 400, "INVALID_INPUT", None)


def test_body_not_object(client):
    r = client.post("/trajectories", raw=b"[1,2,3]", headers={"Content-Type": "application/json"})
    assert_error(r, 400, "INVALID_INPUT", None)


def test_unsupported_media_type(client):
    r = client.post("/trajectories", raw=b"hello", headers={"Content-Type": "text/plain"})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE", None)


def test_json_with_charset_accepted(client):
    import json
    r = client.post("/trajectories", raw=json.dumps(make_doc()).encode(),
                    headers={"Content-Type": "application/json; charset=utf-8"})
    assert r.status == 201, r.body


def test_payload_too_large(client):
    doc = make_doc()
    doc["metrics"] = {"blob": "a" * (5 * 1024 * 1024 + 100)}
    r = client.post("/trajectories", doc)
    assert_error(r, 413, "PAYLOAD_TOO_LARGE", None)


def test_invalid_doc_not_stored(client):
    client.post("/trajectories", make_doc(task=""))
    r = client.get("/trajectories")
    assert r.status == 200
    assert r.json()["items"] == []
