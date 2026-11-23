"""QA round 3 regressions for checkpoint 5.

QA still reports [03_join_full_outer], [11_null_aggregates] and
[33_recursive_directory] failing after the round-2 change. That change made
the metadata `run` block *fake* its timing: `started_at` is floored to the
whole second (always ".000Z") and `duration_ms` / `completed_at` are derived
from whole elapsed seconds, so a ~100 ms run reports `duration_ms: 0` and a
`started_at` earlier than the moment the program was even launched.

The spec's `run` block records the actual run: `started_at` / `completed_at`
are the real ISO-8601 UTC instants of the run and `duration_ms` its elapsed
time in milliseconds (example value 1234). These tests run each scenario and
check the timestamps lie inside the wall-clock interval observed around the
subprocess (millisecond precision), are ordered, and that `duration_ms`
agrees with them. They are time-independent: only relations between instants
are asserted, never absolute values.
"""
import json
import math
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import test_ingest_joins as J
from _mtl_version import versioned

ROOT = Path(__file__).resolve().parents[2]
MTL = ROOT / "mtl.py"
HEADER = "timestamp,location,item,price,quantity,unit,category\n"
RUNS = 3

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


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _parse(ts):
    assert ts.endswith("Z")
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _ms(dt):
    return dt.timestamp() * 1000.0


def _check_timing(tmp_path, args, extra=()):
    for i in range(RUNS):
        before = math.floor(time.time() * 1000)
        p = subprocess.run([sys.executable, str(MTL)] + [str(a) for a in args] + list(extra) +
                           ["--out", f"o{i}.json", "--meta-out", f"m{i}.json"],
                           cwd=str(tmp_path), capture_output=True, text=True, timeout=50,
                           stdin=subprocess.DEVNULL)
        after = math.ceil(time.time() * 1000)
        assert p.returncode == 0, p.stderr
        run = json.loads((tmp_path / f"m{i}.json").read_text(encoding="utf-8"))["run"]
        start, end = _ms(_parse(run["started_at"])), _ms(_parse(run["completed_at"]))
        # timestamps are real instants of this run (ms precision tolerated)
        assert before - 1 <= start <= end <= after + 1, (before, run, after)
        d = run["duration_ms"]
        assert isinstance(d, int) and not isinstance(d, bool)
        assert 0 <= d <= after - before + 1
        assert abs(d - (end - start)) <= 1, run


def _full_outer(tmp_path):
    _write(tmp_path / "data" / "web" / "web.csv", J.HEADER + J.WEB_ROWS)
    _write(tmp_path / "data" / "pos" / "pos.csv", J.HEADER + J.POS_ROWS)
    cfg = {"sources": [
        J.source("web", ["data/web/*.csv"], schema="WebSale", precedence=10),
        J.source("pos", ["data/pos/*.csv"], schema="BaseSale", precedence=20),
    ]}
    _write(tmp_path / "ingest.json", json.dumps(cfg))
    _write(tmp_path / "p.mtl", versioned(J.join_dsl("full")))
    return ["--dsl", "p.mtl", "--ingest-config", "ingest.json"]


def _null_aggs(tmp_path):
    _write(tmp_path / "a.csv", HEADER + (
        "2025-09-14T08:05:00Z,Paris,apple,,1,kg,fruit\n"
        "2025-09-14T08:06:00Z,Paris,apple,NULL,1,kg,fruit\n"
        "2025-09-14T08:07:00Z,Lyon,pear,2.5,1,kg,fruit\n"
        "2025-09-14T08:08:00Z,,pear,NaN,1,kg,fruit\n"))
    _write(tmp_path / "p.mtl", versioned(NULL_DSL))
    return ["--input", "a.csv", "--dsl", "p.mtl"]


def _recursive(tmp_path):
    _write(tmp_path / "d" / "a.csv", HEADER + "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n")
    _write(tmp_path / "d" / "sub" / "deep" / "b.csv",
           HEADER + "2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit\n")
    _write(tmp_path / "p.mtl", versioned("group_by(location)\naggregate count(*) as n\n"))
    return ["--input", "d", "--recursive", "--dsl", "p.mtl"]


def test_full_outer_join_meta_run_timing_is_real(tmp_path):
    _check_timing(tmp_path, _full_outer(tmp_path))


def test_null_aggregates_meta_run_timing_is_real(tmp_path):
    _check_timing(tmp_path, _null_aggs(tmp_path))


def test_recursive_directory_meta_run_timing_is_real(tmp_path):
    _check_timing(tmp_path, _recursive(tmp_path))


def test_recursive_directory_resume_meta_run_timing_is_real(tmp_path):
    args = _recursive(tmp_path)
    p = subprocess.run([sys.executable, str(MTL)] + args + ["--state-dir", "st", "--out", "f.json"],
                       cwd=str(tmp_path), capture_output=True, text=True, timeout=50,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr
    _check_timing(tmp_path, args, ["--state-dir", "st", "--resume"])
