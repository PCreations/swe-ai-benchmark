"""QA round 2 (checkpoint 3), corrected in QA round 4.

Spreadsheet precedence puts unary negation *above* exponentiation, so
`-2^2` is `(-2)^2 = 4` (the round-2 version of this file asserted -4,
which contradicts spreadsheet semantics and kept operator_precedence_matrix
failing).  A minus in the exponent position (`2^-1`) still negates the
exponent operand.
"""
import pytest

from conftest import run_cli
from test_checkpoint3 import computed_case

# DATA: A1=1, A2=2, A3=3, A4=4, A5=10


@pytest.mark.parametrize(
    "formula,expected",
    [
        ("-2^2", 4),
        ("-A2^2", 4),
        ("-A3^A2", 9),
        ("-A2^A2+A5", 14),
        ("A5+-A2^A2", 14),
        ("A5*-A2^A2", 40),
        ("-A2^A3^A1*A1", -8),
        ("-(A2)^A2", 4),
    ],
)
def test_unary_minus_binds_tighter_than_exponent(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)


@pytest.mark.parametrize(
    "formula,expected",
    [
        ("(-A2)^2", 4),
        ("-(A2^2)", -4),
        ("A2^-A1", 0.5),
        ("-A2*-A3", 6),
        ("A5-A2^2", 6),
        ("A1-A2^2", -3),
    ],
)
def test_explicit_negation_cases_unchanged(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)


def test_negated_square_negative_result_is_rejected(tmp_path):
    # -(2^2) = -4 is the wrong reading of -A2^2.
    key, sub = computed_case(tmp_path, "-A2^2", -4)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n", res
