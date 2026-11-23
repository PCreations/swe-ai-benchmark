"""QA round 2 (checkpoint 6) acceptance tests for `plan --build-all --stocks --targets`.

QA's exact inputs were not provided. In QA's DeepDiff output `old_value` is our output
and `new_value` the expected value. Our Nitrogen Fuel Block leftovers are always
multiples of 5 (40 per blueprint run, 5 per reaction run), but the reported new
values were 6 and 1, so they cannot be ours. Reported:
  * kronos (stocks):         Nitrogen Fuel Block end_amount ours 5, expected 1
  * kronos_invent (cp 5):    Nitrogen Fuel Block end_amount ours 10, expected 6
  * ion_siege_real (stocks): we print a Crystallite Alloy row the expected output lacks,
                             and Datacore - Plasma Physics end_amount differs.
The specification's example points the same way: it prints Nitrogen Fuel Block
end_amount 34, while naive produced-minus-consumed bookkeeping gives 35. These tests
rebuild the scenarios with the specification's stocks/targets files and config.
"""
from test_plan import read_text_lines
from test_stocks_targets import STOCKS, TARGETS, MAT_HEADER, plan_with_stock

NITROGEN_CONSUMERS = {
    "Fulleride Reaction Formula",
    "Hexite Reaction Formula",
    "Hyperflurite Reaction Formula",
    "Nanotransistors Reaction Formula",
    "Platinum Technite Reaction Formula",
    "Sulfuric Acid Reaction Formula",
}


def _rows(out):
    lines = read_text_lines(out / "materials.csv")
    assert lines[0] == MAT_HEADER
    return {l.split(",")[0]: l.split(",")[1:] for l in lines[1:]}


def _jobs(out):
    return [j.split(",") for j in read_text_lines(out / "jobs.csv")[1:]]


def test_spec_example_nitrogen_fuel_block_row(tmp_path):
    out = plan_with_stock(tmp_path, stocks=STOCKS, targets=TARGETS)
    assert _rows(out)["Nitrogen Fuel Block"] == ["0", "0.0", "0", "34"]


def test_kronos_with_stocks_nitrogen_fuel_block_below_naive_leftover(tmp_path):
    out = plan_with_stock(tmp_path, build="Kronos 1 None x1", stocks=STOCKS, targets=TARGETS)
    jobs = _jobs(out)
    consumed = sum(5 * int(r) * int(c) for n, r, _, c in jobs if n in NITROGEN_CONSUMERS)
    made = sum(40 * int(r) * int(c) for n, r, _, c in jobs if n == "Nitrogen Fuel Block Blueprint")
    naive_end = made - consumed
    assert 0 < naive_end < 40
    row = _rows(out).get("Nitrogen Fuel Block")
    end = int(row[3]) if row else 0
    assert row is None or row[:3] == ["0", "0.0", "0"]
    # QA: expected 1 where the naive count gives 5.
    assert 0 <= end < naive_end


def test_ion_siege_with_stocks_no_crystallite_alloy_leftover_row(tmp_path):
    # With this build the naive count leaves 100 Crystallite Alloy (half a 200-unit run);
    # QA's expected ion_siege output has no Crystallite Alloy row.
    out = plan_with_stock(tmp_path, build="Ion Siege Blaster II 2 None x1", stocks=STOCKS, targets=TARGETS)
    assert "Crystallite Alloy" not in _rows(out)
