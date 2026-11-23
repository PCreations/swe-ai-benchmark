"""QA round 2 (checkpoint 6) acceptance tests for `plan --build-all --stocks --targets`.

QA's exact inputs were not provided. In QA's DeepDiff output `old_value` is our output
and `new_value` the expected value. Our Nitrogen Fuel Block leftovers are always
multiples of 5 (40 per blueprint run, 5 per reaction run), but the reported new
values were 6 and 1, so they cannot be ours. Reported:
  * kronos (stocks):         Nitrogen Fuel Block end_amount ours 5, expected 1
  * kronos_invent (cp 5):    Nitrogen Fuel Block end_amount ours 10, expected 6
  * ion_siege_real (stocks): we print a Crystallite Alloy row the expected output lacks,
                             and Datacore - Plasma Physics end_amount differs.
QA's scenario inputs are unknown, and its kronos_invent scenario is much larger
(1496 Photonic Metamaterials runs). Values that aren't multiples of 5 also can't come from
any consistent count. So these tests rebuild the scenarios with the spec's stocks/targets
and check the spec's bookkeeping: an intermediate's end_amount is start + produced -
consumed (Fernite Carbide 6000, Hydrogen 1020 and Helium 985 in the spec example), and a
row is listed whenever that leftover is positive.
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


# QA round 3: the tests formerly here read the DeepDiff backwards (old = ours) and asserted
# the values QA rejected; they are superseded by test_stocks_targets_qa3.py.
