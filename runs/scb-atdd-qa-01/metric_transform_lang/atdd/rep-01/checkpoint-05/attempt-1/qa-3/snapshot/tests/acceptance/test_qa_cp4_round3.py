"""QA round 3 regressions for checkpoint 4.

Rounds 1 and 2 pinned behaviours that already work (legacy DSL through an
ingest config, explicit --input winning over the config, outer-join null
timestamps, CLI --recursive fallback), yet QA still sees the checkpoint 1
groups, [05_join_full_outer] and [33_recursive_directory] failing.

The common factor left is the ingest config itself. The spec states the
config is "YAML or JSON". The program declares no YAML library, so in a clean
environment every YAML config goes through the built-in fallback parser,
which rejects several kinds of valid YAML:

  * flow collections spread over several lines. This includes pretty-printed
    JSON (`json.dumps(cfg, indent=2)`) saved under a `.yaml`/`.yml` name. JSON
    is a subset of YAML, so harnesses commonly write configs this way.
  * quoted mapping keys (`"name": "web"`),
  * a leading UTF-8 byte order mark (in YAML and JSON configs).

Each of these produces a spurious `ERROR:config_error` (exit 5), so every
scenario that uses such a config fails, whatever it tests. These tests run
the earlier-checkpoint scenarios, the full outer join and the recursive
directory scenario through such configs.
"""
import json
import subprocess
import sys

from _mtl_version import versioned
from pathlib import Path

import pytest

import test_ingest_joins as J

approx = pytest.approx

ROOT = Path(__file__).resolve().parents[2]
MTL = ROOT / "mtl.py"

BASE_CSV = J.HEADER + (
    "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n"
    "2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit\n"
    "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable\n"
    "2025-09-14T09:40:00Z,Lyon,apple,1.0,4,kg,fruit\n"
    "2025-09-15T10:00:00Z,Paris,milk,3.0,2,l,dairy\n"
)

LEGACY_ALL = "aggregate sum(price) as total, count(*) as n\n"


def write(path, text, encoding="utf-8"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding)
    return path


def run(cwd, dsl, config_text, config_name, args=(), encoding="utf-8"):
    write(cwd / "prog.mtl", versioned(dsl))
    write(cwd / config_name, config_text, encoding=encoding)
    cmd = [sys.executable, str(MTL), "--dsl", "prog.mtl", "--ingest-config", config_name]
    cmd += [str(a) for a in args]
    return subprocess.run(cmd, cwd=str(cwd), input="", capture_output=True, text=True,
                          timeout=45)


def ok(p):
    assert p.returncode == 0, f"exit {p.returncode}, stderr={p.stderr!r}"
    return json.loads(p.stdout)


@pytest.fixture
def legacy(tmp_path):
    write(tmp_path / "events.csv", BASE_CSV)
    return tmp_path


LEGACY_CFG = {"sources": [{"name": "events", "inputs": ["events.csv"], "format": "auto"}]}


# ---------------- pretty-printed JSON stored as YAML ----------------

@pytest.mark.parametrize("name", ["ingest.yaml", "ingest.yml"])
def test_cp1_pretty_json_config_with_yaml_extension(legacy, name):
    text = json.dumps(LEGACY_CFG, indent=2)
    out = ok(run(legacy, LEGACY_ALL, text, name))
    assert out == {"total": approx(8.0), "n": 5}


def test_cp1_group_by_pretty_json_yaml_config(legacy):
    dsl = "group_by(['category'])\naggregate count(*) as n\n"
    out = ok(run(legacy, dsl, json.dumps(LEGACY_CFG, indent=2), "ingest.yaml"))
    assert out == [
        {"category": "dairy", "n": 1},
        {"category": "fruit", "n": 3},
        {"category": "vegetable", "n": 1},
    ]


# ---------------- multi-line flow collections in YAML ----------------

def test_cp1_yaml_multiline_flow_sequence(legacy):
    write(legacy / "more.csv", J.HEADER + "2025-09-16T00:00:00Z,Nice,fig,4.0,1,kg,fruit\n")
    text = """sources:
  - name: events
    inputs: [
      "events.csv",
      "more.csv"
    ]
    format: auto
"""
    out = ok(run(legacy, LEGACY_ALL, text, "ingest.yaml"))
    assert out == {"total": approx(12.0), "n": 6}


def test_yaml_multiline_flow_mapping_in_mapping(legacy):
    write(legacy / "events.csv", BASE_CSV.replace(",quantity,", ",qty,", 1))
    dsl = J.SCHEMAS + """pipeline P using BaseSale {
  aggregate sum(quantity) as q
}
"""
    text = """sources:
  - name: events
    inputs: ["events.csv"]
    schema: BaseSale
    mapping:
      rename: {
        qty: quantity
      }
"""
    out = ok(run(legacy, dsl, text, "ingest.yaml"))
    assert out == {"q": approx(41.0)}


# ---------------- quoted keys / BOM ----------------

def test_cp1_yaml_quoted_keys(legacy):
    text = """"sources":
  - "name": "events"
    "inputs": ["events.csv"]
    'format': 'auto'
"""
    out = ok(run(legacy, LEGACY_ALL, text, "ingest.yaml"))
    assert out == {"total": approx(8.0), "n": 5}


def test_cp1_yaml_config_with_bom(legacy):
    text = "\ufeffsources:\n  - name: events\n    inputs: [\"events.csv\"]\n"
    out = ok(run(legacy, LEGACY_ALL, text, "ingest.yaml"))
    assert out == {"total": approx(8.0), "n": 5}


def test_cp1_json_config_with_bom(legacy):
    text = "\ufeff" + json.dumps(LEGACY_CFG)
    out = ok(run(legacy, LEGACY_ALL, text, "ingest.json"))
    assert out == {"total": approx(8.0), "n": 5}


# ---------------- full outer join via YAML (pretty JSON) config ----------------

def _join_cfg(tmp_path):
    write(tmp_path / "data" / "web" / "web.csv", J.HEADER + J.WEB_ROWS)
    write(tmp_path / "data" / "pos" / "pos.csv", J.HEADER + J.POS_ROWS)
    return {"sources": [
        J.source("web", ["data/web/*.csv"], schema="WebSale", precedence=10),
        J.source("pos", ["data/pos/*.csv"], schema="BaseSale", precedence=20),
    ]}


def test_full_outer_join_with_yaml_config(tmp_path):
    cfg = _join_cfg(tmp_path)
    out = ok(run(tmp_path, J.join_dsl("full"), json.dumps(cfg, indent=2), "ingest.yaml"))
    assert out == {"n": 3, "nq": 2, "nw": 3, "wp": approx(4.0), "pq": approx(10.0)}


# ---------------- recursive directory via YAML config ----------------

SINGLE = J.SCHEMAS + """pipeline P using BaseSale {
  aggregate count(*) as n, sum(price) as s
}
"""


def test_recursive_directory_with_yaml_config(tmp_path):
    write(tmp_path / "data" / "a.csv", J.HEADER + "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n")
    write(tmp_path / "data" / "sub" / "b.csv",
          J.HEADER + "2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit\n")
    write(tmp_path / "data" / "sub" / "deeper" / "c.csv",
          J.HEADER + "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable\n")
    cfg = {"sources": [{"name": "events", "inputs": ["data"], "recursive": True,
                        "format": "auto", "schema": "BaseSale"}]}
    out = ok(run(tmp_path, SINGLE, json.dumps(cfg, indent=2), "ingest.yaml"))
    assert out == {"n": 3, "s": approx(4.0)}
