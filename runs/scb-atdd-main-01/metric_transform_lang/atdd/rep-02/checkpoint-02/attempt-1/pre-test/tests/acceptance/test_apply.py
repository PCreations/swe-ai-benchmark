import pytest

from conftest import HEADER, assert_error


def test_len_transform(run_mtl):
    res = run_mtl("apply(len(item), item_len)\naggregate sum(item_len) as s, max(item_len) as m\n")
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out["s"] == 26
    assert out["m"] == 6


def test_applied_column_usable_in_filter(run_mtl):
    res = run_mtl("apply(len(item), item_len)\nfilter(item_len == 6)\naggregate count(*) as n\n")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 2}


def test_day_month_year(run_mtl):
    dsl = (
        "apply(day(timestamp), d)\napply(month(timestamp), mo)\napply(year(timestamp), y)\n"
        "aggregate sum(d) as sd, sum(mo) as sm, max(y) as my, min(y) as ly\n"
    )
    res = run_mtl(dsl)
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out == {"ly": 2025, "my": 2025, "sd": 70, "sm": 45}


def _round_csv(prices):
    rows = [f"2025-09-14T08:0{i}:00Z,Paris,x{i},{p},1,kg,c" for i, p in enumerate(prices)]
    return HEADER + "\n" + "\n".join(rows) + "\n"


def test_round_half_away_from_zero_default_digits(run_mtl):
    csv = _round_csv(["2.5", "-2.5", "1.4"])
    res = run_mtl("apply(round(price), rp)\naggregate sum(rp) as s, min(rp) as lo, max(rp) as hi\n", csv=csv)
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out["hi"] == 3
    assert out["lo"] == -3
    assert out["s"] == 1


def test_round_with_digits(run_mtl):
    csv = _round_csv(["1.25", "-1.25"])
    res = run_mtl("apply(round(price, 1), rp)\naggregate min(rp) as lo, max(rp) as hi\n", csv=csv)
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out["hi"] == pytest.approx(1.3)
    assert out["lo"] == pytest.approx(-1.3)


def test_apply_overrides_existing_column(run_mtl):
    res = run_mtl("apply(round(price), price)\naggregate sum(price) as s\n")
    assert res.returncode == 0, res.stderr
    assert res.json()["s"] == pytest.approx(9.0)


def test_len_on_number_is_type_error(run_mtl):
    res = run_mtl("apply(len(price), l)\naggregate count(*) as n\n")
    assert_error(res, 2, "type_error")


def test_day_on_string_is_type_error(run_mtl):
    res = run_mtl("apply(day(item), d)\naggregate count(*) as n\n")
    assert_error(res, 2, "type_error")


def test_month_on_number_is_type_error(run_mtl):
    res = run_mtl("apply(month(price), m)\naggregate count(*) as n\n")
    assert_error(res, 2, "type_error")


def test_round_on_string_is_type_error(run_mtl):
    res = run_mtl("apply(round(item), r)\naggregate count(*) as n\n")
    assert_error(res, 2, "type_error")
