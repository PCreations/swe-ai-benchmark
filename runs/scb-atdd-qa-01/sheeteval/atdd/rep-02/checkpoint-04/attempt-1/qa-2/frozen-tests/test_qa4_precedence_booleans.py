"""QA round 3 (checkpoint 3): operator_precedence_matrix still failing.

Rounds 1 and 2 adjusted exponent associativity and unary minus; the matrix
still failed.  The remaining divergence: comparison operators (lowest
precedence) yield spreadsheet booleans TRUE/FALSE, not the numbers 1/0.
A matrix row such as `A1+A2*A3=A4+A3` evaluates to TRUE, so it must match an
answer-key cell holding the boolean TRUE, and concatenating a comparison
result produces the text "TRUE"/"FALSE".
"""
import pytest

from conftest import run_cli
from test_checkpoint3 import computed_case

# DATA: A1=1, A2=2, A3=3, A4=4, A5=10


@pytest.mark.parametrize(
    "formula,expected",
    [
        ("A2^3^2>500", False),
        ("A1+A2*A3=A4+A3", True),
        ("A2^A3^A2=64", True),
        ("A1+A2>A3", False),
        ("A2*A3>A5-A4", False),
        ("A5-A2^2<>A4+A2", False),
        ("A3>=A3", True),
        ("A3<A2", False),
    ],
)
def test_comparison_yields_boolean(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)


@pytest.mark.parametrize(
    "formula,expected",
    [
        ('(A1<A2)&"x"', "TRUEx"),
        ('A1&A2=A3&"2"', False),
        ('A1&A2="12"', True),
    ],
)
def test_comparison_and_concatenation(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)
