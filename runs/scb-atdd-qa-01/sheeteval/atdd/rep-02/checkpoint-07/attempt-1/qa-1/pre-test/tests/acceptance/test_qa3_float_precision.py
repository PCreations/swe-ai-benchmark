"""QA round 3 (checkpoint 3): operator_precedence_matrix still failing.

Mixed-precedence formulas whose results are decimal fractions must match
the answer-key value as a spreadsheet would compute it (15 significant
digits), not differ by binary floating-point noise such as
2.2000000000000002 vs 2.2.  The same applies to `=` comparisons.
"""
import pytest

from conftest import run_cli
from test_checkpoint3 import computed_case

# DATA: A1=1, A2=2, A3=3, A4=4, A5=10


@pytest.mark.parametrize(
    "formula,expected",
    [
        ("A2+A4*A3/A5-A1", 2.2),
        ("A1-A5/A5*0.9", 0.1),
        ("0.1*A3", 0.3),
        ("A1/A5+A2/A5", 0.3),
        ("0.1*A3=0.3", 1),
        ("A1-0.9=0.1", 1),
        ("A5/A3*A3", 10),
    ],
)
def test_fractional_precedence_results_match_key(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)


def test_fractional_wrong_result_still_rejected(tmp_path):
    key, sub = computed_case(tmp_path, "A2+A4*A3/A5-A1", 2.3)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n", res
