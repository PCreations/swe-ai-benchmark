"""QA round 3 (checkpoint 7): operator_precedence_matrix (checkpoint 3)
still failing.

Earlier rounds settled associativity, unary minus, booleans, float
precision, key formulas without cached values, 15-digit concatenation and
negative zero.  An untested part of a precedence matrix remains: chained
comparison operators, which share the lowest precedence and are
left-associative.  The checkpoint-3 spec has comparisons yield 1 / 0 (see
test_checkpoint3.test_operators, e.g. `A3>A2` -> 1), so a comparison result
then feeds the next comparison as the number 1 or 0:

    A1<A2<A3  ==  (1<2)<3  ==  1<3  ==  1

The current engine treats the intermediate TRUE as a boolean, which ranks
above every number (spreadsheet type ordering), so `TRUE<3` is FALSE and
the row fails.

Expected values are numbers (1 / 0) in the answer key.  A TRUE/FALSE
result already matches a key holding 1 / 0, so these tests stay compatible
with test_qa4_precedence_booleans.
"""
import pytest

from conftest import run_cli
from test_checkpoint3 import computed_case

# DATA: A1=1, A2=2, A3=3, A4=4, A5=10

CHAINED = [
    ("A1<A2<A3", 1),          # (1) < 3
    ("A3<A2<A1", 1),          # (0) < 1
    ("A3>A2>A1", 0),          # (1) > 1
    ("A1<A2=A1", 1),          # (1) = 1
    ("A3=A3=A1", 1),          # (1) = 1
    ("A1+A2=A3=A1", 1),       # (3=3) = 1
    ("A2*A3>A4<=A1", 1),      # (6>4) <= 1
    ("A5<A1<>A1", 1),         # (0) <> 1
    ("A3>A2>=A1+A1", 0),      # (1) >= 2
]


@pytest.mark.parametrize("formula,expected", CHAINED)
def test_chained_comparisons_left_associative_numeric(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)


def test_chained_comparison_wrong_value_rejected(tmp_path):
    key, sub = computed_case(tmp_path, "A1<A2<A3", 0)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n", res
