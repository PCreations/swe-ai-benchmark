"""QA round 1 (checkpoint 6) acceptance tests for `plan --build-all --stocks --targets`.

QA reported (exact inputs not provided):
- ion_siege_real: the reference materials.csv contains a `Crystallite Alloy` row that
  our output lacks, and the `Datacore - Plasma Physics` end_amount differs.
- kronos / kronos_invent: Nitrogen Fuel Block end_amount mismatches (expected 5/10,
  got 1/6). This failure class is covered by the spec-literal value 34 in
  test_stocks_targets.py::test_nitrogen_fuel_block_end_amount_matches_spec.

The Ion Siege scenario is reconstructed with the specification's stocks/targets files.
"""
from test_plan import read_text_lines
from test_stocks_targets import STOCKS, TARGETS, MAT_HEADER, plan_with_stock

ION_SIEGE = "Ion Siege Blaster II 10 None x1"


def _rows(out):
    lines = read_text_lines(out / "materials.csv")
    assert lines[0] == MAT_HEADER
    return {l.split(",")[0]: l.split(",")[1:] for l in lines[1:]}


def test_ion_siege_with_stocks_lists_crystallite_alloy(tmp_path):
    out = plan_with_stock(tmp_path, build=ION_SIEGE, stocks=STOCKS, targets=TARGETS)
    rows = _rows(out)
    assert "Crystallite Alloy" in rows, sorted(rows)
    to_buy, volume, start, end = rows["Crystallite Alloy"]
    assert to_buy == "0" and volume == "0.0" and start == "0"
    assert int(end) > 0


def test_ion_siege_with_stocks_is_deterministic(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = plan_with_stock(tmp_path / "a", build=ION_SIEGE, stocks=STOCKS, targets=TARGETS)
    b = plan_with_stock(tmp_path / "b", build=ION_SIEGE, stocks=STOCKS, targets=TARGETS)
    for name in ("materials.csv", "jobs.csv"):
        assert (a / name).read_text(encoding="utf-8") == (b / name).read_text(encoding="utf-8")
