"""QA round 3 (checkpoint 5): 03_join_full_outer, 33_recursive_directory.

* Full outer join without window(): rows from the unmatched side whose
  projected timestamp is null are kept (null timestamps only matter when
  windowing, as for single-source inputs).
* Metadata `format` of a gzipped CSV is "csv" (gzip is transparent).
"""
import gzip
import json
import subprocess
import sys

from conftest import MTL

H = "timestamp,location,item,price,quantity,unit,category"


def _run(cwd, args):
    p = subprocess.run([sys.executable, str(MTL)] + args, cwd=cwd, capture_output=True,
                       text=True, timeout=30, input="")
    assert p.returncode == 0, (p.returncode, p.stderr)
    return p


def test_full_outer_join_keeps_unmatched_right_rows_without_window(tmp_path):
    (tmp_path / "w.csv").write_text("timestamp,item,price\n2025-09-14T08:05:00Z,apple,1.5\n"
                                    "2025-09-14T08:20:00Z,pear,2.5\n")
    (tmp_path / "p.csv").write_text("timestamp,item,quantity\n2025-09-14T08:10:00Z,apple,7\n"
                                    "2025-09-14T08:30:00Z,kiwi,2\n")
    (tmp_path / "c.json").write_text(json.dumps({"sources": [
        {"name": "web", "inputs": ["w.csv"], "schema": "W"},
        {"name": "pos", "inputs": ["p.csv"], "schema": "P"}]}))
    (tmp_path / "j.mtl").write_text("""mtl_version 1.5
schema W { timestamp: timestamp, item: string, price: float }
schema P { timestamp: timestamp, item: string, quantity: float }
pipeline J using W {
  sources { web as A, pos as B }
  join A with B on (A.item == B.item) type full
    project { A.timestamp as timestamp, B.item as pitem, A.price as price, B.quantity as qty }
  group_by(pitem)
  aggregate count(*) as n, sum(qty) as q
}
""")
    p = _run(tmp_path, ["--dsl", "j.mtl", "--ingest-config", "c.json"])
    assert json.loads(p.stdout) == [
        {"pitem": "apple", "n": 1, "q": 7.0},
        {"pitem": "kiwi", "n": 1, "q": 2.0},
        {"pitem": None, "n": 1, "q": None},
    ]


def test_meta_format_of_gzipped_csv_is_csv(tmp_path):
    d = tmp_path / "d" / "sub"
    d.mkdir(parents=True)
    (d / "e.csv.gz").write_bytes(gzip.compress(
        (H + "\n2025-09-14T08:20:00Z,LA,c,1.0,1,kg,veg\n").encode()))
    (tmp_path / "p.mtl").write_text("mtl_version 1.5\naggregate count(*) as n\n")
    _run(tmp_path, ["--dsl", "p.mtl", "--input", "d", "--recursive", "--out", "o.json",
                    "--meta-out", "m.json"])
    meta = json.loads((tmp_path / "m.json").read_text())
    assert [f["format"] for f in meta["inputs"]["sources"][0]["files"]] == ["csv"]
