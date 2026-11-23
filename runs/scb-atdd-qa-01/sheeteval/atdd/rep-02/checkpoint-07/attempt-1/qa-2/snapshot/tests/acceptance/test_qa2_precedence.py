"""QA round 2 (checkpoint 3), revised in checkpoint-6 QA round 3 and again
in checkpoint-7 QA round 2.

Exponentiation is right-associative (QA scenario
`computed_exponent_right_assoc`) and binds tighter than unary minus
(mathematical convention): `-2^2 == -(2^2) == -4`.  The intermediate
spreadsheet reading (`-2^2 == 4`) left operator_precedence_matrix failing;
see test_qa14_round2_cp7.
"""
import pytest

from conftest import run_cli
from test_checkpoint3 import computed_case

# DATA: A1=1, A2=2, A3=3, A4=4, A5=10


# Superseded in checkpoint-7 QA round 2: the unary-minus expectations
# (`-2^2 == 4`) contradicted the spec's mathematical precedence; see
# test_qa14_round2_cp7, which pins `-2^2 == -4`.  The remaining cases are
# unaffected by that change.


@pytest.mark.parametrize(
    "formula,expected",
    [
        ("(-A2)^2", 4),
        ("-(A2^2)", -4),
        ("A2^-A1", 0.5),
        ("-A2*-A3", 6),
        ("A5-A2^2", 6),
        ("A1-A2^2", -3),
        ("-(A2)^2", -4),
        ("-A2^A3", -8),
    ],
)
def test_explicit_negation_cases_unchanged(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)
