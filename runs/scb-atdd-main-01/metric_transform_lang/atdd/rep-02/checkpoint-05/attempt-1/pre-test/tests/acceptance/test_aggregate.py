import math

import pytest

from conftest import HEADER, assert_error


def test_basic_aggregates_single_object(run_mtl):
    dsl = (
        "aggregate sum(price) as total, average(price) as avg, median(quantity) as med, "
        "count(*) as n, min(price) as lo, max(price) as hi\n"
    )
    res = run_mtl(dsl)
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert isinstance(out, dict)
    assert out["total"] == pytest.approx(8.0)
    assert out["avg"] == pytest.approx(1.6)
    assert out["med"] == pytest.approx(3.0)
    assert out["n"] == 5
    assert out["lo"] == pytest.approx(0.5)
    assert out["hi"] == pytest.approx(3.0)


def test_population_std_and_var(run_mtl):
    res = run_mtl("aggregate std(price) as s, var(price) as v\n")
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out["v"] == pytest.approx(0.74)
    assert out["s"] == pytest.approx(math.sqrt(0.74))


def test_median_even_count(run_mtl):
    res = run_mtl("filter(location == 'Lyon')\naggregate median(quantity) as m\n")
    assert res.returncode == 0, res.stderr
    assert res.json()["m"] == pytest.approx(2.5)


def test_aggregate_alias_key_order_lexicographic(run_mtl):
    res = run_mtl("aggregate sum(price) as zeta, count(*) as alpha, max(price) as Mid\n")
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert list(out.keys()) == ["Mid", "alpha", "zeta"]


def test_numbers_are_json_numbers(run_mtl):
    res = run_mtl("aggregate count(*) as n, sum(price) as s\n")
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert isinstance(out["n"], (int, float)) and not isinstance(out["n"], bool)
    assert isinstance(out["s"], (int, float))


def test_empty_input_rows_null_semantics(run_mtl):
    dsl = (
        "filter(price > 100)\n"
        "aggregate count(*) as n, sum(price) as s, average(price) as a, "
        "median(price) as md, std(price) as sd, var(price) as v, "
        "min(price) as lo, max(price) as hi\n"
    )
    res = run_mtl(dsl)
    assert res.returncode == 0, res.stderr
    assert res.json() == {
        "a": None, "hi": None, "lo": None, "md": None,
        "n": 0, "s": None, "sd": None, "v": None,
    }


def test_multiline_aggregate_from_spec(run_mtl):
    dsl = """aggregate sum(price) as total_revenue,
          average(price) as avg_price,
          median(quantity) as median_qty,
          count(*) as n,
          std(price) as price_std,
          var(price) as price_var,
          min(price) as min_price,
          max(price) as max_price
"""
    res = run_mtl(dsl)
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert list(out.keys()) == sorted(out.keys())
    assert set(out.keys()) == {
        "total_revenue", "avg_price", "median_qty", "n",
        "price_std", "price_var", "min_price", "max_price",
    }
    assert out["total_revenue"] == pytest.approx(8.0)
    assert out["n"] == 5
    assert out["median_qty"] == pytest.approx(3.0)


def test_comments_and_blank_lines(run_mtl):
    dsl = "# a comment\n\nfilter(category == 'fruit')\n\n# another\naggregate count(*) as n\n"
    res = run_mtl(dsl)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 3}


def test_non_finite_result_is_runtime_error(run_mtl):
    csv = HEADER + "\n" + "\n".join([
        "2025-09-14T08:00:00Z,Paris,a,1e308,1,kg,x",
        "2025-09-14T08:01:00Z,Paris,b,1e308,1,kg,x",
    ]) + "\n"
    res = run_mtl("aggregate sum(price) as s\n", csv=csv)
    assert_error(res, 4, "runtime_error")


def test_aggregate_over_string_is_type_error(run_mtl):
    res = run_mtl("aggregate sum(item) as s\n")
    assert_error(res, 2, "type_error")


def test_average_over_string_is_type_error(run_mtl):
    res = run_mtl("aggregate average(location) as a\n")
    assert_error(res, 2, "type_error")


def test_extra_columns_and_reordered_columns(run_mtl):
    csv = "\n".join([
        "category,discount,price,channel,item,timestamp,unit,quantity,location",
        "fruit,0.5,1.0,web,apple,2025-09-14T08:00:00Z,kg,1,Paris",
        "fruit,1.5,2.0,store,pear,2025-09-14T08:10:00Z,kg,2,Paris",
        "dairy,2.0,3.0,web,milk,2025-09-14T08:20:00Z,l,3,Lyon",
    ]) + "\n"
    res = run_mtl("filter(channel == 'web')\naggregate sum(discount) as d, sum(price) as p\n", csv=csv)
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out["d"] == pytest.approx(2.5)
    assert out["p"] == pytest.approx(4.0)
