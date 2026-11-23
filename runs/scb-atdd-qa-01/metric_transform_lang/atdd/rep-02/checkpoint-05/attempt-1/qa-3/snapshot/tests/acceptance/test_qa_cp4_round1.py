"""QA round 1 (checkpoint 4): checkpoint-1 regressions, [05_join_full_outer],
[33_recursive_directory]."""
import subprocess
import sys

from conftest import MTL, with_header

HEADER = "timestamp,location,item,price,quantity,unit,category"
SCHEMA = """schema Sale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}
"""


def _run(cwd, args):
    for a in args:  # Part 5: DSL files need an mtl_version header
        if str(a).endswith(".mtl"):
            fp = cwd / str(a)
            fp.write_text(with_header(fp.read_text(encoding="utf-8")), encoding="utf-8")
    p = subprocess.run([sys.executable, str(MTL)] + [str(a) for a in args],
                       input="", capture_output=True, text=True, timeout=30, cwd=str(cwd))
    return p.returncode, p.stdout, p.stderr


def test_cp1_explicit_input_without_csv_extension(tmp_path):
    # Checkpoint 1 only knew CSV: an explicitly named --input file is CSV
    # regardless of its extension.
    (tmp_path / "sales.txt").write_text(
        HEADER + "\n2025-09-14T08:05:00Z,NYC,apple,1.5,10,kg,fruit\n"
        "2025-09-14T09:10:00Z,SF,apple,2.0,5,kg,fruit\n", encoding="utf-8")
    (tmp_path / "p.mtl").write_text("aggregate count(*) as n, sum(price) as s\n")
    code, out, err = _run(tmp_path, ["--input", "sales.txt", "--dsl", "p.mtl"])
    assert code == 0, err
    assert out.strip() == '{"n": 2, "s": 3.5}'


def _web_tree(tmp_path):
    d = tmp_path / "data" / "web"
    (d / "2025" / "09").mkdir(parents=True)
    (d / "a.csv").write_text(HEADER + "\n2025-09-14T08:05:00Z,NYC,apple,1.5,10,kg,fruit\n")
    (d / "2025" / "09" / "b.csv").write_text(
        HEADER + "\n2025-09-14T08:20:00Z,SF,pear,2.5,3,kg,fruit\n")


def test_recursive_directory_source(tmp_path):
    _web_tree(tmp_path)
    (tmp_path / "c.yaml").write_text(
        "sources:\n  - name: web\n    inputs: [\"data/web\"]\n    recursive: true\n"
        "    format: auto\n    schema: Sale\n")
    (tmp_path / "s.mtl").write_text(
        SCHEMA + "pipeline P using Sale {\n  aggregate count(*) as n, sum(price) as s\n}\n")
    code, out, err = _run(tmp_path, ["--ingest-config", "c.yaml", "--dsl", "s.mtl"])
    assert code == 0, err
    assert out.strip() == '{"n": 2, "s": 4.0}'


def test_recursive_glob_source(tmp_path):
    _web_tree(tmp_path)
    (tmp_path / "c.yaml").write_text(
        "sources:\n  - name: web\n    inputs: [\"data/web/**/*.csv\"]\n    recursive: true\n"
        "    schema: Sale\n")
    (tmp_path / "s.mtl").write_text(
        SCHEMA + "pipeline P using Sale {\n  aggregate count(*) as n\n}\n")
    code, out, err = _run(tmp_path, ["--ingest-config", "c.yaml", "--dsl", "s.mtl"])
    assert code == 0, err
    assert out.strip() == '{"n": 2}'


def test_join_full_outer(tmp_path):
    (tmp_path / "web.csv").write_text(
        HEADER + "\n2025-09-14T08:05:00Z,NYC,apple,1.5,10,kg,fruit\n"
        "2025-09-14T08:20:00Z,SF,pear,2.5,3,kg,fruit\n")
    (tmp_path / "pos.csv").write_text(
        HEADER + "\n2025-09-14T08:10:00Z,NYC,apple,1.5,7,kg,fruit\n"
        "2025-09-14T08:30:00Z,LA,kiwi,1.0,2,kg,fruit\n")
    (tmp_path / "c.yaml").write_text(
        "sources:\n  - name: web\n    inputs: [\"web.csv\"]\n    schema: Sale\n"
        "    precedence: 10\n  - name: pos\n    inputs: [\"pos.csv\"]\n    schema: Sale\n"
        "    precedence: 20\n")
    (tmp_path / "j.mtl").write_text(SCHEMA + """pipeline J using Sale {
  sources { web as W, pos as P }
  join W with P
    on (W.item == P.item & W.location == P.location)
    type full
    project {
      W.timestamp as timestamp,
      W.item as witem,
      P.item as pitem,
      W.price as web_price,
      P.quantity as pos_qty
    }
  aggregate count(*) as n, count(web_price) as nw, count(pos_qty) as np,
            sum(pos_qty) as q
}
""")
    code, out, err = _run(tmp_path, ["--ingest-config", "c.yaml", "--dsl", "j.mtl"])
    assert code == 0, err
    # full outer: matched apple, web-only pear, pos-only kiwi.  The pos-only
    # row has a null working timestamp (W.timestamp); a null timestamp only
    # matters when windowing (see test_null_timestamp_after_project_* in
    # test_ingest_joins.py), so without window() the row is kept -- exactly as
    # null timestamps are kept for single-source inputs.
    import json
    res = json.loads(out)
    assert res["n"] == 3
    assert res["nw"] == 2
    assert res["np"] == 2
    assert res["q"] == 9
    code, out2, err = _run(tmp_path, ["--ingest-config", "c.yaml", "--dsl", "j.mtl", "--strict"])
    assert code == 0, (code, out2, err)
    assert json.loads(out2) == res


def test_single_line_blocks(tmp_path):
    (tmp_path / "s.csv").write_text(
        HEADER + "\n2025-09-14T08:05:00Z,NYC,apple,1.5,10,kg,fruit\n"
        "2025-09-14T09:10:00Z,SF,apple,2.0,5,kg,fruit\n")
    (tmp_path / "p.mtl").write_text(
        "schema Base { timestamp: timestamp, location: string, item: string, price: float, "
        "quantity: float, unit: string, category: string }\n"
        "pipeline P using Base { aggregate count(*) as n, sum(price) as s }\n")
    code, out, err = _run(tmp_path, ["--input", "s.csv", "--dsl", "p.mtl"])
    assert code == 0, err
    assert out.strip() == '{"n": 2, "s": 3.5}'


def test_join_type_full_outer_synonym(tmp_path):
    (tmp_path / "web.csv").write_text(
        HEADER + "\n2025-09-14T08:05:00Z,NYC,apple,1.5,10,kg,fruit\n")
    (tmp_path / "pos.csv").write_text(
        HEADER + "\n2025-09-14T08:30:00Z,LA,kiwi,1.0,2,kg,fruit\n")
    (tmp_path / "c.yaml").write_text(
        "sources:\n  - name: web\n    inputs: [\"web.csv\"]\n    schema: Sale\n"
        "  - name: pos\n    inputs: [\"pos.csv\"]\n    schema: Sale\n")
    (tmp_path / "j.mtl").write_text(SCHEMA + """pipeline J using Sale {
  sources { web as W, pos as P }
  join W with P on (W.item == P.item) type full outer
    project { coalesce(W.timestamp, P.timestamp) as timestamp, coalesce(W.item, P.item) as item }
  group_by(['item'])
  aggregate count(*) as n
}
""")
    code, out, err = _run(tmp_path, ["--ingest-config", "c.yaml", "--dsl", "j.mtl"])
    assert code == 0, err
    assert out.strip() == '[{"item": "apple", "n": 1}, {"item": "kiwi", "n": 1}]'


def test_cp1_input_from_stdin(tmp_path):
    (tmp_path / "p.mtl").write_text(with_header("aggregate count(*) as n\n"))
    p = subprocess.run([sys.executable, str(MTL), "--input", "-", "--dsl", "p.mtl"],
                       input=HEADER + "\n2025-09-14T08:05:00Z,NYC,apple,1.5,10,kg,fruit\n",
                       capture_output=True, text=True, timeout=30, cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == '{"n": 1}'
