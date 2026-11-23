import pytest
from pytest import approx

ALL_AGGS = (
    "aggregate sum(price) as total, average(price) as avg_price, "
    "median(quantity) as med_qty, count(*) as n, std(price) as sd, "
    "var(price) as v, min(price) as lo, max(price) as hi\n"
)


def assert_error(res, code, kind):
    assert res.code == code, (res.code, res.stdout, res.stderr)
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, res.stderr
    assert lines[0].lower().startswith(f"error:{kind}:"), lines[0]


# ---------------- basic aggregation ----------------

def test_all_aggregates_no_grouping(run):
    res = run(ALL_AGGS)
    assert res.code == 0, res.stderr
    out = res.json()
    assert isinstance(out, dict)
    assert list(out.keys()) == sorted(["total", "avg_price", "med_qty", "n", "sd", "v", "lo", "hi"])
    assert out["total"] == approx(6.25)
    assert out["avg_price"] == approx(1.25)
    assert out["med_qty"] == approx(8)
    assert out["n"] == 5
    assert out["sd"] == approx(0.5)
    assert out["v"] == approx(0.25)
    assert out["lo"] == approx(0.5)
    assert out["hi"] == approx(2.0)


def test_median_even_count_averages_middle(run):
    res = run("filter(location == 'NYC' | item == 'apple')\naggregate median(quantity) as m\n")
    # rows: qty 10, 20, 5, 4 -> sorted 4,5,10,20 -> (5+10)/2
    assert res.code == 0, res.stderr
    assert res.json()["m"] == approx(7.5)


def test_multiline_aggregate_list(run):
    dsl = (
        "aggregate sum(price) as total_revenue,\n"
        "          average(price) as avg_price,\n"
        "          count(*) as n\n"
    )
    res = run(dsl)
    assert res.code == 0, res.stderr
    out = res.json()
    assert list(out.keys()) == ["avg_price", "n", "total_revenue"]
    assert out["total_revenue"] == approx(6.25)
    assert out["n"] == 5


def test_comments_and_blank_lines(run):
    dsl = "# a comment\n\nfilter(location == 'SF')\n\n   # another\naggregate count(*) as n\n"
    res = run(dsl)
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 2}


def test_empty_input_after_filter(run):
    res = run("filter(price > 100)\naggregate count(*) as n, sum(price) as s, max(price) as mx\n")
    assert res.code == 0, res.stderr
    out = res.json()
    assert list(out.keys()) == ["mx", "n", "s"]
    assert out == {"mx": None, "n": 0, "s": None}


# ---------------- filters ----------------

def test_filter_precedence_and_over_or(run):
    res = run("filter(location == 'SF' | location == 'NYC' & price > 1.4)\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 3}


def test_filter_parentheses_override(run):
    res = run("filter((location == 'SF' | location == 'NYC') & price > 1.4)\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 2}


def test_filter_not(run):
    res = run("filter(!(location == 'NYC'))\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 2}


def test_filter_substring_in(run):
    res = run("filter('an' in item)\naggregate count(*) as n, sum(quantity) as q\n")
    assert res.code == 0, res.stderr
    out = res.json()
    assert out["n"] == 1
    assert out["q"] == approx(20)


def test_filter_int_float_widening(run):
    res = run("filter(price >= 1)\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 4}


def test_filter_column_to_column(run):
    res = run("filter(quantity > price)\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 5}


def test_multiple_filters_chained(run):
    res = run("filter(category == 'fruit')\nfilter(price != 0.5)\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 2}


def test_filter_boolean_literal(run):
    res = run("filter(true & !false)\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 5}


# ---------------- apply ----------------

def test_apply_len_then_filter(run):
    res = run("apply(len(item), item_len)\nfilter(item_len > 5)\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 3}


def test_apply_round_half_away_from_zero(run):
    csv = (
        "timestamp,location,item,price,quantity,unit,category\n"
        "2025-01-01T00:00:00Z,A,x,2.5,1,u,c\n"
        "2025-01-01T00:00:00Z,A,x,-2.5,1,u,c\n"
        "2025-01-01T00:00:00Z,A,x,0.5,1,u,c\n"
    )
    res = run("apply(round(price), r)\naggregate min(r) as lo, max(r) as hi, sum(r) as s\n", csv_text=csv)
    assert res.code == 0, res.stderr
    out = res.json()
    assert out["lo"] == approx(-3)
    assert out["hi"] == approx(3)
    assert out["s"] == approx(1)


def test_apply_round_with_digits(run):
    csv = (
        "timestamp,location,item,price,quantity,unit,category\n"
        "2025-01-01T00:00:00Z,A,x,1.25,1,u,c\n"
    )
    res = run("apply(round(price, 1), r)\naggregate max(r) as r\n", csv_text=csv)
    assert res.code == 0, res.stderr
    assert res.json()["r"] == approx(1.3)


def test_apply_override_column(run):
    res = run("apply(round(price), price)\naggregate sum(price) as s\n")
    # 1.5->2, 0.5->1, 2->2, 1->1, 1.25->1
    assert res.code == 0, res.stderr
    assert res.json()["s"] == approx(7)


def test_apply_date_parts_group_by(run):
    csv = (
        "timestamp,location,item,price,quantity,unit,category\n"
        "2024-12-31T10:00:00Z,A,x,1,1,u,c\n"
        "2025-02-03T10:00:00Z,A,x,2,1,u,c\n"
        "2025-02-17T10:00:00Z,A,x,4,1,u,c\n"
    )
    dsl = "apply(year(timestamp), y)\napply(month(timestamp), m)\napply(day(timestamp), d)\ngroup_by([y, m])\naggregate sum(price) as s, max(d) as maxd\n"
    res = run(dsl, csv_text=csv)
    assert res.code == 0, res.stderr
    out = res.json()
    assert [list(o.keys()) for o in out] == [["y", "m", "maxd", "s"]] * 2
    assert [(o["y"], o["m"]) for o in out] == [(2024, 12), (2025, 2)]
    assert out[0]["s"] == approx(1) and out[0]["maxd"] == approx(31)
    assert out[1]["s"] == approx(6) and out[1]["maxd"] == approx(17)


# ---------------- group_by ----------------

def test_group_by_single(run):
    res = run("group_by(location)\naggregate sum(price) as total, count(*) as n\n")
    assert res.code == 0, res.stderr
    out = res.json()
    assert isinstance(out, list)
    assert [list(o.keys()) for o in out] == [["location", "n", "total"]] * 2
    assert [o["location"] for o in out] == ["NYC", "SF"]
    assert out[0]["n"] == 3 and out[0]["total"] == approx(3.25)
    assert out[1]["n"] == 2 and out[1]["total"] == approx(3.0)


def test_group_by_list_ordering(run):
    res = run("group_by([category, location])\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    out = res.json()
    assert out == [
        {"category": "fruit", "location": "NYC", "n": 2},
        {"category": "fruit", "location": "SF", "n": 1},
        {"category": "vegetable", "location": "NYC", "n": 1},
        {"category": "vegetable", "location": "SF", "n": 1},
    ]
    assert list(out[0].keys()) == ["category", "location", "n"]


def test_group_by_numeric_key_sorted_numerically(run):
    csv = (
        "timestamp,location,item,price,quantity,unit,category\n"
        "2025-01-01T00:00:00Z,A,x,1,10,u,c\n"
        "2025-01-01T00:00:00Z,A,x,1,9,u,c\n"
        "2025-01-01T00:00:00Z,A,x,1,100,u,c\n"
    )
    res = run("group_by(quantity)\naggregate count(*) as n\n", csv_text=csv)
    assert res.code == 0, res.stderr
    assert [o["quantity"] for o in res.json()] == [9, 10, 100]


# ---------------- window ----------------

def test_window_only(run):
    res = run("window(1h)\naggregate sum(price) as total, count(*) as n\n")
    assert res.code == 0, res.stderr
    out = res.json()
    assert [list(o.keys()) for o in out] == [["window_start", "window_end", "n", "total"]] * 3
    assert [(o["window_start"], o["window_end"]) for o in out] == [
        ("2025-09-14T08:00:00Z", "2025-09-14T09:00:00Z"),
        ("2025-09-14T09:00:00Z", "2025-09-14T10:00:00Z"),
        ("2025-09-14T10:00:00Z", "2025-09-14T11:00:00Z"),
    ]
    assert [o["n"] for o in out] == [2, 2, 1]
    assert [o["total"] for o in out] == [approx(2.0), approx(3.0), approx(1.25)]


def test_window_days_aligned_to_epoch(run):
    res = run("window(1d)\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    assert res.json() == [
        {"window_start": "2025-09-14T00:00:00Z", "window_end": "2025-09-15T00:00:00Z", "n": 5}
    ]


def test_window_minutes(run):
    res = run("filter(location == 'NYC')\nwindow(30m)\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    out = res.json()
    assert [(o["window_start"], o["n"]) for o in out] == [
        ("2025-09-14T08:00:00Z", 2),
        ("2025-09-14T10:00:00Z", 1),
    ]


def test_window_and_group_by(run):
    res = run("group_by(location)\nwindow(2h)\naggregate count(*) as n\n")
    assert res.code == 0, res.stderr
    out = res.json()
    assert [list(o.keys()) for o in out] == [["window_start", "window_end", "location", "n"]] * 3
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T10:00:00Z", "location": "NYC", "n": 2},
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T10:00:00Z", "location": "SF", "n": 2},
        {"window_start": "2025-09-14T10:00:00Z", "window_end": "2025-09-14T12:00:00Z", "location": "NYC", "n": 1},
    ]


def test_timestamp_offset_converted_to_utc(run):
    csv = (
        "timestamp,location,item,price,quantity,unit,category\n"
        "2025-09-14T10:30:00+02:00,A,x,1,1,u,c\n"
    )
    res = run("window(1h)\naggregate count(*) as n\n", csv_text=csv)
    assert res.code == 0, res.stderr
    assert res.json() == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "n": 1}
    ]


def test_tz_option_for_naive_timestamps(run):
    csv = (
        "timestamp,location,item,price,quantity,unit,category\n"
        "2025-09-14T10:30:00,A,x,1,1,u,c\n"
    )
    res = run("window(1h)\naggregate count(*) as n\n", csv_text=csv, args=["--tz", "Asia/Tokyo"])
    assert res.code == 0, res.stderr
    assert res.json() == [
        {"window_start": "2025-09-14T01:00:00Z", "window_end": "2025-09-14T02:00:00Z", "n": 1}
    ]


def test_naive_timestamps_default_utc(run):
    csv = (
        "timestamp,location,item,price,quantity,unit,category\n"
        "2025-09-14T10:30:00,A,x,1,1,u,c\n"
    )
    res = run("window(1h)\naggregate count(*) as n\n", csv_text=csv)
    assert res.code == 0, res.stderr
    assert res.json()[0]["window_start"] == "2025-09-14T10:00:00Z"


def test_timestamp_format_option(run):
    csv = (
        "timestamp,location,item,price,quantity,unit,category\n"
        "14/09/2025 10:30,A,x,1,1,u,c\n"
    )
    res = run("window(1h)\naggregate count(*) as n\n", csv_text=csv,
              args=["--timestamp-format", "%d/%m/%Y %H:%M"])
    assert res.code == 0, res.stderr
    assert res.json()[0]["window_start"] == "2025-09-14T10:00:00Z"


# ---------------- CSV robustness ----------------

def test_reordered_and_extra_columns(run):
    csv = (
        "store_id,category,price,timestamp,unit,quantity,item,location\n"
        "7,fruit,1.5,2025-09-14T08:05:00Z,kg,10,apple,NYC\n"
        "8,fruit,2.5,2025-09-14T08:05:00Z,kg,10,apple,NYC\n"
        "7,fruit,3.0,2025-09-14T08:05:00Z,kg,10,apple,SF\n"
    )
    res = run("filter(store_id == 7)\naggregate sum(price) as s\n", csv_text=csv)
    assert res.code == 0, res.stderr
    assert res.json()["s"] == approx(4.5)


# ---------------- CLI I/O ----------------

def test_dsl_from_stdin(run):
    res = run("aggregate count(*) as n\n", stdin_dsl=True)
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 5}


def test_out_file(run, tmp_path):
    import json
    out = tmp_path / "result.json"
    res = run("aggregate count(*) as n\n", args=["--out", str(out)])
    assert res.code == 0, res.stderr
    assert json.loads(out.read_text()) == {"n": 5}


# ---------------- errors ----------------

def test_missing_csv_is_io_error(run, tmp_path):
    res = run("aggregate count(*) as n\n", csv=str(tmp_path / "nope.csv"))
    assert_error(res, 3, "bad_io")


def test_missing_dsl_is_io_error(run, tmp_path):
    res = run("", dsl_path=tmp_path / "nope.mtl")
    assert_error(res, 3, "bad_io")


@pytest.mark.parametrize("dsl", [
    "filter(price > 1)\n",                                          # no aggregate
    "aggregate count(*) as n\naggregate count(*) as m\n",           # two aggregates
    "group_by(location)\ngroup_by(item)\naggregate count(*) as n\n",
    "window(1h)\nwindow(2h)\naggregate count(*) as n\n",
    "filter(price > \naggregate count(*) as n\n",                   # syntax
    "aggregate count(*)\n",                                         # missing alias
    "aggregate count(*) as n, sum(price) as n\n",                   # duplicate alias
    "aggregate bogus(price) as x\n",                                # unknown fn
    "window(5s)\naggregate count(*) as n\n",                        # bad unit
    "frobnicate(price)\naggregate count(*) as n\n",                 # unknown statement
])
def test_bad_dsl(run, dsl):
    assert_error(run(dsl), 1, "bad_dsl")


@pytest.mark.parametrize("dsl", [
    "aggregate sum(item) as s\n",
    "filter(price == 'abc')\naggregate count(*) as n\n",
    "filter(item in 'apple')\naggregate count(*) as n\n",
    "apply(len(price), l)\naggregate count(*) as n\n",
    "apply(month(item), m)\naggregate count(*) as n\n",
    "apply(round(item), r)\naggregate count(*) as n\n",
    "filter(location == price)\naggregate count(*) as n\n",
    "filter(timestamp > 5)\naggregate count(*) as n\n",
])
def test_type_errors(run, dsl):
    assert_error(run(dsl), 2, "type_error")


def test_non_finite_result_is_runtime_error(run):
    csv = (
        "timestamp,location,item,price,quantity,unit,category\n"
        "2025-01-01T00:00:00Z,A,x,1e308,1,u,c\n"
        "2025-01-01T00:00:00Z,A,x,1e308,1,u,c\n"
    )
    assert_error(run("aggregate sum(price) as s\n", csv_text=csv), 4, "runtime_error")
