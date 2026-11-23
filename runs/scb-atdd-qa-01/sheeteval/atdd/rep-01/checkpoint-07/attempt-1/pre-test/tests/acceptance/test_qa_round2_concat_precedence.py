"""QA round 2: operator_precedence_matrix still failing.

The spec lists operator precedence from highest to lowest: "parentheses, unary
negation, exponentiation, multiplication and division, addition and
subtraction, comparisons, and string concatenation".  String concatenation
(`&`) therefore binds *looser* than comparisons: `=2&3>1` is `2&(3>1)` and
comparisons inside it yield 1/0, giving the text "21".
"""
import pytest

from test_formula_kinds import F, grade
from test_scoring_report import ann, score_line


CONCAT_CASES = [
    ("=2&3>1", "21"),            # 2 & (3>1)       not ("23">1)
    ("=1&2=12", "10"),           # 1 & (2=12)      not ("12"=12)
    ('="a"&1+1>1', "a1"),        # "a" & ((1+1)>1) not ("a2">1)
    ("=A1&A2<A3", "41"),         # 4 & (7<10)
    ("=1+2&3*2", "36"),          # arithmetic binds tighter than &
    ("=2^2&1<0", "40"),          # 2^2 & (1<0)
]


@pytest.mark.parametrize("formula,expected", CONCAT_CASES)
def test_concat_binds_looser_than_comparison(runner, formula, expected):
    cells = {"A1": 4, "A2": 7, "A3": 10, "B9": F(formula, expected)}
    res = grade(
        runner,
        {"B9": expected},
        {"B9": ann(5, kind="computed")},
        ["B9"],
        cells,
    )
    assert score_line(res) == "Assignment Score: 5 / 5", (formula, res.stdout, res.stderr)
