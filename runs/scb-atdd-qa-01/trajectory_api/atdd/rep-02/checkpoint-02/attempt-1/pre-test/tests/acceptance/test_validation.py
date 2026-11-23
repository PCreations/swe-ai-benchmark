import json

import pytest

from conftest import asst, make_doc, null_step


def assert_error(r, status, code, field_path="__any__"):
    assert r.status == status, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    err = r.json["error"]
    assert err["code"] == code
    assert isinstance(err["message"], str) and err["message"]
    assert "field_path" in err
    if field_path != "__any__":
        assert err["field_path"] == field_path


def test_non_cumulative_output_tokens(server):
    doc = make_doc(metrics={}, trajectory=[
        asst("Step 1", 5, 10, 0.001),
        asst("Step 2", 2, 9, 0.0009),
    ])
    r = server.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", "trajectory[1].output_tokens")


def test_non_cumulative_cost(server):
    doc = make_doc(trajectory=[
        asst("Step 1", 5, 10, 0.002),
        null_step("user", "x"),
        asst("Step 2", 2, 12, 0.001),
    ])
    r = server.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", "trajectory[2].cost")


@pytest.mark.parametrize("field", ["task", "environment", "model", "framework", "date", "trajectory", "metrics"])
def test_missing_required_field(server, field):
    doc = make_doc()
    del doc[field]
    r = server.post("/trajectories", doc)
    assert_error(r, 400, "INVALID_INPUT", field)


@pytest.mark.parametrize("field", ["task", "environment", "model", "framework"])
@pytest.mark.parametrize("value", ["", 5, None, "x" * 201])
def test_invalid_string_fields(server, field, value):
    r = server.post("/trajectories", make_doc(**{field: value}))
    assert_error(r, 400, "INVALID_INPUT", field)


def test_string_field_max_length_ok(server):
    server.create(make_doc(task="x" * 200))


@pytest.mark.parametrize("value", [
    "2025-10-12T00:00:00+00:00",
    "2025-10-12",
    "not-a-date",
    "2025-13-40T00:00:00Z",
    "2999-01-01T00:00:00Z",
    123,
])
def test_invalid_date(server, value):
    r = server.post("/trajectories", make_doc(date=value))
    assert_error(r, 400, "INVALID_INPUT", "date")


def test_empty_trajectory(server):
    r = server.post("/trajectories", make_doc(trajectory=[]))
    assert_error(r, 400, "INVALID_INPUT", "trajectory")


def test_trajectory_not_array(server):
    r = server.post("/trajectories", make_doc(trajectory={"role": "user"}))
    assert_error(r, 400, "INVALID_INPUT", "trajectory")


@pytest.mark.parametrize("role", ["Assistant", "tool", "", None])
def test_invalid_role(server, role):
    step = null_step("user", "x")
    step["role"] = role
    r = server.post("/trajectories", make_doc(trajectory=[null_step("user", "a"), step]))
    assert_error(r, 400, "INVALID_INPUT", "trajectory[1].role")


@pytest.mark.parametrize("content", ["", None, 7, "x" * 50001])
def test_invalid_content(server, content):
    step = null_step("user", "x")
    step["content"] = content
    r = server.post("/trajectories", make_doc(trajectory=[step]))
    assert_error(r, 400, "INVALID_INPUT", "trajectory[0].content")


def test_content_max_length_ok(server):
    server.create(make_doc(trajectory=[null_step("user", "x" * 50000)]))


@pytest.mark.parametrize("field", ["input_tokens", "output_tokens", "cost"])
def test_assistant_null_numbers_rejected(server, field):
    step = asst("a", 1, 2, 0.1)
    step[field] = None
    r = server.post("/trajectories", make_doc(trajectory=[step]))
    assert_error(r, 400, "INVALID_INPUT", f"trajectory[0].{field}")


@pytest.mark.parametrize("field,value", [
    ("input_tokens", -1),
    ("input_tokens", 1.5),
    ("input_tokens", "3"),
    ("output_tokens", -1),
    ("output_tokens", 2.5),
    ("output_tokens", True),
    ("cost", -0.01),
    ("cost", "0.1"),
])
def test_assistant_bad_numbers_rejected(server, field, value):
    step = asst("a", 1, 2, 0.1)
    step[field] = value
    r = server.post("/trajectories", make_doc(trajectory=[step]))
    assert_error(r, 400, "INVALID_INPUT", f"trajectory[0].{field}")


@pytest.mark.parametrize("role", ["user", "system", "environment"])
@pytest.mark.parametrize("field,value", [("input_tokens", 1), ("output_tokens", 0), ("cost", 0.0)])
def test_non_assistant_numbers_must_be_null(server, role, field, value):
    step = null_step(role, "x")
    step[field] = value
    r = server.post("/trajectories", make_doc(trajectory=[null_step("user", "a"), step]))
    assert_error(r, 400, "INVALID_INPUT", f"trajectory[1].{field}")


def test_step_not_object(server):
    r = server.post("/trajectories", make_doc(trajectory=["hello"]))
    assert_error(r, 400, "INVALID_INPUT", "trajectory[0]")


@pytest.mark.parametrize("value", [[1, 2], {"a": 1}, None])
def test_metrics_value_invalid(server, value):
    r = server.post("/trajectories", make_doc(metrics={"ok": 1, "bad": value}))
    assert_error(r, 400, "INVALID_INPUT", "metrics.bad")


@pytest.mark.parametrize("value", [[], "str", 5, None])
def test_metrics_not_object(server, value):
    r = server.post("/trajectories", make_doc(metrics=value))
    assert_error(r, 400, "INVALID_INPUT", "metrics")


def test_metrics_too_many_entries(server):
    r = server.post("/trajectories", make_doc(metrics={f"k{i}": i for i in range(51)}))
    assert_error(r, 400, "INVALID_INPUT")


def test_metrics_fifty_entries_ok(server):
    server.create(make_doc(metrics={f"k{i}": i for i in range(50)}))


def test_metrics_key_too_long(server):
    r = server.post("/trajectories", make_doc(metrics={"k" * 65: 1}))
    assert_error(r, 400, "INVALID_INPUT")


def test_metrics_key_empty(server):
    r = server.post("/trajectories", make_doc(metrics={"": 1}))
    assert_error(r, 400, "INVALID_INPUT")


def test_body_not_object(server):
    r = server.post("/trajectories", [make_doc()])
    assert_error(r, 400, "INVALID_INPUT", None)


def test_malformed_json(server):
    r = server.post("/trajectories", b"{not json", headers={"Content-Type": "application/json"})
    assert_error(r, 400, "INVALID_INPUT", None)


def test_unsupported_media_type(server):
    body = json.dumps(make_doc()).encode()
    r = server.post("/trajectories", body, headers={"Content-Type": "text/plain"})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE", None)


def test_content_type_with_charset_accepted(server):
    body = json.dumps(make_doc()).encode()
    r = server.post("/trajectories", body,
                    headers={"Content-Type": "application/json; charset=utf-8"})
    assert r.status == 201


def test_payload_too_large(server):
    doc = make_doc(trajectory=[null_step("user", "x" * 40000) for _ in range(140)])
    body = json.dumps(doc).encode()
    assert len(body) > 5 * 1024 * 1024
    r = server.post("/trajectories", body, headers={"Content-Type": "application/json"})
    assert_error(r, 413, "PAYLOAD_TOO_LARGE", None)


def test_invalid_doc_not_stored(server):
    server.post("/trajectories", make_doc(task=""))
    r = server.get("/trajectories")
    assert r.status == 200
    assert r.json["items"] == []
