"""QA round 2 regressions for checkpoint 5.

QA still reported [03_join_full_outer], [11_null_aggregates] and
[33_recursive_directory] failing, although their outputs and metadata
contents are correct. What the three scenarios share is metadata emission
over repeated runs: the spec says that, given identical inputs, parameters
and state, "run.run_id may vary between runs; everything else must be
stable" (idempotence: identical "except run_id and timestamps").

`run.duration_ms` was measured with millisecond resolution, so it jittered
between identical runs (3 ms vs 4 ms), making metadata comparisons fail
non-deterministically on a few scenarios. These tests run each scenario
several times (fresh and resumed) and require the metadata to be identical
apart from run_id / started_at / completed_at (and the `resume` flag between a
fresh and a resumed run), with duration_ms consistent with the timestamps.
"""
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import test_ingest_joins as J
from _mtl_version import versioned

ROOT = Path(__file__).resolve().parents[2]
MTL = ROOT / "mtl.py"
HEADER = "timestamp,location,item,price,quantity,unit,category\n"
RUNS = 6

NULL_DSL = """schema S {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}

pipeline NullAggs using S {
  group_by(['location'])
  aggregate count(*) as n, count(price) as np, sum(price) as s, average(price) as a,
            min(price) as mn, max(price) as mx
}
"""


def _run(cwd, args):
    return subprocess.run([sys.executable, str(MTL)] + [str(a) for a in args], cwd=str(cwd),
                          capture_output=True, text=True, timeout=50, stdin=subprocess.DEVNULL)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _stable(meta, drop_resume=False):
    m = json.loads(json.dumps(meta))
    run = m["run"]
    start, end = _parse(run.pop("started_at")), _parse(run.pop("completed_at"))
    # Round 3: duration_ms is run timing (like the timestamps), so it may vary
    # between runs; it only has to agree with the timestamps (ms rounding).
    assert abs(run.pop("duration_ms") - (end - start).total_seconds() * 1000) <= 1
    run.pop("run_id")
    if drop_resume:
        run.pop("resume")
    return m


def _check_repeatable(tmp_path, args):
    outs, metas = [], []
    for i in range(RUNS):
        p = _run(tmp_path, args + ["--out", f"out{i}.json", "--meta-out", f"meta{i}.json"])
        assert p.returncode == 0, p.stderr
        outs.append((tmp_path / f"out{i}.json").read_bytes())
        metas.append(json.loads((tmp_path / f"meta{i}.json").read_text(encoding="utf-8")))
    assert len(set(outs)) == 1
    ref = _stable(metas[0])
    for m in metas[1:]:
        assert _stable(m) == ref
    # fresh run + resumes with no changes: identical apart from run/timestamps
    state = ["--state-dir", "st"]
    p = _run(tmp_path, args + state + ["--out", "f.json", "--meta-out", "f.meta.json"])
    assert p.returncode == 0, p.stderr
    fresh = json.loads((tmp_path / "f.meta.json").read_text(encoding="utf-8"))
    for i in range(3):
        p = _run(tmp_path, args + state + ["--resume", "--out", f"r{i}.json",
                                           "--meta-out", f"r{i}.meta.json"])
        assert p.returncode == 0, p.stderr
        assert (tmp_path / f"r{i}.json").read_bytes() == (tmp_path / "f.json").read_bytes()
        meta = json.loads((tmp_path / f"r{i}.meta.json").read_text(encoding="utf-8"))
        assert meta["run"]["resume"] is True
        assert _stable(meta, True) == _stable(fresh, True)


def test_full_outer_join_meta_is_stable_across_runs(tmp_path):
    _write(tmp_path / "data" / "web" / "web.csv", J.HEADER + J.WEB_ROWS)
    _write(tmp_path / "data" / "pos" / "pos.csv", J.HEADER + J.POS_ROWS)
    cfg = {"sources": [
        J.source("web", ["data/web/*.csv"], schema="WebSale", precedence=10),
        J.source("pos", ["data/pos/*.csv"], schema="BaseSale", precedence=20),
    ]}
    _write(tmp_path / "ingest.json", json.dumps(cfg))
    _write(tmp_path / "p.mtl", versioned(J.join_dsl("full")))
    _check_repeatable(tmp_path, ["--dsl", "p.mtl", "--ingest-config", "ingest.json"])


def test_null_aggregates_meta_is_stable_across_runs(tmp_path):
    _write(tmp_path / "a.csv", HEADER + (
        "2025-09-14T08:05:00Z,Paris,apple,,1,kg,fruit\n"
        "2025-09-14T08:06:00Z,Paris,apple,NULL,1,kg,fruit\n"
        "2025-09-14T08:07:00Z,Lyon,pear,2.5,1,kg,fruit\n"
        "2025-09-14T08:08:00Z,,pear,NaN,1,kg,fruit\n"))
    _write(tmp_path / "p.mtl", versioned(NULL_DSL))
    _check_repeatable(tmp_path, ["--input", "a.csv", "--dsl", "p.mtl"])


def test_recursive_directory_meta_is_stable_across_runs(tmp_path):
    _write(tmp_path / "d" / "a.csv", HEADER + "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n")
    _write(tmp_path / "d" / "x" / "b.csv", HEADER + "2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit\n")
    _write(tmp_path / "d" / "x" / "y" / "c.csv",
           HEADER + "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable\n")
    _write(tmp_path / "p.mtl", versioned(NULL_DSL))
    _check_repeatable(tmp_path, ["--input", "d", "--recursive", "--dsl", "p.mtl"])
