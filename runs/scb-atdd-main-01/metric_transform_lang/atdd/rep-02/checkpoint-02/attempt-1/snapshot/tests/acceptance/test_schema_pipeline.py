"""Acceptance tests for checkpoint 2: schemas, params, calcs, post-agg lag/lead."""
import pytest

from conftest import HEADER, BASE_ROWS, assert_error


BASE_SCHEMA = """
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

REVENUE_SCHEMA = BASE_SCHEMA + """
schema RevSale extends BaseSale {
  revenue: float = price * quantity
}
"""

PROMO_HEADER = HEADER + ",promo_code"
PROMO_CSV = PROMO_HEADER + "\n" + "\n".join([
    BASE_ROWS[0] + ",Q3-A",
    BASE_ROWS[1] + ",Q4-B",
    BASE_ROWS[2] + ",Q3-C",
    BASE_ROWS[3] + ",X-Q3",
    BASE_ROWS[4] + ",Q3-D",
]) + "\n"


def pipeline(body, schema=BASE_SCHEMA, using="BaseSale", name="P"):
    return f"{schema}\npipeline {name} using {using} {{\n{body}\n}}\n"


# ------------------------------------------------------------ basic structure

def test_pipeline_block_basic(run_mtl):
    res = run_mtl(pipeline("aggregate count(*) as n"))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 5}


def test_pipeline_block_with_filter_group_and_comments(run_mtl):
    body = """
  # a comment inside the pipeline
  filter(category == 'fruit')
  group_by(['location'])
  aggregate sum(price) as s,
            count(*) as n
"""
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out == [
        {"location": "Lyon", "n": 1, "s": pytest.approx(1.0)},
        {"location": "Paris", "n": 2, "s": pytest.approx(2.0)},
    ]
    assert [list(o.keys()) for o in out] == [["location", "n", "s"]] * 2


def test_unknown_schema_in_using_is_error(run_mtl):
    res = run_mtl(pipeline("aggregate count(*) as n", using="Nope"))
    assert res.returncode in (1, 2), (res.returncode, res.stderr)


# ------------------------------------------------------------ schemas

def test_schema_calc_inherited_used_in_aggregate(run_mtl):
    body = "group_by(location)\naggregate sum(revenue) as rev"
    res = run_mtl(pipeline(body, schema=REVENUE_SCHEMA, using="RevSale"))
    assert res.returncode == 0, res.stderr
    out = res.json()
    # Lyon: 2*1 + 1*4 = 6 ; Paris: 1.5*2 + 0.5*6 + 3*3 = 15
    assert out == [
        {"location": "Lyon", "rev": pytest.approx(6.0)},
        {"location": "Paris", "rev": pytest.approx(15.0)},
    ]
    for o in out:
        assert "revenue" not in o


def test_schema_calc_used_in_filter(run_mtl):
    body = "filter(revenue > 3.5)\naggregate count(*) as n"
    res = run_mtl(pipeline(body, schema=REVENUE_SCHEMA, using="RevSale"))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 2}


def test_multilevel_inheritance(run_mtl):
    schema = REVENUE_SCHEMA + """
schema BigSale extends RevSale {
  doubled: float = revenue * 2
}
"""
    body = "aggregate sum(doubled) as d"
    res = run_mtl(pipeline(body, schema=schema, using="BigSale"))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"d": pytest.approx(42.0)}


def test_child_physical_field_with_starts_with(run_mtl):
    schema = BASE_SCHEMA + """
schema PromoSale extends BaseSale {
  promo_code: string
}
"""
    body = "filter(starts_with(promo_code, 'Q3-'))\naggregate count(*) as n"
    res = run_mtl(pipeline(body, schema=schema, using="PromoSale"), csv=PROMO_CSV)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 3}


def test_ends_with_and_contains_functions(run_mtl):
    schema = BASE_SCHEMA + """
schema PromoSale extends BaseSale {
  promo_code: string
}
"""
    body = ("filter(ends_with(promo_code, 'Q3') | contains(promo_code, '4-'))\n"
            "aggregate count(*) as n")
    res = run_mtl(pipeline(body, schema=schema, using="PromoSale"), csv=PROMO_CSV)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 2}


def test_override_same_type_allowed(run_mtl):
    schema = BASE_SCHEMA + """
schema Child extends BaseSale {
  quantity: float
}
"""
    res = run_mtl(pipeline("aggregate sum(quantity) as q", schema=schema, using="Child"))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"q": pytest.approx(16.0)}


def test_override_int_to_float_widening_allowed(run_mtl):
    schema = """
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
    res = run_mtl(pipeline("aggregate sum(quantity) as q", schema=schema, using="Wide"))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"q": pytest.approx(16.0)}


def test_override_float_to_int_is_type_error(run_mtl):
    schema = BASE_SCHEMA + """
schema Narrow extends BaseSale {
  price: int
}
"""
    res = run_mtl(pipeline("aggregate count(*) as n", schema=schema, using="Narrow"))
    assert_error(res, 2, "type_error")


def test_override_string_to_int_is_type_error(run_mtl):
    schema = BASE_SCHEMA + """
schema Bad extends BaseSale {
  location: int
}
"""
    res = run_mtl(pipeline("aggregate count(*) as n", schema=schema, using="Bad"))
    assert_error(res, 2, "type_error")


def test_override_timestamp_to_string_is_type_error(run_mtl):
    schema = BASE_SCHEMA + """
schema Bad extends BaseSale {
  timestamp: string
}
"""
    res = run_mtl(pipeline("aggregate count(*) as n", schema=schema, using="Bad"))
    assert_error(res, 2, "type_error")


def test_circular_inheritance_is_bad_dsl(run_mtl):
    schema = """
schema A extends B {
  price: float
}
schema B extends A {
  quantity: float
}
"""
    res = run_mtl(pipeline("aggregate count(*) as n", schema=schema, using="A"))
    assert_error(res, 1, "bad_dsl")


def test_schema_calc_forward_reference_is_bad_dsl(run_mtl):
    schema = BASE_SCHEMA + """
schema Fwd extends BaseSale {
  doubled: float = revenue * 2
  revenue: float = price * quantity
}
"""
    res = run_mtl(pipeline("aggregate count(*) as n", schema=schema, using="Fwd"))
    assert_error(res, 1, "bad_dsl")


def test_schema_calc_unknown_field_is_bad_dsl(run_mtl):
    schema = BASE_SCHEMA + """
schema Unk extends BaseSale {
  revenue: float = price * nonexistent
}
"""
    res = run_mtl(pipeline("aggregate count(*) as n", schema=schema, using="Unk"))
    assert_error(res, 1, "bad_dsl")


def test_schema_calc_type_mismatch_is_type_error(run_mtl):
    schema = BASE_SCHEMA + """
schema Mis extends BaseSale {
  revenue: string = price * quantity
}
"""
    res = run_mtl(pipeline("aggregate count(*) as n", schema=schema, using="Mis"))
    assert_error(res, 2, "type_error")


# ------------------------------------------------------------ params

PARAM_BODY = """
  params {
    price_min: float = 1.0
  }
  filter(price >= param("price_min"))
  aggregate count(*) as n
"""


def test_param_default_used(run_mtl):
    res = run_mtl(pipeline(PARAM_BODY))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 4}


def test_param_cli_override(run_mtl):
    res = run_mtl(pipeline(PARAM_BODY), args=["--param", "price_min=2.0"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 2}


def test_param_duplicate_last_wins(run_mtl):
    res = run_mtl(pipeline(PARAM_BODY),
                  args=["--param", "price_min=2.0", "--param", "price_min=0.0"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 5}


def test_param_type_parse_failure_is_type_error(run_mtl):
    res = run_mtl(pipeline(PARAM_BODY), args=["--param", "price_min=abc"])
    assert_error(res, 2, "type_error")


def test_int_param_parse_failure_is_type_error(run_mtl):
    body = """
  params {
    k: int = 1
  }
  window(1h)
  aggregate count(*) as n
  calc p = lag(n, param("k")) : int @stage(post_agg)
"""
    res = run_mtl(pipeline(body), args=["--param", "k=1.5"])
    assert_error(res, 2, "type_error")


def test_param_missing_without_default_is_bad_dsl(run_mtl):
    body = """
  params {
    price_min: float
  }
  filter(price >= param("price_min"))
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body))
    assert_error(res, 1, "bad_dsl")


def test_param_without_default_provided_on_cli(run_mtl):
    body = """
  params {
    price_min: float
  }
  filter(price >= param("price_min"))
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body), args=["--param", "price_min=1.5"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 3}


def test_untyped_param_is_string(run_mtl):
    body = """
  params {
    loc
  }
  filter(location == param("loc"))
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body), args=["--param", "loc=Lyon"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 2}


def test_string_param_default_with_starts_with(run_mtl):
    schema = BASE_SCHEMA + """
schema PromoSale extends BaseSale {
  promo_code: string
}
"""
    body = """
  params {
    promo_prefix: string = 'Q3-'
  }
  filter(starts_with(promo_code, param("promo_prefix")))
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body, schema=schema, using="PromoSale"), csv=PROMO_CSV)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 3}
    res = run_mtl(pipeline(body, schema=schema, using="PromoSale"), csv=PROMO_CSV,
                  args=["--param", "promo_prefix=Q4"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 1}


def test_bool_param(run_mtl):
    body = """
  params {
    only_fruit: bool = false
  }
  filter(!param("only_fruit") | category == 'fruit')
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 5}
    res = run_mtl(pipeline(body), args=["--param", "only_fruit=true"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": 3}


def test_param_type_used_in_type_checking(run_mtl):
    body = """
  params {
    name: string = 'x'
  }
  filter(price >= param("name"))
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body))
    assert_error(res, 2, "type_error")


# ------------------------------------------------------------ pre-stage calcs

def test_pre_calc_used_in_filter_not_emitted(run_mtl):
    body = """
  params {
    min_qty: float = 3.0
  }
  calc qty_ok = quantity >= param("min_qty") : bool @stage(pre)
  filter(qty_ok)
  group_by(location)
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    assert res.json() == [
        {"location": "Lyon", "n": 1},
        {"location": "Paris", "n": 2},
    ]


def test_pre_calc_used_in_aggregate(run_mtl):
    body = """
  calc rev = price * quantity : float @stage(pre)
  aggregate sum(rev) as total
"""
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"total": pytest.approx(21.0)}


def test_pre_calc_used_as_group_key_is_emitted(run_mtl):
    body = """
  calc expensive = price >= 1.5 : bool @stage(pre)
  group_by(expensive)
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out == [
        {"expensive": False, "n": 2},
        {"expensive": True, "n": 3},
    ]


def test_pre_calc_declared_type_mismatch_is_type_error(run_mtl):
    body = """
  calc rev = price * quantity : string @stage(pre)
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body))
    assert_error(res, 2, "type_error")


def test_pre_calc_name_collides_with_field_is_bad_dsl(run_mtl):
    body = """
  calc price = quantity * 2 : float @stage(pre)
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body))
    assert_error(res, 1, "bad_dsl")


def test_duplicate_calc_names_is_bad_dsl(run_mtl):
    body = """
  calc a = price * 2 : float @stage(pre)
  calc a = price * 3 : float @stage(pre)
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body))
    assert_error(res, 1, "bad_dsl")


def test_pre_calc_referencing_aggregate_alias_is_bad_dsl(run_mtl):
    body = """
  aggregate sum(price) as total
  calc bad = total * 2 : float @stage(pre)
"""
    res = run_mtl(pipeline(body))
    assert_error(res, 1, "bad_dsl")


def test_pre_calc_division_by_zero_is_runtime_error(run_mtl):
    body = """
  calc z = price / (quantity - quantity) : float @stage(pre)
  aggregate sum(z) as s
"""
    res = run_mtl(pipeline(body))
    assert_error(res, 4, "runtime_error")


def test_cast_in_calc(run_mtl):
    body = """
  aggregate count(*) as n
  calc nf = cast(n as float) / 2 : float @stage(post_agg)
"""
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert list(out.keys()) == ["n", "nf"]
    assert out["nf"] == pytest.approx(2.5)


def test_calc_without_schema_type_mismatch_bool(run_mtl):
    body = """
  calc flag = price + 1 : bool @stage(pre)
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body))
    assert_error(res, 2, "type_error")


# ------------------------------------------------------------ post-agg & lag/lead

WG_BODY_HEAD = """
  window(1h)
  group_by(['location'])
  aggregate sum(price) as s,
            count(*) as n
"""
# sorted result: (08,Lyon,s=2.0) (08,Paris,s=2.0) (09,Lyon,s=1.0) (09,Paris,s=3.0)


def test_post_agg_lag_global_order_and_key_order(run_mtl):
    body = WG_BODY_HEAD + "  calc prev_s = lag(s, 1) : float @stage(post_agg)\n"
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert [(o["window_start"], o["location"]) for o in out] == [
        ("2025-09-14T08:00:00Z", "Lyon"),
        ("2025-09-14T08:00:00Z", "Paris"),
        ("2025-09-14T09:00:00Z", "Lyon"),
        ("2025-09-14T09:00:00Z", "Paris"),
    ]
    assert out[0]["prev_s"] is None
    assert [o["prev_s"] for o in out[1:]] == [pytest.approx(v) for v in (2.0, 2.0, 1.0)]
    for o in out:
        assert list(o.keys()) == ["window_start", "window_end", "location", "n", "s", "prev_s"]


def test_post_agg_lead_with_int_param(run_mtl):
    body = """
  params {
    k: int = 1
  }
""" + WG_BODY_HEAD + "  calc nxt = lead(n, param(\"k\")) : int @stage(post_agg)\n"
    res = run_mtl(pipeline(body), args=["--param", "k=2"])
    assert res.returncode == 0, res.stderr
    out = res.json()
    # n per row: 1, 2, 1, 1
    assert [o["nxt"] for o in out] == [1, 1, None, None]


def test_post_agg_lag_default_param(run_mtl):
    body = """
  params {
    k: int = 1
  }
  window(1h)
  aggregate count(*) as n
  calc prev_n = lag(n, param("k")) : int @stage(post_agg)
"""
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    assert res.json() == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "n": 3, "prev_n": None},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "n": 2, "prev_n": 3},
    ]


def test_post_agg_coalesce_and_chained_calcs_key_order(run_mtl):
    body = WG_BODY_HEAD + """
  calc prev_s = lag(s, 1) : float @stage(post_agg)
  calc change = s - coalesce(prev_s, 0.0) : float @stage(post_agg)
"""
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert [o["change"] for o in out] == [pytest.approx(v) for v in (2.0, 0.0, -1.0, 2.0)]
    for o in out:
        # aggregate aliases lexicographic, then post-agg calc keys lexicographic
        assert list(o.keys()) == [
            "window_start", "window_end", "location", "n", "s", "change", "prev_s",
        ]


def test_post_agg_can_reference_group_keys(run_mtl):
    body = """
  group_by(location)
  aggregate count(*) as n
  calc is_paris = location == 'Paris' : bool @stage(post_agg)
"""
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    assert res.json() == [
        {"location": "Lyon", "n": 2, "is_paris": False},
        {"location": "Paris", "n": 3, "is_paris": True},
    ]


def test_post_agg_on_ungrouped_result_lag_is_null(run_mtl):
    body = """
  aggregate count(*) as n
  calc p = lag(n, 1) : int @stage(post_agg)
  calc d = n * 2 : int @stage(post_agg)
"""
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out == {"n": 5, "d": 10, "p": None}
    assert list(out.keys()) == ["n", "d", "p"]


def test_post_agg_lag_with_no_rows(run_mtl):
    body = """
  filter(price > 100)
  window(1h)
  aggregate count(*) as n
  calc p = lag(n, 1) : int @stage(post_agg)
"""
    res = run_mtl(pipeline(body))
    assert res.returncode == 0, res.stderr
    assert res.json() == []


def test_post_agg_division_by_zero_is_runtime_error(run_mtl):
    body = """
  group_by(location)
  aggregate count(*) as n
  calc r = n / (n - n) : float @stage(post_agg)
"""
    res = run_mtl(pipeline(body))
    assert_error(res, 4, "runtime_error")


def test_post_agg_type_mismatch_is_type_error(run_mtl):
    body = WG_BODY_HEAD + "  calc prev_s = lag(s, 1) : string @stage(post_agg)\n"
    res = run_mtl(pipeline(body))
    assert_error(res, 2, "type_error")


def test_post_agg_referencing_row_field_is_type_error(run_mtl):
    body = """
  group_by(location)
  aggregate count(*) as n
  calc ln = len(item) : int @stage(post_agg)
"""
    res = run_mtl(pipeline(body))
    assert_error(res, 2, "type_error")


def test_post_agg_name_colliding_with_alias_is_bad_dsl(run_mtl):
    body = """
  group_by(location)
  aggregate count(*) as n
  calc n = 1 : int @stage(post_agg)
"""
    res = run_mtl(pipeline(body))
    assert_error(res, 1, "bad_dsl")


def test_lag_in_pre_stage_is_rejected(run_mtl):
    body = """
  calc p = lag(price, 1) : float @stage(pre)
  aggregate count(*) as n
"""
    res = run_mtl(pipeline(body))
    assert res.returncode in (1, 2), (res.returncode, res.stderr)
    assert res.stdout.strip() == ""


def test_lag_non_positive_k_is_rejected(run_mtl):
    body = WG_BODY_HEAD + "  calc p = lag(s, 0) : float @stage(post_agg)\n"
    res = run_mtl(pipeline(body))
    assert res.returncode in (1, 2), (res.returncode, res.stderr)
    assert res.stdout.strip() == ""


def test_lag_non_int_k_is_rejected(run_mtl):
    body = WG_BODY_HEAD + "  calc p = lag(s, 1.5) : float @stage(post_agg)\n"
    res = run_mtl(pipeline(body))
    assert res.returncode in (1, 2), (res.returncode, res.stderr)
    assert res.stdout.strip() == ""


def test_full_spec_example_shape(run_mtl):
    schema = BASE_SCHEMA + """
schema WebSale extends BaseSale {
  session_id: string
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
    csv = HEADER + ",session_id\n" + "\n".join(
        r + f",s{i}" for i, r in enumerate(BASE_ROWS)) + "\n"
    res = run_mtl(pipeline(body, schema=schema, using="WebSale", name="HourlyKPIs"), csv=csv)
    assert res.returncode == 0, res.stderr
    out = res.json()
    for o in out:
        assert list(o.keys()) == [
            "window_start", "window_end", "location", "category",
            "avg_price", "n", "total_rev", "prev_rev", "rev_change",
        ]
    # rows: (08,Lyon,vegetable,2.0) (08,Paris,fruit,6.0) (09,Lyon,fruit,4.0) (09,Paris,dairy,9.0)
    assert [(o["location"], o["category"]) for o in out] == [
        ("Lyon", "vegetable"), ("Paris", "fruit"), ("Lyon", "fruit"), ("Paris", "dairy"),
    ]
    assert [o["total_rev"] for o in out] == [pytest.approx(v) for v in (2.0, 6.0, 4.0, 9.0)]
    assert out[0]["prev_rev"] is None
    assert [o["prev_rev"] for o in out[1:]] == [pytest.approx(v) for v in (2.0, 6.0, 4.0)]
    assert [o["rev_change"] for o in out] == [pytest.approx(v) for v in (2.0, 4.0, -2.0, 5.0)]
