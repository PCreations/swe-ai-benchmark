"""Acceptance tests for checkpoint 4: ingest config, named sources, joins."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import MTL, TIMEOUT, assert_error, versioned

HDR = "timestamp,location,item,price,quantity,unit,category"

SCHEMAS = """
schema BaseSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}

schema PosSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
}
"""

WEB_ROWS = [
    "2025-09-14T08:05:00Z,Paris,apple,1.5,2,kg,fruit",
    "2025-09-14T08:30:00Z,Paris,banana,0.5,6,kg,fruit",
    "2025-09-14T09:10:00Z,Lyon,apple,1.0,4,kg,fruit",
]
POS_ROWS = [
    "2025-09-14T08:10:00Z,Paris,apple,1.4,3,kg,fruit",
    "2025-09-14T08:40:00Z,Lyon,carrot,2.0,1,kg,vegetable",
    "2025-09-14T09:40:00Z,Lyon,apple,0.9,5,kg,fruit",
]


def csv_text(rows, header=HDR, sep=","):
    lines = [header.replace(",", sep)] + [r.replace(",", sep) for r in rows]
    return "\n".join(lines) + "\n"


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class Res:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


def src(name, inputs, schema="BaseSale", precedence=10, **extra):
    d = {"name": name, "inputs": [str(i) for i in inputs], "format": "auto",
         "schema": schema, "precedence": precedence}
    d.update(extra)
    return d


def run(tmp_path, dsl, config, args=(), config_name="ingest.json"):
    dsl_path = tmp_path / "pipeline.mtl"
    dsl_path.write_text(versioned(dsl), encoding="utf-8")
    cfg_path = tmp_path / config_name
    if isinstance(config, str):
        cfg_path.write_text(config, encoding="utf-8")
    else:
        cfg_path.write_text(json.dumps(config), encoding="utf-8")
    cmd = [sys.executable, str(MTL), "--dsl", str(dsl_path),
           "--ingest-config", str(cfg_path)] + list(args)
    proc = subprocess.run(cmd, input="", capture_output=True, text=True,
                          timeout=TIMEOUT, cwd=str(tmp_path))
    return Res(proc)


def ok(res):
    assert res.returncode == 0, (res.returncode, res.stdout, res.stderr)
    return res.json()


def setup_web_pos(tmp_path, web_rows=WEB_ROWS, pos_rows=POS_ROWS):
    w = write(tmp_path / "data" / "web" / "w.csv", csv_text(web_rows))
    p = write(tmp_path / "data" / "pos" / "p.csv", csv_text(pos_rows))
    return {"sources": [src("web", [w], precedence=10), src("pos", [p], precedence=20)]}


def pipe(body, using="BaseSale", sources="web as W,\n    pos as P"):
    return (f"{SCHEMAS}\npipeline X using {using} {{\n  sources {{\n    {sources}\n  }}\n"
            f"{body}\n}}\n")


STD_PROJECT = """
    project {
      W.timestamp as timestamp,
      W.location as location,
      W.item as item,
      P.quantity as pos_qty,
      W.price as web_price
    }
"""

ON = "on (W.item == P.item & W.location == P.location)"


def join(type_, extra="", project=STD_PROJECT, on=ON):
    return f"  join W with P\n    {on} {extra}\n    type {type_}\n{project}"


AGG = "  aggregate count(*) as n, count(pos_qty) as c, sum(web_price) as s, sum(pos_qty) as q\n"


# ------------------------------------------------------------------ join types

def test_inner_join(tmp_path):
    cfg = setup_web_pos(tmp_path)
    out = ok(run(tmp_path, pipe(join("inner") + AGG), cfg))
    assert out == {"c": 2, "n": 2, "q": pytest.approx(8.0), "s": pytest.approx(2.5)}


def test_left_join_nulls_skipped_by_count(tmp_path):
    cfg = setup_web_pos(tmp_path)
    out = ok(run(tmp_path, pipe(join("left") + AGG), cfg))
    assert out == {"c": 2, "n": 3, "q": pytest.approx(8.0), "s": pytest.approx(3.0)}


def test_right_join(tmp_path):
    cfg = setup_web_pos(tmp_path)
    project = """
    project {
      P.timestamp as timestamp,
      P.location as location,
      P.item as item,
      P.quantity as pos_qty,
      W.price as web_price
    }
"""
    body = join("right", project=project) + \
        "  aggregate count(*) as n, count(web_price) as c, sum(pos_qty) as q\n"
    out = ok(run(tmp_path, pipe(body), cfg))
    assert out == {"c": 2, "n": 3, "q": pytest.approx(9.0)}


def test_full_join_null_timestamp_rows_dropped_when_windowed(tmp_path):
    cfg = setup_web_pos(tmp_path)
    # full join: W1-P1, W3-P3, W2-null, null-P2 (null timestamp -> bad, dropped)
    body = join("full") + "  window(1d)\n" + \
        "  aggregate count(*) as n, count(pos_qty) as c\n"
    out = ok(run(tmp_path, pipe(body), cfg))
    assert out == [{"window_start": "2025-09-14T00:00:00Z",
                    "window_end": "2025-09-15T00:00:00Z", "c": 2, "n": 3}]


def test_full_join_null_timestamp_strict_fails(tmp_path):
    cfg = setup_web_pos(tmp_path)
    body = join("full") + "  window(1d)\n  aggregate count(*) as n\n"
    res = run(tmp_path, pipe(body), cfg, ["--strict"])
    assert res.returncode != 0
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1 and lines[0].startswith("ERROR:")


def test_join_then_window_and_group(tmp_path):
    cfg = setup_web_pos(tmp_path)
    body = join("inner") + """
  window(1h)
  group_by(['location', 'item'])
  aggregate sum(web_price) as web_rev, sum(pos_qty) as qty
"""
    out = ok(run(tmp_path, pipe(body), cfg))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "Paris", "item": "apple", "qty": pytest.approx(3.0),
         "web_rev": pytest.approx(1.5)},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "location": "Lyon", "item": "apple", "qty": pytest.approx(5.0),
         "web_rev": pytest.approx(1.0)},
    ]
    for o in out:
        assert list(o.keys()) == ["window_start", "window_end", "location", "item",
                                  "qty", "web_rev"]


def test_global_filter_after_join_uses_projected_columns(tmp_path):
    cfg = setup_web_pos(tmp_path)
    body = join("left") + "  filter(web_price >= 1.0)\n  aggregate count(*) as n\n"
    assert ok(run(tmp_path, pipe(body), cfg)) == {"n": 2}


def test_project_timestamp_not_first_entry(tmp_path):
    cfg = setup_web_pos(tmp_path)
    project = """
    project {
      W.price as web_price,
      W.timestamp as timestamp
    }
"""
    body = join("inner", project=project) + "  window(1h)\n  aggregate sum(web_price) as s\n"
    out = ok(run(tmp_path, pipe(body), cfg))
    assert [(o["window_start"], o["s"]) for o in out] == [
        ("2025-09-14T08:00:00Z", pytest.approx(1.5)),
        ("2025-09-14T09:00:00Z", pytest.approx(1.0)),
    ]


# ------------------------------------------------------------------ temporal joins

def test_within_temporal_band(tmp_path):
    cfg = setup_web_pos(tmp_path)
    # W1-P1 are 5 minutes apart; W3-P3 are 30 minutes apart.
    out = ok(run(tmp_path, pipe(join("inner", extra="within 10m") + AGG), cfg))
    assert out == {"c": 1, "n": 1, "q": pytest.approx(3.0), "s": pytest.approx(1.5)}


def test_within_wide_band_matches_both(tmp_path):
    cfg = setup_web_pos(tmp_path)
    out = ok(run(tmp_path, pipe(join("inner", extra="within 30m") + AGG), cfg))
    assert out == {"c": 2, "n": 2, "q": pytest.approx(8.0), "s": pytest.approx(2.5)}


def test_within_left_join_keeps_unmatched(tmp_path):
    cfg = setup_web_pos(tmp_path)
    out = ok(run(tmp_path, pipe(join("left", extra="within 10m") + AGG), cfg))
    assert out == {"c": 1, "n": 3, "q": pytest.approx(3.0), "s": pytest.approx(3.0)}


def test_per_source_tz_used_for_temporal_join(tmp_path):
    w = write(tmp_path / "data" / "web" / "w.csv", csv_text(WEB_ROWS[:1]))
    # 10:10 Europe/Paris (CEST, +02:00) == 08:10Z, 5 minutes after the web row
    p = write(tmp_path / "data" / "pos" / "p.csv",
              csv_text(["2025-09-14T10:10:00,Paris,apple,1.4,3,kg,fruit"]))
    cfg = {"sources": [src("web", [w], precedence=10),
                       src("pos", [p], precedence=20, tz="Europe/Paris")]}
    out = ok(run(tmp_path, pipe(join("inner", extra="within 10m") + AGG), cfg))
    assert out["n"] == 1
    # Without the per-source tz the timestamp is read as UTC (2h off) -> no match.
    cfg["sources"][1].pop("tz")
    out = ok(run(tmp_path, pipe(join("inner", extra="within 10m") + AGG), cfg,
                 ["--tz", "UTC"]))
    assert out["n"] == 0


# ------------------------------------------------------------------ with blocks

def test_with_block_filter_scoped_to_alias(tmp_path):
    cfg = setup_web_pos(tmp_path)
    body = "  with P { filter(price > 1.0) }\n" + join("inner") + AGG
    out = ok(run(tmp_path, pipe(body), cfg))
    assert out == {"c": 1, "n": 1, "q": pytest.approx(3.0), "s": pytest.approx(1.5)}


def test_with_block_pre_calc_usable_in_project(tmp_path):
    cfg = setup_web_pos(tmp_path)
    body = """
  with W {
    calc rev = price * quantity : float @stage(pre)
    calc is_ban = starts_with(item, 'ban') : bool @stage(pre)
    filter(!is_ban)
  }
  join W with P
    on (W.item == P.item & W.location == P.location)
    type left
    project {
      W.timestamp as timestamp,
      W.rev as rev,
      P.quantity as pos_qty
    }
  aggregate count(*) as n, sum(rev) as r
"""
    out = ok(run(tmp_path, pipe(body), cfg))
    assert out == {"n": 2, "r": pytest.approx(7.0)}


# ------------------------------------------------------------------ chained joins

def test_chained_joins(tmp_path):
    cfg = setup_web_pos(tmp_path)
    x = write(tmp_path / "data" / "promo" / "x.csv", csv_text([
        "2025-09-14T07:00:00Z,Paris,apple,0.1,1,kg,promo",
        "2025-09-14T07:00:00Z,Nice,apple,0.1,1,kg,promo",
    ]))
    cfg["sources"].append(src("promo", [x], precedence=30))
    body = """
  join W with P
    on (W.item == P.item & W.location == P.location)
    type inner
    project {
      W.timestamp as timestamp,
      W.location as location,
      W.item as item,
      P.quantity as pos_qty
    } as WP
  join WP with X
    on (WP.item == X.item & WP.location == X.location)
    type inner
    project {
      WP.timestamp as timestamp,
      WP.location as location,
      WP.pos_qty as pos_qty,
      X.category as promo_cat
    }
  group_by(['location', 'promo_cat'])
  aggregate count(*) as n, sum(pos_qty) as q
"""
    out = ok(run(tmp_path, pipe(body, sources="web as W,\n pos as P,\n promo as X"), cfg))
    assert out == [{"location": "Paris", "promo_cat": "promo", "n": 1,
                    "q": pytest.approx(3.0)}]


# ------------------------------------------------------------------ ingest config

def test_precedence_assigns_overlapping_files(tmp_path):
    d = tmp_path / "data"
    write(d / "web" / "w.csv", csv_text(WEB_ROWS))
    write(d / "pos" / "p.csv", csv_text(POS_ROWS))
    # web pattern also matches pos files, but pos has the lower precedence number.
    cfg = {"sources": [
        src("web", [str(d) + "/**/*.csv"], precedence=20, recursive=True),
        src("pos", [str(d) + "/pos/*.csv"], precedence=10),
    ]}
    body = join("inner") + AGG
    out = ok(run(tmp_path, pipe(body), cfg))
    assert out == {"c": 2, "n": 2, "q": pytest.approx(8.0), "s": pytest.approx(2.5)}


def test_multiple_files_per_source(tmp_path):
    w1 = write(tmp_path / "data" / "web" / "a.csv", csv_text(WEB_ROWS[:1]))
    write(tmp_path / "data" / "web" / "b.csv", csv_text(WEB_ROWS[1:]))
    p = write(tmp_path / "data" / "pos" / "p.csv", csv_text(POS_ROWS))
    cfg = {"sources": [src("web", [str(w1.parent) + "/*.csv"], precedence=10),
                       src("pos", [p], precedence=20)]}
    out = ok(run(tmp_path, pipe(join("left") + AGG), cfg))
    assert out["n"] == 3 and out["c"] == 2


def test_per_source_format_and_mapping(tmp_path):
    w = write(tmp_path / "data" / "web" / "w.csv", csv_text(WEB_ROWS))
    # POS feed: TSV with a non-standard extension, 'qty' column, extra debug column,
    # and no unit column.
    p = write(tmp_path / "data" / "pos" / "p.txt", csv_text([
        "2025-09-14T08:10:00Z,Paris,apple,1.4,3,zzz",
        "2025-09-14T09:40:00Z,Lyon,apple,0.9,5,zzz",
    ], header="timestamp,location,item,price,qty,debug_col", sep="\t"))
    cfg = {"sources": [
        src("web", [w], precedence=10),
        src("pos", [p], schema="PosSale", precedence=20, format="tsv",
            mapping={"rename": {"qty": "quantity"},
                     "cast": {"price": "float"},
                     "defaults": {"unit": "ea"},
                     "drop": ["debug_col"]}),
    ]}
    body = """
  join W with P
    on (W.item == P.item & W.location == P.location)
    type inner
    project {
      W.timestamp as timestamp,
      P.unit as unit,
      P.quantity as pos_qty
    }
  group_by(['unit'])
  aggregate sum(pos_qty) as q
"""
    out = ok(run(tmp_path, pipe(body), cfg))
    assert out == [{"unit": "ea", "q": pytest.approx(8.0)}]


def test_per_source_nulls_and_required(tmp_path):
    w = write(tmp_path / "data" / "web" / "w.csv", csv_text(WEB_ROWS))
    p = write(tmp_path / "data" / "pos" / "p.csv", csv_text([
        "2025-09-14T08:10:00Z,Paris,apple,1.4,3,kg,fruit",
        "2025-09-14T09:40:00Z,Lyon,apple,N/A,5,kg,fruit",
    ]))
    cfg = {"sources": [
        src("web", [w], precedence=10),
        src("pos", [p], precedence=20, nulls=["N/A"], required=["price"]),
    ]}
    out = ok(run(tmp_path, pipe(join("inner") + AGG), cfg))
    assert out == {"c": 1, "n": 1, "q": pytest.approx(3.0), "s": pytest.approx(1.5)}
    res = run(tmp_path, pipe(join("inner") + AGG), cfg, ["--strict"])
    assert res.returncode != 0
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1 and lines[0].startswith("ERROR:")


def test_yaml_config(tmp_path):
    w = write(tmp_path / "data" / "web" / "w.csv", csv_text(WEB_ROWS))
    p = write(tmp_path / "data" / "pos" / "p.csv", csv_text(POS_ROWS))
    yaml_text = f"""sources:
  - name: web
    inputs: ["{w}"]
    format: auto
    schema: BaseSale
    precedence: 10
  - name: pos
    inputs: ["{p}"]
    format: auto
    schema: BaseSale
    precedence: 20
"""
    out = ok(run(tmp_path, pipe(join("inner") + AGG), yaml_text, config_name="ingest.yaml"))
    assert out == {"c": 2, "n": 2, "q": pytest.approx(8.0), "s": pytest.approx(2.5)}


def test_output_to_file(tmp_path):
    cfg = setup_web_pos(tmp_path)
    out_path = tmp_path / "out.json"
    res = run(tmp_path, pipe(join("inner") + AGG), cfg, ["--out", str(out_path)])
    assert res.returncode == 0, res.stderr
    assert json.loads(out_path.read_text(encoding="utf-8"))["n"] == 2


# ------------------------------------------------------------------ config errors (5)

def test_malformed_config(tmp_path):
    setup_web_pos(tmp_path)
    res = run(tmp_path, pipe(join("inner") + AGG), "{ not json")
    assert_error(res, 5, "config_error")


def test_config_without_sources_key(tmp_path):
    setup_web_pos(tmp_path)
    res = run(tmp_path, pipe(join("inner") + AGG), {"feeds": []})
    assert_error(res, 5, "config_error")


def test_unknown_source_in_dsl(tmp_path):
    cfg = setup_web_pos(tmp_path)
    res = run(tmp_path, pipe(join("inner") + AGG, sources="web as W,\n nope as P"), cfg)
    assert_error(res, 5, "config_error")


def test_schema_not_in_dsl(tmp_path):
    cfg = setup_web_pos(tmp_path)
    cfg["sources"][1]["schema"] = "Missing"
    res = run(tmp_path, pipe(join("inner") + AGG), cfg)
    assert_error(res, 5, "config_error")


def test_equal_precedence_overlap(tmp_path):
    d = tmp_path / "data"
    write(d / "web" / "w.csv", csv_text(WEB_ROWS))
    write(d / "pos" / "p.csv", csv_text(POS_ROWS))
    cfg = {"sources": [
        src("web", [str(d) + "/**/*.csv"], precedence=10, recursive=True),
        src("pos", [str(d) + "/pos/*.csv"], precedence=10),
    ]}
    res = run(tmp_path, pipe(join("inner") + AGG), cfg)
    assert_error(res, 5, "config_error")


def test_cast_to_unknown_type(tmp_path):
    cfg = setup_web_pos(tmp_path)
    cfg["sources"][1]["mapping"] = {"cast": {"price": "decimal128"}}
    res = run(tmp_path, pipe(join("inner") + AGG), cfg)
    assert_error(res, 5, "config_error")


def test_duplicate_source_names(tmp_path):
    cfg = setup_web_pos(tmp_path)
    cfg["sources"][1]["name"] = "web"
    res = run(tmp_path, pipe(join("inner") + AGG, sources="web as W,\n web as P"), cfg)
    assert_error(res, 5, "config_error")


# ------------------------------------------------------------------ DSL errors (1)

def test_sources_without_join(tmp_path):
    cfg = setup_web_pos(tmp_path)
    res = run(tmp_path, pipe("  aggregate count(*) as n\n"), cfg)
    assert_error(res, 1, "bad_dsl")


def test_join_without_project(tmp_path):
    cfg = setup_web_pos(tmp_path)
    res = run(tmp_path, pipe(join("inner", project="") + "  aggregate count(*) as n\n"), cfg)
    assert_error(res, 1, "bad_dsl")


def test_duplicate_project_columns(tmp_path):
    cfg = setup_web_pos(tmp_path)
    project = """
    project {
      W.timestamp as timestamp,
      W.price as price,
      P.price as price
    }
"""
    res = run(tmp_path, pipe(join("inner", project=project) + "  aggregate count(*) as n\n"), cfg)
    assert_error(res, 1, "bad_dsl")


def test_invalid_join_type(tmp_path):
    cfg = setup_web_pos(tmp_path)
    res = run(tmp_path, pipe(join("sideways") + AGG), cfg)
    assert_error(res, 1, "bad_dsl")


def test_aggregate_inside_with_block(tmp_path):
    cfg = setup_web_pos(tmp_path)
    body = "  with W { aggregate count(*) as n }\n" + join("inner") + AGG
    res = run(tmp_path, pipe(body), cfg)
    assert res.returncode in (1, 2), (res.returncode, res.stderr)
    assert res.stderr.startswith("ERROR:")


# ------------------------------------------------------------------ type errors (2)

def test_on_predicate_type_mismatch(tmp_path):
    cfg = setup_web_pos(tmp_path)
    res = run(tmp_path, pipe(join("inner", on="on (W.item == P.quantity)") + AGG), cfg)
    assert_error(res, 2, "type_error")


def test_ambiguous_timestamp_after_project(tmp_path):
    cfg = setup_web_pos(tmp_path)
    project = """
    project {
      W.location as location,
      W.price as web_price
    }
"""
    res = run(tmp_path, pipe(join("inner", project=project) + "  aggregate count(*) as n\n"), cfg)
    assert_error(res, 2, "type_error")


def test_post_agg_calc_in_with_block(tmp_path):
    cfg = setup_web_pos(tmp_path)
    body = ("  with W { calc z = price * 2 : float @stage(post_agg) }\n"
            + join("inner") + AGG)
    res = run(tmp_path, pipe(body), cfg)
    assert_error(res, 2, "type_error")


def test_project_non_timestamp_as_timestamp(tmp_path):
    cfg = setup_web_pos(tmp_path)
    project = """
    project {
      W.location as timestamp,
      W.price as web_price
    }
"""
    res = run(tmp_path, pipe(join("inner", project=project) + "  aggregate count(*) as n\n"), cfg)
    assert_error(res, 2, "type_error")


# ------------------------------------------------------------------ I/O errors (3)

def test_unreadable_parquet_in_source(tmp_path):
    cfg = setup_web_pos(tmp_path)
    bad = tmp_path / "data" / "pos" / "broken.parquet"
    bad.write_bytes(b"this is not a parquet file")
    cfg["sources"][1]["inputs"] = [str(bad)]
    res = run(tmp_path, pipe(join("inner") + AGG), cfg)
    assert_error(res, 3, "bad_io")
