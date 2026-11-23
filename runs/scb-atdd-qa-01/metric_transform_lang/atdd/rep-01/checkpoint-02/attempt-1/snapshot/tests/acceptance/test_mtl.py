import json
import re

import pytest

from conftest import BASE_CSV

approx = pytest.approx


def ok(r):
    assert r.code == 0, f"exit {r.code}, stderr={r.stderr!r}"
    return r.json()


def assert_error(r, code, kind):
    assert r.code == code, f"expected exit {code}, got {r.code}; stderr={r.stderr!r}"
    lines = [l for l in r.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, r.stderr
    assert re.match(rf"^ERROR:{kind}:", lines[0]), lines[0]


# ---------------- basic aggregation ----------------

def test_all_aggregates_no_group(run):
    dsl = """aggregate sum(price) as total_revenue,
          average(price) as avg_price,
          median(quantity) as median_qty,
          count(*) as n,
          std(price) as price_std,
          var(price) as price_var,
          min(price) as min_price,
          max(price) as max_price
"""
    out = ok(run(dsl))
    assert isinstance(out, dict)
    assert list(out.keys()) == sorted(
        ["total_revenue", "avg_price", "median_qty", "n", "price_std", "price_var", "min_price", "max_price"]
    )
    assert out["total_revenue"] == approx(8.0)
    assert out["avg_price"] == approx(1.6)
    assert out["median_qty"] == approx(5.0)
    assert out["n"] == 5
    assert out["price_var"] == approx(0.74)
    assert out["price_std"] == approx(0.74 ** 0.5)
    assert out["min_price"] == approx(0.5)
    assert out["max_price"] == approx(3.0)


def test_median_even_count(run):
    dsl = "filter(category == 'fruit' | category == 'vegetable')\naggregate median(price) as m\n"
    out = ok(run(dsl))
    # prices 1.5,0.5,2.0,1.0 -> (1.0+1.5)/2
    assert out == {"m": approx(1.25)}


def test_numbers_are_json_numbers(run):
    r = run("aggregate count(*) as n, sum(quantity) as q\n")
    out = ok(r)
    assert type(out["n"]) is int or (isinstance(out["n"], float) and out["n"] == 5)
    assert out["n"] == 5
    assert isinstance(out["q"], (int, float)) and not isinstance(out["q"], bool)
    assert out["q"] == approx(41)
    assert '"5"' not in r.stdout


def test_empty_input_semantics(run):
    dsl = "filter(price > 1000)\naggregate count(*) as n, sum(price) as s, average(price) as a, min(price) as mn, std(price) as sd\n"
    out = ok(run(dsl))
    assert out == {"a": None, "mn": None, "n": 0, "s": None, "sd": None}
    assert list(out.keys()) == ["a", "mn", "n", "s", "sd"]


def test_comments_and_blank_lines(run):
    dsl = """# a comment

filter(location == 'Paris')
   # indented comment

aggregate count(*) as n
"""
    assert ok(run(dsl)) == {"n": 3}


# ---------------- group_by ----------------

def test_group_by_single(run):
    dsl = "group_by(location)\naggregate sum(price) as total, count(*) as n\n"
    out = ok(run(dsl))
    assert isinstance(out, list)
    assert [list(o.keys()) for o in out] == [["location", "n", "total"]] * 2
    assert out[0]["location"] == "Lyon" and out[0]["n"] == 2 and out[0]["total"] == approx(1.5)
    assert out[1]["location"] == "Paris" and out[1]["n"] == 3 and out[1]["total"] == approx(6.5)


def test_group_by_list_order_and_keys(run):
    dsl = "group_by([category, location])\naggregate count(*) as n\n"
    out = ok(run(dsl))
    assert out == [
        {"category": "dairy", "location": "Paris", "n": 1},
        {"category": "fruit", "location": "Lyon", "n": 2},
        {"category": "fruit", "location": "Paris", "n": 1},
        {"category": "vegetable", "location": "Paris", "n": 1},
    ]
    for o in out:
        assert list(o.keys()) == ["category", "location", "n"]


def test_group_by_numeric_sorted_numerically(run):
    csv = """timestamp,location,item,price,quantity,unit,category
2025-09-14T08:05:00Z,Paris,a,1,10,kg,x
2025-09-14T08:05:00Z,Paris,b,1,9,kg,x
2025-09-14T08:05:00Z,Paris,c,1,100,kg,x
2025-09-14T08:05:00Z,Paris,d,1,9,kg,x
"""
    out = ok(run("group_by(quantity)\naggregate count(*) as n\n", csv=csv))
    assert [o["quantity"] for o in out] == [9, 10, 100]
    assert [o["n"] for o in out] == [2, 1, 1]


def test_group_by_unicode_codepoint_order(run):
    csv = """timestamp,location,item,price,quantity,unit,category
2025-09-14T08:05:00Z,b,a,1,1,kg,x
2025-09-14T08:05:00Z,B,a,1,1,kg,x
2025-09-14T08:05:00Z,a,a,1,1,kg,x
2025-09-14T08:05:00Z,É,a,1,1,kg,x
"""
    out = ok(run("group_by(location)\naggregate count(*) as n\n", csv=csv))
    assert [o["location"] for o in out] == ["B", "a", "b", "É"]


# ---------------- window ----------------

def test_window_only(run):
    dsl = "window(1h)\nfilter(location != 'nowhere')\naggregate count(*) as n, sum(price) as s\n"
    csv = "\n".join(BASE_CSV.strip().splitlines()[:-1]) + "\n"
    out = ok(run(dsl, csv=csv))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "n": 2, "s": approx(2.0)},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z", "n": 2, "s": approx(3.0)},
    ]
    for o in out:
        assert list(o.keys()) == ["window_start", "window_end", "n", "s"]


def test_window_days_aligned_to_epoch(run):
    out = ok(run("window(1d)\naggregate count(*) as n\n"))
    assert out == [
        {"window_start": "2025-09-14T00:00:00Z", "window_end": "2025-09-15T00:00:00Z", "n": 4},
        {"window_start": "2025-09-15T00:00:00Z", "window_end": "2025-09-16T00:00:00Z", "n": 1},
    ]


def test_window_minutes(run):
    csv = """timestamp,location,item,price,quantity,unit,category
2025-09-14T08:05:00Z,P,a,1,1,kg,x
2025-09-14T08:14:59Z,P,a,2,1,kg,x
2025-09-14T08:15:00Z,P,a,4,1,kg,x
"""
    out = ok(run("window(15m)\naggregate sum(price) as s\n", csv=csv))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T08:15:00Z", "s": approx(3.0)},
        {"window_start": "2025-09-14T08:15:00Z", "window_end": "2025-09-14T08:30:00Z", "s": approx(4.0)},
    ]


def test_window_and_group_by(run):
    dsl = "group_by(location)\nwindow(24h)\naggregate max(price) as mx, count(*) as n\n"
    out = ok(run(dsl))
    assert out == [
        {"window_start": "2025-09-14T00:00:00Z", "window_end": "2025-09-15T00:00:00Z", "location": "Lyon", "mx": approx(1.0), "n": 2},
        {"window_start": "2025-09-14T00:00:00Z", "window_end": "2025-09-15T00:00:00Z", "location": "Paris", "mx": approx(2.0), "n": 2},
        {"window_start": "2025-09-15T00:00:00Z", "window_end": "2025-09-16T00:00:00Z", "location": "Paris", "mx": approx(3.0), "n": 1},
    ]
    for o in out:
        assert list(o.keys()) == ["window_start", "window_end", "location", "mx", "n"]


def test_offset_timestamps_converted_to_utc(run):
    csv = """timestamp,location,item,price,quantity,unit,category
2025-09-14T10:30:00+02:00,P,a,1,1,kg,x
"""
    out = ok(run("window(1h)\naggregate count(*) as n\n", csv=csv))
    assert out == [{"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "n": 1}]


def test_naive_timestamps_default_utc(run):
    csv = """timestamp,location,item,price,quantity,unit,category
2025-09-14T10:30:00,P,a,1,1,kg,x
"""
    out = ok(run("window(1h)\naggregate count(*) as n\n", csv=csv))
    assert out[0]["window_start"] == "2025-09-14T10:00:00Z"


def test_tz_option_applies_to_naive(run):
    csv = """timestamp,location,item,price,quantity,unit,category
2025-09-14T10:30:00,P,a,1,1,kg,x
2025-09-14T10:30:00+00:00,P,a,1,1,kg,x
"""
    out = ok(run("window(1h)\naggregate count(*) as n\n", csv=csv, args=["--tz", "Asia/Tokyo"]))
    assert out == [
        {"window_start": "2025-09-14T01:00:00Z", "window_end": "2025-09-14T02:00:00Z", "n": 1},
        {"window_start": "2025-09-14T10:00:00Z", "window_end": "2025-09-14T11:00:00Z", "n": 1},
    ]


def test_timestamp_format_option(run):
    csv = """timestamp,location,item,price,quantity,unit,category
14/09/2025 08:05:00,P,a,1,1,kg,x
14/09/2025 09:05:00,P,a,2,1,kg,x
"""
    out = ok(run("window(1h)\naggregate sum(price) as s\n", csv=csv,
                 args=["--timestamp-format", "%d/%m/%Y %H:%M:%S"]))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "s": approx(1.0)},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z", "s": approx(2.0)},
    ]


# ---------------- filter ----------------

def test_filter_numeric_and_widening(run):
    assert ok(run("filter(quantity > 4)\naggregate count(*) as n\n")) == {"n": 3}
    assert ok(run("filter(price >= 1.5)\naggregate count(*) as n\n")) == {"n": 3}
    assert ok(run("filter(quantity == 10)\naggregate count(*) as n\n")) == {"n": 1}


def test_filter_string_eq_neq(run):
    assert ok(run("filter(item == 'apple')\naggregate count(*) as n\n")) == {"n": 2}
    assert ok(run("filter(item != 'apple')\naggregate count(*) as n\n")) == {"n": 3}


def test_filter_in_substring(run):
    assert ok(run("filter('an' in item)\naggregate count(*) as n\n")) == {"n": 1}
    assert ok(run("filter('ar' in location)\naggregate count(*) as n\n")) == {"n": 3}


def test_filter_logical_precedence(run):
    # ! > & > | : Lyon | (Paris & price > 2.5) -> 2 + 1 = 3
    dsl = "filter(location == 'Lyon' | location == 'Paris' & price > 2.5)\naggregate count(*) as n\n"
    assert ok(run(dsl)) == {"n": 3}
    dsl = "filter((location == 'Lyon' | location == 'Paris') & price > 2.5)\naggregate count(*) as n\n"
    assert ok(run(dsl)) == {"n": 1}
    dsl = "filter(!(location == 'Lyon') & quantity > 4)\naggregate count(*) as n\n"
    assert ok(run(dsl)) == {"n": 2}


def test_filter_bool_literal(run):
    assert ok(run("filter(true)\naggregate count(*) as n\n")) == {"n": 5}
    assert ok(run("filter(false | price < 1)\naggregate count(*) as n\n")) == {"n": 1}


def test_multiple_filters_chain(run):
    dsl = "filter(category == 'fruit')\nfilter(price > 0.75)\naggregate count(*) as n\n"
    assert ok(run(dsl)) == {"n": 2}


def test_column_to_column_comparison(run):
    # quantity > price holds for every base row except milk (quantity 2, price 3.0)
    assert ok(run("filter(quantity > price)\naggregate count(*) as n\n")) == {"n": 4}
    assert ok(run("filter(item == location)\naggregate count(*) as n\n")) == {"n": 0}


def test_timestamp_column_comparison(run):
    csv = """timestamp,location,item,price,quantity,unit,category,other_ts
2025-09-14T08:05:00Z,P,a,1,1,kg,x,2025-09-14T09:00:00Z
2025-09-14T10:05:00Z,P,a,1,1,kg,x,2025-09-14T09:00:00Z
"""
    assert ok(run("filter(timestamp < other_ts)\naggregate count(*) as n\n", csv=csv)) == {"n": 1}


# ---------------- apply ----------------

def test_apply_len_and_aggregate(run):
    dsl = "apply(len(item), item_len)\naggregate sum(item_len) as s, max(item_len) as mx\n"
    out = ok(run(dsl))
    # apple5 banana6 carrot6 apple5 milk4 = 26
    assert out == {"mx": 6, "s": 26}


def test_apply_date_parts(run):
    dsl = """apply(day(timestamp), d)
apply(month(timestamp), mo)
apply(year(timestamp), y)
filter(d == 15)
aggregate sum(d) as sd, sum(mo) as sm, sum(y) as sy
"""
    assert ok(run(dsl)) == {"sd": 15, "sm": 9, "sy": 2025}


def test_apply_date_parts_year_end(run):
    csv = """timestamp,location,item,price,quantity,unit,category
2025-12-31T23:30:00Z,P,a,1,1,kg,x
"""
    dsl = "apply(year(timestamp), y)\napply(day(timestamp), d)\naggregate max(y) as y, max(d) as d\n"
    assert ok(run(dsl, csv=csv)) == {"d": 31, "y": 2025}


def test_apply_round_half_away_from_zero(run):
    csv = """timestamp,location,item,price,quantity,unit,category
2025-09-14T08:05:00Z,P,a,2.5,1,kg,x
2025-09-14T08:05:00Z,P,b,-2.5,1,kg,x
2025-09-14T08:05:00Z,P,c,0.5,1,kg,x
"""
    dsl = "apply(round(price), r)\naggregate min(r) as mn, max(r) as mx, sum(r) as s\n"
    assert ok(run(dsl, csv=csv)) == {"mn": approx(-3), "mx": approx(3), "s": approx(1)}


def test_apply_round_with_digits(run):
    csv = """timestamp,location,item,price,quantity,unit,category
2025-09-14T08:05:00Z,P,a,1.25,1,kg,x
2025-09-14T08:05:00Z,P,b,-1.25,1,kg,x
"""
    dsl = "apply(round(price, 1), r)\naggregate min(r) as mn, max(r) as mx\n"
    assert ok(run(dsl, csv=csv)) == {"mn": approx(-1.3), "mx": approx(1.3)}


def test_apply_overrides_column(run):
    dsl = "apply(round(price), price)\naggregate sum(price) as s\n"
    # 2,1,2,1,3 (1.5->2, 0.5->1)
    assert ok(run(dsl)) == {"s": approx(9)}


def test_apply_column_usable_in_group_by(run):
    dsl = "apply(len(item), L)\ngroup_by(L)\naggregate count(*) as n\n"
    assert ok(run(dsl)) == [{"L": 4, "n": 1}, {"L": 5, "n": 2}, {"L": 6, "n": 2}]


# ---------------- CSV robustness ----------------

def test_reordered_and_extra_columns(run):
    csv = """store_id,category,quantity,price,timestamp,unit,item,location,discount
s1,fruit,2,1.0,2025-09-14T08:05:00Z,kg,apple,Paris,0.5
s2,fruit,3,2.0,2025-09-14T08:06:00Z,kg,pear,Lyon,1.5
"""
    dsl = "filter(store_id == 's2')\naggregate sum(discount) as d, sum(price) as p\n"
    assert ok(run(dsl, csv=csv)) == {"d": approx(1.5), "p": approx(2.0)}


# ---------------- I/O ----------------

def test_dsl_from_stdin(run):
    assert ok(run("aggregate count(*) as n\n", dsl_stdin=True)) == {"n": 5}


def test_out_file(run, tmp_path):
    out_path = tmp_path / "result.json"
    r = run("aggregate count(*) as n\n", args=["--out", str(out_path)])
    assert r.code == 0, r.stderr
    assert json.loads(out_path.read_text()) == {"n": 5}


def test_missing_csv_is_io_error(run, tmp_path):
    r = run("aggregate count(*) as n\n", csv_path=tmp_path / "nope.csv")
    assert_error(r, 3, "bad_io")


def test_missing_dsl_is_io_error(run, tmp_path):
    r = run("", dsl_path=tmp_path / "nope.mtl")
    assert_error(r, 3, "bad_io")


# ---------------- DSL errors ----------------

@pytest.mark.parametrize("dsl", [
    "filter(price > 1)\n",
    "aggregate count(*) as n\naggregate sum(price) as s\n",
    "group_by(location)\ngroup_by(item)\naggregate count(*) as n\n",
    "window(1h)\nwindow(2h)\naggregate count(*) as n\n",
    "aggregate count(*)\n",
    "aggregate sum(price) as a, count(*) as a\n",
    "aggregate frobnicate(price) as x\n",
    "filter(price > )\naggregate count(*) as n\n",
    "select price\naggregate count(*) as n\n",
    "window(1y)\naggregate count(*) as n\n",
    "filter(item == \"apple\")\naggregate count(*) as n\n",
    "",
])
def test_bad_dsl(run, dsl):
    assert_error(run(dsl), 1, "bad_dsl")


# ---------------- type errors ----------------

@pytest.mark.parametrize("dsl", [
    "aggregate sum(item) as s\n",
    "aggregate average(timestamp) as s\n",
    "apply(len(price), x)\naggregate count(*) as n\n",
    "apply(day(item), x)\naggregate count(*) as n\n",
    "apply(round(item), x)\naggregate count(*) as n\n",
    "filter(price > 'abc')\naggregate count(*) as n\n",
    "filter(item == 3)\naggregate count(*) as n\n",
    "filter(timestamp > 5)\naggregate count(*) as n\n",
    "filter(item in 'apple pie')\naggregate count(*) as n\n",
    "filter('1' in price)\naggregate count(*) as n\n",
    "filter(item < price)\naggregate count(*) as n\n",
])
def test_type_errors(run, dsl):
    assert_error(run(dsl), 2, "type_error")
