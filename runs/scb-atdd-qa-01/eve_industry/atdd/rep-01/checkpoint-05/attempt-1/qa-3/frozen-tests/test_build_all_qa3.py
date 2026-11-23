"""QA round 3 acceptance test for `plan --build-all` with an invented product.

QA scenario "kronos_invent" reported a single mismatch in materials.csv:
the Nitrogen Fuel Block end_amount was expected to be 10 (observed 6).

NOTE: QA's exact build string/config were not provided. This test uses the
spec's example config (split_days 3, component ME 10 / TE 20, te_bonus 20,
invention_skill 3) with a single invented Kronos, and asserts the end_amount
QA expected. The value is taken from QA's report, not derived independently.
"""
from test_build_all import plan_all
from test_plan import read_text_lines


def test_kronos_invent_nitrogen_fuel_block_leftover(tmp_path):
    out = plan_all(tmp_path, "Kronos 1 None x1", split_days=3, me=10, te=20)
    mats = read_text_lines(out / "materials.csv")
    rows = [m for m in mats if m.startswith("Nitrogen Fuel Block,")]
    assert rows == ["Nitrogen Fuel Block,0,0.0,0,10"]
