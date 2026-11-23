"""QA round 2 (checkpoint 5) regressions.

1. fatal_prereq_uses_unmet_dependency (checkpoint 4): dependencies that are
   not on the current sheet produce a 'not on current sheet' warning even
   when the rule is SKIPPED after a fatal halt, and also when the
   dependency text is not a valid cell coordinate.
2. operator_precedence_matrix (checkpoint 3): `^` is right-associative and
   ^ binds tighter than unary minus (-2^2 == -4); re-corrected in
   checkpoint-7 QA round 2, see test_qa14_round2_cp7.
"""
import pytest

from conftest import run_cli
from test_checkpoint3 import computed_case
from test_checkpoint4 import ann, make_case, run_report


def test_halted_rule_with_off_sheet_dependency_still_warns(tmp_path):
    # B2 is fatal and fails; B3 (skipped) depends on another sheet.
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": 0, "B3": 2, "B4": 3},
        {"B2": ann(1), "B3": ann(2, depends=["Other!B2"]), "B4": ann(4)},
        [("B2", "F"), ("B3", None), ("B4", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 0 / 7\n", res
    assert "not on current sheet" in res.stderr, res
    assert lines[1:4] == [
        "  [INCORRECT] B2 B2: 0 / 1",
        "  [SKIPPED] B3 B3: 0 / 2",
        "  [SKIPPED] B4 B4: 0 / 4",
    ], lines


def test_halted_rule_with_in_sheet_dependency_does_not_warn(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2},
        {"B2": 0, "B3": 2},
        {"B2": ann(1), "B3": ann(2, depends=["B2"])},
        [("B2", "F"), ("B3", None)],
    )
    res, _ = run_report(tmp_path, key, sub)
    assert res.stderr == "", res


@pytest.mark.parametrize("dep", ["B2:B3", "Totals", "B2,C3"])
def test_invalid_dependency_warns_not_on_current_sheet(tmp_path, dep):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": ann(1), "B3": ann(2, depends=[dep]), "B4": ann(4)},
        [("B2", None), ("B3", "F"), ("B4", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 1 / 7\n", res
    assert "not on current sheet" in res.stderr, res
    assert lines[2] == f"  [PREREQ] B3 B3: 0 / 2 (requires {dep})", lines
    assert lines[3] == "  [SKIPPED] B4 B4: 0 / 4", lines


# DATA: A1=1, A2=2, A3=3, A4=4, A5=10
@pytest.mark.parametrize(
    "formula,expected",
    [
        ("-2^2", -4),
        ("-A2^A2+A5", 6),
        ("A5-A2^A3^A1", 2),
        ("2^-A1", 0.5),
        ("-A2^-A1", -0.5),
        ("--A2^2", 4),
        ("(-A2)^2", 4),
        ("A2*-A3^A2", -18),
        ("-A2^A3^A2", -512),
    ],
)
def test_exponent_above_unary_minus_right_assoc(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)
