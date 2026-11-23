"""QA round 1 regressions for checkpoint 5 (versioning, resume, metadata).

QA reported failures in:
  * checkpoint 5 [03_join_full_outer]
  * checkpoint 5 regression [11_null_aggregates]
  * checkpoint 5 regression [33_recursive_directory]

Reproduced problems pinned here:

1. Full outer join metadata: per-file `rows_valid` / `rows_bad` describe the
   *ingestion* of each input file. An unmatched right-side row of a full
   outer join whose working timestamp is null after `project` is dropped by
   the pipeline, but it was a perfectly valid record of its source file. The
   program currently charges that dropped join row to the right source file
   (pos.csv reports rows_valid=2, rows_bad=1 although all 3 rows parsed).

2. Null markers: the empty field is always a null marker (Part 3), and the
   spec's metadata example lists `"null_markers": ["", "NULL", "NaN"]`. The
   program omits "" from `inputs.null_markers`, so the metadata of a run over
   data with empty (null) fields misreports the null set.
"""
import json
import subprocess
import sys
from pathlib import Path

import test_ingest_joins as J
from _mtl_version import versioned

ROOT = Path(__file__).resolve().parents[2]
MTL = ROOT / "mtl.py"
HEADER = "timestamp,location,item,price,quantity,unit,category\n"


def _run(cwd, args):
    return subprocess.run([sys.executable, str(MTL)] + [str(a) for a in args], cwd=str(cwd),
                          capture_output=True, text=True, timeout=50, stdin=subprocess.DEVNULL)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ---------------- full outer join metadata ----------------

def _full_outer(tmp_path):
    _write(tmp_path / "data" / "web" / "web.csv", J.HEADER + J.WEB_ROWS)
    _write(tmp_path / "data" / "pos" / "pos.csv", J.HEADER + J.POS_ROWS)
    cfg = {"sources": [
        J.source("web", ["data/web/*.csv"], schema="WebSale", precedence=10),
        J.source("pos", ["data/pos/*.csv"], schema="BaseSale", precedence=20),
    ]}
    _write(tmp_path / "ingest.json", json.dumps(cfg))
    body = "window(1h)\n  group_by(['location'])\n  aggregate count(*) as n"
    _write(tmp_path / "p.mtl", versioned(J.join_dsl("full", body=body)))
    p = _run(tmp_path, ["--dsl", "p.mtl", "--ingest-config", "ingest.json",
                        "--out", "out.json", "--meta-out", "meta.json"])
    assert p.returncode == 0, p.stderr
    return json.loads((tmp_path / "meta.json").read_text(encoding="utf-8"))


def _files_by_source(meta):
    return {s["name"]: s["files"] for s in meta["inputs"]["sources"]}


def test_full_outer_join_meta_counts_reflect_file_ingestion(tmp_path):
    meta = _full_outer(tmp_path)
    files = _files_by_source(meta)
    assert set(files) == {"web", "pos"}
    for name in ("web", "pos"):
        assert len(files[name]) == 1
        f = files[name][0]
        assert f["format"] == "csv"
        # every row of both files parses cleanly
        assert (f["rows_read"], f["rows_valid"], f["rows_bad"]) == (3, 3, 0), (name, f)


def test_full_outer_join_meta_join_entry(tmp_path):
    meta = _full_outer(tmp_path)
    joins = meta["pipeline"]["joins"]
    assert len(joins) == 1
    j = joins[0]
    assert (j["left"], j["right"], j["type"]) == ("W", "P", "full")
    assert j["on_keys"] == ["W.item==P.item", "W.location==P.location"]
    # file rows were all valid: per-file bad counts are zero
    assert sum(f["rows_bad"] for fs in _files_by_source(meta).values() for f in fs) == 0


# ---------------- null markers in metadata ----------------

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
  aggregate count(*) as n, count(price) as np, sum(price) as s, average(price) as a
}
"""


def test_null_aggregates_meta_lists_empty_string_null_marker(tmp_path):
    _write(tmp_path / "a.csv", HEADER + (
        "2025-09-14T08:05:00Z,Paris,apple,,1,kg,fruit\n"
        "2025-09-14T08:06:00Z,Paris,apple,NULL,1,kg,fruit\n"))
    _write(tmp_path / "p.mtl", versioned(NULL_DSL))
    p = _run(tmp_path, ["--input", "a.csv", "--dsl", "p.mtl", "--meta-out", "meta.json"])
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == {"a": None, "n": 2, "np": 0, "s": None}
    meta = json.loads((tmp_path / "meta.json").read_text(encoding="utf-8"))
    markers = meta["inputs"]["null_markers"]
    assert "" in markers
    assert {"NULL", "NaN"} <= set(markers)
    assert markers == sorted(markers)


def test_recursive_directory_meta_lists_empty_string_null_marker(tmp_path):
    _write(tmp_path / "d" / "a.csv", HEADER + "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n")
    _write(tmp_path / "d" / "sub" / "b.csv", HEADER + "2025-09-14T08:20:00Z,Lyon,banana,,20,kg,fruit\n")
    _write(tmp_path / "p.mtl", versioned(NULL_DSL))
    p = _run(tmp_path, ["--input", "d", "--recursive", "--dsl", "p.mtl", "--meta-out", "meta.json"])
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["n"] == 2
    meta = json.loads((tmp_path / "meta.json").read_text(encoding="utf-8"))
    paths = [f["path"] for s in meta["inputs"]["sources"] for f in s["files"]]
    assert len(paths) == 2 and paths == sorted(paths)
    assert "" in meta["inputs"]["null_markers"]
