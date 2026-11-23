"""QA round 1 regressions for checkpoint 4 (ingest config + joins).

QA reported:
  * checkpoint 1 scenarios (core / cli format / error) failing as a group:
    the checkpoint-4 CLI makes `--ingest-config` the way inputs are supplied,
    so a checkpoint-1 style DSL (bare statements, no schema/pipeline block)
    must keep working when its data comes from an ingest config (the single
    configured source is the input, types inferred as in checkpoint 1).
  * checkpoint 4 [05_join_full_outer]: rows of a full outer join whose working
    `timestamp` is null after `project` are bad rows (spec "Missing
    timestamps") -- dropped in non-strict mode, fatal in strict mode -- even
    when no window() is used.
  * checkpoint 4 regression [33_recursive_directory]: the global CLI
    `--recursive` flag still applies to config sources that do not override
    `recursive` themselves (per-source settings override the CLI; absent ones
    fall back to it).
"""
import json
import re
import subprocess
import sys

from _mtl_version import versioned
from pathlib import Path

import pytest

import test_ingest_joins as J

approx = pytest.approx

ROOT = Path(__file__).resolve().parents[2]
MTL = ROOT / "mtl.py"

BASE_CSV = """timestamp,location,item,price,quantity,unit,category
2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit
2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit
2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable
2025-09-14T09:40:00Z,Lyon,apple,1.0,4,kg,fruit
2025-09-15T10:00:00Z,Paris,milk,3.0,2,l,dairy
"""


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def run(cwd, dsl, config, args=()):
    write(cwd / "prog.mtl", versioned(dsl))
    write(cwd / "ingest.json", json.dumps(config))
    cmd = [sys.executable, str(MTL), "--dsl", "prog.mtl", "--ingest-config", "ingest.json"]
    cmd += [str(a) for a in args]
    return subprocess.run(cmd, cwd=str(cwd), input="", capture_output=True, text=True,
                          timeout=45)


def ok(p):
    assert p.returncode == 0, f"exit {p.returncode}, stderr={p.stderr!r}"
    return json.loads(p.stdout)


def err(p, code, kind):
    assert p.returncode == code, f"expected {code}, got {p.returncode}; stderr={p.stderr!r}"
    lines = [l for l in p.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, p.stderr
    assert re.match(rf"^ERROR:{kind}:", lines[0]), lines[0]


def legacy_cfg(path="events.csv", **kw):
    src = {"name": "events", "inputs": [path], "format": "auto"}
    src.update(kw)
    return {"sources": [src]}


# ---------------- checkpoint 1 DSL fed through --ingest-config ----------------

@pytest.fixture
def legacy(tmp_path):
    write(tmp_path / "events.csv", BASE_CSV)
    return tmp_path


def test_cp1_all_rows_aggregates_via_ingest_config(legacy):
    out = ok(run(legacy, "aggregate sum(price) as total, count(*) as n, median(quantity) as mq\n",
                 legacy_cfg()))
    assert out == {"mq": approx(5.0), "n": 5, "total": approx(8.0)}


def test_cp1_group_by_via_ingest_config(legacy):
    dsl = "group_by(category)\naggregate count(*) as n, sum(price) as s\n"
    out = ok(run(legacy, dsl, legacy_cfg()))
    assert out == [
        {"category": "dairy", "n": 1, "s": approx(3.0)},
        {"category": "fruit", "n": 3, "s": approx(3.0)},
        {"category": "vegetable", "n": 1, "s": approx(2.0)},
    ]


def test_cp1_window_and_filter_via_ingest_config(legacy):
    dsl = "filter(location == 'Paris')\nwindow(1h)\naggregate count(*) as n\n"
    out = ok(run(legacy, dsl, legacy_cfg()))
    assert [(o["window_start"], o["n"]) for o in out] == [
        ("2025-09-14T08:00:00Z", 1),
        ("2025-09-14T09:00:00Z", 1),
        ("2025-09-15T10:00:00Z", 1),
    ]


def test_cp1_custom_timezone_via_ingest_config(tmp_path):
    write(tmp_path / "events.csv",
          "timestamp,location,item,price,quantity,unit,category\n"
          "2025-09-14 08:05:00,Paris,apple,1.5,10,kg,fruit\n"
          "2025-09-14 09:10:00,Paris,carrot,2.0,5,kg,vegetable\n")
    out = ok(run(tmp_path, "window(1h)\naggregate count(*) as n\n", legacy_cfg(),
                 ["--tz", "Europe/Paris"]))
    assert [o["window_start"] for o in out] == ["2025-09-14T06:00:00Z", "2025-09-14T07:00:00Z"]


def test_cp1_output_file_via_ingest_config(legacy):
    p = run(legacy, "aggregate count(*) as n\n", legacy_cfg(), ["--out", "res.json"])
    assert p.returncode == 0, p.stderr
    assert json.loads((legacy / "res.json").read_text(encoding="utf-8")) == {"n": 5}


def test_cp1_type_error_via_ingest_config(legacy):
    p = run(legacy, "filter(location > 3)\naggregate count(*) as n\n", legacy_cfg())
    err(p, 2, "type_error")


def test_cp1_syntax_error_via_ingest_config(legacy):
    p = run(legacy, "filter(price > \naggregate count(*) as n\n", legacy_cfg())
    err(p, 1, "bad_dsl")


# ---------------- full outer join: null working timestamp ----------------

def _join_env(tmp_path):
    write(tmp_path / "data" / "web" / "web.csv", J.HEADER + J.WEB_ROWS)
    write(tmp_path / "data" / "pos" / "pos.csv", J.HEADER + J.POS_ROWS)
    return {"sources": [
        J.source("web", ["data/web/*.csv"], schema="WebSale", precedence=10),
        J.source("pos", ["data/pos/*.csv"], schema="BaseSale", precedence=20),
    ]}


def test_full_outer_join_without_window_drops_null_timestamp_rows(tmp_path):
    cfg = _join_env(tmp_path)
    # Full join yields 4 rows: 2 matches, unmatched web carrot, unmatched pos pear.
    # The pear row has a null W.timestamp -> bad row -> dropped.
    out = ok(run(tmp_path, J.join_dsl("full"), cfg))
    assert out == {"n": 3, "nq": 2, "nw": 3, "wp": approx(4.0), "pq": approx(10.0)}


def test_full_outer_join_group_by_without_window_drops_null_timestamp_rows(tmp_path):
    cfg = _join_env(tmp_path)
    body = "group_by(['location'])\n  aggregate count(*) as n, count(pos_qty) as nq"
    out = ok(run(tmp_path, J.join_dsl("full", body=body), cfg))
    assert out == [
        {"location": "Lyon", "n": 1, "nq": 1},
        {"location": "Paris", "n": 2, "nq": 1},
    ]


def test_full_outer_join_null_timestamp_strict_fails(tmp_path):
    cfg = _join_env(tmp_path)
    p = run(tmp_path, J.join_dsl("full"), cfg, ["--strict"])
    assert p.returncode != 0, p.stdout
    lines = [l for l in p.stderr.splitlines() if l.strip()]
    assert len(lines) == 1 and lines[0].startswith("ERROR:"), p.stderr


# ---------------- recursive directory inputs ----------------

SINGLE = J.SCHEMAS + """pipeline P using BaseSale {
  aggregate count(*) as n, sum(price) as s
}
"""


def _nested(tmp_path):
    write(tmp_path / "data" / "a.csv", J.HEADER + "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n")
    write(tmp_path / "data" / "sub" / "b.csv",
          J.HEADER + "2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit\n")
    write(tmp_path / "data" / "sub" / "deeper" / "c.csv",
          J.HEADER + "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable\n")


def test_cli_recursive_applies_to_config_directory_input(tmp_path):
    _nested(tmp_path)
    cfg = {"sources": [{"name": "events", "inputs": ["data"], "format": "auto"}]}
    out = ok(run(tmp_path, SINGLE, cfg, ["--recursive"]))
    assert out == {"n": 3, "s": approx(4.0)}


def test_directory_input_not_recursive_without_flag(tmp_path):
    _nested(tmp_path)
    cfg = {"sources": [{"name": "events", "inputs": ["data"], "format": "auto"}]}
    out = ok(run(tmp_path, SINGLE, cfg))
    assert out == {"n": 1, "s": approx(1.5)}


def test_source_recursive_false_overrides_cli_flag(tmp_path):
    _nested(tmp_path)
    cfg = {"sources": [{"name": "events", "inputs": ["data"], "format": "auto",
                        "recursive": False}]}
    out = ok(run(tmp_path, SINGLE, cfg, ["--recursive"]))
    assert out == {"n": 1, "s": approx(1.5)}


def test_cli_recursive_applies_to_joined_source_directories(tmp_path):
    write(tmp_path / "data" / "web" / "web.csv", J.HEADER + J.WEB_ROWS)
    write(tmp_path / "data" / "web" / "sub" / "more.csv",
          J.HEADER + "2025-09-14T08:10:00Z,Paris,apple,3.0,1,kg,fruit\n")
    write(tmp_path / "data" / "pos" / "pos.csv", J.HEADER + J.POS_ROWS)
    cfg = {"sources": [
        J.source("web", ["data/web"], schema="WebSale", precedence=10),
        J.source("pos", ["data/pos"], schema="BaseSale", precedence=20),
    ]}
    out = ok(run(tmp_path, J.join_dsl("inner"), cfg, ["--recursive"]))
    assert (out["n"], out["wp"]) == (3, approx(5.0))
