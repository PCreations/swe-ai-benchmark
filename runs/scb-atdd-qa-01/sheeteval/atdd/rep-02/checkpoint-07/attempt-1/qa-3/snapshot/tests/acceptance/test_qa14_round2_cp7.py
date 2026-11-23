"""QA round 2 (checkpoint 7): operator_precedence_matrix (checkpoint 3)
still failing.

The spec's `^` is right-associative (QA scenario
computed_exponent_right_assoc passes), i.e. it follows the mathematical
convention rather than spreadsheet left-to-right evaluation.  Under that
convention exponentiation binds tighter than unary minus:
`-2^2 == -(2^2) == -4`, `-A3^A2+A1 == -8`.  A minus in the exponent still
negates the exponent (`2^-1 == 0.5`, `2^-2^2 == 2^-(2^2)`).
The previous reading (`-2^2 == 4`) was in place while the matrix kept
failing, so test_qa2_precedence / test_qa5_round2 were corrected too.
"""
import pytest

from conftest import run_cli
from test_checkpoint3 import computed_case

# DATA: A1=1, A2=2, A3=3, A4=4, A5=10

MATRIX = [
    ("-2^2", -4),
    ("-A2^2", -4),
    ("-A3^A2", -9),
    ("-A3^A2+A1", -8),
    ("A5+-A2^A2", 6),
    ("A5*-A2^A2", -40),
    ("A2*-A3^A2", -18),
    ("-A2^A2=-4", True),
    ("2^-2^2", 0.0625),
    ("-A2^A3^A1*A1", -8),
    ("(-A2)^2", 4),
    ("A2^-A1", 0.5),
    ("A2^A3^A2", 512),
]


@pytest.mark.parametrize("formula,expected", MATRIX)
def test_exponent_binds_tighter_than_unary_minus(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)


def test_spreadsheet_reading_of_negated_square_is_rejected(tmp_path):
    key, sub = computed_case(tmp_path, "-A2^2", 4)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n", res
