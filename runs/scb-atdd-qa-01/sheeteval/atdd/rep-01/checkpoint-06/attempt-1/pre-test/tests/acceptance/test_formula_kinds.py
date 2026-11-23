"""Acceptance tests: `expression` and `computed` rule kinds and the formula engine."""
import pytest

from test_scoring_report import ann, basic_key, score_line, sub
from xlsx_builder import Formula


def F(text, cached=0):
    """Formula cell; `text` may include the leading '='."""
    return Formula(text[1:] if text.startswith("=") else text, cached)


def grade(runner, key_cells, comments, rows, sub_cells, *extra):
    key = basic_key(runner, key_cells, comments, rows)
    s = sub(runner, sub_cells)
    res = runner.run(key, s, *extra)
    assert res.returncode == 0, res.stdout + res.stderr
    return res


def warnings(res):
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    # Formula kinds must be recognised, never skipped as an unknown kind.
    assert not any("unknown rule kind" in l.lower() for l in lines), res.stderr
    return lines


# ---------------------------------------------------------------- expression


def test_expression_identical_formula_passes(runner):
    res = grade(
        runner,
        {"A1": 1, "A2": 2, "B2": F("=A1+A2", 3)},
        {"B2": ann(5, kind="expression")},
        ["B2"],
        {"A1": 1, "A2": 2, "B2": F("=A1+A2", 3)},
    )
    assert score_line(res) == "Assignment Score: 5 / 5"


def test_expression_case_and_whitespace_insensitive(runner):
    res = grade(
        runner,
        {"A1": 1, "A2": 2, "A3": 3, "B2": F("=SUM(A1:A3)", 6)},
        {"B2": ann(4, kind="expression")},
        ["B2"],
        {"A1": 1, "A2": 2, "A3": 3, "B2": F("= sum( a1:a3 )", 6)},
    )
    assert score_line(res) == "Assignment Score: 4 / 4"


def test_expression_structural_difference_fails(runner):
    res = grade(
        runner,
        {"A1": 1, "A2": 2, "B2": F("=A1+A2", 3), "B3": F("=A1*A2", 2)},
        {"B2": ann(5, kind="expression"), "B3": ann(2, kind="expression")},
        ["B2", "B3"],
        {"A1": 1, "A2": 2, "B2": F("=A2+A1", 3), "B3": F("=A1*A2", 2)},
    )
    assert score_line(res) == "Assignment Score: 2 / 7"


def test_expression_plain_value_submission_fails_without_warning(runner):
    res = grade(
        runner,
        {"A1": 1, "A2": 2, "B2": F("=A1+A2", 3)},
        {"B2": ann(5, kind="expression")},
        ["B2"],
        {"A1": 1, "A2": 2, "B2": 3},
    )
    assert score_line(res) == "Assignment Score: 0 / 5"
    assert warnings(res) == []


def test_expression_key_without_formula_warns_and_scores_zero(runner):
    res = grade(
        runner,
        {"A1": 1, "A2": 2, "B2": 3, "B3": 7},
        {"B2": ann(5, kind="expression"), "B3": ann(2)},
        ["B2", "B3"],
        {"A1": 1, "A2": 2, "B2": F("=A1+A2", 3), "B3": 7},
    )
    assert score_line(res) == "Assignment Score: 2 / 7"
    assert warnings(res), res.stderr


def test_expression_key_without_formula_penalty_scores_zero(runner):
    res = grade(
        runner,
        {"A1": 1, "A2": 2, "B2": 3, "B3": 7},
        {"B2": ann(5, kind="expression", mode="penalty"), "B3": ann(2)},
        ["B2", "B3"],
        {"A1": 1, "A2": 2, "B2": F("=A1+A2", 3), "B3": 7},
    )
    assert score_line(res) == "Assignment Score: 2 / 2"
    assert warnings(res), res.stderr


def test_expression_alternate_formula_matches(runner):
    res = grade(
        runner,
        {"A1": 4, "B2": F("=A1*2", 8), "D2": F("=A1+A1", 8)},
        {"B2": ann(3, kind="expression", alternates=["D2"])},
        ["B2"],
        {"A1": 4, "B2": F("=a1 + a1", 8)},
    )
    assert score_line(res) == "Assignment Score: 3 / 3"


def test_expression_alternate_no_match_fails(runner):
    res = grade(
        runner,
        {"A1": 4, "B2": F("=A1*2", 8), "D2": F("=A1+A1", 8)},
        {"B2": ann(3, kind="expression", alternates=["D2"])},
        ["B2"],
        {"A1": 4, "B2": F("=2*A1", 8)},
    )
    assert score_line(res) == "Assignment Score: 0 / 3"


def test_expression_tolerance_has_no_effect(runner):
    res = grade(
        runner,
        {"A1": 1, "B2": F("=A1+1", 2)},
        {"B2": ann(5, kind="expression", tolerance=10)},
        ["B2"],
        {"A1": 1, "B2": F("=A1+1.0001", 2.0001)},
    )
    assert score_line(res) == "Assignment Score: 0 / 5"


def test_expression_penalty_mode(runner):
    res = grade(
        runner,
        {"A1": 1, "B2": F("=A1*3", 3), "B3": F("=A1*4", 4), "B4": 9},
        {
            "B2": ann(2, kind="expression", mode="penalty"),
            "B3": ann(-3, kind="expression", mode="penalty"),
            "B4": ann(9),
        },
        ["B2", "B3", "B4"],
        {"A1": 1, "B2": F("=A1*3", 3), "B3": F("=A1*5", 5), "B4": 9},
    )
    assert score_line(res) == "Assignment Score: 6 / 9"


# ---------------------------------------------------------------- computed


def test_computed_basic_passes(runner):
    res = grade(
        runner,
        {"B2": 19},
        {"B2": ann(5, kind="computed")},
        ["B2"],
        {"A1": 1, "A2": 2, "A3": 3, "B2": F("=A1+A2*A3^2", 19)},
    )
    assert score_line(res) == "Assignment Score: 5 / 5"


def test_computed_wrong_result_fails(runner):
    res = grade(
        runner,
        {"B2": 19},
        {"B2": ann(5, kind="computed")},
        ["B2"],
        {"A1": 1, "A2": 2, "A3": 3, "B2": F("=(A1+A2)*A3", 9)},
    )
    assert score_line(res) == "Assignment Score: 0 / 5"


def test_computed_plain_value_fails_without_warning(runner):
    res = grade(
        runner,
        {"B2": 19},
        {"B2": ann(5, kind="computed")},
        ["B2"],
        {"A1": 1, "A2": 2, "A3": 3, "B2": 19},
    )
    assert score_line(res) == "Assignment Score: 0 / 5"
    assert warnings(res) == []


def test_computed_uses_submission_cell_values(runner):
    # Key sheet has A1 = 1, but the submission's A1 = 5; evaluation uses submission values.
    res = grade(
        runner,
        {"A1": 1, "B2": 10, "B3": 2},
        {"B2": ann(4, kind="computed"), "B3": ann(1, kind="computed")},
        ["B2", "B3"],
        {"A1": 5, "B2": F("=A1*2", 10), "B3": F("=A1*2", 10)},
    )
    assert score_line(res) == "Assignment Score: 4 / 5"


def test_computed_reference_to_formula_cell(runner):
    res = grade(
        runner,
        {"B2": 14},
        {"B2": ann(3, kind="computed")},
        ["B2"],
        {"A1": 3, "A2": 4, "A4": F("=A1+A2", 7), "B2": F("=A4*2", 14)},
    )
    assert score_line(res) == "Assignment Score: 3 / 3"


def test_computed_tolerance(runner):
    res = grade(
        runner,
        {"B2": 3.33, "B3": 3.33},
        {"B2": ann(2, kind="computed", tolerance=0.01), "B3": ann(5, kind="computed")},
        ["B2", "B3"],
        {"A1": 10, "A2": 3, "B2": F("=A1/A2", 10 / 3), "B3": F("=A1/A2", 10 / 3)},
    )
    assert score_line(res) == "Assignment Score: 2 / 7"


def test_computed_tolerance_boundary_inclusive(runner):
    res = grade(
        runner,
        {"B2": 10},
        {"B2": ann(2, kind="computed", tolerance=2)},
        ["B2"],
        {"A1": 4, "B2": F("=A1*3", 12)},
    )
    assert score_line(res) == "Assignment Score: 2 / 2"


def test_computed_alternate_value(runner):
    res = grade(
        runner,
        {"B2": 10, "D2": 20, "B3": 10, "D3": 20},
        {
            "B2": ann(3, kind="computed", alternates=["D2"]),
            "B3": ann(4, kind="computed", alternates=["D3"]),
        },
        ["B2", "B3"],
        {"A1": 10, "B2": F("=A1*2", 20), "B3": F("=A1*3", 30)},
    )
    assert score_line(res) == "Assignment Score: 3 / 7"


def test_computed_penalty_mode(runner):
    res = grade(
        runner,
        {"B2": 6, "B3": 6, "B4": 1},
        {
            "B2": ann(2, kind="computed", mode="penalty"),
            "B3": ann(5, kind="computed", mode="penalty"),
            "B4": ann(10),
        },
        ["B2", "B3", "B4"],
        {"A1": 3, "B2": F("=A1*2", 6), "B3": F("=A1+2", 5), "B4": 1},
    )
    assert score_line(res) == "Assignment Score: 5 / 10"


FUNCTION_CASES = [
    ("=SUM(A1:A5)", 21),
    ("=sum(a1:a3, 10)", 31),
    ("=SUM(A1:B2)", 23),
    ("=AVERAGE(A1:A4)", 5.25),
    ("=MIN(A1:A5)", 0),
    ("=MAX(A1:A5, 3)", 10),
    ("=COUNT(A1:A6)", 5),
    ('=COUNTIF(A1:A5, ">5")', 2),
    ('=COUNTIF(A1:A5, "<>0")', 3),
    ("=COUNTIF(A1:A5, 10)", 1),
    ("=ABS(C1)", 7.5),
    ("=ROUND(C2, 2)", 3.14),
    ("=ROUND(C2, 0)", 3),
    ("=INT(C3)", 7),
    ("=MOD(A3, 3)", 1),
    ("=IF(A3>5, 100, 200)", 100),
    ("=IF(A1>5, 100, 200)", 200),
    ("=If(A5, 1, 2)", 2),
    ("=(A3>5)+(A3<5)+(A3=10)", 2),
    ("=A3>=10", 1),
    ("=A3<>10", 0),
    ("=A1+A2*A3", 74),
    ("=(A1+A2)*A3", 110),
    ("=2^3^2", 512),  # QA: exponentiation is right-associative
    ("=A3-A2-A1", -1),
    ("=A3/A1/2", 1.25),
    ("=-A1+A3", 6),
    ("=-2^2", 4),
    ("=AA1+B1", 105),
    ("=aa1*2", 200),
    ("=ROUND(SUM(A1:A3)/9, 1)", 2.3),
]


@pytest.mark.parametrize("formula,expected", FUNCTION_CASES)
def test_computed_formula_evaluation(runner, formula, expected):
    cells = {
        "A1": 4, "A2": 7, "A3": 10, "A4": 0, "A5": 0, "A6": "text",
        "B1": 5, "B2": 7,
        "C1": -7.5, "C2": 3.14159, "C3": 7.8,
        "AA1": 100,
        "B9": F(formula, expected),
    }
    res = grade(
        runner,
        {"B9": expected},
        {"B9": ann(5, kind="computed", tolerance="0.000001")},
        ["B9"],
        cells,
    )
    assert score_line(res) == "Assignment Score: 5 / 5", (formula, res.stderr)


@pytest.mark.parametrize("formula,expected", FUNCTION_CASES[:2])
def test_computed_formula_evaluation_wrong_expected_fails(runner, formula, expected):
    cells = {"A1": 4, "A2": 7, "A3": 10, "A4": 0, "A5": 0, "B9": F(formula, expected)}
    res = grade(
        runner,
        {"B9": expected + 1},
        {"B9": ann(5, kind="computed")},
        ["B9"],
        cells,
    )
    assert score_line(res) == "Assignment Score: 0 / 5"


# ---------------------------------------------------------------- error paths


def test_unsupported_function_warns_with_name_and_cell(runner):
    res = grade(
        runner,
        {"B2": 4, "B3": 1},
        {"B2": ann(5, kind="computed"), "B3": ann(1)},
        ["B2", "B3"],
        {"A1": 4, "A2": 5, "B2": F("=VLookup(A1, A1:A2, 1)", 4), "B3": 1},
    )
    assert score_line(res) == "Assignment Score: 1 / 6"
    assert any("VLookup" in l and "B2" in l for l in warnings(res)), res.stderr


def test_unsupported_function_penalty_scores_zero(runner):
    res = grade(
        runner,
        {"B2": 4, "B3": 1},
        {"B2": ann(5, kind="computed", mode="penalty"), "B3": ann(1)},
        ["B2", "B3"],
        {"A1": 4, "B2": F("=Sqrt(A1)", 2), "B3": 1},
    )
    assert score_line(res) == "Assignment Score: 1 / 1"
    assert any("Sqrt" in l for l in warnings(res)), res.stderr


def test_circular_reference_warns_and_scores_zero(runner):
    res = grade(
        runner,
        {"B2": 1, "B3": 1},
        {"B2": ann(5, kind="computed"), "B3": ann(1)},
        ["B2", "B3"],
        {"B2": F("=C2+1", 1), "C2": F("=B2+1", 0), "B3": 1},
    )
    assert score_line(res) == "Assignment Score: 1 / 6"
    assert warnings(res), res.stderr


def test_self_reference_penalty_scores_zero(runner):
    res = grade(
        runner,
        {"B2": 1, "B3": 1},
        {"B2": ann(5, kind="computed", mode="penalty"), "B3": ann(1)},
        ["B2", "B3"],
        {"B2": F("=B2+1", 1), "B3": 1},
    )
    assert score_line(res) == "Assignment Score: 1 / 1"
    assert warnings(res), res.stderr


@pytest.mark.parametrize("formula", ["=(A1+2", "=A1+*2", "=SUM(A1:A2"])
def test_malformed_formula_warns_and_scores_zero(runner, formula):
    res = grade(
        runner,
        {"B2": 3, "B3": 1},
        {"B2": ann(5, kind="computed"), "B3": ann(1)},
        ["B2", "B3"],
        {"A1": 1, "A2": 2, "B2": F(formula, 3), "B3": 1},
    )
    assert score_line(res) == "Assignment Score: 1 / 6"
    assert warnings(res), res.stderr


def test_malformed_formula_penalty_scores_zero(runner):
    res = grade(
        runner,
        {"B2": 3, "B3": 1},
        {"B2": ann(5, kind="computed", mode="penalty"), "B3": ann(1)},
        ["B2", "B3"],
        {"A1": 1, "B2": F("=(A1+2", 3), "B3": 1},
    )
    assert score_line(res) == "Assignment Score: 1 / 1"
    assert warnings(res), res.stderr


def test_quiet_warnings_suppresses_formula_warnings(runner):
    res = grade(
        runner,
        {"B2": 4},
        {"B2": ann(5, kind="computed")},
        ["B2"],
        {"A1": 4, "B2": F("=Foo(A1)", 4)},
        "--quiet-warnings",
    )
    assert score_line(res) == "Assignment Score: 0 / 5"
    assert warnings(res) == []
