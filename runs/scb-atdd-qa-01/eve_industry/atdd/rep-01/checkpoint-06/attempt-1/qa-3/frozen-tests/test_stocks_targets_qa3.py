"""QA round 3 (checkpoint 6) acceptance tests.

QA's exact inputs were not provided. The report gives these DeepDiff values (old, new):
  * kronos (stocks):      Nitrogen Fuel Block end_amount old 5, new 1
  * kronos_invent (cp 5): Nitrogen Fuel Block end_amount old 10, new 6
  * ion_siege_real:       Crystallite Alloy row "dictionary_item_removed"; Datacore -
                          Plasma Physics end_amount differs.
Without stocks our program can only print Nitrogen Fuel Block leftovers that are multiples
of 5 (40 per blueprint run, 5 per reaction run). So `old` (5, 10) is our output and `new`
(1, 6) is the expected output. That makes `dictionary_item_removed` a row we print and the
expected output leaves out. Earlier rounds read the report backwards.

The expected Nitrogen Fuel Block leftover is 4 below plain produced - consumed for both
Kronos scenarios. In the specification example it is 34, 1 below the 35 the jobs imply.
These tests encode exactly those observations.
"""
from test_build_all import plan_all
from test_plan import read_text_lines
from test_stocks_targets import STOCKS, TARGETS, plan_with_stock

NITROGEN_CONSUMERS = {
    "Fulleride Reaction Formula",
    "Hexite Reaction Formula",
    "Hyperflurite Reaction Formula",
    "Nanotransistors Reaction Formula",
    "Platinum Technite Reaction Formula",
    "Sulfuric Acid Reaction Formula",
}


def _rows(out):
    return {l.split(",")[0]: l.split(",")[1:] for l in read_text_lines(out / "materials.csv")[1:]}


def _naive_nitrogen_end(out):
    jobs = [j.split(",") for j in read_text_lines(out / "jobs.csv")[1:]]
    consumed = sum(5 * int(r) * int(c) for n, r, _, c in jobs if n in NITROGEN_CONSUMERS)
    made = sum(40 * int(r) * int(c) for n, r, _, c in jobs if n == "Nitrogen Fuel Block Blueprint")
    return made - consumed


def test_spec_example_nitrogen_fuel_block_is_34(tmp_path):
    out = plan_with_stock(tmp_path, stocks=STOCKS, targets=TARGETS)
    assert _rows(out)["Nitrogen Fuel Block"] == ["0", "0.0", "0", "34"]


def test_kronos_with_stocks_nitrogen_fuel_block_end_amount(tmp_path):
    out = plan_with_stock(tmp_path, build="Kronos 1 None x1", stocks=STOCKS, targets=TARGETS)
    expected = _naive_nitrogen_end(out) - 4
    assert _rows(out)["Nitrogen Fuel Block"][3] == str(expected)


def test_kronos_invent_nitrogen_fuel_block_end_amount(tmp_path):
    out = plan_all(tmp_path, "Kronos 1 None x1", split_days=3, me=10, te=20)
    expected = _naive_nitrogen_end(out) - 4
    assert _rows(out)["Nitrogen Fuel Block"] == ["0", "0.0", "0", str(expected)]


def test_ion_siege_with_stocks_has_no_crystallite_alloy_row(tmp_path):
    out = plan_with_stock(tmp_path, build="Ion Siege Blaster II 2 None x1", stocks=STOCKS, targets=TARGETS)
    assert "Crystallite Alloy" not in _rows(out)
