"""Acceptance tests for checkpoint 2: schemas, calcs, params, post-agg lag/lead."""
import pytest
from pytest import approx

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

# Rows in sales.csv:
# 08:05 NYC apple  1.5  10 fruit      rev 15
# 08:20 NYC banana 0.5  20 fruit      rev 10
# 09:10 SF  apple  2.0   5 fruit      rev 10
# 09:40 SF  carrot 1.0   8 vegetable  rev 8
# 10:15 NYC carrot 1.25  4 vegetable  rev 5


def assert_error(res, code, kind):
    assert res.code == code, (res.code, res.stdout, res.stderr)
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, res.stderr
    assert lines[0].lower().startswith(f"error:{kind}:"), lines[0]


def assert_error_any(res, codes):
    assert res.code in codes, (res.code, res.stdout, res.stderr)
    assert res.stdout.strip() == "" or res.code != 0
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, res.stderr
    assert lines[0].lower().startswith("error:"), lines[0]


def pipeline(body, schema="BaseSale", extra_schemas="", name="P"):
    return BASE + extra_schemas + f"\npipeline {name} using {schema} {{\n{body}\n}}\n"


# ---------------- schemas ----------------

def test_basic_schema_and_pipeline(run):
    res = run(pipeline("  aggregate sum(price) as total, count(*) as n"))
    assert res.code == 0, res.stderr
    out = res.json()
    assert list(out.keys()) == ["n", "total"]
    assert out["total"] == approx(6.25)
    assert out["n"] == 5


def test_pipeline_existing_statements_inside_block(run):
    body = (
        "  filter(location == 'NYC')\n"
        "  window(1h)\n"
        "  aggregate count(*) as n\n"
    )
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    assert res.json() == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "n": 2},
        {"window_start": "2025-09-14T10:00:00Z", "window_end": "2025-09-14T11:00:00Z", "n": 1},
    ]


def test_schema_calc_field_used_in_aggregate(run):
    extra = """
schema RevSale extends BaseSale {
  revenue: float = price * quantity
}
"""
    res = run(pipeline("  group_by(location)\n  aggregate sum(revenue) as rev", "RevSale", extra))
    assert res.code == 0, res.stderr
    out = res.json()
    assert [list(o.keys()) for o in out] == [["location", "rev"]] * 2
    assert out[0]["location"] == "NYC" and out[0]["rev"] == approx(30)
    assert out[1]["location"] == "SF" and out[1]["rev"] == approx(18)


def test_schema_calc_not_in_output_when_unused(run):
    extra = """
schema RevSale extends BaseSale {
  revenue: float = price * quantity
}
"""
    res = run(pipeline("  aggregate count(*) as n", "RevSale", extra))
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 5}


def test_multi_level_inheritance_and_chained_calcs(run):
    extra = """
schema A extends BaseSale {
  revenue: float = price * quantity
}
schema B extends A {
  double_rev: float = revenue * 2
}
"""
    res = run(pipeline("  aggregate sum(double_rev) as d", "B", extra))
    assert res.code == 0, res.stderr
    assert res.json()["d"] == approx(96)


def test_physical_added_field_from_csv(run):
    csv = (
        "timestamp,location,item,price,quantity,unit,category,promo_code\n"
        "2025-09-14T08:05:00Z,NYC,apple,1.5,10,kg,fruit,Q3-A\n"
        "2025-09-14T08:20:00Z,NYC,banana,0.5,20,kg,fruit,Q4-B\n"
        "2025-09-14T09:10:00Z,SF,apple,2.0,5,kg,fruit,Q3-C\n"
    )
    extra = """
schema PromoSale extends BaseSale {
  promo_code: string
}
"""
    res = run(pipeline("  filter(starts_with(promo_code, 'Q3-'))\n  aggregate sum(price) as s",
                       "PromoSale", extra), csv_text=csv)
    assert res.code == 0, res.stderr
    assert res.json() == {"s": approx(3.5)}


def test_override_same_type_allowed(run):
    extra = """
schema Child extends BaseSale {
  quantity: float
  price: float
}
"""
    res = run(pipeline("  aggregate sum(quantity) as q", "Child", extra))
    assert res.code == 0, res.stderr
    assert res.json()["q"] == approx(47)


def test_override_int_to_float_widening_allowed(run):
    base = """
schema IntBase {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: int
  unit: string
  category: string
}
schema Wide extends IntBase {
  quantity: float
}
"""
    res = run(pipeline("  aggregate sum(quantity) as q", "Wide", base))
    assert res.code == 0, res.stderr
    assert res.json()["q"] == approx(47)


@pytest.mark.parametrize("field,newtype", [
    ("price", "int"),          # float -> int narrowing
    ("location", "int"),       # string -> int
    ("timestamp", "string"),   # timestamp -> string
    ("price", "string"),       # float -> string
    ("item", "bool"),          # string -> bool
])
def test_illegal_override_is_type_error(run, field, newtype):
    extra = f"""
schema Bad extends BaseSale {{
  {field}: {newtype}
}}
"""
    assert_error(run(pipeline("  aggregate count(*) as n", "Bad", extra)), 2, "type_error")


def test_inheritance_cycle_is_bad_dsl(run):
    dsl = """
schema A extends B {
  x: float
}
schema B extends A {
  y: float
}
pipeline P using A {
  aggregate count(*) as n
}
"""
    assert_error(run(dsl), 1, "bad_dsl")


def test_self_inheritance_is_bad_dsl(run):
    dsl = BASE + """
schema A extends A {
  x: float
}
pipeline P using A {
  aggregate count(*) as n
}
"""
    assert_error(run(dsl), 1, "bad_dsl")


def test_multiple_inheritance_is_bad_dsl(run):
    extra = """
schema Other {
  promo_code: string
}
schema Multi extends BaseSale, Other {
  x: float = price
}
"""
    assert_error(run(pipeline("  aggregate count(*) as n", "Multi", extra)), 1, "bad_dsl")


def test_schema_calc_forward_reference_is_bad_dsl(run):
    extra = """
schema Fwd extends BaseSale {
  a: float = b * 2
  b: float = price * quantity
}
"""
    assert_error(run(pipeline("  aggregate count(*) as n", "Fwd", extra)), 1, "bad_dsl")


def test_schema_calc_unknown_field_is_bad_dsl(run):
    extra = """
schema Unk extends BaseSale {
  a: float = nonexistent * 2
}
"""
    assert_error(run(pipeline("  aggregate count(*) as n", "Unk", extra)), 1, "bad_dsl")


def test_two_pipelines_is_bad_dsl(run):
    dsl = BASE + """
pipeline P1 using BaseSale {
  aggregate count(*) as n
}
pipeline P2 using BaseSale {
  aggregate count(*) as n
}
"""
    assert_error(run(dsl), 1, "bad_dsl")


def test_unclosed_pipeline_block_is_bad_dsl(run):
    dsl = BASE + "\npipeline P using BaseSale {\n  aggregate count(*) as n\n"
    assert_error(run(dsl), 1, "bad_dsl")


# ---------------- pipeline calcs (pre) ----------------

def test_pre_calc_used_in_filter_not_emitted(run):
    body = (
        "  calc qty_ok = quantity >= 8 : bool @stage(pre)\n"
        "  filter(qty_ok)\n"
        "  aggregate count(*) as n, sum(price) as s\n"
    )
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    out = res.json()
    assert list(out.keys()) == ["n", "s"]
    assert out["n"] == 3
    assert out["s"] == approx(3.0)


def test_pre_calc_used_as_aggregate_input(run):
    body = (
        "  calc rev = price * quantity : float @stage(pre)\n"
        "  aggregate sum(rev) as total_rev, max(rev) as top\n"
    )
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    out = res.json()
    assert list(out.keys()) == ["top", "total_rev"]
    assert out["total_rev"] == approx(48)
    assert out["top"] == approx(15)


def test_pre_calc_used_as_group_key_is_emitted(run):
    body = (
        "  calc loc = location : string @stage(pre)\n"
        "  group_by(loc)\n"
        "  aggregate count(*) as n\n"
    )
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    assert res.json() == [{"loc": "NYC", "n": 3}, {"loc": "SF", "n": 2}]


def test_pre_calc_uses_schema_calc(run):
    extra = """
schema RevSale extends BaseSale {
  revenue: float = price * quantity
}
"""
    body = (
        "  calc big = revenue >= 10 : bool @stage(pre)\n"
        "  filter(big)\n"
        "  aggregate count(*) as n\n"
    )
    res = run(pipeline(body, "RevSale", extra))
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 3}


def test_calc_with_cast(run):
    base = """
schema IntBase {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: int
  unit: string
  category: string
}
"""
    body = (
        "  calc qf = cast(quantity as float) : float @stage(pre)\n"
        "  aggregate sum(qf) as q\n"
    )
    res = run(pipeline(body, "IntBase", base))
    assert res.code == 0, res.stderr
    assert res.json()["q"] == approx(47)


@pytest.mark.parametrize("calc", [
    "calc x = price * quantity : string @stage(pre)",
    "calc x = price * quantity : int @stage(pre)",
    "calc x = price > 1 : float @stage(pre)",
    "calc x = location : bool @stage(pre)",
    "calc x = cast(price as float) : int @stage(pre)",
])
def test_calc_type_mismatch_is_type_error(run, calc):
    body = f"  {calc}\n  aggregate count(*) as n\n"
    assert_error(run(pipeline(body)), 2, "type_error")


def test_calc_name_collides_with_physical_field_is_bad_dsl(run):
    body = "  calc price = quantity * 2 : float @stage(pre)\n  aggregate count(*) as n\n"
    assert_error(run(pipeline(body)), 1, "bad_dsl")


def test_duplicate_calc_names_is_bad_dsl(run):
    body = (
        "  calc a = price * 2 : float @stage(pre)\n"
        "  calc a = price * 3 : float @stage(pre)\n"
        "  aggregate count(*) as n\n"
    )
    assert_error(run(pipeline(body)), 1, "bad_dsl")


def test_aggregate_alias_in_pre_calc_is_bad_dsl(run):
    body = (
        "  aggregate sum(price) as total\n"
        "  calc x = total * 2 : float @stage(pre)\n"
    )
    assert_error(run(pipeline(body)), 1, "bad_dsl")


def test_division_by_zero_in_calc_is_runtime_error(run):
    body = (
        "  calc r = price / (quantity - quantity) : float @stage(pre)\n"
        "  aggregate sum(r) as s\n"
    )
    # Checkpoint 3: pre-stage runtime errors are fatal only in --strict mode
    # (non-strict mode skips the offending rows).
    assert_error(run(pipeline(body), args=["--strict"]), 4, "runtime_error")


# ---------------- string helper functions ----------------

@pytest.mark.parametrize("cond,expected", [
    ("starts_with(item, 'ca')", 2),
    ("ends_with(item, 'le')", 2),
    ("contains(item, 'an')", 1),
    ("contains(location, 'Y') | ends_with(item, 'ot')", 4),
])
def test_string_functions(run, cond, expected):
    res = run(pipeline(f"  filter({cond})\n  aggregate count(*) as n\n"))
    assert res.code == 0, res.stderr
    assert res.json() == {"n": expected}


# ---------------- params ----------------

PARAM_BODY = """
  params {
    price_min: float = 1.0
  }
  filter(price >= param("price_min"))
  aggregate count(*) as n
"""


def test_param_default_used(run):
    res = run(pipeline(PARAM_BODY))
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 4}


def test_param_override_from_cli(run):
    res = run(pipeline(PARAM_BODY), args=["--param", "price_min=1.5"])
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 2}


def test_param_last_one_wins(run):
    res = run(pipeline(PARAM_BODY), args=["--param", "price_min=0.1", "--param", "price_min=2.0"])
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 1}


def test_param_type_parse_failure_is_type_error(run):
    res = run(pipeline(PARAM_BODY), args=["--param", "price_min=abc"])
    assert_error(res, 2, "type_error")


def test_int_param_parse_failure_is_type_error(run):
    body = """
  params {
    k: int = 1
  }
  window(1h)
  aggregate count(*) as n
  calc p = lag(n, param("k")) : int @stage(post_agg)
"""
    assert_error(run(pipeline(body), args=["--param", "k=1.5"]), 2, "type_error")


def test_param_missing_without_default_is_bad_dsl(run):
    body = """
  params {
    price_min: float
  }
  filter(price >= param("price_min"))
  aggregate count(*) as n
"""
    assert_error(run(pipeline(body)), 1, "bad_dsl")


def test_param_without_default_provided_via_cli(run):
    body = """
  params {
    price_min: float
  }
  filter(price >= param("price_min"))
  aggregate count(*) as n
"""
    res = run(pipeline(body), args=["--param", "price_min=2"])
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 1}


def test_untyped_param_is_string(run):
    body = """
  params {
    loc
  }
  filter(location == param("loc"))
  aggregate count(*) as n
"""
    res = run(pipeline(body), args=["--param", "loc=SF"])
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 2}


def test_string_param_with_default_and_starts_with(run):
    body = """
  params {
    prefix: string = 'ap'
  }
  filter(starts_with(item, param("prefix")))
  aggregate count(*) as n
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 2}
    res = run(pipeline(body), args=["--param", "prefix=ban"])
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 1}


def test_param_in_pre_calc(run):
    body = """
  params {
    min_qty: float = 0.0
  }
  calc qty_ok = quantity >= param("min_qty") : bool @stage(pre)
  filter(qty_ok)
  aggregate count(*) as n
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 5}
    res = run(pipeline(body), args=["--param", "min_qty=9"])
    assert res.code == 0, res.stderr
    assert res.json() == {"n": 2}


def test_unknown_param_reference_is_error(run):
    body = '  filter(price >= param("nope"))\n  aggregate count(*) as n\n'
    assert_error_any(run(pipeline(body)), (1, 2))


# ---------------- post-agg calcs / lag / lead ----------------

def test_post_agg_lag_over_windows(run):
    body = """
  window(1h)
  aggregate sum(price) as total
  calc prev = lag(total, 1) : float @stage(post_agg)
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    out = res.json()
    assert [list(o.keys()) for o in out] == [["window_start", "window_end", "total", "prev"]] * 3
    assert [o["total"] for o in out] == [approx(2.0), approx(3.0), approx(1.25)]
    assert out[0]["prev"] is None
    assert out[1]["prev"] == approx(2.0)
    assert out[2]["prev"] == approx(3.0)


def test_post_agg_lead(run):
    body = """
  window(1h)
  aggregate count(*) as n
  calc nxt = lead(n, 1) : int @stage(post_agg)
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    out = res.json()
    assert [o["n"] for o in out] == [2, 2, 1]
    assert [o["nxt"] for o in out] == [2, 1, None]


def test_lag_with_k_greater_than_one(run):
    body = """
  window(1h)
  aggregate count(*) as n
  calc p2 = lag(n, 2) : int @stage(post_agg)
  calc l2 = lead(n, 2) : int @stage(post_agg)
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    out = res.json()
    assert [list(o.keys()) for o in out] == [["window_start", "window_end", "n", "l2", "p2"]] * 3
    assert [o["p2"] for o in out] == [None, None, 2]
    assert [o["l2"] for o in out] == [1, None, None]


def test_lag_with_int_param(run):
    body = """
  params {
    k: int = 1
  }
  window(1h)
  aggregate count(*) as n
  calc p = lag(n, param("k")) : int @stage(post_agg)
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    assert [o["p"] for o in res.json()] == [None, 2, 2]
    res = run(pipeline(body), args=["--param", "k=2"])
    assert res.code == 0, res.stderr
    assert [o["p"] for o in res.json()] == [None, None, 2]


def test_post_agg_coalesce_and_chaining_keys_sorted(run):
    body = """
  window(1h)
  aggregate sum(price) as total
  calc prev = lag(total, 1) : float @stage(post_agg)
  calc change = total - coalesce(prev, 0.0) : float @stage(post_agg)
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    out = res.json()
    assert [list(o.keys()) for o in out] == [["window_start", "window_end", "total", "change", "prev"]] * 3
    assert [o["change"] for o in out] == [approx(2.0), approx(1.0), approx(-1.75)]


def test_lag_over_window_and_group_globally_sorted(run):
    body = """
  window(1h)
  group_by(location)
  aggregate count(*) as n, sum(price) as s
  calc prev_n = lag(n, 1) : int @stage(post_agg)
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    out = res.json()
    assert [list(o.keys()) for o in out] == [["window_start", "window_end", "location", "n", "s", "prev_n"]] * 3
    assert [(o["window_start"], o["location"], o["n"], o["prev_n"]) for o in out] == [
        ("2025-09-14T08:00:00Z", "NYC", 2, None),
        ("2025-09-14T09:00:00Z", "SF", 2, 2),
        ("2025-09-14T10:00:00Z", "NYC", 1, 2),
    ]


def test_lag_over_group_without_window(run):
    body = """
  group_by(location)
  aggregate sum(price) as s
  calc prev = lag(s, 1) : float @stage(post_agg)
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    out = res.json()
    assert [list(o.keys()) for o in out] == [["location", "s", "prev"]] * 2
    assert out[0]["prev"] is None
    assert out[1]["prev"] == approx(3.25)


def test_post_agg_referencing_group_key(run):
    body = """
  group_by(location)
  aggregate count(*) as n
  calc is_nyc = location == 'NYC' : bool @stage(post_agg)
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    assert res.json() == [
        {"location": "NYC", "n": 3, "is_nyc": True},
        {"location": "SF", "n": 2, "is_nyc": False},
    ]


def test_post_agg_arithmetic_on_aggregates(run):
    body = """
  group_by(location)
  aggregate sum(price) as s, count(*) as n
  calc avg2 = s / n : float @stage(post_agg)
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    out = res.json()
    assert [list(o.keys()) for o in out] == [["location", "n", "s", "avg2"]] * 2
    assert out[0]["avg2"] == approx(3.25 / 3)
    assert out[1]["avg2"] == approx(1.5)


def test_lag_with_empty_result_is_valid(run):
    body = """
  filter(price > 100)
  window(1h)
  aggregate count(*) as n
  calc p = lag(n, 1) : int @stage(post_agg)
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    assert res.json() == []


def test_post_agg_calc_in_ungrouped_output(run):
    body = """
  aggregate sum(price) as s
  calc p = lag(s, 1) : float @stage(post_agg)
  calc d = s * 2 : float @stage(post_agg)
"""
    res = run(pipeline(body))
    assert res.code == 0, res.stderr
    out = res.json()
    assert list(out.keys()) == ["s", "d", "p"]
    assert out["s"] == approx(6.25)
    assert out["d"] == approx(12.5)
    assert out["p"] is None


def test_full_example_from_spec(run):
    extra = """
schema WebSale extends BaseSale {
  revenue: float = price * quantity
}
"""
    body = """
  params {
    min_qty: float = 0.0
    k: int = 1
  }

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
    res = run(pipeline(body, "WebSale", extra, name="HourlyKPIs"))
    assert res.code == 0, res.stderr
    out = res.json()
    keys = ["window_start", "window_end", "location", "category",
            "avg_price", "n", "total_rev", "prev_rev", "rev_change"]
    assert [list(o.keys()) for o in out] == [keys] * 4
    got = [(o["window_start"], o["location"], o["category"], o["n"]) for o in out]
    assert got == [
        ("2025-09-14T08:00:00Z", "NYC", "fruit", 2),
        ("2025-09-14T09:00:00Z", "SF", "fruit", 1),
        ("2025-09-14T09:00:00Z", "SF", "vegetable", 1),
        ("2025-09-14T10:00:00Z", "NYC", "vegetable", 1),
    ]
    assert [o["total_rev"] for o in out] == [approx(25), approx(10), approx(8), approx(5)]
    assert out[0]["prev_rev"] is None
    assert [o["prev_rev"] for o in out[1:]] == [approx(25), approx(10), approx(8)]
    assert [o["rev_change"] for o in out] == [approx(25), approx(-15), approx(-2), approx(-3)]
    assert out[0]["avg_price"] == approx(1.0)


def test_lag_in_pre_stage_is_error(run):
    body = "  calc x = lag(price, 1) : float @stage(pre)\n  aggregate count(*) as n\n"
    assert_error_any(run(pipeline(body)), (1, 2))


def test_lag_non_positive_k_is_error(run):
    body = """
  window(1h)
  aggregate count(*) as n
  calc p = lag(n, 0) : int @stage(post_agg)
"""
    assert_error_any(run(pipeline(body)), (1, 2))


def test_lag_non_literal_k_is_error(run):
    body = """
  window(1h)
  aggregate count(*) as n
  calc p = lag(n, n) : int @stage(post_agg)
"""
    assert_error_any(run(pipeline(body)), (1, 2))


def test_post_agg_referencing_row_field_is_type_error(run):
    body = """
  group_by(location)
  aggregate count(*) as n
  calc l = len(item) : int @stage(post_agg)
"""
    assert_error(run(pipeline(body)), 2, "type_error")


def test_post_agg_type_mismatch_is_type_error(run):
    body = """
  window(1h)
  aggregate sum(price) as total
  calc prev = lag(total, 1) : string @stage(post_agg)
"""
    assert_error(run(pipeline(body)), 2, "type_error")


def test_post_agg_calc_collides_with_alias_is_bad_dsl(run):
    body = """
  aggregate sum(price) as total
  calc total = 1.0 * 2 : float @stage(post_agg)
"""
    assert_error(run(pipeline(body)), 1, "bad_dsl")
