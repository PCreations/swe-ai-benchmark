import pytest

from conftest import HEADER, BASE_ROWS


def test_group_by_single_column(run_mtl):
    res = run_mtl("group_by(location)\naggregate sum(price) as s, count(*) as n\n")
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert isinstance(out, list)
    assert [list(o.keys()) for o in out] == [["location", "n", "s"]] * 2
    assert [o["location"] for o in out] == ["Lyon", "Paris"]
    assert out[0]["n"] == 2 and out[0]["s"] == pytest.approx(3.0)
    assert out[1]["n"] == 3 and out[1]["s"] == pytest.approx(5.0)


def test_group_by_list_order_and_keys(run_mtl):
    res = run_mtl("group_by([category, location])\naggregate count(*) as n\n")
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out == [
        {"category": "dairy", "location": "Paris", "n": 1},
        {"category": "fruit", "location": "Lyon", "n": 1},
        {"category": "fruit", "location": "Paris", "n": 2},
        {"category": "vegetable", "location": "Lyon", "n": 1},
    ]
    for o in out:
        assert list(o.keys()) == ["category", "location", "n"]


def test_group_by_numeric_sorted_numerically(run_mtl):
    csv = HEADER + "\n" + "\n".join([
        "2025-09-14T08:00:00Z,Paris,a,1,10,kg,x",
        "2025-09-14T08:01:00Z,Paris,b,1,9,kg,x",
        "2025-09-14T08:02:00Z,Paris,c,1,2,kg,x",
        "2025-09-14T08:03:00Z,Paris,d,1,10,kg,x",
    ]) + "\n"
    res = run_mtl("group_by(quantity)\naggregate count(*) as n\n", csv=csv)
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert [o["quantity"] for o in out] == [2, 9, 10]
    assert [o["n"] for o in out] == [1, 1, 2]


def test_group_by_codepoint_order(run_mtl):
    csv = HEADER + "\n" + "\n".join([
        "2025-09-14T08:00:00Z,berlin,a,1,1,kg,x",
        "2025-09-14T08:01:00Z,Zurich,b,1,1,kg,x",
        "2025-09-14T08:02:00Z,Amsterdam,c,1,1,kg,x",
    ]) + "\n"
    res = run_mtl("group_by(location)\naggregate count(*) as n\n", csv=csv)
    assert res.returncode == 0, res.stderr
    assert [o["location"] for o in res.json()] == ["Amsterdam", "Zurich", "berlin"]


def test_window_only_hourly(run_mtl):
    res = run_mtl("window(1h)\naggregate sum(price) as s, count(*) as n\n")
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "n": 3, "s": pytest.approx(4.0)},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z", "n": 2, "s": pytest.approx(4.0)},
    ]
    for o in out:
        assert list(o.keys()) == ["window_start", "window_end", "n", "s"]


def test_window_minutes(run_mtl):
    res = run_mtl("window(10m)\naggregate count(*) as n\n")
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert [(o["window_start"], o["window_end"]) for o in out] == [
        ("2025-09-14T08:00:00Z", "2025-09-14T08:10:00Z"),
        ("2025-09-14T08:30:00Z", "2025-09-14T08:40:00Z"),
        ("2025-09-14T08:40:00Z", "2025-09-14T08:50:00Z"),
        ("2025-09-14T09:10:00Z", "2025-09-14T09:20:00Z"),
        ("2025-09-14T09:50:00Z", "2025-09-14T10:00:00Z"),
    ]
    assert all(o["n"] == 1 for o in out)


def test_window_days(run_mtl):
    res = run_mtl("window(1d)\naggregate count(*) as n\n")
    assert res.returncode == 0, res.stderr
    assert res.json() == [
        {"window_start": "2025-09-14T00:00:00Z", "window_end": "2025-09-15T00:00:00Z", "n": 5}
    ]


def test_window_7d_epoch_aligned(run_mtl):
    res = run_mtl("window(7d)\naggregate count(*) as n\n")
    assert res.returncode == 0, res.stderr
    assert res.json() == [
        {"window_start": "2025-09-11T00:00:00Z", "window_end": "2025-09-18T00:00:00Z", "n": 5}
    ]


def test_window_output_sorted_regardless_of_input_order(run_mtl):
    csv = HEADER + "\n" + "\n".join(reversed(BASE_ROWS)) + "\n"
    res = run_mtl("window(1h)\naggregate count(*) as n\n", csv=csv)
    assert res.returncode == 0, res.stderr
    assert [o["window_start"] for o in res.json()] == [
        "2025-09-14T08:00:00Z", "2025-09-14T09:00:00Z",
    ]


def test_window_and_group_by(run_mtl):
    res = run_mtl("window(1h)\ngroup_by(location)\naggregate sum(price) as s, count(*) as n\n")
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert [(o["window_start"], o["location"], o["n"]) for o in out] == [
        ("2025-09-14T08:00:00Z", "Lyon", 1),
        ("2025-09-14T08:00:00Z", "Paris", 2),
        ("2025-09-14T09:00:00Z", "Lyon", 1),
        ("2025-09-14T09:00:00Z", "Paris", 1),
    ]
    assert [o["s"] for o in out] == [pytest.approx(v) for v in (2.0, 2.0, 1.0, 3.0)]
    for o in out:
        assert list(o.keys()) == ["window_start", "window_end", "location", "n", "s"]


def test_group_by_before_window_statement_order(run_mtl):
    res = run_mtl("group_by(location)\nwindow(1h)\naggregate count(*) as n\n")
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert len(out) == 4
    assert list(out[0].keys()) == ["window_start", "window_end", "location", "n"]


def test_timestamp_offset_is_converted_to_utc(run_mtl):
    csv = HEADER + "\n" + "\n".join([
        "2025-09-14T10:30:00+02:00,Paris,a,1,1,kg,x",
        "2025-09-14T08:59:00Z,Paris,b,1,1,kg,x",
    ]) + "\n"
    res = run_mtl("window(1h)\naggregate count(*) as n\n", csv=csv)
    assert res.returncode == 0, res.stderr
    assert res.json() == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "n": 2}
    ]


def test_naive_timestamps_default_utc(run_mtl):
    csv = HEADER + "\n2025-09-14T08:30:00,Paris,a,1,1,kg,x\n"
    res = run_mtl("window(1h)\naggregate count(*) as n\n", csv=csv)
    assert res.returncode == 0, res.stderr
    assert res.json()[0]["window_start"] == "2025-09-14T08:00:00Z"


def test_tz_option_applies_to_naive_timestamps(run_mtl):
    csv = HEADER + "\n" + "\n".join([
        "2025-09-14T23:30:00,Paris,a,1,1,kg,x",
        "2025-09-15T03:10:00Z,Paris,b,1,1,kg,x",
    ]) + "\n"
    res = run_mtl("window(1h)\naggregate count(*) as n\n", csv=csv,
                  args=["--tz", "America/New_York"])
    assert res.returncode == 0, res.stderr
    assert res.json() == [
        {"window_start": "2025-09-15T03:00:00Z", "window_end": "2025-09-15T04:00:00Z", "n": 2}
    ]


def test_timestamp_format_option(run_mtl):
    csv = HEADER + "\n" + "\n".join([
        "2025/09/14 08:15,Paris,a,1,1,kg,x",
        "2025/09/14 09:15,Paris,b,1,1,kg,x",
    ]) + "\n"
    res = run_mtl("window(1h)\naggregate count(*) as n\n", csv=csv,
                  args=["--timestamp-format", "%Y/%m/%d %H:%M"])
    assert res.returncode == 0, res.stderr
    assert [o["window_start"] for o in res.json()] == [
        "2025-09-14T08:00:00Z", "2025-09-14T09:00:00Z",
    ]


def test_filter_then_window(run_mtl):
    res = run_mtl("filter(category == 'fruit')\nwindow(1h)\naggregate count(*) as n\n")
    assert res.returncode == 0, res.stderr
    assert [o["n"] for o in res.json()] == [2, 1]
