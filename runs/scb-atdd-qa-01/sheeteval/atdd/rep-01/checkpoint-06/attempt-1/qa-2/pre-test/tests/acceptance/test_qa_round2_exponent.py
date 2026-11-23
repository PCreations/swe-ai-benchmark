"""QA round (formula kinds) 1: exponentiation is right-associative; precedence matrix."""
import pytest

from test_formula_kinds import F, grade
from test_scoring_report import ann, score_line


def _check(runner, formula, expected, cells=None):
    cells = dict(cells or {})
    cells["B9"] = F(formula, expected)
    res = grade(
        runner,
        {"B9": expected},
        {"B9": ann(5, kind="computed", tolerance="0.000001")},
        ["B9"],
        cells,
    )
    assert score_line(res) == "Assignment Score: 5 / 5", (formula, res.stderr)


RIGHT_ASSOC = [
    ("=2^3^2", 512),          # 2^(3^2), not (2^3)^2 = 64
    ("=2^1^3", 2),            # 2^(1^3), not (2^1)^3 = 8
    ("=A1^0.5^2", 2),         # 16^(0.25), not 4^2 = 16
    ("=3^2^0", 3),            # 3^(2^0)=3^1, not (3^2)^0 = 1
]


@pytest.mark.parametrize("formula,expected", RIGHT_ASSOC)
def test_computed_exponent_right_assoc(runner, formula, expected):
    _check(runner, formula, expected, {"A1": 16})


PRECEDENCE_MATRIX = [
    ("=1+2*3", 7),
    ("=(1+2)*3", 9),
    ("=2*3^2", 18),
    ("=(2*3)^2", 36),
    ("=10-4-3", 3),
    ("=24/4/2", 3),
    ("=1+2^3^2", 513),
    ("=2*2^3^2/512", 2),
    ("=1+2^1^3*2", 5),
    ("=-2^2", 4),
    ("=2^-1", 0.5),
    ("=-2^2^3", 256),         # (-2)^(2^3)
    ("=(2^3)^2", 64),
    ("=1+2>2", 1),
    ("=1+2*3=7", 1),
    ("=2^3^2=512", 1),
    ("=2^3^2>100*5", 1),
]


@pytest.mark.parametrize("formula,expected", PRECEDENCE_MATRIX)
def test_operator_precedence_matrix(runner, formula, expected):
    _check(runner, formula, expected)
