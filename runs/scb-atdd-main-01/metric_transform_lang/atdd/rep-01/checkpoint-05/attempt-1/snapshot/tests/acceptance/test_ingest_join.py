"""Checkpoint 4: declarative ingest config, named sources, alias-scoped pre blocks, joins.

Fixtures in data/v4:
  web/w1.csv       (cols: timestamp,location,item,price,qty,unit,debug_col)
     08:05 NYC apple  1.5 qty10 kg
     08:20 NYC banana 0.5 qty20 kg
     09:10 SF  milk   3.0 qty2  kg
  web/sub/w2.csv   09:30 SF PROMO-tea 4.0 qty1 unit=""
  pos/p1.csv       (cols: timestamp,location,item,price,quantity)
     08:07 NYC apple 1.5 q3 | 08:50 NYC banana 0.5 q7 | 09:12 SF milk 3.0 q4 | 11:00 LA bread 2.0 q5
  pos2/q.csv       08:06 NYC apple 1.5 q100
  pos_naive/p.csv  naive "2025-09-14 04:07:00" NYC apple q3 (== 08:07Z in America/New_York)
  pos_na/p.csv     08:07 NYC apple q=NA | 08:21 NYC banana q7
  pos_dat/p1.dat   copy of pos/p1.csv with a non-standard extension
  promo/promos.csv 08:00 NYC apple discount 0.25
  web_bad/w3.csv   08:05 NYC apple qty="" | 09:10 SF milk qty2
"""
import json
import re
import subprocess
import sys

import pytest

from conftest import DATA, MTL, ROOT, Result, versioned

V4 = DATA / "v4"

SCHEMAS = """
schema BaseSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
}
schema WebSale extends BaseSale {
  unit: string
}
schema PromoRow {
  timestamp: timestamp
  location: string
  item: string
  discount: float
}
"""

ON = "on (W.item == P.item & W.location == P.location)"

PROJECT = """project {
    W.timestamp as timestamp,
    W.location  as location,
    W.item      as item,
    P.quantity  as pos_qty,
    W.price     as web_price
  }"""


def web_source(**over):
    src = {
        "name": "web",
        "inputs": [str(V4 / "web" / "**" / "*.csv")],
        "recursive": True,
        "format": "auto",
        "schema": "WebSale",
        "precedence": 10,
        "mapping": {
            "rename": {"qty": "quantity"},
            "cast": {"price": "float", "timestamp": "timestamp"},
            "defaults": {"unit": "ea"},
            "drop": ["debug_col"],
        },
        "required": ["timestamp", "price", "quantity"],
    }
    src.update(over)
    return src


def pos_source(**over):
    src = {
        "name": "pos",
        "inputs": [str(V4 / "pos" / "*.csv")],
        "format": "auto",
        "schema": "BaseSale",
        "precedence": 20,
    }
    src.update(over)
    return src


def config(*sources):
    if not sources:
        sources = (web_source(), pos_source())
    return {"sources": list(sources)}


def prog(body, sources="web as W, pos as P", withs="", schemas=SCHEMAS, using="WebSale"):
    src = f"  sources {{ {sources} }}\n" if sources is not None else ""
    return f"{schemas}\npipeline CrossStream using {using} {{\n{src}{withs}\n{body}\n}}\n"


def join_prog(tail, jtype="inner", within="", on=ON, project=PROJECT, withs=""):
    w = f" within {within}" if within else ""
    body = f"  join W with P\n    {on}{w}\n    type {jtype}\n  {project}\n{tail}\n"
    return prog(body, withs=withs)


def run(tmp_path, dsl, cfg=None, extra=(), cfg_text=None, cfg_name="ingest.json"):
    dsl_path = tmp_path / "prog.mtl"
    dsl_path.write_text(versioned(dsl), encoding="utf-8")
    cfg_path = tmp_path / cfg_name
    if cfg_text is None:
        cfg_text = json.dumps(cfg if cfg is not None else config())
    cfg_path.write_text(cfg_text, encoding="utf-8")
    args = [sys.executable, str(MTL), "--dsl", str(dsl_path),
            "--ingest-config", str(cfg_path)] + list(extra)
    return Result(subprocess.run(args, capture_output=True, text=True, timeout=50,
                                 cwd=str(ROOT), input=""))


def ok(res):
    assert res.code == 0, f"exit={res.code} stdout={res.stdout!r} stderr={res.stderr!r}"
    return res.json()


def assert_error(res, code, kind=None):
    assert res.code == code, f"exit={res.code} stdout={res.stdout!r} stderr={res.stderr!r}"
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, f"expected exactly one stderr line, got {res.stderr!r}"
    assert lines[0].startswith("ERROR:"), lines[0]
    if kind:
        assert re.match(rf"^ERROR:{kind}:", lines[0], re.IGNORECASE), lines[0]
    assert res.stdout.strip() == ""


def assert_fail(res):
    assert res.code != 0, f"expected failure, stdout={res.stdout!r}"
    assert res.stderr.strip().startswith("ERROR:"), res.stderr


# ---------------------------------------------------------------- basic joins

def test_inner_join_global_aggregate(tmp_path):
    dsl = join_prog("  aggregate count(*) as n, sum(pos_qty) as qty, sum(web_price) as rev")
    assert ok(run(tmp_path, dsl)) == {"n": 3, "qty": 14.0, "rev": 5.0}


def test_spec_example_windowed_grouped(tmp_path):
    dsl = join_prog("  window(1h)\n  group_by(['location','item'])\n"
                    "  aggregate sum(web_price) as web_rev,\n            sum(pos_qty) as qty")
    out = ok(run(tmp_path, dsl))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "NYC", "item": "apple", "qty": 3.0, "web_rev": 1.5},
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "NYC", "item": "banana", "qty": 7.0, "web_rev": 0.5},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "location": "SF", "item": "milk", "qty": 4.0, "web_rev": 3.0},
    ]
    for row in out:
        assert list(row.keys()) == ["window_start", "window_end", "location", "item",
                                    "qty", "web_rev"]


def test_temporal_join_within(tmp_path):
    # banana pair is 30 minutes apart -> excluded at 10m
    dsl = join_prog("  aggregate count(*) as n, sum(pos_qty) as qty", within="10m")
    assert ok(run(tmp_path, dsl)) == {"n": 2, "qty": 7.0}


def test_temporal_join_within_is_inclusive(tmp_path):
    dsl = join_prog("  aggregate count(*) as n, sum(pos_qty) as qty", within="30m")
    assert ok(run(tmp_path, dsl)) == {"n": 3, "qty": 14.0}


def test_left_join_nulls_skipped_by_count(tmp_path):
    dsl = join_prog("  aggregate count(*) as n, count(pos_qty) as c, sum(pos_qty) as qty",
                    jtype="left")
    # 4 web rows (incl. recursive web/sub/w2.csv), tea has no POS match
    assert ok(run(tmp_path, dsl)) == {"c": 3, "n": 4, "qty": 14.0}


def test_right_join(tmp_path):
    project = PROJECT.replace("W.timestamp as timestamp", "P.timestamp as timestamp")
    dsl = join_prog("  aggregate count(*) as n, count(web_price) as c, sum(pos_qty) as qty",
                    jtype="right", project=project)
    assert ok(run(tmp_path, dsl)) == {"c": 3, "n": 4, "qty": 19.0}


def test_full_join_null_timestamp_rows_dropped_when_windowing(tmp_path):
    # bread (POS only) gets a null W.timestamp -> bad row, dropped in non-strict mode
    dsl = join_prog("  window(1h)\n  aggregate count(*) as n, count(pos_qty) as c",
                    jtype="full")
    out = ok(run(tmp_path, dsl))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "c": 2, "n": 2},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "c": 1, "n": 2},
    ]


def test_full_join_null_timestamp_strict_fails(tmp_path):
    dsl = join_prog("  window(1h)\n  aggregate count(*) as n", jtype="full")
    assert_fail(run(tmp_path, dsl, extra=["--strict"]))


def test_join_on_with_explicit_casts(tmp_path):
    on = "on (cast(W.price as string) == cast(P.price as string) & W.item == P.item)"
    dsl = join_prog("  aggregate count(*) as n", on=on)
    assert ok(run(tmp_path, dsl)) == {"n": 3}


def test_global_filter_after_join(tmp_path):
    dsl = join_prog("  filter(pos_qty >= 4)\n  aggregate count(*) as n, sum(pos_qty) as qty")
    assert ok(run(tmp_path, dsl)) == {"n": 2, "qty": 11.0}


# ---------------------------------------------------------------- alias-scoped blocks

def test_with_block_filter_on_right_source(tmp_path):
    dsl = join_prog("  aggregate count(*) as n, sum(pos_qty) as qty",
                    withs="  with P { filter(quantity > 3) }\n")
    assert ok(run(tmp_path, dsl)) == {"n": 2, "qty": 11.0}


def test_with_block_pre_calc_projected(tmp_path):
    project = "project { W.timestamp as timestamp, W.w_rev as w_rev }"
    withs = "  with W { calc w_rev = price * quantity : float @stage(pre) }\n"
    dsl = join_prog("  aggregate sum(w_rev) as s", project=project, withs=withs)
    assert ok(run(tmp_path, dsl)) == {"s": 31.0}


def test_with_block_calc_and_filter_spec_style(tmp_path):
    withs = ("  with W { calc w_is_promo = starts_with(item, 'PROMO') : bool @stage(pre)\n"
             "           filter(w_is_promo) }\n")
    dsl = join_prog("  aggregate count(*) as n, count(pos_qty) as c", jtype="left",
                    withs=withs)
    assert ok(run(tmp_path, dsl)) == {"c": 0, "n": 1}


# ---------------------------------------------------------------- mapping / config rules

UNIT_PROJECT = "project { W.timestamp as timestamp, W.unit as unit }"


def test_rename_and_defaults_applied(tmp_path):
    cfg = config(web_source(mapping={"rename": {"qty": "quantity"},
                                     "defaults": {"unit": "ea"}}), pos_source())
    dsl = join_prog("  group_by(unit)\n  aggregate count(*) as n", jtype="left",
                    project=UNIT_PROJECT)
    assert ok(run(tmp_path, dsl, cfg)) == [{"n": 1, "unit": "ea"}, {"n": 3, "unit": "kg"}]


def test_drop_happens_before_defaults(tmp_path):
    cfg = config(web_source(mapping={"drop": ["unit", "debug_col"],
                                     "rename": {"qty": "quantity"},
                                     "defaults": {"unit": "ea"}}), pos_source())
    dsl = join_prog("  group_by(unit)\n  aggregate count(*) as n", jtype="left",
                    project=UNIT_PROJECT)
    assert ok(run(tmp_path, dsl, cfg)) == [{"n": 4, "unit": "ea"}]


def test_precedence_assigns_overlapping_files(tmp_path):
    a = pos_source(name="a", inputs=[str(V4 / "pos" / "*.csv")], precedence=1)
    b = pos_source(name="b", inputs=[str(V4 / "pos" / "*.csv"), str(V4 / "pos2" / "*.csv")],
                   precedence=2)
    body = ("  join A with B\n    on (A.item == B.item & A.location == B.location)\n"
            "    type inner\n  project { A.timestamp as timestamp, B.quantity as bq }\n"
            "  aggregate count(*) as n, sum(bq) as s")
    dsl = prog(body, sources="a as A, b as B", using="BaseSale")
    assert ok(run(tmp_path, dsl, config(a, b))) == {"n": 1, "s": 100.0}


def test_per_source_tz_override(tmp_path):
    cfg = config(web_source(), pos_source(inputs=[str(V4 / "pos_naive" / "*.csv")],
                                          tz="America/New_York"))
    dsl = join_prog("  window(1h)\n  aggregate count(*) as n", within="10m")
    out = ok(run(tmp_path, dsl, cfg, extra=["--tz", "UTC"]))
    assert out == [{"window_start": "2025-09-14T08:00:00Z",
                    "window_end": "2025-09-14T09:00:00Z", "n": 1}]


def test_per_source_tz_overrides_cli_tz(tmp_path):
    cfg = config(web_source(), pos_source(inputs=[str(V4 / "pos_naive" / "*.csv")], tz="UTC"))
    dsl = join_prog("  window(1h)\n  aggregate count(*) as n", within="10m")
    assert ok(run(tmp_path, dsl, cfg, extra=["--tz", "America/New_York"])) == []


def test_per_source_nulls_override(tmp_path):
    cfg = config(web_source(), pos_source(inputs=[str(V4 / "pos_na" / "*.csv")],
                                          nulls=["", "NA"]))
    dsl = join_prog("  aggregate count(*) as n, count(pos_qty) as c")
    assert ok(run(tmp_path, dsl, cfg)) == {"c": 1, "n": 2}


def test_per_source_format_override(tmp_path):
    cfg = config(web_source(), pos_source(inputs=[str(V4 / "pos_dat" / "*.dat")],
                                          format="csv"))
    dsl = join_prog("  aggregate count(*) as n, sum(pos_qty) as qty")
    assert ok(run(tmp_path, dsl, cfg)) == {"n": 3, "qty": 14.0}


def test_required_fields_drop_bad_rows_non_strict(tmp_path):
    bad = tmp_path / "bad.jsonl"
    cfg = config(web_source(inputs=[str(V4 / "web_bad" / "*.csv")]), pos_source())
    dsl = join_prog("  aggregate count(*) as n", jtype="left")
    assert ok(run(tmp_path, dsl, cfg, extra=["--bad-records-out", str(bad)])) == {"n": 1}
    recs = [json.loads(l) for l in bad.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(recs) == 1


def test_required_fields_strict_fails(tmp_path):
    cfg = config(web_source(inputs=[str(V4 / "web_bad" / "*.csv")]), pos_source())
    dsl = join_prog("  aggregate count(*) as n", jtype="left")
    assert_fail(run(tmp_path, dsl, cfg, extra=["--strict"]))


def test_required_checked_after_defaults(tmp_path):
    cfg = config(web_source(inputs=[str(V4 / "web_bad" / "*.csv")],
                            mapping={"rename": {"qty": "quantity"},
                                     "defaults": {"quantity": 1, "unit": "ea"}}),
                 pos_source())
    dsl = join_prog("  aggregate count(*) as n, sum(pos_qty) as qty", jtype="left")
    assert ok(run(tmp_path, dsl, cfg, extra=["--strict"])) == {"n": 2, "qty": 7.0}


def test_yaml_config(tmp_path):
    yaml_text = f"""
sources:
  - name: web
    inputs: ["{V4 / 'web' / '**' / '*.csv'}"]
    recursive: true
    format: auto
    schema: WebSale
    precedence: 10
    mapping:
      rename: {{ qty: quantity }}
      cast: {{ price: float, timestamp: timestamp }}
      defaults: {{ unit: "ea" }}
      drop: ["debug_col"]
    required: ["timestamp","price","quantity"]
  - name: pos
    inputs: ["{V4 / 'pos' / '*.csv'}"]
    format: auto
    schema: BaseSale
    precedence: 20
"""
    dsl = join_prog("  aggregate count(*) as n, sum(pos_qty) as qty")
    res = run(tmp_path, dsl, cfg_text=yaml_text, cfg_name="ingest.yaml")
    assert ok(res) == {"n": 3, "qty": 14.0}


def test_chained_joins_with_join_alias(tmp_path):
    cfg = config(web_source(), pos_source(),
                 {"name": "promo", "inputs": [str(V4 / "promo" / "*.csv")],
                  "schema": "PromoRow", "precedence": 30})
    body = """
  join W with P
    on (W.item == P.item & W.location == P.location)
    type inner
    project { W.timestamp as timestamp, W.location as location, W.item as item,
              P.quantity as pos_qty } as WP
  join WP with X
    on (WP.item == X.item & WP.location == X.location)
    type left
    project { WP.timestamp as timestamp, WP.item as item, WP.pos_qty as pos_qty,
              X.discount as discount }
  aggregate count(*) as n, count(discount) as c, sum(discount) as d, sum(pos_qty) as qty
"""
    dsl = prog(body, sources="web as W, pos as P, promo as X")
    assert ok(run(tmp_path, dsl, cfg)) == {"c": 1, "d": 0.25, "n": 3, "qty": 14.0}


def test_output_to_file(tmp_path):
    out_path = tmp_path / "out.json"
    dsl = join_prog("  aggregate count(*) as n")
    res = run(tmp_path, dsl, extra=["--out", str(out_path)])
    assert res.code == 0, res.stderr
    assert json.loads(out_path.read_text(encoding="utf-8")) == {"n": 3}


# ---------------------------------------------------------------- config errors (5)

def test_malformed_json_config(tmp_path):
    res = run(tmp_path, join_prog("  aggregate count(*) as n"), cfg_text='{"sources": [')
    assert_error(res, 5, "config_error")


def test_config_without_sources(tmp_path):
    res = run(tmp_path, join_prog("  aggregate count(*) as n"), cfg_text='{"feeds": []}')
    assert_error(res, 5, "config_error")


def test_missing_config_file(tmp_path):
    dsl_path = tmp_path / "prog.mtl"
    dsl_path.write_text(versioned(join_prog("  aggregate count(*) as n")), encoding="utf-8")
    args = [sys.executable, str(MTL), "--dsl", str(dsl_path),
            "--ingest-config", str(tmp_path / "nope.json")]
    res = Result(subprocess.run(args, capture_output=True, text=True, timeout=50,
                                cwd=str(ROOT), input=""))
    assert res.code in (3, 5), res.stderr
    assert res.stderr.strip().startswith("ERROR:")


def test_unknown_source_in_dsl(tmp_path):
    dsl = join_prog("  aggregate count(*) as n").replace("pos as P", "store as P")
    assert_error(run(tmp_path, dsl), 5, "config_error")


def test_unknown_schema_in_config(tmp_path):
    cfg = config(web_source(), pos_source(schema="NoSuchSchema"))
    assert_error(run(tmp_path, join_prog("  aggregate count(*) as n"), cfg), 5, "config_error")


def test_equal_precedence_overlap(tmp_path):
    cfg = config(web_source(), pos_source(),
                 pos_source(name="pos_dup", inputs=[str(V4 / "pos" / "p1.csv")]))
    assert_error(run(tmp_path, join_prog("  aggregate count(*) as n"), cfg), 5, "config_error")


def test_cast_to_unknown_type(tmp_path):
    cfg = config(web_source(mapping={"rename": {"qty": "quantity"},
                                     "cast": {"price": "decimal128"}}), pos_source())
    assert_error(run(tmp_path, join_prog("  aggregate count(*) as n"), cfg), 5, "config_error")


def test_duplicate_source_names(tmp_path):
    cfg = config(web_source(), pos_source(),
                 pos_source(inputs=[str(V4 / "pos2" / "*.csv")], precedence=40))
    assert_error(run(tmp_path, join_prog("  aggregate count(*) as n"), cfg), 5, "config_error")


# ---------------------------------------------------------------- DSL errors (1)

def test_sources_without_join(tmp_path):
    assert_error(run(tmp_path, prog("  aggregate count(*) as n")), 1, "bad_dsl")


def test_join_without_project(tmp_path):
    dsl = prog(f"  join W with P\n    {ON}\n    type inner\n  aggregate count(*) as n")
    assert_error(run(tmp_path, dsl), 1, "bad_dsl")


def test_duplicate_project_names(tmp_path):
    project = "project { W.timestamp as timestamp, W.item as item, P.item as item }"
    assert_error(run(tmp_path, join_prog("  aggregate count(*) as n", project=project)),
                 1, "bad_dsl")


def test_unqualified_colliding_column_in_project(tmp_path):
    project = "project { W.timestamp as timestamp, item as item }"
    assert_error(run(tmp_path, join_prog("  aggregate count(*) as n", project=project)),
                 1, "bad_dsl")


def test_group_by_inside_with_block(tmp_path):
    dsl = join_prog("  aggregate count(*) as n", withs="  with W { group_by(item) }\n")
    assert_error(run(tmp_path, dsl), 1, "bad_dsl")


def test_invalid_join_type(tmp_path):
    dsl = join_prog("  aggregate count(*) as n", jtype="outer")
    assert_error(run(tmp_path, dsl), 1, "bad_dsl")


# ---------------------------------------------------------------- type errors (2)

def test_on_predicate_type_mismatch(tmp_path):
    on = "on (W.price == P.item)"
    assert_error(run(tmp_path, join_prog("  aggregate count(*) as n", on=on)), 2, "type_error")


def test_ambiguous_timestamp_omitted_in_project(tmp_path):
    project = "project { W.item as item, P.quantity as pos_qty }"
    assert_error(run(tmp_path, join_prog("  aggregate count(*) as n", project=project)),
                 2, "type_error")


def test_post_agg_calc_in_with_block(tmp_path):
    withs = "  with W { calc x = price * 2 : float @stage(post_agg) }\n"
    assert_error(run(tmp_path, join_prog("  aggregate count(*) as n", withs=withs)),
                 2, "type_error")
