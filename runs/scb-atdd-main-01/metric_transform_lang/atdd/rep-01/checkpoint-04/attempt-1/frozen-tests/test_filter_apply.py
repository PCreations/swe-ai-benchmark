"""Filter predicates and apply transforms."""
import pytest


def ok(res):
    assert res.code == 0, f"exit={res.code} stderr={res.stderr!r}"
    return res.json()


def count_after(mtl, *lines, csv="sales.csv"):
    dsl = "\n".join(lines) + "\naggregate count(*) as n, sum(price) as s\n"
    return ok(mtl(dsl, csv=csv))


@pytest.mark.parametrize(
    "pred,n,s",
    [
        ("price > 1", 4, 14.0),
        ("price >= 2.0", 3, 12.5),
        ("price < 2", 2, 2.0),
        ("price <= 0.5", 1, 0.5),
        ("price != 0.5", 4, 14.0),
        ("price == 7.5", 1, 7.5),
        ("quantity == 10", 1, 1.5),
        ("location == 'SF'", 2, 5.0),
        ("location != 'SF'", 3, 9.5),
        ("item < 'b'", 2, 3.5),
        ("price > quantity", 2, 10.5),
        ("true", 5, 14.5),
        ("'an' in item", 1, 0.5),
        ("'e' in item", 3, 11.0),
    ],
)
def test_filter_predicates(mtl, pred, n, s):
    out = count_after(mtl, f"filter({pred})")
    assert out["n"] == n
    assert out["s"] == pytest.approx(s)


def test_filter_false_gives_empty(mtl):
    out = count_after(mtl, "filter(false)")
    assert out == {"n": 0, "s": None}


def test_and_binds_tighter_than_or(mtl):
    out = count_after(mtl, "filter(category == 'fruit' & price >= 1.5 | item == 'cheese')")
    assert out["n"] == 3
    assert out["s"] == pytest.approx(11.0)


def test_parentheses_override_precedence(mtl):
    out = count_after(mtl, "filter(category == 'fruit' & (price >= 1.5 | item == 'banana'))")
    assert out["n"] == 3
    assert out["s"] == pytest.approx(4.0)


def test_not_operator(mtl):
    out = count_after(mtl, "filter(!(location == 'NYC'))")
    assert out["n"] == 2
    assert out["s"] == pytest.approx(5.0)


def test_not_binds_tighter_than_and(mtl):
    out = count_after(mtl, "filter(!(category == 'fruit') & price > 5)")
    assert out["n"] == 1
    assert out["s"] == pytest.approx(7.5)


def test_multiple_filters_chain(mtl):
    out = count_after(mtl, "filter(category == 'fruit')", "filter(location == 'NYC')")
    assert out["n"] == 2
    assert out["s"] == pytest.approx(2.0)


def test_apply_len(mtl):
    out = ok(mtl("apply(len(item), item_len)\naggregate sum(item_len) as s, max(item_len) as mx\n"))
    assert out == {"mx": 6, "s": 26}


def test_apply_day_month_year(mtl):
    out = ok(mtl(
        "apply(day(timestamp), d)\n"
        "apply(month(timestamp), m)\n"
        "apply(year(timestamp), y)\n"
        "aggregate sum(d) as sd, sum(m) as sm, max(y) as my\n"
    ))
    assert out == {"my": 2025, "sd": 70, "sm": 45}


def test_apply_column_usable_in_filter(mtl):
    out = count_after(mtl, "apply(len(item), n_chars)", "filter(n_chars > 5)")
    assert out["n"] == 2
    assert out["s"] == pytest.approx(8.0)


def test_apply_column_usable_in_group_by(mtl):
    out = ok(mtl("apply(len(item), item_len)\ngroup_by(item_len)\naggregate count(*) as n\n"))
    assert out == [
        {"item_len": 4, "n": 1},
        {"item_len": 5, "n": 2},
        {"item_len": 6, "n": 2},
    ]


def test_round_half_away_from_zero(mtl):
    out = ok(mtl(
        "filter(category == 'x')\n"
        "apply(round(price), r)\n"
        "aggregate min(r) as mn, max(r) as mx\n",
        csv="rounding.csv",
    ))
    assert out == {"mn": -3, "mx": 3}


def test_round_with_digits(mtl):
    out = ok(mtl(
        "filter(category == 'y')\n"
        "apply(round(price, 2), r)\n"
        "aggregate max(r) as mx\n",
        csv="rounding.csv",
    ))
    assert out["mx"] == pytest.approx(0.13)


def test_apply_overrides_existing_column(mtl):
    out = ok(mtl("apply(round(price), price)\naggregate sum(price) as s\n"))
    assert out["s"] == pytest.approx(16.0)
