"""QA round 1 (checkpoint 5): 03_join_full_outer, 11_null_aggregates,
33_recursive_directory.

All three scenarios naturally produce groups whose group key is null (the
unmatched side of a full outer join, null markers in a grouping column,
nested files missing the grouping column).  Group rows are ordered by group
key ascending with null keys sorted last.
"""
import json
import subprocess
import sys
from pathlib import Path

from conftest import MTL, with_header

HEADER = "timestamp,location,item,price,quantity,unit,category"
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
"""


def _write(p, text):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _run(tmp_path, dsl, args):
    d = _write(tmp_path / "p.mtl", with_header(dsl))
    proc = subprocess.run([sys.executable, str(MTL), "--dsl", str(d)] + [str(a) for a in args],
                          input="", capture_output=True, text=True, timeout=30,
                          cwd=str(tmp_path))
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return json.loads(proc.stdout)


def test_full_outer_join_null_group_key_sorted_last(tmp_path):
    _write(tmp_path / "w" / "w.csv",
           "timestamp,location,item,price\n"
           "2025-09-14T08:05:00Z,NYC,apple,1.5\n"
           "2025-09-14T08:20:00Z,NYC,banana,0.5\n"
           "2025-09-14T09:10:00Z,SF,apple,2.0\n")
    _write(tmp_path / "p" / "p.csv",
           "timestamp,location,item,quantity\n"
           "2025-09-14T08:00:00Z,NYC,apple,10\n"
           "2025-09-14T08:50:00Z,NYC,banana,20\n"
           "2025-09-14T09:12:00Z,SF,carrot,8\n")
    cfg = _write(tmp_path / "ingest.json", json.dumps({"sources": [
        {"name": "web", "inputs": [str(tmp_path / "w" / "*.csv")], "format": "auto",
         "schema": "Web", "precedence": 10},
        {"name": "pos", "inputs": [str(tmp_path / "p" / "*.csv")], "format": "auto",
         "schema": "Pos", "precedence": 20},
    ]}))
    dsl = SCHEMAS + """
pipeline J using Web {
  sources { web as W, pos as P }
  join W with P
    on (W.item == P.item & W.location == P.location)
    type full
    project { coalesce(W.timestamp, P.timestamp) as timestamp, W.item as item, W.price as web_price, P.quantity as pos_qty }
  group_by(item)
  aggregate count(*) as n, sum(pos_qty) as qty
}
"""
    out = _run(tmp_path, dsl, ["--ingest-config", cfg])
    assert out == [
        {"item": "apple", "n": 2, "qty": 10.0},
        {"item": "banana", "n": 1, "qty": 20.0},
        {"item": None, "n": 1, "qty": 8.0},
    ]


def test_null_aggregates_null_group_key_last(tmp_path):
    p = _write(tmp_path / "n.csv", HEADER + "\n"
               "2025-09-14T08:00:00Z,NYC,a,1.0,1,,c\n"
               "2025-09-14T08:10:00Z,NYC,b,,1,kg,c\n"
               "2025-09-14T08:20:00Z,NYC,c,NULL,1,NULL,c\n"
               "2025-09-14T08:30:00Z,NYC,d,3.0,1,lb,c\n")
    dsl = ("group_by(unit)\n"
           "aggregate count(*) as n, count(price) as cp, sum(price) as s\n")
    out = _run(tmp_path, dsl, ["--input", p])
    assert out == [
        {"unit": "kg", "cp": 0, "n": 1, "s": None},
        {"unit": "lb", "cp": 1, "n": 1, "s": 3.0},
        {"unit": None, "cp": 1, "n": 2, "s": 1.0},
    ]


def test_recursive_directory_missing_group_column_last(tmp_path):
    d = tmp_path / "d"
    _write(d / "a.csv", HEADER + "\n2025-09-14T08:00:00Z,NYC,a,1.0,1,kg,fruit\n")
    _write(d / "sub" / "b.csv", "timestamp,location,item,price\n"
           "2025-09-14T08:05:00Z,SF,b,2.0\n")
    _write(d / "sub" / "deeper" / "c.tsv",
           (HEADER + "\n2025-09-14T08:10:00Z,LA,c,4.0,1,kg,veg\n").replace(",", "\t"))
    dsl = "window(1h)\ngroup_by(category)\naggregate count(*) as n, sum(price) as s\n"
    out = _run(tmp_path, dsl, ["--input", d, "--recursive"])
    ws = {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z"}
    assert out == [
        dict(ws, category="fruit", n=1, s=1.0),
        dict(ws, category="veg", n=1, s=4.0),
        dict(ws, category=None, n=1, s=2.0),
    ]
