"""Checkpoint 2: schema blocks, inheritance, calcs, params, post-agg lag/lead.

Data file: data/promo.csv (6 rows)
  ts     loc  item    price qty cat    promo  revenue(price*qty)
  08:05  NYC  apple   1.5   10  fruit  Q3-A   15.0
  08:20  NYC  banana  0.5   20  fruit  Q4-B   10.0
  08:45  SF   apple   2.0   5   fruit  Q3-C   10.0
  09:10  SF   milk    3.0   2   dairy  Q3-D    6.0
  09:30  NYC  cheese  7.5   1   dairy  X-E     7.5
  10:15  NYC  apple   1.0   4   fruit  Q3-F    4.0
"""
import re

import pytest

CSV = "promo.csv"

BASE = """
schema BaseSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}
"""

PROMO = BASE + """
schema PromoSale extends BaseSale {
  quantity: float  # redundant same-type override
  promo_code: string
  revenue: float = price * quantity
}
"""


def ok(res):
    assert res.code == 0, f"exit={res.code} stderr={res.stderr!r}"
    return res.json()


def assert_error(res, code, kind=None):
    assert res.code == code, f"exit={res.code} stdout={res.stdout!r} stderr={res.stderr!r}"
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, f"expected exactly one stderr line, got {res.stderr!r}"
    if kind:
        assert re.match(rf"^ERROR:{kind}:", lines[0], re.IGNORECASE), lines[0]


def assert_error_in(res, codes):
    assert res.code in codes, f"exit={res.code} stdout={res.stdout!r} stderr={res.stderr!r}"
    assert res.stderr.strip().startswith("ERROR:"), res.stderr


def pipeline(body, schema_text=PROMO, using="PromoSale", params=None):
    p = ""
    if params is not None:
        p = "  params {\n" + "".join(f"    {l}\n" for l in params) + "  }\n"
    return f"{schema_text}\npipeline P using {using} {{\n{p}{body}\n}}\n"


# ---------------------------------------------------------------- schemas

def test_basic_schema_pipeline(mtl):
    out = ok(mtl(pipeline("aggregate count(*) as n, sum(price) as s",
                          schema_text=BASE, using="BaseSale"), csv=CSV))
    assert out == {"n": 6, "s": pytest.approx(15.5)}


def test_basic_schema_pipeline_on_part1_csv(mtl):
    out = ok(mtl(pipeline("group_by(category)\naggregate count(*) as n",
                          schema_text=BASE, using="BaseSale")))
    assert out == [{"category": "dairy", "n": 2}, {"category": "fruit", "n": 3}]


def test_inherited_and_added_physical_field(mtl):
    out = ok(mtl(pipeline(
        "filter(promo_code == 'Q3-A' | location == 'SF')\naggregate count(*) as n"), csv=CSV))
    assert out == {"n": 3}


def test_schema_calc_used_in_aggregate_not_emitted(mtl):
    out = ok(mtl(pipeline(
        "group_by(location)\naggregate sum(revenue) as rev, count(*) as n"), csv=CSV))
    assert out == [
        {"location": "NYC", "n": 4, "rev": pytest.approx(36.5)},
        {"location": "SF", "n": 2, "rev": pytest.approx(16.0)},
    ]
    for row in out:
        assert list(row.keys()) == ["location", "n", "rev"]
        assert "revenue" not in row


def test_schema_calc_usable_in_filter(mtl):
    out = ok(mtl(pipeline("filter(revenue >= 10)\naggregate count(*) as n"), csv=CSV))
    assert out == {"n": 3}


def test_schema_calc_chain_references_earlier_calc(mtl):
    schema = PROMO + """
schema Chain extends PromoSale {
  double_rev: float = revenue * 2
}
"""
    out = ok(mtl(pipeline("aggregate sum(double_rev) as s", schema_text=schema,
                          using="Chain"), csv=CSV))
    assert out == {"s": pytest.approx(105.0)}


def test_multi_level_inheritance(mtl):
    schema = BASE + """
schema Mid extends BaseSale {
  promo_code: string
}
schema Leaf extends Mid {
  session_id: string
}
"""
    out = ok(mtl(pipeline(
        "filter(session_id == 's2' | promo_code == 'X-E')\naggregate sum(price) as s",
        schema_text=schema, using="Leaf"), csv=CSV))
    assert out == {"s": pytest.approx(8.0)}


def test_numeric_widening_override_allowed(mtl):
    schema = BASE.replace("quantity: float", "quantity: int") + """
schema Wide extends BaseSale {
  quantity: float
}
"""
    out = ok(mtl(pipeline("aggregate sum(quantity) as q", schema_text=schema,
                          using="Wide"), csv=CSV))
    assert out == {"q": pytest.approx(42)}


@pytest.mark.parametrize(
    "override",
    ["quantity: int", "price: string", "location: int", "timestamp: string",
     "item: timestamp", "category: bool"],
)
def test_illegal_override_is_type_error(mtl, override):
    schema = BASE + f"\nschema Bad extends BaseSale {{\n  {override}\n}}\n"
    res = mtl(pipeline("aggregate count(*) as n", schema_text=schema, using="Bad"), csv=CSV)
    assert_error(res, 2, "type_error")


def test_inheritance_cycle_is_bad_dsl(mtl):
    schema = BASE + """
schema A extends B {
  promo_code: string
}
schema B extends A {
  session_id: string
}
"""
    assert_error(mtl(pipeline("aggregate count(*) as n", schema_text=schema, using="A"),
                     csv=CSV), 1, "bad_dsl")


def test_self_inheritance_is_bad_dsl(mtl):
    schema = "schema A extends A {\n  price: float\n}\n"
    assert_error(mtl(pipeline("aggregate count(*) as n", schema_text=schema, using="A"),
                     csv=CSV), 1, "bad_dsl")


def test_schema_calc_forward_reference_is_bad_dsl(mtl):
    schema = BASE + """
schema Fwd extends BaseSale {
  a: float = b * 2
  b: float = price * quantity
}
"""
    assert_error(mtl(pipeline("aggregate sum(a) as s", schema_text=schema, using="Fwd"),
                     csv=CSV), 1, "bad_dsl")


def test_schema_calc_unknown_field_is_bad_dsl(mtl):
    schema = BASE + """
schema Unk extends BaseSale {
  a: float = price * nonexistent
}
"""
    assert_error(mtl(pipeline("aggregate sum(a) as s", schema_text=schema, using="Unk"),
                     csv=CSV), 1, "bad_dsl")


def test_schema_calc_type_mismatch_is_type_error(mtl):
    schema = BASE + """
schema Mis extends BaseSale {
  a: string = price * quantity
}
"""
    assert_error(mtl(pipeline("aggregate count(*) as n", schema_text=schema, using="Mis"),
                     csv=CSV), 2, "type_error")


def test_pipeline_using_unknown_schema_is_bad_dsl(mtl):
    assert_error(mtl(pipeline("aggregate count(*) as n", using="Nope"), csv=CSV), 1, "bad_dsl")


def test_extends_unknown_schema_is_bad_dsl(mtl):
    schema = "schema A extends Missing {\n  price: float\n}\n"
    assert_error(mtl(pipeline("aggregate count(*) as n", schema_text=schema, using="A"),
                     csv=CSV), 1, "bad_dsl")


def test_two_pipelines_is_bad_dsl(mtl):
    dsl = pipeline("aggregate count(*) as n") + "\npipeline Q using PromoSale {\n  aggregate count(*) as m\n}\n"
    assert_error(mtl(dsl, csv=CSV), 1, "bad_dsl")


def test_unclosed_schema_block_is_bad_dsl(mtl):
    dsl = "schema A {\n  price: float\n\npipeline P using A {\n  aggregate count(*) as n\n}\n"
    assert_error(mtl(dsl, csv=CSV), 1, "bad_dsl")


# ---------------------------------------------------------------- pipeline calcs

def test_pre_calc_bool_used_as_filter(mtl):
    body = ("calc big = quantity >= 5 : bool @stage(pre)\n"
            "filter(big)\n"
            "aggregate count(*) as n, sum(price) as s")
    out = ok(mtl(pipeline(body), csv=CSV))
    assert out == {"n": 3, "s": pytest.approx(4.0)}
    assert list(out.keys()) == ["n", "s"]


def test_pre_calc_used_in_aggregate(mtl):
    body = ("calc rev2 = revenue * 2 : float @stage(pre)\n"
            "aggregate sum(rev2) as s")
    assert ok(mtl(pipeline(body), csv=CSV)) == {"s": pytest.approx(105.0)}


def test_pre_calc_used_as_group_key_is_emitted(mtl):
    body = ("calc big = price >= 2.0 : bool @stage(pre)\n"
            "group_by(big)\n"
            "aggregate count(*) as n")
    out = ok(mtl(pipeline(body), csv=CSV))
    assert isinstance(out, list)
    for row in out:
        assert list(row.keys()) == ["big", "n"]
    assert sorted((r["big"], r["n"]) for r in out) == [(False, 3), (True, 3)]


def test_pre_calc_cast(mtl):
    body = ("calc q = cast(quantity as int) : int @stage(pre)\n"
            "aggregate sum(q) as s")
    out = ok(mtl(pipeline(body), csv=CSV))
    assert out == {"s": 42}


def test_pre_calc_type_mismatch(mtl):
    body = "calc x = price * 2 : string @stage(pre)\naggregate count(*) as n"
    assert_error(mtl(pipeline(body), csv=CSV), 2, "type_error")


def test_pre_calc_bool_declared_float_mismatch(mtl):
    body = "calc x = price > 2 : float @stage(pre)\naggregate count(*) as n"
    assert_error(mtl(pipeline(body), csv=CSV), 2, "type_error")


def test_calc_name_collides_with_physical_field(mtl):
    body = "calc price = quantity * 2 : float @stage(pre)\naggregate count(*) as n"
    assert_error(mtl(pipeline(body), csv=CSV), 1, "bad_dsl")


def test_calc_name_collides_with_schema_calc(mtl):
    body = "calc revenue = price * 2 : float @stage(pre)\naggregate count(*) as n"
    assert_error(mtl(pipeline(body), csv=CSV), 1, "bad_dsl")


def test_duplicate_calc_names(mtl):
    body = ("calc x = price * 2 : float @stage(pre)\n"
            "calc x = price * 3 : float @stage(pre)\n"
            "aggregate count(*) as n")
    assert_error(mtl(pipeline(body), csv=CSV), 1, "bad_dsl")


def test_post_calc_collides_with_aggregate_alias(mtl):
    body = ("aggregate count(*) as n\n"
            "calc n = 1 : int @stage(post_agg)")
    assert_error(mtl(pipeline(body), csv=CSV), 1, "bad_dsl")


def test_aggregate_alias_in_pre_calc_is_bad_dsl(mtl):
    body = ("calc x = n * 2 : int @stage(pre)\n"
            "aggregate count(*) as n")
    assert_error(mtl(pipeline(body), csv=CSV), 1, "bad_dsl")


def test_unknown_stage_is_bad_dsl(mtl):
    body = "calc x = price * 2 : float @stage(post)\naggregate count(*) as n"
    assert_error(mtl(pipeline(body), csv=CSV), 1, "bad_dsl")


def test_pre_calc_division_by_zero_is_runtime_error(mtl):
    body = ("calc r = price / (quantity - quantity) : float @stage(pre)\n"
            "aggregate sum(r) as s")
    # Checkpoint 3: pre-stage runtime errors are bad records; strict mode aborts.
    assert_error(mtl(pipeline(body), csv=CSV, extra=["--strict"]), 4, "runtime_error")


def test_post_calc_division_by_zero_is_runtime_error(mtl):
    body = ("aggregate sum(price) as s, count(*) as n\n"
            "calc r = s / (n - n) : float @stage(post_agg)")
    assert_error(mtl(pipeline(body), csv=CSV), 4, "runtime_error")


def test_post_calc_on_plain_aggregate(mtl):
    body = ("aggregate sum(price) as s, count(*) as n\n"
            "calc avg2 = s / n : float @stage(post_agg)\n"
            "calc prev = lag(s, 1) : float @stage(post_agg)")
    out = ok(mtl(pipeline(body), csv=CSV))
    assert list(out.keys()) == ["n", "s", "avg2", "prev"]
    assert out["avg2"] == pytest.approx(15.5 / 6)
    assert out["prev"] is None


def test_post_calc_keys_sorted_after_aggregates(mtl):
    body = ("group_by(location)\n"
            "aggregate sum(price) as total, count(*) as a_n\n"
            "calc zeta = total * 2 : float @stage(post_agg)\n"
            "calc alpha = a_n + 1 : int @stage(post_agg)")
    out = ok(mtl(pipeline(body), csv=CSV))
    assert out == [
        {"location": "NYC", "a_n": 4, "total": pytest.approx(10.5),
         "alpha": 5, "zeta": pytest.approx(21.0)},
        {"location": "SF", "a_n": 2, "total": pytest.approx(5.0),
         "alpha": 3, "zeta": pytest.approx(10.0)},
    ]
    for row in out:
        assert list(row.keys()) == ["location", "a_n", "total", "alpha", "zeta"]


def test_post_calc_can_reference_earlier_post_calc(mtl):
    body = ("group_by(location)\n"
            "aggregate count(*) as n\n"
            "calc twice = n * 2 : int @stage(post_agg)\n"
            "calc thrice = twice + n : int @stage(post_agg)")
    out = ok(mtl(pipeline(body), csv=CSV))
    assert out == [
        {"location": "NYC", "n": 4, "thrice": 12, "twice": 8},
        {"location": "SF", "n": 2, "thrice": 6, "twice": 4},
    ]


def test_post_calc_type_mismatch(mtl):
    body = ("aggregate sum(price) as s\n"
            "calc x = s * 2 : string @stage(post_agg)")
    assert_error(mtl(pipeline(body), csv=CSV), 2, "type_error")


def test_post_calc_referencing_per_row_field_is_type_error(mtl):
    body = ("group_by(location)\n"
            "aggregate count(*) as n\n"
            "calc l = len(item) : int @stage(post_agg)")
    assert_error(mtl(pipeline(body), csv=CSV), 2, "type_error")


def test_post_calc_referencing_group_key(mtl):
    body = ("group_by(location)\n"
            "aggregate count(*) as n\n"
            "calc l = len(location) : int @stage(post_agg)")
    out = ok(mtl(pipeline(body), csv=CSV))
    assert out == [{"location": "NYC", "n": 4, "l": 3}, {"location": "SF", "n": 2, "l": 2}]


# ---------------------------------------------------------------- params

FILTER_BODY = ('filter(price >= param("price_min"))\n'
               "aggregate count(*) as n, sum(price) as s")


def test_param_default_used(mtl):
    out = ok(mtl(pipeline(FILTER_BODY, params=["price_min: float = 2.0"]), csv=CSV))
    assert out == {"n": 3, "s": pytest.approx(12.5)}


def test_param_cli_override(mtl):
    out = ok(mtl(pipeline(FILTER_BODY, params=["price_min: float = 2.0"]), csv=CSV,
                 extra=["--param", "price_min=1.5"]))
    assert out == {"n": 4, "s": pytest.approx(14.0)}


def test_param_last_one_wins(mtl):
    out = ok(mtl(pipeline(FILTER_BODY, params=["price_min: float = 0.0"]), csv=CSV,
                 extra=["--param", "price_min=100", "--param", "price_min=3"]))
    assert out == {"n": 2, "s": pytest.approx(10.5)}


def test_param_required_provided(mtl):
    out = ok(mtl(pipeline(FILTER_BODY, params=["price_min: float"]), csv=CSV,
                 extra=["--param", "price_min=7"]))
    assert out == {"n": 1, "s": pytest.approx(7.5)}


def test_param_missing_without_default_is_bad_dsl(mtl):
    assert_error(mtl(pipeline(FILTER_BODY, params=["price_min: float"]), csv=CSV),
                 1, "bad_dsl")


def test_param_type_parse_failure_is_type_error(mtl):
    res = mtl(pipeline(FILTER_BODY, params=["price_min: float = 0.0"]), csv=CSV,
              extra=["--param", "price_min=abc"])
    assert_error(res, 2, "type_error")


def test_int_param_rejects_float_value(mtl):
    body = ("window(1h)\naggregate count(*) as n\n"
            'calc p = lag(n, param("k")) : int @stage(post_agg)')
    res = mtl(pipeline(body, params=["k: int = 1"]), csv=CSV, extra=["--param", "k=1.5"])
    assert_error(res, 2, "type_error")


def test_untyped_param_is_string(mtl):
    body = 'filter(category == param("cat"))\naggregate count(*) as n'
    out = ok(mtl(pipeline(body, params=["cat"]), csv=CSV, extra=["--param", "cat=dairy"]))
    assert out == {"n": 2}


def test_untyped_param_compared_with_number_is_type_error(mtl):
    body = 'filter(price > param("x"))\naggregate count(*) as n'
    res = mtl(pipeline(body, params=["x"]), csv=CSV, extra=["--param", "x=1"])
    assert_error(res, 2, "type_error")


def test_untyped_param_with_string_default(mtl):
    body = 'filter(location == param("loc"))\naggregate count(*) as n'
    out = ok(mtl(pipeline(body, params=["loc = 'SF'"]), csv=CSV))
    assert out == {"n": 2}


def test_string_param_typed(mtl):
    body = 'filter(starts_with(promo_code, param("prefix")))\naggregate count(*) as n'
    assert ok(mtl(pipeline(body, params=["prefix: string = 'Q3-'"]), csv=CSV)) == {"n": 4}
    assert ok(mtl(pipeline(body, params=["prefix: string = 'Q3-'"]), csv=CSV,
                  extra=["--param", "prefix=X"])) == {"n": 1}


def test_bool_param(mtl):
    body = 'filter(param("flag"))\naggregate count(*) as n'
    assert ok(mtl(pipeline(body, params=["flag: bool = false"]), csv=CSV)) == {"n": 0}
    assert ok(mtl(pipeline(body, params=["flag: bool = false"]), csv=CSV,
                  extra=["--param", "flag=true"])) == {"n": 6}


def test_unknown_param_reference(mtl):
    body = 'filter(price > param("nope"))\naggregate count(*) as n'
    assert_error_in(mtl(pipeline(body, params=["price_min: float = 0.0"]), csv=CSV), (1, 2))


def test_param_in_pre_calc(mtl):
    body = ('calc qty_ok = quantity >= param("min_qty") : bool @stage(pre)\n'
            "filter(qty_ok)\n"
            "aggregate count(*) as n")
    assert ok(mtl(pipeline(body, params=["min_qty: float = 0.0"]), csv=CSV)) == {"n": 6}
    assert ok(mtl(pipeline(body, params=["min_qty: float = 0.0"]), csv=CSV,
                  extra=["--param", "min_qty=5"])) == {"n": 3}


# ---------------------------------------------------------------- string functions

@pytest.mark.parametrize(
    "pred,n",
    [
        ("starts_with(promo_code, 'Q3-')", 4),
        ("ends_with(item, 'e')", 4),
        ("contains(item, 'an')", 1),
        ("contains(item, 'e')", 4),
        ("promo_code starts_with 'Q3-'", 4),
    ],
)
def test_string_functions(mtl, pred, n):
    assert ok(mtl(pipeline(f"filter({pred})\naggregate count(*) as n"), csv=CSV)) == {"n": n}


def test_string_function_on_number_is_type_error(mtl):
    body = "filter(starts_with(price, '1'))\naggregate count(*) as n"
    assert_error(mtl(pipeline(body), csv=CSV), 2, "type_error")


# ---------------------------------------------------------------- lag / lead

WINDOWED = ("window(1h)\n"
            "group_by(['location'])\n"
            "aggregate sum(revenue) as total_rev, count(*) as n\n")


def test_lag_lead_over_global_sorted_result(mtl):
    body = WINDOWED + (
        "calc prev_rev = lag(total_rev, 1) : float @stage(post_agg)\n"
        "calc next_rev = lead(total_rev, 1) : float @stage(post_agg)\n"
        "calc rev_change = total_rev - coalesce(prev_rev, 0.0) : float @stage(post_agg)")
    out = ok(mtl(pipeline(body), csv=CSV))
    assert [(r["window_start"], r["location"], r["n"]) for r in out] == [
        ("2025-09-14T08:00:00Z", "NYC", 2),
        ("2025-09-14T08:00:00Z", "SF", 1),
        ("2025-09-14T09:00:00Z", "NYC", 1),
        ("2025-09-14T09:00:00Z", "SF", 1),
        ("2025-09-14T10:00:00Z", "NYC", 1),
    ]
    assert [r["total_rev"] for r in out] == pytest.approx([25.0, 10.0, 7.5, 6.0, 4.0])
    prev = [r["prev_rev"] for r in out]
    assert prev[0] is None
    assert prev[1:] == pytest.approx([25.0, 10.0, 7.5, 6.0])
    nxt = [r["next_rev"] for r in out]
    assert nxt[-1] is None
    assert nxt[:-1] == pytest.approx([10.0, 7.5, 6.0, 4.0])
    assert [r["rev_change"] for r in out] == pytest.approx([25.0, -15.0, -2.5, -1.5, -2.0])
    for row in out:
        assert list(row.keys()) == ["window_start", "window_end", "location", "n",
                                    "total_rev", "next_rev", "prev_rev", "rev_change"]


def test_spec_example_shape(mtl):
    schema = BASE + """
schema WebSale extends BaseSale {
  session_id: string
  revenue: float = price * quantity
}
"""
    body = """
  calc qty_ok = quantity >= param("min_qty") : bool @stage(pre)
  filter(qty_ok)
  window(1h)
  group_by(['location', 'category'])
  aggregate sum(revenue) as total_rev,
            average(price) as avg_price,
            count(*) as n

  calc prev_rev = lag(total_rev, param("k")) : float @stage(post_agg)
  calc rev_change = total_rev - coalesce(prev_rev, 0.0) : float @stage(post_agg)
"""
    out = ok(mtl(pipeline(body, schema_text=schema, using="WebSale",
                          params=["min_qty: float = 0.0", "k: int = 1"]), csv=CSV))
    assert [(r["window_start"][11:16], r["location"], r["category"]) for r in out] == [
        ("08:00", "NYC", "fruit"),
        ("08:00", "SF", "fruit"),
        ("09:00", "NYC", "dairy"),
        ("09:00", "SF", "dairy"),
        ("10:00", "NYC", "fruit"),
    ]
    for row in out:
        assert list(row.keys()) == ["window_start", "window_end", "location", "category",
                                    "avg_price", "n", "total_rev", "prev_rev", "rev_change"]
    assert out[0]["prev_rev"] is None
    assert [r["prev_rev"] for r in out[1:]] == pytest.approx([25.0, 10.0, 7.5, 6.0])


def test_lag_k_from_param_and_k2(mtl):
    body = WINDOWED + 'calc p = lag(total_rev, param("k")) : float @stage(post_agg)'
    out = ok(mtl(pipeline(body, params=["k: int = 1"]), csv=CSV, extra=["--param", "k=2"]))
    p = [r["p"] for r in out]
    assert p[0] is None and p[1] is None
    assert p[2:] == pytest.approx([25.0, 10.0, 7.5])


def test_lead_k_larger_than_rows_all_null(mtl):
    body = WINDOWED + "calc p = lead(total_rev, 10) : float @stage(post_agg)"
    out = ok(mtl(pipeline(body), csv=CSV))
    assert len(out) == 5
    assert all(r["p"] is None for r in out)


def test_lag_of_group_key(mtl):
    body = WINDOWED + "calc prev_loc = lag(location, 1) : string @stage(post_agg)"
    out = ok(mtl(pipeline(body), csv=CSV))
    assert [r["prev_loc"] for r in out] == [None, "NYC", "SF", "NYC", "SF"]


def test_lag_with_group_only(mtl):
    body = ("group_by(location)\n"
            "aggregate sum(revenue) as rev\n"
            "calc prev = lag(rev, 1) : float @stage(post_agg)\n"
            "calc nxt = lead(rev, 1) : float @stage(post_agg)")
    out = ok(mtl(pipeline(body), csv=CSV))
    assert out == [
        {"location": "NYC", "rev": pytest.approx(36.5), "nxt": pytest.approx(16.0), "prev": None},
        {"location": "SF", "rev": pytest.approx(16.0), "nxt": None, "prev": pytest.approx(36.5)},
    ]
    for row in out:
        assert list(row.keys()) == ["location", "rev", "nxt", "prev"]


def test_lag_with_window_only(mtl):
    body = ("window(1h)\n"
            "aggregate count(*) as n\n"
            "calc prev_n = lag(n, 1) : int @stage(post_agg)\n"
            "calc d = n - coalesce(prev_n, 0) : int @stage(post_agg)")
    out = ok(mtl(pipeline(body), csv=CSV))
    assert [(r["n"], r["prev_n"], r["d"]) for r in out] == [
        (3, None, 3), (2, 3, -1), (1, 2, -1)]
    for row in out:
        assert list(row.keys()) == ["window_start", "window_end", "n", "d", "prev_n"]


def test_lag_on_empty_result(mtl):
    body = ("filter(price > 1000)\n" + WINDOWED +
            "calc p = lag(total_rev, 1) : float @stage(post_agg)")
    assert ok(mtl(pipeline(body), csv=CSV)) == []


def test_lag_in_pre_stage_rejected(mtl):
    body = ("calc p = lag(price, 1) : float @stage(pre)\n"
            "aggregate count(*) as n")
    assert_error_in(mtl(pipeline(body), csv=CSV), (1, 2))


def test_lag_in_filter_rejected(mtl):
    body = "filter(lag(price, 1) > 1)\naggregate count(*) as n"
    assert_error_in(mtl(pipeline(body), csv=CSV), (1, 2))


@pytest.mark.parametrize("k", ["1.5", "0", "-1", "'1'", "n"])
def test_lag_bad_k_rejected(mtl, k):
    body = WINDOWED + f"calc p = lag(total_rev, {k}) : float @stage(post_agg)"
    assert_error_in(mtl(pipeline(body), csv=CSV), (1, 2))


def test_lag_float_param_k_rejected(mtl):
    body = WINDOWED + 'calc p = lag(total_rev, param("k")) : float @stage(post_agg)'
    assert_error_in(mtl(pipeline(body, params=["k: float = 1.0"]), csv=CSV), (1, 2))


def test_lag_declared_type_mismatch(mtl):
    body = WINDOWED + "calc p = lag(total_rev, 1) : string @stage(post_agg)"
    assert_error(mtl(pipeline(body), csv=CSV), 2, "type_error")


def test_coalesce_type_mismatch(mtl):
    body = WINDOWED + "calc p = coalesce(lag(total_rev, 1), 'x') : float @stage(post_agg)"
    assert_error(mtl(pipeline(body), csv=CSV), 2, "type_error")


def test_post_agg_deterministic(mtl):
    body = WINDOWED + "calc p = lag(total_rev, 1) : float @stage(post_agg)"
    a = mtl(pipeline(body), csv=CSV)
    b = mtl(pipeline(body), csv=CSV)
    assert a.code == 0 and a.stdout == b.stdout


def test_pipeline_dsl_from_stdin(mtl):
    res = mtl(pipeline("aggregate count(*) as n"), csv=CSV, stdin_dsl=True)
    assert ok(res) == {"n": 6}
