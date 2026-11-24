"""QA round 1 (checkpoint 2): GO line keeps the sign of slightly negative security.

Doril's raw security is about -0.014; rounded to 1 decimal it must print as
"-0.0" (team decision: the negative sign is not normalised away).
"""
import pytest

from test_jump_planner import lines_of, plan

SENDAYA = "Sendaya V - CONCORD Bureau"
AAM1A = "AAM-1A II - Moon 11 - Archangels Testing Facilities"
NDQ0D = "N-DQ0D IV - Trust Partners Trading Post"


@pytest.mark.parametrize(
    "end, jump",
    [
        (AAM1A, "JUMP 3.31 LY: AAM-1A (34K isotopes)"),
        (NDQ0D, "JUMP 9.49 LY: N-DQ0D (95K isotopes)"),
    ],
    ids=["sendaya-aam1a", "sendaya-ndq0d"],
)
def test_go_line_prints_negative_zero_security(end, jump):
    out = lines_of(plan(SENDAYA, end, "--cloak"))
    assert out[0] == f"START: {SENDAYA}"
    assert out[1] == "UNDOCK"
    assert out[2] == "GO: Sendaya (0.3) -> Doril (-0.0)"
    assert out[3] == jump
    assert out[4] == f"DOCK: {end}"
    assert out[5] == "SUMMARY:"
