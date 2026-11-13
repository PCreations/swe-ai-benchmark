"""Aggregations, grouping, windowing and output normalization."""
import json
import math

import pytest


def ok(res):
    assert res.code == 0, f"exit={res.code} stderr={res.stderr!r}"
    return res.json()


def test_plain_aggregate_all_functions(mtl):
    out = ok(mtl(
        "aggregate sum(price) as total, average(price) as avg_price, "
        "median(quantity) as med_q, count(*) as n, std(price) as p_std, "
        "var(price) as p_var, min(price) as min_p, max(price) as max_p\n"
    ))
    assert isinstance(out, dict)
    assert list(out.keys()) == sorted(
        ["total", "avg_price", "med_q", "n", "p_std", "p_var", "min_p", "max_p"]
    )
    assert out["total"] == pytest.approx(14.5)
    assert out["avg_price"] == pytest.approx(2.9)
    assert out["med_q"] == pytest.approx(5.0)
    assert out["n"] == 5
    assert out["p_var"] == pytest.approx(5.94)
    assert out["p_std"] == pytest.approx(math.sqrt(5.94))
    assert out["min_p"] == pytest.approx(0.5)
    assert out["max_p"] == pytest.approx(7.5)


def test_numbers_are_json_numbers(mtl):
    out = ok(mtl("aggregate count(*) as n, sum(price) as s\n"))
    for v in out.values():
        assert isinstance(v, (int, float)) and not isinstance(v, bool)


def test_median_even_count(mtl):
    out = ok(mtl("filter(category == 'dairy')\naggregate median(price) as m\n"))
    assert out == {"m": pytest.approx(5.25)}


def test_multiline_aggregate_list(mtl):
    dsl = (
        "aggregate sum(price) as total_revenue,\n"
        "          average(price) as avg_price,\n"
        "          count(*) as n\n"
    )
    out = ok(mtl(dsl))
    assert list(out.keys()) == ["avg_price", "n", "total_revenue"]
    assert out["n"] == 5
    assert out["total_revenue"] == pytest.approx(14.5)


def test_comments_and_blank_lines(mtl):
    dsl = (
        "# a comment\n"
        "\n"
        "filter(price > 1)\n"
        "   \n"
        "# another comment\n"
        "aggregate count(*) as n\n"
    )
    assert ok(mtl(dsl)) == {"n": 4}


def test_empty_input_semantics(mtl):
    out = ok(mtl(
        "filter(price > 1000)\n"
        "aggregate count(*) as n, sum(price) as s, average(price) as a, "
        "median(price) as md, std(price) as sd, var(price) as v, "
        "min(price) as mn, max(price) as mx\n"
    ))
    assert out == {
        "a": None, "md": None, "mn": None, "mx": None,
        "n": 0, "s": None, "sd": None, "v": None,
    }
    assert list(out.keys()) == ["a", "md", "mn", "mx", "n", "s", "sd", "v"]


def test_group_by_single(mtl):
    out = ok(mtl(
        "group_by(category)\n"
        "aggregate sum(price) as total, count(*) as n, median(price) as med\n"
    ))
    assert out == [
        {"category": "dairy", "med": pytest.approx(5.25), "n": 2, "total": pytest.approx(10.5)},
        {"category": "fruit", "med": pytest.approx(1.5), "n": 3, "total": pytest.approx(4.0)},
    ]
    for row in out:
        assert list(row.keys()) == ["category", "med", "n", "total"]


def test_group_by_list_order_and_keys(mtl):
    out = ok(mtl(
        "group_by([location, category])\n"
        "aggregate sum(price) as total, count(*) as n\n"
    ))
    assert [(r["location"], r["category"], r["n"]) for r in out] == [
        ("NYC", "dairy", 1),
        ("NYC", "fruit", 2),
        ("SF", "dairy", 1),
        ("SF", "fruit", 1),
    ]
    assert [r["total"] for r in out] == pytest.approx([7.5, 2.0, 3.0, 2.0])
    for row in out:
        assert list(row.keys()) == ["location", "category", "n", "total"]


def test_group_by_list_declared_order_matters(mtl):
    out = ok(mtl("group_by([category, location])\naggregate count(*) as n\n"))
    assert [(r["category"], r["location"]) for r in out] == [
        ("dairy", "NYC"), ("dairy", "SF"), ("fruit", "NYC"), ("fruit", "SF"),
    ]
    assert list(out[0].keys()) == ["category", "location", "n"]


def test_group_by_numeric_sorted_numerically(mtl):
    out = ok(mtl("group_by(quantity)\naggregate count(*) as n\n"))
    assert [r["quantity"] for r in out] == [1, 2, 5, 10, 20]
    for r in out:
        assert isinstance(r["quantity"], (int, float))


def test_group_by_unicode_codepoint_order(mtl, tmp_path):
    csv = tmp_path / "u.csv"
    csv.write_text(
        "timestamp,location,item,price,quantity,unit,category\n"
        "2025-09-14T08:05:00Z,b,x,1,1,kg,c\n"
        "2025-09-14T08:05:00Z,a,x,1,1,kg,c\n"
        "2025-09-14T08:05:00Z,B,x,1,1,kg,c\n"
        "2025-09-14T08:05:00Z,é,x,1,1,kg,c\n",
        encoding="utf-8",
    )
    out = ok(mtl("group_by(location)\naggregate count(*) as n\n", csv=csv))
    assert [r["location"] for r in out] == ["B", "a", "b", "é"]


def test_window_only(mtl):
    out = ok(mtl("window(1h)\naggregate sum(price) as total, count(*) as n\n"))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "n": 3, "total": pytest.approx(4.0)},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "n": 2, "total": pytest.approx(10.5)},
    ]
    for row in out:
        assert list(row.keys()) == ["window_start", "window_end", "n", "total"]


def test_window_minutes_start_inclusive(mtl):
    out = ok(mtl("window(30m)\naggregate count(*) as n\n"))
    assert [(r["window_start"], r["window_end"], r["n"]) for r in out] == [
        ("2025-09-14T08:00:00Z", "2025-09-14T08:30:00Z", 2),
        ("2025-09-14T08:30:00Z", "2025-09-14T09:00:00Z", 1),
        ("2025-09-14T09:00:00Z", "2025-09-14T09:30:00Z", 1),
        ("2025-09-14T09:30:00Z", "2025-09-14T10:00:00Z", 1),
    ]


def test_window_days_aligned_to_epoch(mtl):
    out = ok(mtl("window(7d)\naggregate count(*) as n\n"))
    assert out == [
        {"window_start": "2025-09-11T00:00:00Z", "window_end": "2025-09-18T00:00:00Z", "n": 5}
    ]


def test_window_24h(mtl):
    out = ok(mtl("window(24h)\naggregate count(*) as n\n"))
    assert out == [
        {"window_start": "2025-09-14T00:00:00Z", "window_end": "2025-09-15T00:00:00Z", "n": 5}
    ]


def test_window_and_group_by(mtl):
    out = ok(mtl(
        "window(1h)\n"
        "group_by(location)\n"
        "aggregate sum(price) as total, count(*) as n\n"
    ))
    assert [(r["window_start"], r["window_end"], r["location"], r["n"]) for r in out] == [
        ("2025-09-14T08:00:00Z", "2025-09-14T09:00:00Z", "NYC", 2),
        ("2025-09-14T08:00:00Z", "2025-09-14T09:00:00Z", "SF", 1),
        ("2025-09-14T09:00:00Z", "2025-09-14T10:00:00Z", "NYC", 1),
        ("2025-09-14T09:00:00Z", "2025-09-14T10:00:00Z", "SF", 1),
    ]
    assert [r["total"] for r in out] == pytest.approx([2.0, 2.0, 7.5, 3.0])
    for row in out:
        assert list(row.keys()) == ["window_start", "window_end", "location", "n", "total"]


def test_group_by_before_window_statement_order(mtl):
    out = ok(mtl("group_by(location)\nwindow(1h)\naggregate count(*) as n\n"))
    assert [(r["window_start"], r["location"]) for r in out] == [
        ("2025-09-14T08:00:00Z", "NYC"),
        ("2025-09-14T08:00:00Z", "SF"),
        ("2025-09-14T09:00:00Z", "NYC"),
        ("2025-09-14T09:00:00Z", "SF"),
    ]


def test_tz_applied_to_naive_timestamps(mtl):
    out = ok(mtl("window(1h)\naggregate count(*) as n\n", csv="naive.csv",
                 extra=["--tz", "America/New_York"]))
    assert out == [
        {"window_start": "2025-09-14T12:00:00Z", "window_end": "2025-09-14T13:00:00Z", "n": 2}
    ]


def test_naive_timestamps_default_utc(mtl):
    out = ok(mtl("window(1h)\naggregate count(*) as n\n", csv="naive.csv"))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "n": 2}
    ]


def test_offsets_respected(mtl):
    out = ok(mtl("window(1h)\naggregate count(*) as n, sum(price) as s\n",
                 csv="offsets.csv", extra=["--tz", "Asia/Tokyo"]))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "n": 2, "s": pytest.approx(4.0)}
    ]


def test_custom_timestamp_format(mtl):
    out = ok(mtl("window(1h)\naggregate count(*) as n\n", csv="custom_format.csv",
                 extra=["--timestamp-format", "%d/%m/%Y %H:%M"]))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "n": 1},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z", "n": 1},
    ]


def test_shuffled_columns_and_extra_columns(mtl):
    out = ok(mtl(
        "filter(store_id == 2)\n"
        "group_by(note)\n"
        "aggregate sum(price) as s, count(*) as n\n",
        csv="shuffled_extra.csv",
    ))
    assert out == [
        {"note": "promo", "n": 1, "s": pytest.approx(2.0)},
        {"note": "regular", "n": 2, "s": pytest.approx(3.5)},
    ]


def test_out_file(mtl, tmp_path):
    dest = tmp_path / "result.json"
    res = mtl("aggregate count(*) as n\n", extra=["--out", str(dest)])
    assert res.code == 0, res.stderr
    assert json.loads(dest.read_text(encoding="utf-8")) == {"n": 5}


def test_dsl_from_stdin(mtl):
    res = mtl("filter(category == 'fruit')\naggregate count(*) as n\n", stdin_dsl=True)
    assert ok(res) == {"n": 3}


def test_deterministic_output(mtl):
    dsl = "window(1h)\ngroup_by([location, category])\naggregate sum(price) as s, std(price) as sd\n"
    a = mtl(dsl)
    b = mtl(dsl)
    assert a.code == 0 and b.code == 0
    assert a.stdout == b.stdout
