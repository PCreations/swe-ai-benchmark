import json

import pytest

from conftest import Server
from traj_helpers import (UUID4_RE, ZTS_RE, asst, assert_error, example_doc,
                          simple_doc, step)


# ---------------------------------------------------------------- startup

def test_ready_line_with_explicit_args():
    s = Server(address="127.0.0.1").start()
    try:
        assert s.ready_line == "READY agent_trajectories_api 127.0.0.1 %d" % s.port
    finally:
        s.stop()


# ---------------------------------------------------------------- create

def test_create_valid_example(server):
    r = server.post("/trajectories", example_doc(task="create_example"))
    assert r.status == 201, r.raw
    assert r.content_type.lower().replace(" ", "") == "application/json;charset=utf-8"
    b = r.json
    assert UUID4_RE.match(b["id"])
    assert b["date"] == "2025-10-12T00:00:00Z"
    assert b["task"] == "create_example"
    assert b["environment"] == "local-sim"
    assert b["model"] == "gpt-x-pro"
    assert b["framework"] == "my-agent-v2"
    assert b["metrics"] == {"pass": True, "score": 0.87, "notes": "ok"}
    assert b["metrics"]["pass"] is True
    assert b["steps"] == 5
    assert b["final_output_tokens"] == 28
    assert b["final_cost"] == 0.0039
    assert isinstance(b["final_cost"], float)
    assert isinstance(b["created_at"], str) and ZTS_RE.match(b["created_at"])


def test_create_ids_unique(server):
    a = server.post("/trajectories", simple_doc("ids_unique"))
    b = server.post("/trajectories", simple_doc("ids_unique"))
    assert a.status == 201 and b.status == 201
    assert a.json["id"] != b.json["id"]


def test_create_without_assistant_steps_has_zero_finals(server):
    doc = simple_doc("no_assistant", trajectory=[step("user", "hi"), step("environment", "ok")])
    r = server.post("/trajectories", doc)
    assert r.status == 201, r.raw
    assert r.json["steps"] == 2
    assert r.json["final_output_tokens"] == 0
    assert r.json["final_cost"] == 0


def test_create_empty_metrics_ok(server):
    r = server.post("/trajectories", simple_doc("empty_metrics", metrics={}))
    assert r.status == 201, r.raw
    assert r.json["metrics"] == {}


def test_metrics_echoed_exactly(server):
    metrics = {"flag": False, "n": 3, "f": 1.5, "s": "text", "neg": -2}
    r = server.post("/trajectories", simple_doc("metrics_echo", metrics=metrics))
    assert r.status == 201, r.raw
    m = r.json["metrics"]
    assert m == metrics
    assert m["flag"] is False
    assert isinstance(m["n"], int) and not isinstance(m["n"], bool)
    assert isinstance(m["f"], float)


def test_equal_cumulative_totals_allowed(server):
    doc = simple_doc("equal_totals", trajectory=[
        asst("a", 1, 10, 0.1),
        asst("b", 1, 10, 0.1),
    ])
    r = server.post("/trajectories", doc)
    assert r.status == 201, r.raw
    assert r.json["final_output_tokens"] == 10
    assert r.json["final_cost"] == 0.1


def test_zero_values_allowed_for_assistant(server):
    doc = simple_doc("zero_vals", trajectory=[asst("a", 0, 0, 0)])
    r = server.post("/trajectories", doc)
    assert r.status == 201, r.raw
    assert r.json["final_output_tokens"] == 0
    assert r.json["final_cost"] == 0


# ---------------------------------------------------------------- validation

def test_invalid_running_totals_example(server):
    doc = simple_doc("bad_totals", trajectory=[
        asst("Step 1", 5, 10, 0.001),
        asst("Step 2", 2, 9, 0.0009),
    ])
    r = server.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", "trajectory[1].output_tokens")


def test_decreasing_cost_rejected(server):
    doc = simple_doc("bad_cost", trajectory=[
        asst("Step 1", 5, 10, 0.002),
        step("user", "more"),
        asst("Step 2", 2, 12, 0.001),
    ])
    r = server.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", "trajectory[2].cost")


@pytest.mark.parametrize("field", ["date", "task", "environment", "model", "framework",
                                   "metrics", "trajectory"])
def test_missing_top_level_field(server, field):
    doc = simple_doc("missing_" + field)
    del doc[field]
    r = server.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", field)


@pytest.mark.parametrize("field", ["task", "environment", "model", "framework"])
def test_empty_string_fields_rejected(server, field):
    doc = simple_doc("empty_" + field)
    doc[field] = ""
    r = server.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", field)


@pytest.mark.parametrize("field", ["task", "environment", "model", "framework"])
def test_non_string_fields_rejected(server, field):
    doc = simple_doc("nonstr_" + field)
    doc[field] = 123
    r = server.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", field)


@pytest.mark.parametrize("field", ["task", "environment", "model", "framework"])
def test_string_length_limit(server, field):
    ok = simple_doc("len_ok")
    ok[field] = "x" * 200
    assert server.post("/trajectories", ok).status == 201
    bad = simple_doc("len_bad")
    bad[field] = "x" * 201
    assert_error(server.post("/trajectories", bad), 400, "INVALID_INPUT", field)


@pytest.mark.parametrize("date", [
    "2025-10-12T00:00:00",          # no Z
    "2025-10-12T00:00:00+00:00",    # offset instead of Z
    "2025-10-12",                   # date only
    "not-a-date",
    "2025-13-40T00:00:00Z",
    "",
])
def test_invalid_date_rejected(server, date):
    doc = simple_doc("bad_date", date=date)
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT", "date")


def test_non_string_date_rejected(server):
    doc = simple_doc("bad_date_type")
    doc["date"] = 1700000000
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT", "date")


def test_future_date_rejected(server):
    doc = simple_doc("future", date="2999-01-01T00:00:00Z")
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT", "date")


def test_empty_trajectory_rejected(server):
    doc = simple_doc("empty_traj", trajectory=[])
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT", "trajectory")


def test_trajectory_not_array_rejected(server):
    doc = simple_doc("traj_obj")
    doc["trajectory"] = {"role": "user"}
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT", "trajectory")


@pytest.mark.parametrize("role", ["Assistant", "USER", "tool", "", None])
def test_invalid_role_rejected(server, role):
    doc = simple_doc("bad_role", trajectory=[step("user", "q"), step(role, "x")])
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT", "trajectory[1].role")


def test_empty_content_rejected(server):
    doc = simple_doc("empty_content", trajectory=[step("user", "")])
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT",
                 "trajectory[0].content")


def test_non_string_content_rejected(server):
    doc = simple_doc("nonstr_content", trajectory=[step("user", 5)])
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT",
                 "trajectory[0].content")


def test_content_length_limit(server):
    ok = simple_doc("content_ok", trajectory=[step("user", "a" * 50000)])
    assert server.post("/trajectories", ok).status == 201
    bad = simple_doc("content_bad", trajectory=[step("user", "a" * 50001)])
    assert_error(server.post("/trajectories", bad), 400, "INVALID_INPUT",
                 "trajectory[0].content")


@pytest.mark.parametrize("field", ["input_tokens", "output_tokens", "cost"])
def test_assistant_null_numbers_rejected(server, field):
    s = asst("a", 1, 2, 0.1)
    s[field] = None
    doc = simple_doc("asst_null", trajectory=[step("user", "q"), s])
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT",
                 "trajectory[1]." + field)


@pytest.mark.parametrize("field", ["input_tokens", "output_tokens", "cost"])
def test_assistant_negative_numbers_rejected(server, field):
    s = asst("a", 1, 2, 0.1)
    s[field] = -1
    doc = simple_doc("asst_neg", trajectory=[s])
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT",
                 "trajectory[0]." + field)


@pytest.mark.parametrize("field,value", [
    ("input_tokens", 1.5),
    ("output_tokens", 2.5),
    ("input_tokens", "3"),
    ("output_tokens", True),
    ("cost", "0.1"),
    ("cost", True),
])
def test_assistant_bad_number_types_rejected(server, field, value):
    s = asst("a", 1, 2, 0.1)
    s[field] = value
    doc = simple_doc("asst_type", trajectory=[s])
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT",
                 "trajectory[0]." + field)


@pytest.mark.parametrize("role", ["user", "system", "environment"])
@pytest.mark.parametrize("field", ["input_tokens", "output_tokens", "cost"])
def test_non_assistant_numbers_must_be_null(server, role, field):
    s = step(role, "x")
    s[field] = 0
    doc = simple_doc("nonasst_num", trajectory=[s])
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT",
                 "trajectory[0]." + field)


def test_step_not_object_rejected(server):
    doc = simple_doc("step_str", trajectory=[step("user", "q"), "oops"])
    r = server.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", "trajectory[1]")


def test_metrics_not_object_rejected(server):
    doc = simple_doc("metrics_list")
    doc["metrics"] = [1, 2]
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT", "metrics")


@pytest.mark.parametrize("value", [None, [1], {"a": 1}])
def test_metrics_bad_value_types_rejected(server, value):
    doc = simple_doc("metrics_bad_val", metrics={"k": value})
    r = server.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT")
    assert r.json["error"]["field_path"] is not None
    assert r.json["error"]["field_path"].startswith("metrics")


def test_metrics_empty_key_rejected(server):
    doc = simple_doc("metrics_empty_key", metrics={"": 1})
    assert_error(server.post("/trajectories", doc), 400, "INVALID_INPUT")


def test_metrics_key_length_limit(server):
    ok = simple_doc("metrics_key_ok", metrics={"k" * 64: 1})
    assert server.post("/trajectories", ok).status == 201
    bad = simple_doc("metrics_key_bad", metrics={"k" * 65: 1})
    assert_error(server.post("/trajectories", bad), 400, "INVALID_INPUT")


def test_metrics_entry_limit(server):
    ok = simple_doc("metrics_50", metrics={"k%d" % i: i for i in range(50)})
    assert server.post("/trajectories", ok).status == 201
    bad = simple_doc("metrics_51", metrics={"k%d" % i: i for i in range(51)})
    r = server.post("/trajectories", bad)
    assert_error(r, 400, "INVALID_INPUT", "metrics")


def test_body_not_object_rejected(server):
    r = server.post("/trajectories", [1, 2, 3])
    assert_error(r, 400, "INVALID_INPUT")


def test_malformed_json_rejected(server):
    r = server.request("POST", "/trajectories", raw=b"{not json",
                       headers={"Content-Type": "application/json"})
    assert_error(r, 400, "INVALID_INPUT", None)


def test_unsupported_media_type(server):
    r = server.request("POST", "/trajectories",
                       raw=json.dumps(simple_doc("media")).encode(),
                       headers={"Content-Type": "text/plain"})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE", None)


def test_json_with_charset_accepted(server):
    r = server.request("POST", "/trajectories",
                       raw=json.dumps(simple_doc("charset_ok")).encode(),
                       headers={"Content-Type": "application/json; charset=utf-8"})
    assert r.status == 201, r.raw


def test_payload_too_large(server):
    big = simple_doc("too_big", trajectory=[step("user", "a" * 40000) for _ in range(150)])
    raw = json.dumps(big).encode()
    assert len(raw) > 5 * 1024 * 1024
    r = server.request("POST", "/trajectories", raw=raw,
                       headers={"Content-Type": "application/json"})
    assert_error(r, 413, "PAYLOAD_TOO_LARGE", None)


def test_rejected_documents_not_stored(server):
    doc = simple_doc("never_stored_xyz", trajectory=[])
    assert server.post("/trajectories", doc).status == 400
    r = server.get("/trajectories?task=never_stored_xyz")
    assert r.status == 200
    assert r.json == {"items": [], "next_cursor": None}
