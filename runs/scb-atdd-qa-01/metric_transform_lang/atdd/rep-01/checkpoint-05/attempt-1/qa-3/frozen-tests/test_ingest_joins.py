"""Acceptance tests for Part 4: declarative ingest config, named sources, joins."""
import json
import re
import subprocess
import sys

from _mtl_version import versioned
from pathlib import Path

import pytest

approx = pytest.approx

ROOT = Path(__file__).resolve().parents[2]
MTL = ROOT / "mtl.py"

HEADER = "timestamp,location,item,price,quantity,unit,category\n"

WEB_ROWS = (
    "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n"
    "2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit\n"
    "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable\n"
)
POS_ROWS = (
    "2025-09-14T08:00:00Z,Paris,apple,1.4,3,kg,fruit\n"
    "2025-09-14T08:30:00Z,Lyon,banana,0.6,7,kg,fruit\n"
    "2025-09-14T12:00:00Z,Nice,pear,1.0,1,kg,fruit\n"
)
# Matches on (item, location): W1-P1 (5 min apart), W2-P2 (10 min apart).
# W3 (Paris carrot) and P3 (Nice pear) have no partner.

SCHEMAS = """schema BaseSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}

schema WebSale extends BaseSale {
  revenue: float = price * quantity
}
"""

PROJECT = """project {
      W.timestamp as timestamp,
      W.location  as location,
      W.item      as item,
      P.quantity  as pos_qty,
      W.price     as web_price
    }"""


def join_dsl(jtype="inner", extra_join="", body="aggregate count(*) as n, count(pos_qty) as nq, "
             "count(web_price) as nw, sum(web_price) as wp, sum(pos_qty) as pq",
             project=PROJECT, pre=""):
    return SCHEMAS + f"""
pipeline CrossStream using WebSale {{
  sources {{
    web as W,
    pos as P
  }}
{pre}
  join W with P
    on (W.item == P.item & W.location == P.location)
    {extra_join}
    type {jtype}
    {project}

  {body}
}}
"""


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def source(name, inputs, schema="BaseSale", precedence=10, **kw):
    d = {"name": name, "inputs": [str(i) for i in inputs], "format": "auto",
         "schema": schema, "precedence": precedence}
    d.update(kw)
    return d


@pytest.fixture
def env(tmp_path):
    """Writes the default web/pos files and returns a helper object."""
    web = write(tmp_path / "data" / "web" / "web.csv", HEADER + WEB_ROWS)
    pos = write(tmp_path / "data" / "pos" / "pos.csv", HEADER + POS_ROWS)

    class Env:
        path = tmp_path
        web_file = web
        pos_file = pos

        @staticmethod
        def default_config(**web_kw):
            return {"sources": [
                source("web", [tmp_path / "data" / "web" / "*.csv"], schema="WebSale",
                       precedence=10, **web_kw),
                source("pos", [tmp_path / "data" / "pos" / "*.csv"], schema="BaseSale",
                       precedence=20),
            ]}

        @staticmethod
        def run(dsl, config=None, args=(), config_text=None, config_name="ingest.json"):
            dsl_path = write(tmp_path / "prog.mtl", versioned(dsl))
            cfg_path = tmp_path / config_name
            if config_text is not None:
                write(cfg_path, config_text)
            else:
                if config is None:
                    config = Env.default_config()
                write(cfg_path, json.dumps(config))
            cmd = [sys.executable, str(MTL), "--dsl", str(dsl_path),
                   "--ingest-config", str(cfg_path)] + [str(a) for a in args]
            proc = subprocess.run(cmd, input="", capture_output=True, text=True,
                                  timeout=45, cwd=str(tmp_path))
            return Result(proc)

    return Env


def ok(r):
    assert r.code == 0, f"exit {r.code}, stderr={r.stderr!r}"
    return r.json()


def err(r, code, kind):
    assert r.code == code, f"expected exit {code}, got {r.code}; stderr={r.stderr!r} stdout={r.stdout!r}"
    lines = [l for l in r.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, r.stderr
    assert re.match(rf"^ERROR:{kind}:", lines[0]), lines[0]


# ---------------- join types ----------------

def test_inner_join(env):
    out = ok(env.run(join_dsl("inner")))
    assert out == {"n": 2, "nq": 2, "nw": 2, "wp": approx(2.0), "pq": approx(10.0)}


def test_left_join_keeps_unmatched_left_with_nulls(env):
    out = ok(env.run(join_dsl("left")))
    assert out == {"n": 3, "nq": 2, "nw": 3, "wp": approx(4.0), "pq": approx(10.0)}


def test_right_join_keeps_unmatched_right_with_nulls(env):
    project = PROJECT.replace("W.timestamp as timestamp", "P.timestamp as timestamp")
    out = ok(env.run(join_dsl("right", project=project)))
    assert out == {"n": 3, "nq": 3, "nw": 2, "wp": approx(2.0), "pq": approx(11.0)}


def test_full_join_windowed_drops_rows_without_timestamp(env):
    # The unmatched POS row has a null W.timestamp after projection -> cannot be windowed -> dropped.
    body = """window(1d)
  group_by(['location'])
  aggregate count(*) as n, count(pos_qty) as nq, sum(web_price) as wp"""
    out = ok(env.run(join_dsl("full", body=body)))
    assert out == [
        {"window_start": "2025-09-14T00:00:00Z", "window_end": "2025-09-15T00:00:00Z",
         "location": "Lyon", "n": 1, "nq": 1, "wp": approx(0.5)},
        {"window_start": "2025-09-14T00:00:00Z", "window_end": "2025-09-15T00:00:00Z",
         "location": "Paris", "n": 2, "nq": 1, "wp": approx(3.5)},
    ]


def test_full_join_keeps_both_unmatched_sides(env):
    project = """project {
      P.timestamp as timestamp,
      W.price as web_price,
      P.quantity as pos_qty
    }"""
    # Use POS timestamp: the unmatched web row (carrot) gets a null timestamp and is dropped
    # when windowed, while the unmatched POS row (pear) survives.
    body = """window(1d)
  aggregate count(*) as n, count(web_price) as nw, sum(pos_qty) as pq"""
    out = ok(env.run(join_dsl("full", project=project, body=body)))
    assert len(out) == 1
    o = out[0]
    assert o["window_start"] == "2025-09-14T00:00:00Z"
    assert (o["n"], o["nw"], o["pq"]) == (3, 2, approx(11.0))


def test_windowed_grouped_join_output_and_ordering(env):
    body = """window(1h)
  group_by(['location', 'item'])
  aggregate sum(web_price) as web_rev,
            sum(pos_qty)   as qty"""
    out = ok(env.run(join_dsl("left", body=body)))
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "Lyon", "item": "banana", "qty": approx(7.0), "web_rev": approx(0.5)},
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "Paris", "item": "apple", "qty": approx(3.0), "web_rev": approx(1.5)},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "location": "Paris", "item": "carrot", "qty": None, "web_rev": approx(2.0)},
    ]
    for o in out:
        assert list(o.keys()) == ["window_start", "window_end", "location", "item", "qty", "web_rev"]


def test_output_to_file(env):
    out_path = env.path / "result.json"
    r = env.run(join_dsl("inner"), args=["--out", out_path])
    assert r.code == 0, r.stderr
    assert json.loads(out_path.read_text(encoding="utf-8"))["n"] == 2


def test_repeated_runs_identical(env):
    body = """window(1h)
  group_by(['location', 'item'])
  aggregate sum(web_price) as web_rev, count(*) as n"""
    r1 = env.run(join_dsl("full", body=body))
    r2 = env.run(join_dsl("full", body=body))
    assert r1.code == 0, r1.stderr
    assert r1.stdout == r2.stdout


# ---------------- temporal joins ----------------

def test_within_band_excludes_far_pairs(env):
    out = ok(env.run(join_dsl("inner", extra_join="within 5m")))
    assert out["n"] == 1
    assert out["wp"] == approx(1.5)


def test_within_band_is_inclusive(env):
    out = ok(env.run(join_dsl("inner", extra_join="within 10m")))
    assert out["n"] == 2


def test_within_band_left_join_keeps_left_rows(env):
    out = ok(env.run(join_dsl("left", extra_join="within 5m")))
    assert (out["n"], out["nq"]) == (3, 1)


def test_per_source_tz_used_for_temporal_join(env):
    # POS file has naive local Paris timestamps; 10:00 Paris == 08:00Z.
    write(env.pos_file, HEADER +
          "2025-09-14T10:00:00,Paris,apple,1.4,3,kg,fruit\n"
          "2025-09-14T10:30:00,Lyon,banana,0.6,7,kg,fruit\n")
    cfg = env.default_config()
    cfg["sources"][1]["tz"] = "Europe/Paris"
    out = ok(env.run(join_dsl("inner", extra_join="within 10m"), config=cfg))
    assert out["n"] == 2


# ---------------- alias-scoped pre blocks ----------------

def test_with_block_filter_applies_before_join(env):
    pre = "  with P { filter(price > 1.0) }\n"
    out = ok(env.run(join_dsl("inner", pre=pre)))
    assert (out["n"], out["wp"]) == (1, approx(1.5))


def test_with_block_filter_on_left_with_left_join(env):
    pre = "  with W { filter(quantity < 15) }\n"
    out = ok(env.run(join_dsl("left", pre=pre)))
    # banana web row filtered out before the join
    assert (out["n"], out["nq"], out["wp"]) == (2, 1, approx(3.5))


def test_with_block_calc_usable_in_project(env):
    pre = """  with W { calc w_is_fruit = category == 'fruit' : bool @stage(pre)
           filter(w_is_fruit) }
"""
    project = """project {
      W.timestamp as timestamp,
      W.price as web_price,
      P.quantity as pos_qty,
      W.w_is_fruit as fruit
    }"""
    body = "aggregate count(*) as n, count(fruit) as nf"
    out = ok(env.run(join_dsl("left", pre=pre, project=project, body=body)))
    assert out == {"n": 2, "nf": 2}


def test_schema_derived_field_usable_in_project(env):
    project = """project {
      W.timestamp as timestamp,
      W.revenue as web_rev,
      P.quantity as pos_qty
    }"""
    body = "aggregate sum(web_rev) as r"
    out = ok(env.run(join_dsl("inner", project=project, body=body)))
    assert out == {"r": approx(25.0)}


def test_global_filter_after_join(env):
    body = """filter(pos_qty > 5)
  aggregate count(*) as n, sum(web_price) as wp"""
    out = ok(env.run(join_dsl("inner", body=body)))
    assert out == {"n": 1, "wp": approx(0.5)}


def test_post_join_calc(env):
    body = """calc diff = web_price * pos_qty : float @stage(pre)
  aggregate sum(diff) as d"""
    out = ok(env.run(join_dsl("inner", body=body)))
    assert out == {"d": approx(1.5 * 3 + 0.5 * 7)}


def test_on_with_explicit_cast_is_allowed(env, tmp_path):
    dsl = SCHEMAS + """
schema PosInt {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: int
  unit: string
  category: string
}

pipeline X using WebSale {
  sources { web as W, pos as P }
  join W with P
    on (W.item == P.item & W.quantity == cast(P.quantity as float))
    type inner
    project { W.timestamp as timestamp, W.price as web_price }
  aggregate count(*) as n
}
"""
    write(env.pos_file, HEADER + "2025-09-14T08:00:00Z,Paris,apple,1.4,10,kg,fruit\n")
    cfg = env.default_config()
    cfg["sources"][1]["schema"] = "PosInt"
    out = ok(env.run(dsl, config=cfg))
    assert out == {"n": 1}


# ---------------- chained joins ----------------

def test_chained_join_with_named_result(env):
    write(env.path / "data" / "promo" / "promo.csv",
          "timestamp,location,item,price,quantity,unit,category\n"
          "2025-09-14T07:00:00Z,Paris,apple,0.1,1,kg,promo\n")
    cfg = env.default_config()
    cfg["sources"].append(source("promo", [env.path / "data" / "promo" / "*.csv"], precedence=30))
    dsl = SCHEMAS + """
pipeline Chain using WebSale {
  sources { web as W, pos as P, promo as X }
  join W with P
    on (W.item == P.item & W.location == P.location)
    type left
    project {
      W.timestamp as timestamp,
      W.item as item,
      W.location as location,
      W.price as web_price,
      P.quantity as pos_qty
    } as WP
  join WP with X
    on (WP.item == X.item & WP.location == X.location)
    type left
    project {
      WP.timestamp as timestamp,
      WP.item as item,
      WP.web_price as web_price,
      WP.pos_qty as pos_qty,
      X.price as discount
    }
  aggregate count(*) as n, count(discount) as nd, sum(discount) as disc, sum(pos_qty) as pq
}
"""
    out = ok(env.run(dsl, config=cfg))
    assert out == {"n": 3, "nd": 1, "disc": approx(0.1), "pq": approx(10.0)}


# ---------------- ingest config: mapping, required, formats, precedence ----------------

def test_mapping_drop_rename_cast_defaults(env):
    write(env.pos_file,
          "timestamp,location,item,price,qty,category,debug_col\n"
          "2025-09-14T08:00:00Z,Paris,apple,1.4,3,fruit,x\n"
          "2025-09-14T08:30:00Z,Lyon,banana,0.6,7,fruit,y\n")
    cfg = env.default_config()
    cfg["sources"][1]["mapping"] = {
        "drop": ["debug_col"],
        "rename": {"qty": "quantity"},
        "cast": {"price": "float", "quantity": "float", "timestamp": "timestamp"},
        "defaults": {"unit": "ea"},
    }
    project = """project {
      W.timestamp as timestamp,
      P.quantity as pos_qty,
      P.unit as pos_unit
    }"""
    body = """group_by(['pos_unit'])
  aggregate count(*) as n, sum(pos_qty) as pq"""
    out = ok(env.run(join_dsl("inner", project=project, body=body), config=cfg))
    assert out == [{"pos_unit": "ea", "n": 2, "pq": approx(10.0)}]


def test_mapping_defaults_fill_nulls(env):
    write(env.pos_file, HEADER +
          "2025-09-14T08:00:00Z,Paris,apple,1.4,,kg,fruit\n"
          "2025-09-14T08:30:00Z,Lyon,banana,0.6,7,kg,fruit\n")
    cfg = env.default_config()
    cfg["sources"][1]["mapping"] = {"defaults": {"quantity": 100}}
    out = ok(env.run(join_dsl("inner"), config=cfg))
    assert out["pq"] == approx(107.0)
    assert out["nq"] == 2


def test_required_fields_drop_rows_non_strict(env):
    write(env.pos_file, HEADER +
          "2025-09-14T08:00:00Z,Paris,apple,,3,kg,fruit\n"
          "2025-09-14T08:30:00Z,Lyon,banana,0.6,7,kg,fruit\n")
    cfg = env.default_config()
    cfg["sources"][1]["required"] = ["timestamp", "price", "quantity"]
    out = ok(env.run(join_dsl("inner"), config=cfg))
    assert (out["n"], out["pq"]) == (1, approx(7.0))


def test_required_fields_logged_to_bad_records(env):
    write(env.pos_file, HEADER +
          "2025-09-14T08:00:00Z,Paris,apple,,3,kg,fruit\n"
          "2025-09-14T08:30:00Z,Lyon,banana,0.6,7,kg,fruit\n")
    cfg = env.default_config()
    cfg["sources"][1]["required"] = ["price"]
    bad = env.path / "bad.jsonl"
    out = ok(env.run(join_dsl("inner"), config=cfg, args=["--bad-records-out", bad]))
    assert out["n"] == 1
    lines = [l for l in bad.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(lines) == 1
    json.loads(lines[0])


def test_required_fields_strict_fails(env):
    write(env.pos_file, HEADER +
          "2025-09-14T08:00:00Z,Paris,apple,,3,kg,fruit\n")
    cfg = env.default_config()
    cfg["sources"][1]["required"] = ["price"]
    r = env.run(join_dsl("inner"), config=cfg, args=["--strict"])
    err(r, 2, "type_error")
    assert r.stdout.strip() == ""


def test_required_satisfied_by_defaults(env):
    write(env.pos_file, HEADER +
          "2025-09-14T08:00:00Z,Paris,apple,,3,kg,fruit\n")
    cfg = env.default_config()
    cfg["sources"][1]["required"] = ["price"]
    cfg["sources"][1]["mapping"] = {"defaults": {"price": 9.0}}
    out = ok(env.run(join_dsl("inner"), config=cfg, args=["--strict"]))
    assert out["n"] == 1


def test_precedence_assigns_overlapping_file_to_lowest(env):
    d = env.path / "mixed"
    write(d / "web_1.csv", HEADER + WEB_ROWS)
    write(d / "pos_1.csv", HEADER + POS_ROWS)
    cfg = {"sources": [
        source("pos", [d / "*.csv"], precedence=20),
        source("web", [d / "web_*.csv"], schema="WebSale", precedence=10),
    ]}
    out = ok(env.run(join_dsl("inner"), config=cfg))
    # if web_1.csv were also a pos file, there would be 3 matches instead of 2
    assert out == {"n": 2, "nq": 2, "nw": 2, "wp": approx(2.0), "pq": approx(10.0)}


def test_recursive_source_inputs(env):
    write(env.path / "data" / "web" / "sub" / "more.csv", HEADER +
          "2025-09-14T08:10:00Z,Paris,apple,3.0,1,kg,fruit\n")
    cfg = env.default_config()
    cfg["sources"][0]["inputs"] = [str(env.path / "data" / "web" / "**" / "*.csv")]
    cfg["sources"][0]["recursive"] = True
    out = ok(env.run(join_dsl("inner"), config=cfg))
    assert (out["n"], out["wp"]) == (3, approx(5.0))


def test_per_source_format_override(env):
    txt = write(env.path / "data" / "pos" / "pos.dat",
                HEADER.replace(",", "\t") + POS_ROWS.replace(",", "\t"))
    env.pos_file.unlink()
    cfg = env.default_config()
    cfg["sources"][1]["inputs"] = [str(txt)]
    cfg["sources"][1]["format"] = "tsv"
    out = ok(env.run(join_dsl("inner"), config=cfg))
    assert out["n"] == 2


def test_per_source_nulls_override(env):
    write(env.pos_file, HEADER +
          "2025-09-14T08:00:00Z,Paris,apple,1.4,NA,kg,fruit\n"
          "2025-09-14T08:30:00Z,Lyon,banana,0.6,7,kg,fruit\n")
    cfg = env.default_config()
    cfg["sources"][1]["nulls"] = ["", "NA"]
    out = ok(env.run(join_dsl("inner"), config=cfg, args=["--strict"]))
    assert (out["n"], out["nq"], out["pq"]) == (2, 1, approx(7.0))


def test_yaml_config(env):
    text = f"""sources:
  - name: web
    inputs: ["{env.path / 'data' / 'web' / '*.csv'}"]
    format: auto
    schema: WebSale
    precedence: 10
  - name: pos
    inputs: ["{env.path / 'data' / 'pos' / '*.csv'}"]
    format: auto
    schema: BaseSale
    precedence: 20
    mapping:
      defaults: {{ unit: "ea" }}
"""
    out = ok(env.run(join_dsl("inner"), config_text=text, config_name="ingest.yaml"))
    assert out["n"] == 2


# ---------------- config errors (5) ----------------

def test_malformed_config_is_config_error(env):
    err(env.run(join_dsl(), config_text="{not json"), 5, "config_error")


def test_config_without_sources_is_config_error(env):
    err(env.run(join_dsl(), config={"nothing": []}), 5, "config_error")


def test_unknown_source_name_in_dsl(env):
    dsl = join_dsl().replace("pos as P", "store as P")
    err(env.run(dsl), 5, "config_error")


def test_equal_precedence_overlap_is_config_error(env):
    cfg = env.default_config()
    cfg["sources"][1]["inputs"].append(str(env.web_file))
    cfg["sources"][1]["precedence"] = 10
    err(env.run(join_dsl(), config=cfg), 5, "config_error")


def test_schema_not_in_dsl_is_config_error(env):
    cfg = env.default_config()
    cfg["sources"][1]["schema"] = "NoSuchSchema"
    err(env.run(join_dsl(), config=cfg), 5, "config_error")


def test_cast_to_unknown_type_is_config_error(env):
    cfg = env.default_config()
    cfg["sources"][1]["mapping"] = {"cast": {"price": "decimal128"}}
    err(env.run(join_dsl(), config=cfg), 5, "config_error")


def test_duplicate_source_names_is_config_error(env):
    cfg = env.default_config()
    cfg["sources"][1]["name"] = "web"
    err(env.run(join_dsl(), config=cfg), 5, "config_error")


# ---------------- I/O errors (3) ----------------

def test_unreadable_parquet_is_io_error(env):
    bad = write(env.path / "data" / "pos" / "broken.parquet", "this is not parquet")
    cfg = env.default_config()
    cfg["sources"][1]["inputs"] = [str(bad)]
    r = env.run(join_dsl(), config=cfg)
    err(r, 3, "bad_io")
    assert "broken.parquet" in r.stderr


def test_config_directory_is_io_error(env):
    dsl_path = write(env.path / "prog.mtl", versioned(join_dsl()))
    cfgdir = env.path / "cfgdir"
    cfgdir.mkdir()
    proc = subprocess.run([sys.executable, str(MTL), "--dsl", str(dsl_path),
                           "--ingest-config", str(cfgdir)],
                          input="", capture_output=True, text=True, timeout=45,
                          cwd=str(env.path))
    assert proc.returncode in (3, 5), proc.stderr
    assert re.match(r"^ERROR:(bad_io|config_error):", proc.stderr.strip())


# ---------------- DSL syntax errors (1) ----------------

def test_sources_without_join_is_dsl_error(env):
    dsl = SCHEMAS + """
pipeline X using WebSale {
  sources { web as W, pos as P }
  aggregate count(*) as n
}
"""
    err(env.run(dsl), 1, "bad_dsl")


def test_join_without_project_is_dsl_error(env):
    err(env.run(join_dsl(project="")), 1, "bad_dsl")


def test_duplicate_project_names_is_dsl_error(env):
    project = """project {
      W.timestamp as timestamp,
      W.item as item,
      P.item as item
    }"""
    err(env.run(join_dsl(project=project, body="aggregate count(*) as n")), 1, "bad_dsl")


def test_join_unknown_join_type_is_dsl_error(env):
    err(env.run(join_dsl("sideways")), 1, "bad_dsl")


def test_group_inside_with_block_is_dsl_error(env):
    pre = "  with W { group_by(['location']) }\n"
    err(env.run(join_dsl(pre=pre)), 1, "bad_dsl")


# ---------------- type errors (2) ----------------

def test_on_type_mismatch_is_type_error(env):
    dsl = SCHEMAS + """
schema PosInt {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: int
  unit: string
  category: string
}

pipeline X using WebSale {
  sources { web as W, pos as P }
  join W with P
    on (W.item == P.quantity)
    type inner
    project { W.timestamp as timestamp, W.price as web_price }
  aggregate count(*) as n
}
"""
    cfg = env.default_config()
    cfg["sources"][1]["schema"] = "PosInt"
    err(env.run(dsl, config=cfg), 2, "type_error")


def test_omitted_timestamp_with_both_sides_timestamped_is_type_error(env):
    project = """project {
      W.item as item,
      W.price as web_price,
      P.quantity as pos_qty
    }"""
    err(env.run(join_dsl(project=project, body="aggregate count(*) as n")), 2, "type_error")


def test_projected_timestamp_wrong_type_is_type_error(env):
    project = """project {
      W.item as timestamp,
      W.price as web_price
    }"""
    err(env.run(join_dsl(project=project, body="aggregate count(*) as n")), 2, "type_error")


def test_post_agg_calc_inside_with_block_is_type_error(env):
    pre = "  with W { calc x = price * 2 : float @stage(post_agg) }\n"
    err(env.run(join_dsl(pre=pre)), 2, "type_error")


def test_on_references_unknown_column_is_type_error(env):
    dsl = join_dsl().replace("W.location == P.location", "W.location == P.nowhere")
    r = env.run(dsl)
    assert r.code in (1, 2), r.stderr
    assert re.match(r"^ERROR:(bad_dsl|type_error):", r.stderr.strip())
