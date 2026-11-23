"""Acceptance tests for checkpoint 4: ingest config, named sources, joins."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import with_header
from pytest import approx

HERE = Path(__file__).resolve().parent
MTL = HERE.parent.parent / "mtl.py"

SCHEMAS = """
schema Web {
  timestamp: timestamp
  location: string
  item: string
  price: float
}
schema Pos {
  timestamp: timestamp
  location: string
  item: string
  quantity: float
}
schema Promo {
  timestamp: timestamp
  item: string
  discount: float
}
"""

WEB_CSV = (
    "timestamp,location,item,price\n"
    "2025-09-14T08:05:00Z,NYC,apple,1.5\n"
    "2025-09-14T08:20:00Z,NYC,banana,0.5\n"
    "2025-09-14T09:10:00Z,SF,apple,2.0\n"
)
POS_CSV = (
    "timestamp,location,item,quantity\n"
    "2025-09-14T08:00:00Z,NYC,apple,10\n"
    "2025-09-14T08:50:00Z,NYC,banana,20\n"
    "2025-09-14T09:12:00Z,SF,carrot,8\n"
)
PROMO_CSV = (
    "timestamp,item,discount\n"
    "2025-09-14T07:00:00Z,apple,0.1\n"
)

ON = "on (W.item == P.item & W.location == P.location)"
PROJ = "project { W.timestamp as timestamp, W.location as location, W.item as item, P.quantity as pos_qty, W.price as web_price }"


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def src(name, pattern, schema, precedence=10, **kw):
    d = {"name": name, "inputs": [str(pattern)], "format": "auto",
         "schema": schema, "precedence": precedence}
    d.update(kw)
    return d


@pytest.fixture
def ingest(tmp_path):
    def _run(dsl, sources=None, config_text=None, config_name="ingest.json", args=()):
        d = write(tmp_path / "prog.mtl", with_header(dsl))
        if config_text is None:
            config_text = json.dumps({"sources": sources})
        c = write(tmp_path / config_name, config_text)
        cmd = [sys.executable, str(MTL), "--dsl", str(d), "--ingest-config", str(c)]
        cmd += [str(a) for a in args]
        proc = subprocess.run(cmd, input="", capture_output=True, text=True,
                              timeout=30, cwd=str(tmp_path))
        return Result(proc)
    return _run


@pytest.fixture
def std(tmp_path):
    """Write standard web/pos/promo data; return default source list."""
    write(tmp_path / "data" / "web" / "web.csv", WEB_CSV)
    write(tmp_path / "data" / "pos" / "pos.csv", POS_CSV)
    write(tmp_path / "data" / "promo" / "promo.csv", PROMO_CSV)
    return [
        src("web", tmp_path / "data" / "web" / "*.csv", "Web", 10),
        src("pos", tmp_path / "data" / "pos" / "*.csv", "Pos", 20),
        src("promo", tmp_path / "data" / "promo" / "*.csv", "Promo", 30),
    ]


def prog(body, schemas=SCHEMAS, using="Web"):
    return schemas + f"\npipeline X using {using} {{\n{body}\n}}\n"


def two_sources(join_type="inner", on=ON, proj=PROJ, within="", tail="aggregate count(*) as n"):
    w = f" within {within}" if within else ""
    return prog(
        "  sources { web as W, pos as P }\n"
        f"  join W with P\n    {on}{w}\n    type {join_type}\n    {proj}\n"
        f"  {tail}\n"
    )


def ok(res):
    assert res.code == 0, (res.code, res.stdout, res.stderr)
    return res.json()


def assert_error(res, code, kind=None):
    assert res.code == code, (res.code, res.stdout, res.stderr)
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, res.stderr
    assert lines[0].startswith("ERROR:"), lines[0]
    if kind:
        assert lines[0].lower().startswith(f"error:{kind}:"), lines[0]


# ---------------- basic joins ----------------

def test_inner_join_aggregate(ingest, std):
    dsl = two_sources(tail="aggregate count(*) as n, sum(web_price) as web_rev, sum(pos_qty) as qty")
    assert ok(ingest(dsl, std)) == {"n": 2, "qty": approx(30.0), "web_rev": approx(2.0)}


def test_spec_example_window_group(ingest, std):
    tail = ("window(1h)\n  group_by(['location','item'])\n"
            "  aggregate sum(web_price) as web_rev,\n            sum(pos_qty) as qty")
    out = ok(ingest(two_sources(tail=tail), std))
    assert [list(o.keys()) for o in out] == [
        ["window_start", "window_end", "location", "item", "qty", "web_rev"]] * 2
    assert out == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "NYC", "item": "apple", "qty": approx(10.0), "web_rev": approx(1.5)},
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "NYC", "item": "banana", "qty": approx(20.0), "web_rev": approx(0.5)},
    ]


def test_left_join_nulls_and_count_semantics(ingest, std):
    tail = "aggregate count(*) as n, count(pos_qty) as cq, sum(pos_qty) as qty, sum(web_price) as rev"
    out = ok(ingest(two_sources("left", tail=tail), std))
    assert out == {"cq": 2, "n": 3, "qty": approx(30.0), "rev": approx(4.0)}


def test_right_join(ingest, std):
    proj = ("project { P.timestamp as timestamp, P.item as item, "
            "W.price as web_price, P.quantity as pos_qty }")
    tail = "aggregate count(*) as n, count(web_price) as cw, sum(pos_qty) as qty"
    out = ok(ingest(two_sources("right", proj=proj, tail=tail), std))
    assert out == {"cw": 2, "n": 3, "qty": approx(38.0)}


def test_full_join_group_by(ingest, std):
    proj = ("project { coalesce(W.timestamp, P.timestamp) as timestamp, "
            "coalesce(W.item, P.item) as item, W.price as web_price, P.quantity as pos_qty }")
    tail = "group_by(item)\n  aggregate count(*) as n, count(web_price) as cw, count(pos_qty) as cp"
    out = ok(ingest(two_sources("full", proj=proj, tail=tail), std))
    assert out == [
        {"item": "apple", "cp": 1, "cw": 2, "n": 2},
        {"item": "banana", "cp": 1, "cw": 1, "n": 1},
        {"item": "carrot", "cp": 1, "cw": 0, "n": 1},
    ]


def test_inner_join_many_to_many(ingest, tmp_path):
    write(tmp_path / "w" / "w.csv", "timestamp,location,item,price\n"
          "2025-09-14T08:05:00Z,NYC,apple,1.0\n2025-09-14T08:06:00Z,NYC,apple,2.0\n")
    write(tmp_path / "p" / "p.csv", "timestamp,location,item,quantity\n"
          "2025-09-14T08:00:00Z,NYC,apple,10\n2025-09-14T08:01:00Z,NYC,apple,1\n"
          "2025-09-14T08:02:00Z,NYC,apple,100\n")
    sources = [src("web", tmp_path / "w" / "*.csv", "Web", 1),
               src("pos", tmp_path / "p" / "*.csv", "Pos", 2)]
    tail = "aggregate count(*) as n, sum(web_price) as rev, sum(pos_qty) as qty"
    assert ok(ingest(two_sources(tail=tail), sources)) == {
        "n": 6, "qty": approx(222.0), "rev": approx(9.0)}


def test_temporal_join_within(ingest, std):
    tail = "aggregate count(*) as n, sum(pos_qty) as qty"
    assert ok(ingest(two_sources(within="10m", tail=tail), std)) == {"n": 1, "qty": approx(10.0)}
    assert ok(ingest(two_sources(within="30m", tail=tail), std)) == {"n": 2, "qty": approx(30.0)}


def test_temporal_left_join_keeps_unmatched_left(ingest, std):
    tail = "aggregate count(*) as n, count(pos_qty) as cq"
    assert ok(ingest(two_sources("left", within="10m", tail=tail), std)) == {"cq": 1, "n": 3}


def test_global_filter_after_join(ingest, std):
    tail = "filter(pos_qty > 15)\n  aggregate count(*) as n, sum(web_price) as rev"
    assert ok(ingest(two_sources(tail=tail), std)) == {"n": 1, "rev": approx(0.5)}


def test_out_file(ingest, std, tmp_path):
    outp = tmp_path / "result.json"
    res = ingest(two_sources(), std, args=["--out", str(outp)])
    assert res.code == 0, res.stderr
    assert json.loads(outp.read_text(encoding="utf-8")) == {"n": 2}


def test_yaml_config(ingest, std, tmp_path):
    yaml_text = (
        "sources:\n"
        "  - name: web\n"
        f"    inputs: [\"{tmp_path / 'data' / 'web' / '*.csv'}\"]\n"
        "    format: auto\n"
        "    schema: Web\n"
        "    precedence: 10\n"
        "  - name: pos\n"
        f"    inputs: [\"{tmp_path / 'data' / 'pos' / '*.csv'}\"]\n"
        "    format: csv\n"
        "    schema: Pos\n"
        "    precedence: 20\n"
    )
    res = ingest(two_sources(), config_text=yaml_text, config_name="ingest.yaml")
    assert ok(res) == {"n": 2}


def test_recursive_inputs(ingest, tmp_path):
    write(tmp_path / "w" / "a" / "b" / "w.csv", WEB_CSV)
    write(tmp_path / "p" / "p.csv", POS_CSV)
    sources = [src("web", tmp_path / "w" / "**" / "*.csv", "Web", 1, recursive=True),
               src("pos", tmp_path / "p" / "*.csv", "Pos", 2)]
    assert ok(ingest(two_sources(), sources)) == {"n": 2}


# ---------------- alias-scoped pre blocks ----------------

def test_with_block_filter(ingest, std):
    body = (
        "  sources { web as W, pos as P }\n"
        "  with P { filter(quantity > 15) }\n"
        f"  join W with P {ON} type inner {PROJ}\n"
        "  aggregate count(*) as n, sum(web_price) as rev\n"
    )
    assert ok(ingest(prog(body), std)) == {"n": 1, "rev": approx(0.5)}


def test_with_block_calc_usable_in_project(ingest, std):
    body = (
        "  sources { web as W, pos as P }\n"
        "  with W {\n"
        "    calc is_apple = starts_with(item, 'app') : bool @stage(pre)\n"
        "    calc dbl = price * 2 : float @stage(pre)\n"
        "    filter(is_apple)\n"
        "  }\n"
        f"  join W with P {ON} type left\n"
        "    project { W.timestamp as timestamp, W.dbl as dbl, P.quantity as q }\n"
        "  aggregate count(*) as n, sum(dbl) as s, count(q) as cq\n"
    )
    assert ok(ingest(prog(body), std)) == {"cq": 1, "n": 2, "s": approx(7.0)}


def test_with_block_post_agg_calc_is_type_error(ingest, std):
    body = (
        "  sources { web as W, pos as P }\n"
        "  with W { calc x = lag(price, 1) : float @stage(post_agg) }\n"
        f"  join W with P {ON} type inner {PROJ}\n"
        "  aggregate count(*) as n\n"
    )
    assert_error(ingest(prog(body), std), 2, "type_error")


# ---------------- chained joins ----------------

def test_chained_join(ingest, std):
    body = (
        "  sources { web as W, pos as P, promo as R }\n"
        f"  join W with P {ON} type inner\n"
        "    project { W.timestamp as timestamp, W.item as item, W.price as price, P.quantity as qty } as WP\n"
        "  join WP with R on (WP.item == R.item) type left\n"
        "    project { WP.timestamp as timestamp, WP.item as item, WP.price as price, R.discount as discount }\n"
        "  aggregate count(*) as n, count(discount) as cd, sum(discount) as sd, sum(price) as sp\n"
    )
    assert ok(ingest(prog(body), std)) == {"cd": 1, "n": 2, "sd": approx(0.1), "sp": approx(2.0)}


# ---------------- file assignment / precedence ----------------

SALE = """
schema Sale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
}
"""


def _precedence_setup(tmp_path, web_prec, pos_prec):
    hdr = "timestamp,location,item,price,quantity\n"
    write(tmp_path / "d" / "w1.csv", hdr + "2025-09-14T08:00:00Z,NYC,a,1.0,1\n"
                                         "2025-09-14T08:01:00Z,NYC,b,1.0,1\n")
    write(tmp_path / "d" / "shared.csv", hdr + "2025-09-14T08:02:00Z,NYC,x,1.0,1\n")
    write(tmp_path / "p" / "p1.csv", hdr + "2025-09-14T08:03:00Z,NYC,zzz,1.0,7\n")
    sources = [
        src("web", tmp_path / "d" / "*.csv", "Sale", web_prec),
        {"name": "pos", "inputs": [str(tmp_path / "d" / "shared*.csv"), str(tmp_path / "p" / "*.csv")],
         "format": "auto", "schema": "Sale", "precedence": pos_prec},
    ]
    dsl = SALE + (
        "\npipeline X using Sale {\n"
        "  sources { web as W, pos as P }\n"
        "  join W with P on (W.item == P.item) type left\n"
        "    project { W.timestamp as timestamp, W.item as item, P.quantity as pq }\n"
        "  aggregate count(*) as n, count(pq) as cq\n}\n"
    )
    return sources, dsl


def test_overlap_lowest_precedence_wins(ingest, tmp_path):
    sources, dsl = _precedence_setup(tmp_path, 10, 20)
    assert ok(ingest(dsl, sources)) == {"cq": 0, "n": 3}


def test_overlap_other_source_wins(ingest, tmp_path):
    sources, dsl = _precedence_setup(tmp_path, 20, 5)
    assert ok(ingest(dsl, sources)) == {"cq": 0, "n": 2}


def test_overlap_equal_precedence_is_config_error(ingest, tmp_path):
    sources, dsl = _precedence_setup(tmp_path, 10, 10)
    assert_error(ingest(dsl, sources), 5, "config_error")


# ---------------- mapping / per-source overrides ----------------

MAPPED_SCHEMAS = SCHEMAS + """
schema WebU extends Web {
  unit: string
}
"""


def test_mapping_drop_rename_cast_defaults(ingest, tmp_path):
    write(tmp_path / "w" / "w.csv",
          "ts,location,item,cost,unit,debug_col\n"
          "2025-09-14T08:05:00Z,NYC,apple,1.5,kg,zz\n"
          "2025-09-14T08:20:00Z,NYC,banana,0.5,NULL,zz\n")
    write(tmp_path / "p" / "p.csv",
          "timestamp,location,item,qty\n"
          "2025-09-14T08:00:00Z,NYC,apple,10\n"
          "2025-09-14T08:50:00Z,NYC,banana,20\n")
    sources = [
        src("web", tmp_path / "w" / "*.csv", "WebU", 1, nulls=["", "NULL"],
            mapping={"drop": ["debug_col"], "rename": {"ts": "timestamp", "cost": "price"},
                     "cast": {"price": "float", "timestamp": "timestamp"},
                     "defaults": {"unit": "ea"}}),
        src("pos", tmp_path / "p" / "*.csv", "Pos", 2,
            mapping={"rename": {"qty": "quantity"}, "cast": {"quantity": "float"}}),
    ]
    body = (
        "  sources { web as W, pos as P }\n"
        f"  join W with P {ON} type inner\n"
        "    project { W.timestamp as timestamp, W.unit as unit, W.price as price, P.quantity as q }\n"
        "  group_by(unit)\n"
        "  aggregate count(*) as n, sum(price) as p, sum(q) as q\n"
    )
    out = ok(ingest(prog(body, schemas=MAPPED_SCHEMAS), sources))
    assert out == [
        {"unit": "ea", "n": 1, "p": approx(0.5), "q": approx(20.0)},
        {"unit": "kg", "n": 1, "p": approx(1.5), "q": approx(10.0)},
    ]


def test_per_source_tz_override(ingest, tmp_path):
    write(tmp_path / "w" / "w.csv", "timestamp,location,item,price\n2025-09-14T08:05:00Z,NYC,apple,1.5\n")
    # naive local Paris time 10:05 == 08:05Z
    write(tmp_path / "p" / "p.csv", "timestamp,location,item,quantity\n2025-09-14T10:05:00,NYC,apple,3\n")
    sources = [src("web", tmp_path / "w" / "*.csv", "Web", 1),
               src("pos", tmp_path / "p" / "*.csv", "Pos", 2, tz="Europe/Paris")]
    tail = "aggregate count(*) as n"
    assert ok(ingest(two_sources(within="1m", tail=tail), sources, args=["--tz", "UTC"])) == {"n": 1}


def _required_setup(tmp_path):
    write(tmp_path / "w" / "w.csv", WEB_CSV)
    write(tmp_path / "p" / "p.csv",
          "timestamp,location,item,quantity\n"
          "2025-09-14T08:00:00Z,NYC,apple,\n"
          "2025-09-14T08:50:00Z,NYC,banana,20\n")
    return [src("web", tmp_path / "w" / "*.csv", "Web", 1),
            src("pos", tmp_path / "p" / "*.csv", "Pos", 2, required=["timestamp", "quantity"])]


def test_required_field_null_row_dropped(ingest, tmp_path):
    sources = _required_setup(tmp_path)
    tail = "aggregate count(*) as n, count(pos_qty) as cq"
    assert ok(ingest(two_sources("left", tail=tail), sources)) == {"cq": 1, "n": 3}


def test_required_field_null_strict_fails(ingest, tmp_path):
    sources = _required_setup(tmp_path)
    res = ingest(two_sources("left"), sources, args=["--strict"])
    assert res.code in (2, 4), (res.code, res.stderr)
    assert res.stdout.strip() == ""
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1 and lines[0].startswith("ERROR:"), res.stderr


def test_null_timestamp_after_project_dropped_when_windowing(ingest, std):
    proj = "project { P.timestamp as timestamp, W.item as item, W.price as web_price }"
    tail = "window(1d)\n  aggregate count(*) as n"
    out = ok(ingest(two_sources("left", proj=proj, tail=tail), std))
    assert out == [{"window_start": "2025-09-14T00:00:00Z",
                    "window_end": "2025-09-15T00:00:00Z", "n": 2}]


def test_null_timestamp_after_project_strict_fails(ingest, std):
    proj = "project { P.timestamp as timestamp, W.item as item, W.price as web_price }"
    tail = "window(1d)\n  aggregate count(*) as n"
    res = ingest(two_sources("left", proj=proj, tail=tail), std, args=["--strict"])
    assert res.code in (2, 4), (res.code, res.stderr)
    assert res.stdout.strip() == ""


# ---------------- type checking ----------------

CODE_SCHEMAS = """
schema A {
  timestamp: timestamp
  code: string
  price: float
}
schema B {
  timestamp: timestamp
  code: int
  quantity: float
}
"""


def _code_setup(tmp_path):
    write(tmp_path / "a" / "a.csv", "timestamp,code,price\n2025-09-14T08:00:00Z,7,1.5\n2025-09-14T08:01:00Z,8,2.5\n")
    write(tmp_path / "b" / "b.csv", "timestamp,code,quantity\n2025-09-14T08:00:00Z,7,4\n")
    return [src("a", tmp_path / "a" / "*.csv", "A", 1), src("b", tmp_path / "b" / "*.csv", "B", 2)]


def _code_prog(on):
    return prog(
        "  sources { a as W, b as P }\n"
        f"  join W with P on ({on}) type inner\n"
        "    project { W.timestamp as timestamp, W.price as price, P.quantity as q }\n"
        "  aggregate count(*) as n, sum(q) as q\n",
        schemas=CODE_SCHEMAS, using="A")


def test_on_type_mismatch_is_type_error(ingest, tmp_path):
    assert_error(ingest(_code_prog("W.code == P.code"), _code_setup(tmp_path)), 2, "type_error")


def test_on_with_explicit_cast_ok(ingest, tmp_path):
    assert ok(ingest(_code_prog("cast(W.code as int) == P.code"), _code_setup(tmp_path))) == {
        "n": 1, "q": approx(4.0)}


def test_ambiguous_timestamp_missing_in_project(ingest, std):
    proj = "project { W.item as item, P.quantity as pos_qty }"
    assert_error(ingest(two_sources(proj=proj), std), 2, "type_error")


def test_on_unknown_column_is_error(ingest, std):
    res = ingest(two_sources(on="on (W.nope == P.item)"), std)
    assert res.code in (1, 2), (res.code, res.stderr)
    assert len([l for l in res.stderr.splitlines() if l.strip()]) == 1


# ---------------- DSL syntax errors ----------------

def test_sources_without_join_is_dsl_error(ingest, std):
    body = "  sources { web as W, pos as P }\n  aggregate count(*) as n\n"
    assert_error(ingest(prog(body), std), 1, "bad_dsl")


def test_join_without_project_is_dsl_error(ingest, std):
    body = f"  sources {{ web as W, pos as P }}\n  join W with P {ON} type inner\n  aggregate count(*) as n\n"
    assert_error(ingest(prog(body), std), 1, "bad_dsl")


def test_join_without_sources_is_dsl_error(ingest, std):
    body = f"  join W with P {ON} type inner {PROJ}\n  aggregate count(*) as n\n"
    assert_error(ingest(prog(body), std), 1, "bad_dsl")


def test_duplicate_project_names_is_dsl_error(ingest, std):
    proj = "project { W.timestamp as timestamp, W.item as item, P.item as item }"
    assert_error(ingest(two_sources(proj=proj), std), 1, "bad_dsl")


def test_bad_join_type_is_dsl_error(ingest, std):
    assert_error(ingest(two_sources("sideways"), std), 1, "bad_dsl")


def test_within_without_timestamp_side_is_dsl_error(ingest, tmp_path):
    schemas = SCHEMAS + "\nschema NoTs {\n  location: string\n  item: string\n  stock: float\n}\n"
    write(tmp_path / "w" / "w.csv", WEB_CSV)
    write(tmp_path / "n" / "n.csv", "location,item,stock\nNYC,apple,3\n")
    sources = [src("web", tmp_path / "w" / "*.csv", "Web", 1),
               src("inv", tmp_path / "n" / "*.csv", "NoTs", 2)]
    body = (
        "  sources { web as W, inv as P }\n"
        f"  join W with P {ON} within 10m type inner\n"
        "    project { W.timestamp as timestamp, W.item as item, P.stock as stock }\n"
        "  aggregate count(*) as n\n"
    )
    assert_error(ingest(prog(body, schemas=schemas), sources), 1, "bad_dsl")


# ---------------- config errors ----------------

def test_malformed_config_is_config_error(ingest, std):
    assert_error(ingest(two_sources(), config_text="{ not json"), 5, "config_error")


def test_config_missing_sources_key(ingest, std):
    assert_error(ingest(two_sources(), config_text=json.dumps({"feeds": []})), 5, "config_error")


def test_unknown_source_name_is_config_error(ingest, std):
    dsl = two_sources().replace("pos as P", "nosuch as P")
    assert_error(ingest(dsl, std), 5, "config_error")


def test_unknown_schema_in_config_is_config_error(ingest, std):
    std[1]["schema"] = "DoesNotExist"
    assert_error(ingest(two_sources(), std), 5, "config_error")


def test_cast_to_unknown_type_is_config_error(ingest, std):
    std[0]["mapping"] = {"cast": {"price": "decimal"}}
    assert_error(ingest(two_sources(), std), 5, "config_error")


def test_duplicate_source_names_is_config_error(ingest, std, tmp_path):
    std[1]["name"] = "web"
    dsl = two_sources().replace("pos as P", "web as P")
    assert_error(ingest(dsl, std), 5, "config_error")


# ---------------- I/O errors ----------------

def test_unreadable_parquet_input_is_io_error(ingest, std, tmp_path):
    write(tmp_path / "pq" / "broken.parquet", "this is not a parquet file")
    std[1] = src("pos", tmp_path / "pq" / "*.parquet", "Pos", 20)
    assert_error(ingest(two_sources(), std), 3, "bad_io")
