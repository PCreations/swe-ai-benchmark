import pytest

from conftest import asst, make_doc, null_step


def seed(server):
    server.create(make_doc(date="2025-10-12T05:00:00Z", task="A", model="M1", environment="E1"))
    server.create(make_doc(date="2025-10-12T20:00:00Z", task="A", model="M2", environment="E1",
                           trajectory=[null_step("user", "only user")]))
    server.create(make_doc(date="2025-10-13T00:00:00Z", task="B", model="M1", environment="E2",
                           trajectory=[null_step("user", "needle here"), asst("x", 1, 10, 1.5)]))


def check_row(row, bucket, group, count, cost, steps, out):
    assert row["bucket"] == bucket
    assert row["group"] == group
    assert row["count_runs"] == count
    assert row["sum_cost"] == pytest.approx(cost, abs=1e-12)
    assert row["avg_steps"] == pytest.approx(steps, abs=1e-9)
    assert row["avg_output_tokens"] == pytest.approx(out, abs=1e-9)


def get_rows(server, params=None):
    r = server.get("/reports", params)
    assert r.status == 200, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    return r.json["rows"]


def test_report_default_overall(server):
    seed(server)
    rows = get_rows(server)
    assert len(rows) == 1
    check_row(rows[0], None, None, 3, 1.5039, 2.667, 12.667)


def test_report_explicit_none(server):
    seed(server)
    rows = get_rows(server, {"group_by": "none", "window": "none"})
    assert len(rows) == 1
    check_row(rows[0], None, None, 3, 1.5039, 2.667, 12.667)


def test_report_single_run_sum_cost_exact(server):
    server.create(make_doc())
    rows = get_rows(server)
    assert rows[0]["sum_cost"] == 0.0039
    assert rows[0]["avg_steps"] == 5.0
    assert rows[0]["avg_output_tokens"] == 28.0


def test_report_group_by_model(server):
    seed(server)
    rows = get_rows(server, {"group_by": "model"})
    assert len(rows) == 2
    check_row(rows[0], None, {"model": "M1"}, 2, 1.5039, 3.5, 19.0)
    check_row(rows[1], None, {"model": "M2"}, 1, 0, 1.0, 0.0)


def test_report_group_by_task(server):
    seed(server)
    rows = get_rows(server, {"group_by": "task"})
    assert len(rows) == 2
    check_row(rows[0], None, {"task": "A"}, 2, 0.0039, 3.0, 14.0)
    check_row(rows[1], None, {"task": "B"}, 1, 1.5, 2.0, 10.0)


def test_report_group_by_environment(server):
    seed(server)
    rows = get_rows(server, {"group_by": "environment"})
    assert len(rows) == 2
    check_row(rows[0], None, {"environment": "E1"}, 2, 0.0039, 3.0, 14.0)
    check_row(rows[1], None, {"environment": "E2"}, 1, 1.5, 2.0, 10.0)


def test_report_window_day(server):
    seed(server)
    rows = get_rows(server, {"window": "day"})
    assert len(rows) == 2
    check_row(rows[0], "2025-10-12T00:00:00Z", None, 2, 0.0039, 3.0, 14.0)
    check_row(rows[1], "2025-10-13T00:00:00Z", None, 1, 1.5, 2.0, 10.0)


def test_report_window_week_starts_monday(server):
    seed(server)
    rows = get_rows(server, {"window": "week"})
    assert len(rows) == 2
    check_row(rows[0], "2025-10-06T00:00:00Z", None, 2, 0.0039, 3.0, 14.0)
    check_row(rows[1], "2025-10-13T00:00:00Z", None, 1, 1.5, 2.0, 10.0)


def test_report_window_month_group_task(server):
    seed(server)
    server.create(make_doc(date="2025-09-30T23:59:59Z", task="B"))
    rows = get_rows(server, {"window": "month", "group_by": "task"})
    assert len(rows) == 3
    check_row(rows[0], "2025-09-01T00:00:00Z", {"task": "B"}, 1, 0.0039, 5.0, 28.0)
    check_row(rows[1], "2025-10-01T00:00:00Z", {"task": "A"}, 2, 0.0039, 3.0, 14.0)
    check_row(rows[2], "2025-10-01T00:00:00Z", {"task": "B"}, 1, 1.5, 2.0, 10.0)


def test_report_group_model_window_day(server):
    seed(server)
    rows = get_rows(server, {"group_by": "model", "window": "day"})
    assert len(rows) == 3
    check_row(rows[0], "2025-10-12T00:00:00Z", {"model": "M1"}, 1, 0.0039, 5.0, 28.0)
    check_row(rows[1], "2025-10-12T00:00:00Z", {"model": "M2"}, 1, 0, 1.0, 0.0)
    check_row(rows[2], "2025-10-13T00:00:00Z", {"model": "M1"}, 1, 1.5, 2.0, 10.0)


def test_report_spec_example(server):
    server.create(make_doc())
    server.create(make_doc(task="other"))
    rows = get_rows(server, {"group_by": "model", "window": "day", "task": "cot_math_gsm8k"})
    assert rows == [{
        "bucket": "2025-10-12T00:00:00Z",
        "group": {"model": "gpt-x-pro"},
        "count_runs": 1,
        "sum_cost": 0.0039,
        "avg_steps": 5.0,
        "avg_output_tokens": 28.0,
    }]


@pytest.mark.parametrize("params,count", [
    ({"task": "A"}, 2),
    ({"environment": "E2"}, 1),
    ({"model": "M1"}, 2),
    ({"framework": "my-agent-v2"}, 3),
    ({"framework": "nope"}, 0),
    ({"start": "2025-10-12T20:00:00Z"}, 2),
    ({"end": "2025-10-12T20:00:00Z"}, 1),
    ({"q": "NEEDLE"}, 1),
])
def test_report_filters(server, params, count):
    seed(server)
    rows = get_rows(server, dict(params, group_by="task"))
    assert sum(r["count_runs"] for r in rows) == count


def test_report_avg_rounding(server):
    server.create(make_doc(trajectory=[null_step("user", "a")]))
    server.create(make_doc(trajectory=[null_step("user", "a")]))
    server.create(make_doc(trajectory=[null_step("user", "a"), asst("b", 1, 2, 0.1)]))
    rows = get_rows(server)
    assert rows[0]["avg_steps"] == 1.333
    assert rows[0]["avg_output_tokens"] == 0.667


@pytest.mark.parametrize("params", [
    {"group_by": "framework"},
    {"group_by": "bogus"},
    {"window": "year"},
    {"start": "not-a-date"},
])
def test_report_invalid_params(server, params):
    r = server.get("/reports", params)
    assert r.status == 400
    assert r.json["error"]["code"] == "INVALID_QUERY"
    assert "field_path" in r.json["error"]
