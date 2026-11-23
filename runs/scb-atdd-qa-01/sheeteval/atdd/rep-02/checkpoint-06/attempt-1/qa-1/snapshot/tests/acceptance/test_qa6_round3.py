"""Checkpoint-4 QA round 3.

1. fatal_prereq_uses_unmet_dependency: a `rule.depends` entry that refers to
   a cell not on the current sheet must be treated as unmet and the stderr
   warning must contain the fragment 'not on current sheet' (no sheet name
   or other words wedged in between).
2. computed_exponent_right_assoc / operator_precedence_matrix (checkpoint 3
   regressions): the scenario name shows `^` is right-associative,
   so 2^3^2 == 2^(3^2) == 512.  Earlier rounds guessed left-associativity
   and the matrix kept failing.
"""
import pytest

from conftest import run_cli
from test_checkpoint3 import computed_case
from test_checkpoint4 import ann, make_case, run_report


@pytest.mark.parametrize(
    "deps",
    [["Other!B2"], ["B2", "Other!B2"], ["'Other Sheet'!B2"]],
)
def test_fatal_prereq_off_sheet_dependency_warning(tmp_path, deps):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": ann(1), "B3": ann(2, depends=deps), "B4": ann(4)},
        [("B2", None), ("B3", "F"), ("B4", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 1 / 7\n", res
    assert "not on current sheet" in res.stderr, res
    assert lines[2].startswith("  [PREREQ] B3 B3: 0 / 2 (requires "), lines
    assert lines[3] == "  [SKIPPED] B4 B4: 0 / 4", lines


@pytest.mark.parametrize(
    "formula,expected",
    [
        ("2^3^2", 512),
        ("A2^A3^A2", 512),
        ("A2^A2^A3", 256),
        ("A4^A1^A5", 4),
        ("2^2^2^0", 4),
    ],
)
def test_computed_exponent_right_assoc(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)


# DATA: A1=1, A2=2, A3=3, A4=4, A5=10
RIGHT_ASSOC_MATRIX = [
    ("A2+A3*A4", 14),
    ("A2*A3^A2", 18),
    ("A2*2^3^2", 1024),
    ("A1+2^3^2-A5", 503),
    ("(2^3)^2", 64),
    ("2^(3^2)", 512),
    ("A5/A2^A2^A1", 2.5),
    ("A5-A4-A3+A2", 5),
    ("A5/A2*A2", 10),
    ("A2^3^2>500", True),
    ("A2^A3^A2=512", True),
    ("A2^A3^A2=64", False),
]


def test_operator_precedence_matrix_right_assoc(tmp_path):
    failures = []
    for i, (formula, expected) in enumerate(RIGHT_ASSOC_MATRIX):
        d = tmp_path / f"m{i}"
        d.mkdir()
        key, sub = computed_case(d, formula, expected)
        res = run_cli(key, sub)
        if res.returncode != 0 or res.stdout != "Assignment Score: 5 / 5\n":
            failures.append((formula, expected, res.stdout))
    assert not failures, failures


@pytest.mark.parametrize("deps", [["Z9"], ["B2", "Z9"], ["Z9", "B2"]])
def test_fatal_prereq_dependency_without_rule_on_sheet_warns(tmp_path, deps):
    # Z9 has no cell and no rule on the current sheet: the dependency is
    # unmet, a 'not on current sheet' warning is emitted, and the fatal
    # rule halts the rest of the sheet.
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": ann(1), "B3": ann(2, depends=deps), "B4": ann(4)},
        [("B2", None), ("B3", "F"), ("B4", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 1 / 7\n", res
    assert "not on current sheet" in res.stderr, res
    assert lines[1:4] == [
        "  [CORRECT] B2 B2: 1 / 1",
        "  [PREREQ] B3 B3: 0 / 2 (requires Z9)",
        "  [SKIPPED] B4 B4: 0 / 4",
    ], lines
