"""QA round 1 (checkpoint 5) regressions.

1. operator_precedence_matrix (checkpoint 3): evaluated results carry 15
   significant digits, but an answer-key value stored at full binary
   precision (10/3 -> 3.3333333333333335, 2^0.25 -> 1.189207115002721)
   must still match the evaluated formula.
2. fatal_prereq_uses_unmet_dependency (checkpoint 4): a dependency that has
   no evaluated rule on the current sheet (a manual rule, or a rule that
   comes later in the checklist) is unmet and produces the
   'not on current sheet' warning; a fatal gated rule then halts the sheet.
"""
import pytest

from conftest import run_cli
from test_checkpoint3 import computed_case
from test_checkpoint4 import ann, make_case, run_report

# DATA: A1=1, A2=2, A3=3, A4=4, A5=10


@pytest.mark.parametrize(
    "formula,expected",
    [
        ("A5/A3", 10 / 3),
        ("A2^0.5^2", 2 ** 0.25),
        ("A1+A5/A3*A2", 1 + 10 / 3 * 2),
        ("A5^0.5", 10 ** 0.5),
        ("-A5/A3", -10 / 3),
    ],
)
def test_full_precision_key_values_match(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)


def test_full_precision_wrong_value_still_rejected(tmp_path):
    key, sub = computed_case(tmp_path, "A5/A3", 10 / 3 + 1e-9)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n", res


def test_fatal_prereq_forward_dependency_warns(tmp_path):
    # B3 depends on B5, whose rule comes later: unmet, warned, sheet halted.
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
        {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
        {"B2": ann(1), "B3": ann(2, depends=["B5"]), "B4": ann(4), "B5": ann(8)},
        [("B2", None), ("B3", "F"), ("B4", None), ("B5", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert "not on current sheet" in res.stderr, res
    assert lines[1:5] == [
        "  [CORRECT] B2 B2: 1 / 1",
        "  [PREREQ] B3 B3: 0 / 2 (requires B5)",
        "  [SKIPPED] B4 B4: 0 / 4",
        "  [SKIPPED] B5 B5: 0 / 8",
    ], lines
    assert res.stdout == "Assignment Score: 1 / 15\n", res


def test_fatal_prereq_manual_dependency_warns(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": ann(1), "B3": ann(2, depends=["B2"]), "B4": ann(4)},
        [("B2", "M"), ("B3", "F"), ("B4", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert "not on current sheet" in res.stderr, res
    assert lines[1:3] == [
        "  [PREREQ] B3 B3: 0 / 2 (requires B2)",
        "  [SKIPPED] B4 B4: 0 / 4",
    ], lines
    assert res.stdout == "Assignment Score: 0 / 6\n", res
