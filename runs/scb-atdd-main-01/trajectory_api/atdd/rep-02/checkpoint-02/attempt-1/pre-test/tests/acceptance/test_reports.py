import urllib.parse

import pytest

from traj_helpers import asst, assert_error, example_doc, simple_doc, step


def _create(server, doc):
    r = server.post("/trajectories", doc)
    assert r.status == 201, r.raw
    return r.json


def _report(server, **params):
    r = server.get("/reports?" + urllib.parse.urlencode(params))
    assert r.status == 200, r.raw
    assert r.content_type.lower().replace(" ", "") == "application/json;charset=utf-8"
    return r.json["rows"]


def _traj(steps, out, cost):
    """Build a trajectory with `steps` steps whose final totals are out/cost."""
    t = [step("user", "q") for _ in range(steps - 1)]
    t.append(asst("a", 1, out, cost))
    return t


def test_report_example(server):
    _create(server, example_doc(task="report_example"))
    rows = _report(server, group_by="model", window="day", task="report_example")
    assert rows == [{
        "bucket": "2025-10-12T00:00:00Z",
        "group": {"model": "gpt-x-pro"},
        "count_runs": 1,
        "sum_cost": 0.0039,
        "avg_steps": 5.0,
        "avg_output_tokens": 28.0,
    }]


def test_report_default_no_grouping(server):
    task = "report_default"
    _create(server, simple_doc(task, trajectory=_traj(2, 10, 0.25)))
    _create(server, simple_doc(task, trajectory=_traj(4, 20, 0.5)))
    _create(server, simple_doc(task, trajectory=[step("user", "q")]))  # no assistant
    rows = _report(server, task=task)
    assert len(rows) == 1
    row = rows[0]
    assert row["bucket"] is None
    assert row["group"] is None
    assert row["count_runs"] == 3
    assert row["sum_cost"] == pytest.approx(0.75)
    assert row["avg_steps"] == pytest.approx(2.333, abs=1e-9)
    assert row["avg_output_tokens"] == pytest.approx(10.0, abs=1e-9)


def test_report_explicit_none(server):
    task = "report_none"
    _create(server, simple_doc(task, trajectory=_traj(1, 1, 0.1)))
    rows = _report(server, task=task, group_by="none", window="none")
    assert len(rows) == 1
    assert rows[0]["bucket"] is None and rows[0]["group"] is None
    assert rows[0]["count_runs"] == 1


def test_report_rounding_three_decimals(server):
    task = "report_round"
    _create(server, simple_doc(task, trajectory=_traj(1, 1, 0.0)))
    _create(server, simple_doc(task, trajectory=_traj(1, 1, 0.0)))
    _create(server, simple_doc(task, trajectory=_traj(3, 3, 0.0)))
    rows = _report(server, task=task)
    # steps 1,1,3 -> 5/3 = 1.6666.. -> 1.667 ; tokens 1,1,3 -> 1.667
    assert rows[0]["avg_steps"] == pytest.approx(1.667, abs=1e-9)
    assert rows[0]["avg_output_tokens"] == pytest.approx(1.667, abs=1e-9)


def test_report_sum_cost_full_precision(server):
    task = "report_precision"
    _create(server, simple_doc(task, trajectory=_traj(1, 1, 0.123456789)))
    rows = _report(server, task=task)
    assert rows[0]["sum_cost"] == 0.123456789


def test_report_empty_no_match(server):
    rows = _report(server, task="no_such_task_for_report_42")
    # Either zero rows or a single zeroed row is not specified; with grouping
    # there must be no rows at all.
    grouped = _report(server, task="no_such_task_for_report_42", group_by="model")
    assert grouped == []
    assert isinstance(rows, list)


def test_report_group_by_model_sorted(server):
    task = "report_group_model"
    _create(server, simple_doc(task, model="zeta", trajectory=_traj(2, 10, 1.0)))
    _create(server, simple_doc(task, model="alpha", trajectory=_traj(2, 10, 1.0)))
    _create(server, simple_doc(task, model="alpha", trajectory=_traj(4, 30, 2.0)))
    _create(server, simple_doc(task, model="Beta", trajectory=_traj(1, 5, 0.5)))
    rows = _report(server, task=task, group_by="model")
    assert [r["group"] for r in rows] == [{"model": "Beta"}, {"model": "alpha"}, {"model": "zeta"}]
    assert all(r["bucket"] is None for r in rows)
    alpha = rows[1]
    assert alpha["count_runs"] == 2
    assert alpha["sum_cost"] == pytest.approx(3.0)
    assert alpha["avg_steps"] == pytest.approx(3.0)
    assert alpha["avg_output_tokens"] == pytest.approx(20.0)


def test_report_group_by_task(fresh_server):
    _create(fresh_server, simple_doc("t_b", trajectory=_traj(1, 1, 0.1)))
    _create(fresh_server, simple_doc("t_a", trajectory=_traj(1, 1, 0.1)))
    _create(fresh_server, simple_doc("t_a", trajectory=_traj(1, 1, 0.1)))
    rows = _report(fresh_server, group_by="task")
    assert [(r["group"], r["count_runs"]) for r in rows] == [
        ({"task": "t_a"}, 2), ({"task": "t_b"}, 1)]


def test_report_group_by_environment(server):
    task = "report_group_env"
    _create(server, simple_doc(task, environment="e2", trajectory=_traj(1, 1, 0.1)))
    _create(server, simple_doc(task, environment="e1", trajectory=_traj(1, 1, 0.1)))
    rows = _report(server, task=task, group_by="environment")
    assert [r["group"] for r in rows] == [{"environment": "e1"}, {"environment": "e2"}]


def test_report_window_day(server):
    task = "report_day"
    _create(server, simple_doc(task, date="2025-03-02T23:59:59Z", trajectory=_traj(1, 1, 0.1)))
    _create(server, simple_doc(task, date="2025-03-01T10:00:00Z", trajectory=_traj(1, 1, 0.1)))
    _create(server, simple_doc(task, date="2025-03-01T00:00:00Z", trajectory=_traj(1, 1, 0.1)))
    rows = _report(server, task=task, window="day")
    assert [(r["bucket"], r["group"], r["count_runs"]) for r in rows] == [
        ("2025-03-01T00:00:00Z", None, 2),
        ("2025-03-02T00:00:00Z", None, 1),
    ]


def test_report_window_week_iso_monday(server):
    task = "report_week"
    # 2025-10-12 is a Sunday -> week of Monday 2025-10-06
    _create(server, simple_doc(task, date="2025-10-12T23:00:00Z", trajectory=_traj(1, 1, 0.1)))
    _create(server, simple_doc(task, date="2025-10-06T00:00:00Z", trajectory=_traj(1, 1, 0.1)))
    # Monday 2025-10-13 -> next week
    _create(server, simple_doc(task, date="2025-10-13T00:00:00Z", trajectory=_traj(1, 1, 0.1)))
    rows = _report(server, task=task, window="week")
    assert [(r["bucket"], r["count_runs"]) for r in rows] == [
        ("2025-10-06T00:00:00Z", 2),
        ("2025-10-13T00:00:00Z", 1),
    ]


def test_report_window_month(server):
    task = "report_month"
    _create(server, simple_doc(task, date="2025-02-28T12:00:00Z", trajectory=_traj(1, 1, 0.1)))
    _create(server, simple_doc(task, date="2025-01-31T23:59:59Z", trajectory=_traj(1, 1, 0.1)))
    _create(server, simple_doc(task, date="2025-01-01T00:00:00Z", trajectory=_traj(1, 1, 0.1)))
    rows = _report(server, task=task, window="month")
    assert [(r["bucket"], r["count_runs"]) for r in rows] == [
        ("2025-01-01T00:00:00Z", 2),
        ("2025-02-01T00:00:00Z", 1),
    ]


def test_report_window_and_group_sorted(server):
    task = "report_win_group"
    _create(server, simple_doc(task, date="2025-04-02T00:00:00Z", model="b", trajectory=_traj(1, 1, 0.1)))
    _create(server, simple_doc(task, date="2025-04-02T00:00:00Z", model="a", trajectory=_traj(1, 1, 0.1)))
    _create(server, simple_doc(task, date="2025-04-01T00:00:00Z", model="b", trajectory=_traj(1, 1, 0.1)))
    rows = _report(server, task=task, window="day", group_by="model")
    assert [(r["bucket"], r["group"]) for r in rows] == [
        ("2025-04-01T00:00:00Z", {"model": "b"}),
        ("2025-04-02T00:00:00Z", {"model": "a"}),
        ("2025-04-02T00:00:00Z", {"model": "b"}),
    ]


def test_report_filters_applied(server):
    task = "report_filters"
    _create(server, simple_doc(task, date="2025-06-01T00:00:00Z", framework="fA",
                               trajectory=[step("user", "find the needle"), asst("x", 1, 1, 1.0)]))
    _create(server, simple_doc(task, date="2025-06-02T00:00:00Z", framework="fA",
                               trajectory=_traj(1, 1, 2.0)))
    _create(server, simple_doc(task, date="2025-06-03T00:00:00Z", framework="fB",
                               trajectory=_traj(1, 1, 4.0)))
    assert _report(server, task=task, framework="fA")[0]["count_runs"] == 2
    assert _report(server, task=task, q="NEEDLE")[0]["sum_cost"] == pytest.approx(1.0)
    r = _report(server, task=task, start="2025-06-02T00:00:00Z", end="2025-06-03T00:00:00Z")
    assert r[0]["count_runs"] == 1
    assert r[0]["sum_cost"] == pytest.approx(2.0)
    r = _report(server, task=task, model="m1", environment="env1")
    assert r[0]["count_runs"] == 3
    assert r[0]["sum_cost"] == pytest.approx(7.0)


@pytest.mark.parametrize("params", [
    {"group_by": "framework"},
    {"group_by": "MODEL"},
    {"window": "year"},
    {"window": "hour"},
    {"start": "yesterday"},
    {"end": "2025-01-01T00:00:00"},
])
def test_report_invalid_query(server, params):
    r = server.get("/reports?" + urllib.parse.urlencode(params))
    assert_error(r, 400, "INVALID_QUERY")
