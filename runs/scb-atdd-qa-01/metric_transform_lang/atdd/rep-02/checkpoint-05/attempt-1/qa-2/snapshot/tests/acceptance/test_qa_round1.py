"""QA round 1 regression tests (checkpoint 3 [04_many_files], checkpoint 2 [02_schema_forward_reference])."""
import json
from pathlib import Path

HEADER = "timestamp,location,item,price,quantity,unit,category"


def _assert_error(res, code, kind):
    assert res.code == code, (res.code, res.stdout, res.stderr)
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, res.stderr
    assert lines[0].lower().startswith(f"error:{kind}:"), lines[0]


def test_schema_extends_forward_reference_is_bad_dsl(run):
    # A schema may only extend a schema declared before it.
    dsl = """
schema Wide extends Base {
  revenue: float = price * quantity
}
schema Base {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}
pipeline P using Wide {
  aggregate sum(revenue) as r
}
"""
    _assert_error(run(dsl), 1, "bad_dsl")


def test_many_files_glob_skips_unsupported_files(mtl, tmp_path):
    # Many data files spread over a directory; a glob that also matches
    # non-data files (unsupported extensions) only ingests the supported ones.
    d = tmp_path / "many"
    d.mkdir()
    expected = 0.0
    for i in range(60):
        price = i + 0.5
        expected += price
        (d / f"part-{i:03d}.csv").write_text(
            f"{HEADER}\n2025-09-14T08:{i % 60:02d}:00Z,NYC,apple,{price},1,kg,fruit\n",
            encoding="utf-8")
    (d / "README.txt").write_text("not data\n", encoding="utf-8")
    (d / "manifest.json").write_text("{}\n", encoding="utf-8")
    res = mtl("aggregate count(*) as n, sum(price) as s\n", [str(d / "*")])
    assert res.code == 0, (res.code, res.stdout, res.stderr)
    assert json.loads(res.stdout) == {"n": 60, "s": expected}
