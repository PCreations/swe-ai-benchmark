"""Acceptance tests for Part 2: schemas, calcs, params, post-agg lag/lead."""
import re

import pytest

approx = pytest.approx

PROMO_CSV = """timestamp,location,item,price,quantity,unit,category,promo_code
2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit,Q3-A
2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit,Q3-B
2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable,Q4-A
2025-09-14T09:40:00Z,Lyon,apple,1.0,4,kg,fruit,Q3-C
2025-09-15T10:00:00Z,Paris,milk,3.0,2,l,dairy,X-Q3
"""
# revenue (price*quantity): 15, 10, 10, 4, 6  -> total 45

SCHEMAS = """schema BaseSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}

schema PromoSale extends BaseSale {
  quantity: float  # same type override is allowed but redundant
  promo_code: string
  revenue: float = price * quantity
}
"""


def pipeline(body, params=None, schema="PromoSale", schemas=SCHEMAS):
    text = schemas + "\npipeline P using " + schema + " {\n"
    if params is not None:
        text += "  params {\n" + params + "\n  }\n"
    text += body + "\n}\n"
    return text


def ok(r):
    assert r.code == 0, f"exit {r.code}, stderr={r.stderr!r}"
    return r.json()


def assert_error(r, code, kind):
    assert r.code == code, f"expected exit {code}, got {r.code}; stderr={r.stderr!r}"
    lines = [l for l in r.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, r.stderr
    assert re.match(rf"^ERROR:{kind}:", lines[0]), lines[0]


def assert_error_any(r, allowed):
    kinds = {1: "bad_dsl", 2: "type_error"}
    assert r.code in allowed, f"expected exit in {allowed}, got {r.code}; stderr={r.stderr!r}"
    lines = [l for l in r.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, r.stderr
    assert re.match(rf"^ERROR:{kinds[r.code]}:", lines[0]), lines[0]


# ---------------- schemas ----------------

def test_schema_calc_field_inherited(run):
    out = ok(run(pipeline("aggregate sum(revenue) as r, count(*) as n"), csv=PROMO_CSV))
    assert out == {"n": 5, "r": approx(45.0)}
    assert list(out.keys()) == ["n", "r"]


def test_inherited_fields_in_filter_and_group_by(run):
    body = "filter(category == 'fruit')\ngroup_by(location)\naggregate sum(revenue) as r"
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    assert out == [
        {"location": "Lyon", "r": approx(14.0)},
        {"location": "Paris", "r": approx(15.0)},
    ]
    for o in out:
        assert list(o.keys()) == ["location", "r"]


def test_group_by_quoted_list(run):
    body = "group_by(['location', 'category'])\naggregate count(*) as n"
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    assert out == [
        {"location": "Lyon", "category": "fruit", "n": 2},
        {"location": "Paris", "category": "dairy", "n": 1},
        {"location": "Paris", "category": "fruit", "n": 1},
        {"location": "Paris", "category": "vegetable", "n": 1},
    ]


def test_schema_calc_not_emitted_unless_used(run):
    out = ok(run(pipeline("group_by(location)\naggregate count(*) as n"), csv=PROMO_CSV))
    assert out == [{"location": "Lyon", "n": 2}, {"location": "Paris", "n": 3}]


def test_schema_chain_calc_references_earlier_calc(run):
    schemas = SCHEMAS + """
schema Deep extends PromoSale {
  double_rev: float = revenue * 2
}
"""
    out = ok(run(pipeline("aggregate sum(double_rev) as d", schema="Deep", schemas=schemas), csv=PROMO_CSV))
    assert out == {"d": approx(90.0)}


def test_numeric_widening_override_allowed(run):
    schemas = """schema A {
  timestamp: timestamp
  location: string
  price: float
  quantity: int
}
schema B extends A {
  quantity: float
}
"""
    out = ok(run(pipeline("aggregate sum(quantity) as q", schema="B", schemas=schemas), csv=PROMO_CSV))
    assert out == {"q": approx(41)}


@pytest.mark.parametrize("base_t,child_t,sample", [
    ("float", "int", "1.5"),
    ("string", "int", "abc"),
    ("int", "string", "3"),
    ("timestamp", "string", "2025-09-14T08:05:00Z"),
    ("bool", "int", "true"),
    ("int", "bool", "3"),
])
def test_illegal_override_is_type_error(run, base_t, child_t, sample):
    csv = ("timestamp,location,price,flag\n"
           f"2025-09-14T08:05:00Z,Paris,1.5,{sample}\n")
    schemas = f"""schema A {{
  timestamp: timestamp
  location: string
  price: float
  flag: {base_t}
}}
schema B extends A {{
  flag: {child_t}
}}
"""
    r = run(pipeline("aggregate count(*) as n", schema="B", schemas=schemas), csv=csv)
    assert_error(r, 2, "type_error")


def test_schema_inheritance_cycle_is_bad_dsl(run):
    schemas = """schema A extends B {
  price: float
}
schema B extends A {
  quantity: float
}
"""
    r = run(pipeline("aggregate count(*) as n", schema="A", schemas=schemas), csv=PROMO_CSV)
    assert_error(r, 1, "bad_dsl")


def test_schema_calc_forward_reference_is_bad_dsl(run):
    schemas = """schema A {
  timestamp: timestamp
  revenue: float = price * quantity
  price: float
  quantity: float
}
"""
    r = run(pipeline("aggregate sum(revenue) as r", schema="A", schemas=schemas), csv=PROMO_CSV)
    assert_error(r, 1, "bad_dsl")


def test_schema_calc_unknown_field_is_bad_dsl(run):
    schemas = SCHEMAS + """
schema C extends BaseSale {
  bad: float = price * nonexistent
}
"""
    r = run(pipeline("aggregate count(*) as n", schema="C", schemas=schemas), csv=PROMO_CSV)
    assert_error(r, 1, "bad_dsl")


def test_unknown_using_schema_is_bad_dsl(run):
    r = run(pipeline("aggregate count(*) as n", schema="Nope"), csv=PROMO_CSV)
    assert_error(r, 1, "bad_dsl")


def test_unknown_base_schema_is_bad_dsl(run):
    schemas = "schema A extends Missing {\n  price: float\n}\n"
    r = run(pipeline("aggregate count(*) as n", schema="A", schemas=schemas), csv=PROMO_CSV)
    assert_error(r, 1, "bad_dsl")


def test_two_pipelines_is_bad_dsl(run):
    text = pipeline("aggregate count(*) as n") + "\npipeline Q using PromoSale {\naggregate count(*) as n\n}\n"
    assert_error(run(text, csv=PROMO_CSV), 1, "bad_dsl")


def test_pipeline_dsl_from_stdin(run):
    out = ok(run(pipeline("aggregate sum(revenue) as r"), csv=PROMO_CSV, dsl_stdin=True))
    assert out == {"r": approx(45.0)}


# ---------------- pre-stage calcs ----------------

def test_pre_calc_used_in_filter_not_emitted(run):
    body = """calc qty_ok = quantity >= param("min_qty") : bool @stage(pre)
filter(qty_ok)
group_by(location)
aggregate count(*) as n"""
    out = ok(run(pipeline(body, params="min_qty: float = 5.0"), csv=PROMO_CSV))
    assert out == [{"location": "Lyon", "n": 1}, {"location": "Paris", "n": 2}]


def test_pre_calc_used_as_aggregate_input(run):
    body = """calc half = price / 2 : float @stage(pre)
aggregate sum(half) as s"""
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    assert out == {"s": approx(4.0)}


def test_pre_calc_as_group_key_emitted(run):
    body = """calc rev2 = price * quantity : float @stage(pre)
group_by(rev2)
aggregate count(*) as n"""
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    assert [o["rev2"] for o in out] == [approx(4), approx(6), approx(10), approx(15)]
    assert [o["n"] for o in out] == [1, 1, 2, 1]
    for o in out:
        assert list(o.keys()) == ["rev2", "n"]


def test_arithmetic_precedence(run):
    body = """calc v = 1 + price * 2 - quantity / 2 : float @stage(pre)
filter(item == 'apple' & location == 'Paris')
aggregate sum(v) as s"""
    # 1 + 3 - 5 = -1
    assert ok(run(pipeline(body), csv=PROMO_CSV)) == {"s": approx(-1.0)}


def test_calc_type_mismatch_is_type_error(run):
    body = "calc x = price * quantity : string @stage(pre)\naggregate count(*) as n"
    assert_error(run(pipeline(body), csv=PROMO_CSV), 2, "type_error")


def test_post_calc_type_mismatch_is_type_error(run):
    body = "aggregate sum(price) as s\ncalc x = s * 2 : bool @stage(post_agg)"
    assert_error(run(pipeline(body), csv=PROMO_CSV), 2, "type_error")


def test_calc_name_collides_with_physical_field(run):
    body = "calc price = quantity * 2 : float @stage(pre)\naggregate count(*) as n"
    assert_error(run(pipeline(body), csv=PROMO_CSV), 1, "bad_dsl")


def test_duplicate_calc_name(run):
    body = """calc a = price * 2 : float @stage(pre)
calc a = price * 3 : float @stage(pre)
aggregate count(*) as n"""
    assert_error(run(pipeline(body), csv=PROMO_CSV), 1, "bad_dsl")


def test_pre_calc_referencing_aggregate_alias_is_bad_dsl(run):
    body = """calc x = total * 2 : float @stage(pre)
aggregate sum(price) as total"""
    assert_error(run(pipeline(body), csv=PROMO_CSV), 1, "bad_dsl")


def test_division_by_zero_in_calc_is_runtime_error(run):
    body = """calc x = price / (quantity - quantity) : float @stage(pre)
aggregate sum(x) as s"""
    # Part 3: row-level runtime errors are bad records; they abort only in --strict mode.
    assert_error(run(pipeline(body), csv=PROMO_CSV, args=["--strict"]), 4, "runtime_error")
    r = run(pipeline(body), csv=PROMO_CSV)
    assert r.code == 0, r.stderr
    assert r.json() == {"s": None}


def test_cast_in_pre_calc(run):
    body = """calc q = cast(price as int) : int @stage(pre)
filter(item == 'carrot')
aggregate sum(q) as s"""
    assert ok(run(pipeline(body), csv=PROMO_CSV)) == {"s": 2}


# ---------------- string functions ----------------

def test_starts_with_ends_with_contains_functions(run):
    def count(cond):
        return ok(run(pipeline(f"filter({cond})\naggregate count(*) as n"), csv=PROMO_CSV))["n"]
    assert count("starts_with(promo_code, 'Q3-')") == 3
    assert count("ends_with(promo_code, 'A')") == 2
    assert count("contains(promo_code, 'Q3')") == 4
    assert count("contains(item, 'an')") == 1


def test_starts_with_infix_with_param(run):
    body = """filter(price >= param("price_min") & promo_code starts_with param("promo_prefix"))
aggregate count(*) as n"""
    params = "price_min: float = 0.0\npromo_prefix: string = 'Q3-'"
    assert ok(run(pipeline(body, params=params), csv=PROMO_CSV)) == {"n": 3}


# ---------------- params ----------------

def test_param_default_and_override(run):
    body = 'filter(price >= param("price_min"))\naggregate count(*) as n'
    params = "price_min: float = 1.0"
    assert ok(run(pipeline(body, params=params), csv=PROMO_CSV)) == {"n": 4}
    assert ok(run(pipeline(body, params=params), csv=PROMO_CSV,
                  args=["--param", "price_min=2"])) == {"n": 2}


def test_param_last_one_wins(run):
    body = 'filter(price >= param("price_min"))\naggregate count(*) as n'
    params = "price_min: float = 1.0"
    r = run(pipeline(body, params=params), csv=PROMO_CSV,
            args=["--param", "price_min=0", "--param", "price_min=2.5"])
    assert ok(r) == {"n": 1}


def test_untyped_param_is_string(run):
    body = 'filter(location == param("region"))\naggregate count(*) as n'
    r = run(pipeline(body, params="region"), csv=PROMO_CSV, args=["--param", "region=Lyon"])
    assert ok(r) == {"n": 2}


def test_untyped_param_compared_to_number_is_type_error(run):
    body = 'filter(price > param("threshold"))\naggregate count(*) as n'
    r = run(pipeline(body, params="threshold"), csv=PROMO_CSV, args=["--param", "threshold=1"])
    assert_error(r, 2, "type_error")


def test_string_param_default(run):
    body = 'filter(category == param("cat"))\naggregate count(*) as n'
    assert ok(run(pipeline(body, params="cat: string = 'fruit'"), csv=PROMO_CSV)) == {"n": 3}


def test_bool_param(run):
    body = 'filter(param("keep"))\naggregate count(*) as n'
    params = "keep: bool = true"
    assert ok(run(pipeline(body, params=params), csv=PROMO_CSV)) == {"n": 5}
    assert ok(run(pipeline(body, params=params), csv=PROMO_CSV,
                  args=["--param", "keep=false"])) == {"n": 0}


def test_int_param_in_calc(run):
    body = """calc big = quantity > param("limit") : bool @stage(pre)
filter(big)
aggregate count(*) as n"""
    params = "limit: int"
    assert ok(run(pipeline(body, params=params), csv=PROMO_CSV, args=["--param", "limit=4"])) == {"n": 3}


def test_missing_param_without_default_is_bad_dsl(run):
    body = 'filter(price >= param("price_min"))\naggregate count(*) as n'
    r = run(pipeline(body, params="price_min: float"), csv=PROMO_CSV)
    assert_error(r, 1, "bad_dsl")


@pytest.mark.parametrize("decl,value", [
    ("k: int = 1", "k=abc"),
    ("k: int = 1", "k=1.5"),
    ("k: float = 1.0", "k=xyz"),
    ("k: bool = true", "k=maybe"),
])
def test_param_parse_failure_is_type_error(run, decl, value):
    body = "aggregate count(*) as n"
    r = run(pipeline(body, params=decl), csv=PROMO_CSV, args=["--param", value])
    assert_error(r, 2, "type_error")


def test_param_undeclared_reference_is_error(run):
    body = 'filter(price >= param("nope"))\naggregate count(*) as n'
    assert_error_any(run(pipeline(body), csv=PROMO_CSV), (1, 2))


# ---------------- post-agg calcs, lag / lead ----------------

WG_BODY = """window(1d)
group_by(location)
aggregate sum(price) as total, count(*) as n
"""
# sorted rows: (09-14, Lyon) total 1.5 n 2 ; (09-14, Paris) 3.5 n 2 ; (09-15, Paris) 3.0 n 1
D14 = ("2025-09-14T00:00:00Z", "2025-09-15T00:00:00Z")
D15 = ("2025-09-15T00:00:00Z", "2025-09-16T00:00:00Z")


def test_lag_over_window_and_group(run):
    body = WG_BODY + "calc prev = lag(total, 1) : float @stage(post_agg)"
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    assert out == [
        {"window_start": D14[0], "window_end": D14[1], "location": "Lyon", "n": 2, "total": approx(1.5), "prev": None},
        {"window_start": D14[0], "window_end": D14[1], "location": "Paris", "n": 2, "total": approx(3.5), "prev": approx(1.5)},
        {"window_start": D15[0], "window_end": D15[1], "location": "Paris", "n": 1, "total": approx(3.0), "prev": approx(3.5)},
    ]
    for o in out:
        assert list(o.keys()) == ["window_start", "window_end", "location", "n", "total", "prev"]


def test_lead_over_window_and_group(run):
    body = WG_BODY + "calc nxt = lead(n, 1) : int @stage(post_agg)"
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    assert [o["nxt"] for o in out] == [2, 1, None]


def test_lag_with_int_param(run):
    body = WG_BODY + 'calc prev = lag(total, param("k")) : float @stage(post_agg)'
    out = ok(run(pipeline(body, params="k: int = 1"), csv=PROMO_CSV, args=["--param", "k=2"]))
    assert [o["prev"] for o in out] == [None, None, approx(1.5)]
    out = ok(run(pipeline(body, params="k: int = 1"), csv=PROMO_CSV))
    assert [o["prev"] for o in out] == [None, approx(1.5), approx(3.5)]


def test_post_calc_coalesce_and_key_order(run):
    body = WG_BODY + """calc prev_total = lag(total, 1) : float @stage(post_agg)
calc delta = total - coalesce(prev_total, 0.0) : float @stage(post_agg)"""
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    assert [o["delta"] for o in out] == [approx(1.5), approx(2.0), approx(-0.5)]
    for o in out:
        assert list(o.keys()) == ["window_start", "window_end", "location", "n", "total", "delta", "prev_total"]


def test_post_calc_keys_after_aggregate_aliases(run):
    body = """group_by(location)
aggregate sum(price) as z_total
calc a_double = z_total * 2 : float @stage(post_agg)"""
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    assert out == [
        {"location": "Lyon", "z_total": approx(1.5), "a_double": approx(3.0)},
        {"location": "Paris", "z_total": approx(6.5), "a_double": approx(13.0)},
    ]
    for o in out:
        assert list(o.keys()) == ["location", "z_total", "a_double"]


def test_post_calc_references_group_key(run):
    body = """group_by(location)
aggregate count(*) as n
calc is_paris = location == 'Paris' : bool @stage(post_agg)"""
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    assert out == [
        {"location": "Lyon", "n": 2, "is_paris": False},
        {"location": "Paris", "n": 3, "is_paris": True},
    ]


def test_post_calc_cast(run):
    body = """aggregate count(*) as n
calc nf = cast(n as float) / 2 : float @stage(post_agg)"""
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    assert out == {"n": 5, "nf": approx(2.5)}
    assert list(out.keys()) == ["n", "nf"]


def test_lag_without_window_or_group_is_null(run):
    body = """aggregate count(*) as n
calc p = lag(n, 1) : int @stage(post_agg)
calc q = lead(n, 1) : int @stage(post_agg)"""
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    assert out == {"n": 5, "p": None, "q": None}
    assert list(out.keys()) == ["n", "p", "q"]


def test_lag_with_no_rows(run):
    body = """filter(price > 1000)
group_by(location)
aggregate count(*) as n
calc p = lag(n, 1) : int @stage(post_agg)"""
    assert ok(run(pipeline(body), csv=PROMO_CSV)) == []


def test_post_calc_on_window_only(run):
    body = """window(1h)
aggregate sum(revenue) as r
calc prev_r = lag(r, 1) : float @stage(post_agg)
calc growth = r - coalesce(prev_r, 0.0) : float @stage(post_agg)"""
    out = ok(run(pipeline(body), csv=PROMO_CSV))
    # 08h: 25, 09h: 14, 10h (next day): 6
    assert [o["window_start"] for o in out] == [
        "2025-09-14T08:00:00Z", "2025-09-14T09:00:00Z", "2025-09-15T10:00:00Z"]
    assert [o["r"] for o in out] == [approx(25), approx(14), approx(6)]
    assert [o["prev_r"] for o in out] == [None, approx(25), approx(14)]
    assert [o["growth"] for o in out] == [approx(25), approx(-11), approx(-8)]
    for o in out:
        assert list(o.keys()) == ["window_start", "window_end", "r", "growth", "prev_r"]


def test_full_spec_example(run):
    schemas = """schema BaseSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}

schema WebSale extends BaseSale {
  session_id: string
  revenue: float = price * quantity
}
"""
    csv = """timestamp,location,item,price,quantity,unit,category,session_id
2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit,s1
2025-09-14T08:20:00Z,Paris,pear,2.0,3,kg,fruit,s2
2025-09-14T08:30:00Z,Paris,kiwi,9.0,0,kg,fruit,s3
2025-09-14T09:10:00Z,Paris,apple,1.0,4,kg,fruit,s4
"""
    text = schemas + """
pipeline HourlyKPIs using WebSale {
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
}
"""
    out = ok(run(text, csv=csv, args=["--param", "min_qty=1"]))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "Paris", "category": "fruit", "avg_price": approx(1.75), "n": 2,
         "total_rev": approx(21.0), "prev_rev": None, "rev_change": approx(21.0)},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "location": "Paris", "category": "fruit", "avg_price": approx(1.0), "n": 1,
         "total_rev": approx(4.0), "prev_rev": approx(21.0), "rev_change": approx(-17.0)},
    ]
    for o in out:
        assert list(o.keys()) == ["window_start", "window_end", "location", "category",
                                  "avg_price", "n", "total_rev", "prev_rev", "rev_change"]


def test_lag_in_pre_stage_is_error(run):
    body = """calc p = lag(price, 1) : float @stage(pre)
aggregate count(*) as n"""
    assert_error_any(run(pipeline(body), csv=PROMO_CSV), (1, 2))


@pytest.mark.parametrize("k", ["0", "-1", "'a'", "1.5", "price"])
def test_lag_invalid_k(run, k):
    body = WG_BODY + f"calc prev = lag(total, {k}) : float @stage(post_agg)"
    assert_error_any(run(pipeline(body), csv=PROMO_CSV), (1, 2))


def test_post_calc_referencing_row_field_is_type_error(run):
    body = """group_by(location)
aggregate count(*) as n
calc l = len(item) : int @stage(post_agg)"""
    assert_error(run(pipeline(body), csv=PROMO_CSV), 2, "type_error")


def test_coalesce_type_mismatch_is_type_error(run):
    body = WG_BODY + """calc prev = lag(total, 1) : float @stage(post_agg)
calc bad = coalesce(prev, 'x') : float @stage(post_agg)"""
    assert_error(run(pipeline(body), csv=PROMO_CSV), 2, "type_error")


def test_part1_dsl_still_works_with_extra_column(run):
    out = ok(run("filter(location == 'Paris')\naggregate count(*) as n\n", csv=PROMO_CSV))
    assert out == {"n": 3}
