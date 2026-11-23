import re

import pytest

from conftest import asst, make_doc, null_step, start_server, stop_server

UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
TS_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def test_ready_line_and_custom_address_port():
    srv = start_server()
    try:
        assert srv.ready_line == f"READY agent_trajectories_api 127.0.0.1 {srv.port}"
    finally:
        stop_server(srv.proc)


def test_create_valid_trajectory(server):
    doc = make_doc()
    r = server.post("/trajectories", doc)
    assert r.status == 201
    assert r.content_type.lower().startswith("application/json")
    assert "charset=utf-8" in r.content_type.lower().replace(" ", "")
    b = r.json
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


def test_create_without_assistant_steps_has_zero_finals(server):
    doc = make_doc(metrics={}, trajectory=[null_step("user", "hi")])
    b = server.create(doc)
    assert b["steps"] == 1
    assert b["final_output_tokens"] == 0
    assert b["final_cost"] == 0
    assert b["metrics"] == {}


def test_ids_are_unique(server):
    a = server.create(make_doc())
    b = server.create(make_doc())
    assert a["id"] != b["id"]


def test_get_by_id_returns_record_and_derived(server):
    doc = make_doc()
    created = server.create(doc)
    r = server.get(f"/trajectories/{created['id']}")
    assert r.status == 200
    assert r.content_type.lower().startswith("application/json")
    b = r.json
    assert b["id"] == created["id"]
    # Part 2 adds server-managed "status"/"rev" which may appear in the record.
    record = {k: v for k, v in b["record"].items() if k not in ("status", "rev")}
    assert record == doc
    assert b["derived"] == {"steps": 5, "final_output_tokens": 28, "final_cost": 0.0039, "tool_calls": [], "tool_call_count": 0,
        # Part 5: derived includes wd and exec_log.
        "wd": {"step_states": [], "active_toolpack_version": None}, "exec_log": []}


def test_get_unknown_id_is_404(server):
    r = server.get("/trajectories/7d3c2a5e-1b2c-4d3e-8f90-123456789abc")
    assert r.status == 404
    assert r.content_type.lower().startswith("application/json")
    assert r.json["error"]["code"] == "NOT_FOUND"
    assert "message" in r.json["error"]
    assert "field_path" in r.json["error"]


def test_running_totals(server):
    created = server.create(make_doc())
    r = server.get(f"/trajectories/{created['id']}/totals")
    assert r.status == 200
    b = r.json
    assert b["id"] == created["id"]
    expected = [
        (0, "system", 0, 0.0),
        (1, "user", 0, 0.0),
        (2, "assistant", 20, 0.0025),
        (3, "environment", 20, 0.0025),
        (4, "assistant", 28, 0.0039),
    ]
    assert len(b["running_totals"]) == 5
    for row, (idx, role, tok, cost) in zip(b["running_totals"], expected):
        assert row["step_index"] == idx
        assert row["role"] == role
        assert row["cumulative_output_tokens"] == tok
        assert row["cumulative_cost"] == pytest.approx(cost)
        assert isinstance(row["cumulative_cost"], (int, float))


def test_running_totals_unknown_id_is_404(server):
    r = server.get("/trajectories/7d3c2a5e-1b2c-4d3e-8f90-123456789abc/totals")
    assert r.status == 404
    assert r.json["error"]["code"] == "NOT_FOUND"


def test_metrics_echoed_exactly(server):
    metrics = {"b": False, "i": 3, "f": 1.5, "s": "text", "neg": -2}
    created = server.create(make_doc(metrics=metrics))
    assert created["metrics"] == metrics
    assert created["metrics"]["b"] is False
    assert isinstance(created["metrics"]["i"], int)
    got = server.get(f"/trajectories/{created['id']}").json
    assert got["record"]["metrics"] == metrics


def test_equal_running_totals_are_allowed(server):
    doc = make_doc(trajectory=[asst("a", 1, 10, 0.5), asst("b", 1, 10, 0.5)])
    b = server.create(doc)
    assert b["final_output_tokens"] == 10
    assert b["final_cost"] == 0.5
