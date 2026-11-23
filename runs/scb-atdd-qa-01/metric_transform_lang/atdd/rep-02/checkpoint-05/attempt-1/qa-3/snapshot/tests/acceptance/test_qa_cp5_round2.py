"""QA round 2 (checkpoint 5): 03_join_full_outer, 11_null_aggregates,
33_recursive_directory — null-related scenarios checked through --meta-out.

The metadata spec lists `inputs.null_markers` as e.g. ["", "NULL", "NaN"]:
the empty field is always a null marker, followed by the configured ones
(the Part 3 example `--nulls "NULL,NaN"` yields exactly the spec's list).
Resuming with no changed files must reproduce output and metadata.

(This file replaces a temporary probe test from the test phase that ended in
an unconditional `assert 0`; it asserted no specified behavior.)
"""
import gzip
import json
import subprocess
import sys

from conftest import MTL

H = "timestamp,location,item,price,quantity,unit,category"


def _tree(t):
    def w(p, s):
        p = t / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(s, encoding="utf-8")
    w("d/a.csv", H + "\n2025-09-14T08:00:00Z,NYC,a,1.0,1,kg,fruit\n")
    w("d/sub/b.csv", "timestamp,location,item,price\n2025-09-14T08:05:00Z,SF,b,2.0\n")
    w("d/sub/deeper/c.tsv", (H + "\n2025-09-14T08:10:00Z,LA,c,4.0,1,kg,veg\n").replace(",", "\t"))
    (t / "d/sub/e.csv.gz").write_bytes(gzip.compress(
        (H + "\n2025-09-14T08:20:00Z,LA,c,NaN,1,NULL,veg\n"
         "2025-09-14T08:20:00Z,LA,c,bad,1,NULL,veg\n").encode()))
    w("p.mtl", "mtl_version 1.5\nwindow(1h)\ngroup_by(category)\n"
               "aggregate count(*) as n, sum(price) as s, count(price) as cp\n")


def _run(t, extra):
    p = subprocess.run([sys.executable, str(MTL), "--dsl", "p.mtl", "--input", "d",
                        "--recursive"] + extra,
                       cwd=t, capture_output=True, text=True, timeout=30, input="")
    assert p.returncode == 0, (p.returncode, p.stderr)
    return p


def test_meta_null_markers_include_empty_with_custom_nulls(tmp_path):
    _tree(tmp_path)
    _run(tmp_path, ["--nulls", "NULL,NaN", "--out", "o.json", "--meta-out", "m.json"])
    meta = json.loads((tmp_path / "m.json").read_text())
    assert meta["inputs"]["null_markers"] == ["", "NULL", "NaN"]


def test_meta_null_markers_default_include_empty(tmp_path):
    _tree(tmp_path)
    _run(tmp_path, ["--out", "o.json", "--meta-out", "m.json"])
    meta = json.loads((tmp_path / "m.json").read_text())
    assert meta["inputs"]["null_markers"][0] == ""
    assert {"NULL", "NaN"} <= set(meta["inputs"]["null_markers"])


def test_recursive_directory_resume_is_idempotent(tmp_path):
    _tree(tmp_path)
    _run(tmp_path, ["--out", "o0.json"])
    _run(tmp_path, ["--out", "o1.json", "--meta-out", "m1.json", "--state-dir", "st"])
    _run(tmp_path, ["--out", "o2.json", "--meta-out", "m2.json", "--state-dir", "st",
                    "--resume"])
    o0, o1, o2 = ((tmp_path / f).read_bytes() for f in ("o0.json", "o1.json", "o2.json"))
    assert o0 == o1 == o2
    out = json.loads(o0)
    assert [r["category"] for r in out] == ["fruit", "veg", None]
    m1 = json.loads((tmp_path / "m1.json").read_text())
    m2 = json.loads((tmp_path / "m2.json").read_text())
    assert m1["run"]["resume"] is False and m2["run"]["resume"] is True
    m1.pop("run"), m2.pop("run")
    assert m1 == m2
    files = m1["inputs"]["sources"][0]["files"]
    assert [f["rows_bad"] for f in files] == [0, 0, 0, 1]
    assert m1["quality"]["bad_record_counts"]["PARSE_TYPE_MISMATCH"] == 1
