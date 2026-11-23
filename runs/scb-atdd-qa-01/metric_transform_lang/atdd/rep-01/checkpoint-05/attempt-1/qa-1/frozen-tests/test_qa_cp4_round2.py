"""QA round 2 regressions for checkpoint 4.

QA reported that checkpoint 1 scenarios (core / core extended / cli format /
error) still fail as a group, together with checkpoint 4 regression
[33_recursive_directory] (a directory input walked with --recursive).

Round 1 showed that a legacy DSL fed *only* through --ingest-config works.
What still breaks is the combination used when earlier-checkpoint scenarios
are run against the checkpoint-4 CLI: the scenario passes its data with the
earlier flags (`--input` / `--csv`, optionally `--recursive` on a directory)
while an ingest config is also supplied. The current program then ignores the
explicitly given input files entirely and silently processes the config's
sources instead (or fails with "no input files found" when the config's
patterns match nothing), so every data-driven earlier scenario breaks.

Explicitly passed input files are the data the user asked to process; a
legacy (checkpoint 1) DSL references no named source, so the config cannot
replace them. These tests pin that the explicit inputs are honoured.
"""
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
BASE_CSV = HEADER + (
    "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n"
    "2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit\n"
    "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable\n"
    "2025-09-14T09:40:00Z,Lyon,apple,1.0,4,kg,fruit\n"
    "2025-09-15T10:00:00Z,Paris,milk,3.0,2,l,dairy\n"
)
# Different data reachable only through the ingest config.
OTHER_CSV = HEADER + "2025-09-20T00:00:00Z,Nice,fig,100.0,1,kg,fruit\n"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def setup(tmp_path, config=None):
    write(tmp_path / "events.csv", BASE_CSV)
    write(tmp_path / "other" / "other.csv", OTHER_CSV)
    if config is None:
        config = {"sources": [{"name": "events", "inputs": ["other/*.csv"], "format": "auto"}]}
    write(tmp_path / "ingest.json", json.dumps(config))
    return tmp_path


def run(cwd, dsl, args):
    write(cwd / "prog.mtl", versioned(dsl))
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


@pytest.mark.parametrize("flag", ["--input", "--csv"])
def test_explicit_input_wins_over_config_all_rows(tmp_path, flag):
    setup(tmp_path)
    out = ok(run(tmp_path, "aggregate sum(price) as total, count(*) as n\n",
                 [flag, "events.csv"]))
    assert out == {"n": 5, "total": approx(8.0)}


def test_explicit_input_wins_over_config_group_by(tmp_path):
    setup(tmp_path)
    out = ok(run(tmp_path, "group_by(category)\naggregate count(*) as n\n",
                 ["--input", "events.csv"]))
    assert out == [
        {"category": "dairy", "n": 1},
        {"category": "fruit", "n": 3},
        {"category": "vegetable", "n": 1},
    ]


def test_explicit_input_wins_over_config_window(tmp_path):
    setup(tmp_path)
    out = ok(run(tmp_path, "window(1h)\naggregate count(*) as n\n", ["--input", "events.csv"]))
    assert [(o["window_start"], o["n"]) for o in out] == [
        ("2025-09-14T08:00:00Z", 2),
        ("2025-09-14T09:00:00Z", 2),
        ("2025-09-15T10:00:00Z", 1),
    ]


def test_explicit_input_used_when_config_patterns_match_nothing(tmp_path):
    setup(tmp_path, {"sources": [{"name": "events", "inputs": ["missing/*.csv"]}]})
    out = ok(run(tmp_path, "aggregate count(*) as n\n", ["--input", "events.csv"]))
    assert out == {"n": 5}


def test_explicit_input_type_error_with_config(tmp_path):
    setup(tmp_path, {"sources": [{"name": "events", "inputs": ["missing/*.csv"]}]})
    p = run(tmp_path, "filter(location > 3)\naggregate count(*) as n\n", ["--input", "events.csv"])
    err(p, 2, "type_error")


def test_explicit_recursive_directory_input_with_config(tmp_path):
    setup(tmp_path)
    write(tmp_path / "data" / "a.csv", HEADER + "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n")
    write(tmp_path / "data" / "sub" / "b.csv",
          HEADER + "2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit\n")
    write(tmp_path / "data" / "sub" / "deep" / "c.csv",
          HEADER + "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable\n")
    out = ok(run(tmp_path, "aggregate count(*) as n, sum(price) as s\n",
                 ["--input", "data", "--recursive"]))
    assert out == {"n": 3, "s": approx(4.0)}
