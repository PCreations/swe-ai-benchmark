"""QA round 2 regression tests (checkpoint 3 [04_many_files], checkpoint 2 [02_schema_forward_reference])."""
import json

HEADER = "timestamp,location,item,price,quantity,unit,category"


def _assert_error(res, code, kind):
    assert res.code == code, (res.code, res.stdout, res.stderr)
    lines = [l for l in res.stderr.splitlines()
             if l.strip() and l.lower().startswith("error:")]
    assert len(lines) == 1, res.stderr
    assert lines[0].lower().startswith(f"error:{kind}:"), lines[0]


def test_schema_calc_forward_reference_to_later_physical_field_is_bad_dsl(run):
    # Calc fields may only reference fields declared before them; `price`
    # and `quantity` are declared after `revenue` in the same schema.
    dsl = """
schema S {
  timestamp: timestamp
  location: string
  item: string
  revenue: float = price * quantity
  price: float
  quantity: float
  unit: string
  category: string
}
pipeline P using S {
  aggregate sum(revenue) as r
}
"""
    _assert_error(run(dsl), 1, "bad_dsl")


def test_many_files_union_tolerates_glob_matching_nothing(mtl, tmp_path):
    # The input set is the union of all --input matches: a glob that matches
    # no file (here: no TSV files exist) contributes nothing and is not fatal
    # as long as other inputs supply files.
    d = tmp_path / "many"
    d.mkdir()
    expected = 0.0
    for i in range(40):
        price = i + 0.25
        expected += price
        (d / f"part-{i:03d}.csv").write_text(
            f"{HEADER}\n2025-09-14T08:{i:02d}:00Z,NYC,apple,{price},1,kg,fruit\n",
            encoding="utf-8")
    res = mtl("aggregate count(*) as n, sum(price) as s\n",
              [str(d / "*.csv"), str(d / "*.tsv"), str(d / "*.tsv.gz")])
    assert res.code == 0, (res.code, res.stdout, res.stderr)
    assert json.loads(res.stdout) == {"n": 40, "s": expected}
