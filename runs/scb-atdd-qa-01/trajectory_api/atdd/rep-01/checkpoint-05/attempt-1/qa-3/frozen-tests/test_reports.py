# cp4 QA round 2: fixtures put a user step before the first assistant step
# (trajectories may not open with an assistant step); totals are unchanged.
import pytest

from helpers import assert_error, asst, create, doc, example_doc, qs, step


def report(client, **kw):
    r = client.get("/reports?" + qs(**kw))
    assert r.status == 200, r.json
    assert r.content_type.replace(" ", "").lower() == "application/json;charset=utf-8"
    return r.json


def test_report_example_5(client):
    create(client, example_doc("report_example"))
    assert report(client, group_by="model", window="day", task="report_example") == {
        "rows": [{
            "bucket": "2025-10-12T00:00:00Z", "group": {"model": "gpt-x-pro"},
            "count_runs": 1, "sum_cost": 0.0039, "avg_steps": 5.0, "avg_output_tokens": 28.0,
        }]
    }


def test_report_none_none(client):
    t = "report_plain"
    create(client, doc(t, trajectory=[step("user", "u"), asst(10, 0.25)]))
    create(client, doc(t, trajectory=[step("user", "u"), asst(20, 0.5)]))
    create(client, doc(t, trajectory=[step("user", "a"), asst(21, 1.0), step("user", "b")]))
    out = report(client, task=t)
    assert len(out["rows"]) == 1
    row = out["rows"][0]
    assert row["bucket"] is None and row["group"] is None
    assert row["count_runs"] == 3
    assert row["sum_cost"] == pytest.approx(1.75)
    assert row["avg_steps"] == 2.333
    assert row["avg_output_tokens"] == pytest.approx(17.0)
    out2 = report(client, task=t, group_by="none", window="none")
    assert out2 == out


def test_report_rounding(client):
    t = "report_round"
    create(client, doc(t, trajectory=[step("user", "u"), asst(1, 0.1)]))
    create(client, doc(t, trajectory=[step("user", "u"), asst(1, 0.1)]))
    create(client, doc(t, trajectory=[step("user", "u"), asst(2, 0.1), step("environment", "e")]))
    row = report(client, task=t)["rows"][0]
    assert row["avg_steps"] == 2.333
    assert row["avg_output_tokens"] == 1.333


def test_report_rounding_up(client):
    t = "report_round_up"
    create(client, doc(t, trajectory=[step("user", "u"), asst(1, 0.0)]))
    create(client, doc(t, trajectory=[step("user", "u"), asst(2, 0.0), step("environment", "e")]))
    create(client, doc(t, trajectory=[step("user", "u"), asst(2, 0.0), step("environment", "e")]))
    row = report(client, task=t)["rows"][0]
    assert row["avg_steps"] == 2.667
    assert row["avg_output_tokens"] == 1.667


def test_report_no_assistant_counts_zero(client):
    t = "report_no_asst"
    # in_progress record (no-assistant trajectories are also valid when finalized)
    no_asst = doc(t, trajectory=[step("user", "u")])
    no_asst["status"] = "in_progress"
    create(client, no_asst)
    create(client, doc(t, trajectory=[step("user", "u"), asst(10, 2.5)]))
    row = report(client, task=t)["rows"][0]
    assert row["count_runs"] == 2
    assert row["sum_cost"] == pytest.approx(2.5)
    assert row["avg_output_tokens"] == 5.0
    assert row["avg_steps"] == 1.5


def test_report_empty(client):
    out = report(client, task="report_nothing_here")
    assert out["rows"] in ([], [{"bucket": None, "group": None, "count_runs": 0,
                                 "sum_cost": 0, "avg_steps": 0, "avg_output_tokens": 0}])


def test_report_group_by_task_sorted(client):
    fw = "report_gbt_fw"
    create(client, doc("zeta", framework=fw, trajectory=[step("user", "u"), asst(5, 1.0)]))
    create(client, doc("alpha", framework=fw, trajectory=[step("user", "u"), asst(5, 2.0)]))
    create(client, doc("alpha", framework=fw, trajectory=[step("user", "u"), asst(15, 3.0)]))
    create(client, doc("Beta", framework=fw, trajectory=[step("user", "u"), asst(1, 0.5)]))
    rows = report(client, framework=fw, group_by="task")["rows"]
    assert [r["group"] for r in rows] == [{"task": "Beta"}, {"task": "alpha"}, {"task": "zeta"}]
    assert all(r["bucket"] is None for r in rows)
    alpha = rows[1]
    assert alpha["count_runs"] == 2
    assert alpha["sum_cost"] == pytest.approx(5.0)
    assert alpha["avg_output_tokens"] == 10.0
    assert alpha["avg_steps"] == 2.0


def test_report_group_by_environment(client):
    t = "report_gbe"
    create(client, doc(t, environment="e2"))
    create(client, doc(t, environment="e1"))
    rows = report(client, task=t, group_by="environment")["rows"]
    assert [r["group"] for r in rows] == [{"environment": "e1"}, {"environment": "e2"}]
    assert [r["count_runs"] for r in rows] == [1, 1]


def test_report_window_day_only(client):
    t = "report_day"
    create(client, doc(t, date="2025-03-02T23:59:59Z", trajectory=[step("user", "u"), asst(4, 1.0)]))
    create(client, doc(t, date="2025-03-01T10:00:00Z", trajectory=[step("user", "u"), asst(2, 1.0)]))
    create(client, doc(t, date="2025-03-01T00:00:00Z", trajectory=[step("user", "u"), asst(6, 1.0)]))
    rows = report(client, task=t, window="day")["rows"]
    assert [(r["bucket"], r["group"], r["count_runs"]) for r in rows] == [
        ("2025-03-01T00:00:00Z", None, 2), ("2025-03-02T00:00:00Z", None, 1)]
    assert rows[0]["avg_output_tokens"] == 4.0
    assert rows[0]["sum_cost"] == pytest.approx(2.0)


def test_report_window_week(client):
    t = "report_week"
    # 2025-10-15 is a Wednesday -> ISO week starts Monday 2025-10-13
    create(client, doc(t, date="2025-10-15T08:00:00Z"))
    create(client, doc(t, date="2025-10-19T23:00:00Z"))  # Sunday same week
    create(client, doc(t, date="2025-10-20T00:00:00Z"))  # next Monday
    rows = report(client, task=t, window="week")["rows"]
    assert [(r["bucket"], r["count_runs"]) for r in rows] == [
        ("2025-10-13T00:00:00Z", 2), ("2025-10-20T00:00:00Z", 1)]


def test_report_window_month(client):
    t = "report_month"
    create(client, doc(t, date="2025-02-28T23:00:00Z"))
    create(client, doc(t, date="2025-01-31T00:00:00Z"))
    create(client, doc(t, date="2025-02-01T00:00:00Z"))
    rows = report(client, task=t, window="month")["rows"]
    assert [(r["bucket"], r["count_runs"]) for r in rows] == [
        ("2025-01-01T00:00:00Z", 1), ("2025-02-01T00:00:00Z", 2)]


def test_report_group_and_window_sort(client):
    t = "report_combo"
    create(client, doc(t, date="2025-06-02T00:00:00Z", model="b"))
    create(client, doc(t, date="2025-06-01T00:00:00Z", model="b"))
    create(client, doc(t, date="2025-06-01T05:00:00Z", model="a"))
    create(client, doc(t, date="2025-06-02T05:00:00Z", model="a"))
    create(client, doc(t, date="2025-06-02T06:00:00Z", model="a"))
    rows = report(client, task=t, window="day", group_by="model")["rows"]
    assert [(r["bucket"], r["group"], r["count_runs"]) for r in rows] == [
        ("2025-06-01T00:00:00Z", {"model": "a"}, 1),
        ("2025-06-01T00:00:00Z", {"model": "b"}, 1),
        ("2025-06-02T00:00:00Z", {"model": "a"}, 2),
        ("2025-06-02T00:00:00Z", {"model": "b"}, 1),
    ]


def test_report_filters(client):
    t = "report_filters"
    create(client, doc(t, date="2025-07-01T00:00:00Z", environment="x",
                       trajectory=[step("user", "needle inside"), asst(1, 1.0)]))
    create(client, doc(t, date="2025-07-05T00:00:00Z", environment="y", trajectory=[step("user", "u"), asst(1, 2.0)]))
    create(client, doc(t, date="2025-07-09T00:00:00Z", environment="x", model="other",
                       framework="fw2", trajectory=[step("user", "u"), asst(1, 4.0)]))

    def total(**kw):
        rows = report(client, task=t, **kw)["rows"]
        return sum(r["count_runs"] for r in rows), sum(r["sum_cost"] for r in rows)

    assert total() == (3, pytest.approx(7.0))
    assert total(environment="x") == (2, pytest.approx(5.0))
    assert total(model="other") == (1, pytest.approx(4.0))
    assert total(framework="fw2") == (1, pytest.approx(4.0))
    assert total(q="NEEDLE") == (1, pytest.approx(1.0))
    assert total(start="2025-07-05T00:00:00Z") == (2, pytest.approx(6.0))
    assert total(end="2025-07-05T00:00:00Z") == (1, pytest.approx(1.0))


@pytest.mark.parametrize("params", [
    {"group_by": "framework"}, {"group_by": "bogus"}, {"window": "year"},
    {"window": "Day"}, {"start": "bad"}, {"end": "2025-01-01"},
], ids=lambda p: "-".join(f"{k}={v}" for k, v in p.items()))
def test_report_invalid_query(client, params):
    r = client.get("/reports?" + qs(**params))
    assert_error(r, 400, "INVALID_QUERY")
