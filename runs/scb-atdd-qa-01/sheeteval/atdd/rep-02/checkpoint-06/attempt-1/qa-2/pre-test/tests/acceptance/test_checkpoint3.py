"""Acceptance tests for sheeteval checkpoint 3: formula-based rule kinds
`expression` and `computed`, and the formula evaluation engine."""
import re

import pytest

from conftest import build_key, build_submission, run_cli
from xlsx_builder import Formula

SCORE_RE = re.compile(r"^Assignment Score: (\S+) / (\S+)$")


def ann(kind="computed", points=5, tolerance=None, mode=None, alternates=None):
    text = ""
    if alternates is not None:
        text += "alternates: [" + ", ".join(f'"{a}"' for a in alternates) + "]\n"
    text += f"rule:\n  kind: {kind}\n  points: {points}\n"
    if tolerance is not None:
        text += f"  tolerance: {tolerance}\n"
    if mode is not None:
        text += f"  mode: {mode}\n"
    return text


def score_line(res):
    lines = res.stdout.splitlines()
    assert len(lines) == 1, res
    m = SCORE_RE.match(lines[0])
    assert m, res
    return m.group(1), m.group(2)


def make_case(tmp_path, key_cells, sub_cells, comments, checklist, sheet="Sheet1"):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[(sheet, key_cells, comments)],
        checklists={sheet: [["number"]] + [[c] for c in checklist]},
    )
    sub = build_submission(tmp_path / "sub.xlsx", [(sheet, sub_cells)])
    return key, sub


DATA = {"A1": 1, "A2": 2, "A3": 3, "A4": 4, "A5": 10}


def computed_case(tmp_path, formula, expected, cached=0, data=None, tolerance=None, points=5):
    data = dict(DATA if data is None else data)
    key_cells = dict(data)
    key_cells["B2"] = expected
    sub_cells = dict(data)
    sub_cells["B2"] = Formula(formula, cached)
    return make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("computed", points=points, tolerance=tolerance)}, ["B2"],
    )


# ---------------------------------------------------------------- computed: basics


def test_computed_correct_formula_passes(tmp_path):
    key, sub = computed_case(tmp_path, "SUM(A1:A3)", 6, cached=6)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"
    assert res.stderr == ""


def test_computed_wrong_formula_fails(tmp_path):
    key, sub = computed_case(tmp_path, "SUM(A1:A2)", 6, cached=3)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"


def test_computed_evaluates_formula_not_cached_value(tmp_path):
    # Cached value is wrong; evaluation of the formula gives the right answer.
    key, sub = computed_case(tmp_path, "A1+A2+A3", 6, cached=999)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_computed_cached_value_alone_is_not_enough(tmp_path):
    # Cached value matches, but the formula evaluates to something else.
    key, sub = computed_case(tmp_path, "A1+A2", 6, cached=6)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"


def test_computed_uses_submission_values(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[("Sheet1", {"A1": 1, "A2": 2, "B2": 30}, {"B2": ann("computed")})],
        checklists={"Sheet1": [["number"], ["B2"]]},
    )
    sub = build_submission(
        tmp_path / "sub.xlsx",
        [("Sheet1", {"A1": 10, "A2": 20, "B2": Formula("A1+A2", 30)})],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_computed_plain_value_fails_without_warning(tmp_path):
    key_cells = dict(DATA, B2=6)
    sub_cells = dict(DATA, B2=6)
    key, sub = make_case(tmp_path, key_cells, sub_cells, {"B2": ann("computed")}, ["B2"])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"
    assert res.stderr == ""


def test_computed_key_formula_cell_uses_its_value(tmp_path):
    key_cells = dict(DATA, B2=Formula("SUM(A1:A4)", 10))
    sub_cells = dict(DATA, B2=Formula("A1+A2+A3+A4", 10))
    key, sub = make_case(tmp_path, key_cells, sub_cells, {"B2": ann("computed")}, ["B2"])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_computed_log_line(tmp_path):
    key, sub = computed_case(tmp_path, "A1*A5", 10, cached=10)
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Sheet1.B2: computed CORRECT"
    ]


def test_computed_references_chain_of_formulas(tmp_path):
    data = {"A1": 2, "A2": Formula("A1*3", 6)}
    key, sub = computed_case(tmp_path, "A2+1", 7, cached=7, data=data)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


# ---------------------------------------------------------------- operators


@pytest.mark.parametrize(
    "formula,expected",
    [
        ("A2+A3*A4", 14),
        ("(A2+A3)*A4", 20),
        ("A5-A4-A3", 3),
        ("A5/A4", 2.5),
        ("A5/A2/A2", 2.5),
        ("A2^A3", 8),
        ("-A3+A5", 7),
        ("A5-(-A3)", 13),
        ("2*A3^2", 18),
        ("A5 - A2 * A3 + A4 / A2", 6),
        ("1.5+A1", 2.5),
        ("A3>A2", 1),
        ("A3<A2", 0),
        ("A3>=A3", 1),
        ("A3<=A2", 0),
        ("A3=A3", 1),
        ("A3<>A3", 0),
        ("A3<>A4", 1),
        ("A1+A2>A3", 0),
        ("a2*b1+a5", 10),
    ],
)
def test_operators(tmp_path, formula, expected):
    data = dict(DATA, B1=0)
    key, sub = computed_case(tmp_path, formula, expected, data=data)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)


def test_operator_wrong_result_fails(tmp_path):
    # Precedence matters: 2+3*4 = 14, not 20.
    key, sub = computed_case(tmp_path, "A2+A3*A4", 20)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"


def test_string_concatenation(tmp_path):
    data = {"A1": "foo", "A2": "bar"}
    key, sub = computed_case(tmp_path, "A1&A2", "foobar", cached="foobar", data=data)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_string_literal_concatenation(tmp_path):
    data = {"A1": "foo"}
    key, sub = computed_case(tmp_path, 'A1&"-x"', "foo-x", cached="foo-x", data=data)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


# ---------------------------------------------------------------- functions


@pytest.mark.parametrize(
    "formula,expected",
    [
        ("SUM(A1:A5)", 20),
        ("SUM(A1,A2,A5)", 13),
        ("SUM(A1:A2,A4:A5,100)", 117),
        ("SUM(A1:B2)", 3 + 7 + 8),
        ("sum(a1:a3)", 6),
        ("Sum(A1:A3)", 6),
        ("SUM(A1:A6)", 20),
        ("AVERAGE(A1:A4)", 2.5),
        ("AVERAGE(A1:A5)", 4),
        ("MIN(A1:A5)", 1),
        ("MIN(A2:A5,-7)", -7),
        ("MAX(A1:A5)", 10),
        ("MAX(A1:A3,A4)", 4),
        ("COUNT(A1:A6)", 5),
        ("COUNT(C1:C2)", 1),
        ('COUNTIF(A1:A5,">2")', 3),
        ('COUNTIF(A1:A5,"<>3")', 4),
        ('COUNTIF(A1:A5,"<=2")', 2),
        ('COUNTIF(A1:A5,">=10")', 1),
        ('COUNTIF(A1:A5,"<3")', 2),
        ("COUNTIF(A1:A5,3)", 1),
        ("ABS(A1-A5)", 9),
        ("ABS(A5)", 10),
        ("ROUND(A5/A3,2)", 3.33),
        ("ROUND(3.14159,3)", 3.142),
        ("ROUND(A5/A3,0)", 3),
        ("INT(7.8)", 7),
        ("INT(A5/A3)", 3),
        ("MOD(A5,A3)", 1),
        ("MOD(17,5)", 2),
        ("IF(A5>5,A1,A2)", 1),
        ("IF(A1>5,A1,A2)", 2),
        ("IF(0,A1,A2)", 2),
        ("IF(A3,A4,A5)", 4),
        ("SUM(A1:A3)*2+MAX(A4,A5)", 22),
        ("IF(SUM(A1:A2)=3,ROUND(A5/A4,1),0)", 2.5),
        ("abs(-a3)", 3),
    ],
)
def test_functions(tmp_path, formula, expected):
    if formula == "SUM(A1:B2)":
        # The 2-D range must not include the graded cell, so grade D9 instead.
        data = {"A1": 3, "A2": 7, "B1": 8, "C5": "x"}
        key_cells = dict(data, D9=expected)
        sub_cells = dict(data, D9=Formula(formula, 0))
        key, sub = make_case(tmp_path, key_cells, sub_cells, {"D9": ann("computed")}, ["D9"])
    else:
        data = dict(DATA, C1="text", C2=7)
        key, sub = computed_case(tmp_path, formula, expected, data=data)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)


def test_countif_exact_text_match(tmp_path):
    data = {"A1": "yes", "A2": "no", "A3": "yes", "A4": "maybe"}
    key, sub = computed_case(tmp_path, 'COUNTIF(A1:A4,"yes")', 2, data=data)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_countif_not_equal_zero(tmp_path):
    data = {"A1": 0, "A2": 5, "A3": 0, "A4": -1}
    key, sub = computed_case(tmp_path, 'COUNTIF(A1:A4,"<>0")', 2, data=data)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_sum_and_count_ignore_text_cells(tmp_path):
    data = {"A1": 1, "A2": "hello", "A3": 4}
    key, sub = computed_case(tmp_path, "SUM(A1:A3)+COUNT(A1:A3)*100", 205, data=data)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_range_in_lowercase_and_reversed_case(tmp_path):
    key, sub = computed_case(tmp_path, "max(a1:A5)", 10)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


# ---------------------------------------------------------------- computed: tolerance


def test_computed_tolerance_within(tmp_path):
    key, sub = computed_case(tmp_path, "A5/A3", 3.33, tolerance=0.01)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_computed_tolerance_boundary_inclusive(tmp_path):
    key, sub = computed_case(tmp_path, "A5+A1", 10.5, tolerance=0.5)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_computed_tolerance_outside(tmp_path):
    key, sub = computed_case(tmp_path, "A5/A3", 3.3, tolerance=0.01)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"


def test_computed_no_tolerance_exact(tmp_path):
    key, sub = computed_case(tmp_path, "A5/A3", 3.33)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"


# ---------------------------------------------------------------- computed: alternates / penalty


def test_computed_alternate_value_matches(tmp_path):
    key_cells = dict(DATA, B2=100, D5=20)
    sub_cells = dict(DATA, B2=Formula("SUM(A1:A5)", 20))
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("computed", points=4, alternates=["D5"])}, ["B2"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 4 / 4\n"


def test_computed_no_alternate_matches(tmp_path):
    key_cells = dict(DATA, B2=100, D5=21)
    sub_cells = dict(DATA, B2=Formula("SUM(A1:A5)", 20))
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("computed", points=4, alternates=["D5"])}, ["B2"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 4\n"


def test_computed_penalty_incorrect(tmp_path):
    key_cells = dict(DATA, B2=6)
    sub_cells = dict(DATA, B2=Formula("A1+A2", 3))
    key, sub = make_case(
        tmp_path, key_cells, sub_cells, {"B2": ann("computed", points=3, mode="penalty")}, ["B2"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: -3 / 0\n"


def test_computed_penalty_correct(tmp_path):
    key_cells = dict(DATA, B2=6, B3=1)
    sub_cells = dict(DATA, B2=Formula("SUM(A1:A3)", 6), B3=1)
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("computed", points=3, mode="penalty"), "B3": ann("literal", points=2)},
        ["B2", "B3"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 2 / 2\n"


def test_computed_penalty_plain_value_fails(tmp_path):
    key_cells = dict(DATA, B2=6)
    sub_cells = dict(DATA, B2=6)
    key, sub = make_case(
        tmp_path, key_cells, sub_cells, {"B2": ann("computed", points=3, mode="penalty")}, ["B2"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: -3 / 0\n"
    assert res.stderr == ""


# ---------------------------------------------------------------- expression kind


def expr_case(tmp_path, key_formula, sub_value, points=5, mode=None, extra_key=None, alternates=None):
    key_cells = dict(DATA, B2=key_formula)
    if extra_key:
        key_cells.update(extra_key)
    sub_cells = dict(DATA, B2=sub_value)
    return make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("expression", points=points, mode=mode, alternates=alternates)}, ["B2"],
    )


def test_expression_identical_passes(tmp_path):
    key, sub = expr_case(tmp_path, Formula("SUM(A1:A3)", 6), Formula("SUM(A1:A3)", 6))
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"
    assert res.stderr == ""


def test_expression_case_insensitive(tmp_path):
    key, sub = expr_case(tmp_path, Formula("SUM(A1:A3)", 6), Formula("sum(a1:a3)", 6))
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_expression_whitespace_insensitive(tmp_path):
    key, sub = expr_case(tmp_path, Formula("A1+A2*A3", 7), Formula(" A1 + A2  *  A3 ", 7))
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_expression_whitespace_inside_function_call(tmp_path):
    key, sub = expr_case(tmp_path, Formula("SUM(A1:A3,A5)", 16), Formula("SUM( A1:A3 , A5 )", 16))
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_expression_leading_equals_ignored(tmp_path):
    key, sub = expr_case(tmp_path, Formula("A1+A2", 3), Formula("=A1+A2", 3))
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_expression_different_order_fails(tmp_path):
    # Same value, but structurally different formula text.
    key, sub = expr_case(tmp_path, Formula("A1+A2", 3), Formula("A2+A1", 3))
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"


def test_expression_equivalent_but_different_text_fails(tmp_path):
    key, sub = expr_case(tmp_path, Formula("SUM(A1:A3)", 6), Formula("A1+A2+A3", 6))
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"


def test_expression_extra_parentheses_fail(tmp_path):
    key, sub = expr_case(tmp_path, Formula("A1+A2", 3), Formula("(A1+A2)", 3))
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"


def test_expression_plain_value_fails_without_warning(tmp_path):
    key, sub = expr_case(tmp_path, Formula("SUM(A1:A3)", 6), 6)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"
    assert res.stderr == ""


def test_expression_plain_text_of_formula_fails(tmp_path):
    # A string value that looks like the formula is not a formula.
    key, sub = expr_case(tmp_path, Formula("SUM(A1:A3)", 6), "SUM(A1:A3)")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"


def test_expression_tolerance_has_no_effect(tmp_path):
    key_cells = dict(DATA, B2=Formula("A1+A2", 3))
    sub_cells = dict(DATA, B2=Formula("A1+A3", 4))
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("expression", points=5, tolerance=100)}, ["B2"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"


def test_expression_alternate_formula_matches(tmp_path):
    key, sub = expr_case(
        tmp_path, Formula("A1+A2+A3", 6), Formula("sum(A1:A3)", 6), points=4,
        extra_key={"D5": Formula("SUM(A1:A3)", 6)}, alternates=["D5"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 4 / 4\n"


def test_expression_no_alternate_matches(tmp_path):
    key, sub = expr_case(
        tmp_path, Formula("A1+A2+A3", 6), Formula("A3+A2+A1", 6), points=4,
        extra_key={"D5": Formula("SUM(A1:A3)", 6)}, alternates=["D5"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 4\n"


def test_expression_penalty_incorrect(tmp_path):
    key, sub = expr_case(tmp_path, Formula("A1+A2", 3), Formula("A1-A2", -1), points=2, mode="penalty")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: -2 / 0\n"


def test_expression_penalty_correct(tmp_path):
    key, sub = expr_case(tmp_path, Formula("A1+A2", 3), Formula("a1+a2", 3), points=2, mode="penalty")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 0\n"


def test_expression_log_line(tmp_path):
    key, sub = expr_case(tmp_path, Formula("A1+A2", 3), Formula("A2+A1", 3))
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Sheet1.B2: expression INCORRECT"
    ]


def test_expression_key_without_formula_warns_and_scores_zero(tmp_path):
    key_cells = dict(DATA, B2=3, B3=1)
    sub_cells = dict(DATA, B2=Formula("A1+A2", 3), B3=1)
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("expression", points=5), "B3": ann("literal", points=2)}, ["B2", "B3"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert res.stderr.strip() != ""


def test_expression_key_without_formula_penalty_scores_zero(tmp_path):
    key_cells = dict(DATA, B2=3, B3=1)
    sub_cells = dict(DATA, B2=Formula("A1+A2", 3), B3=1)
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("expression", points=5, mode="penalty"), "B3": ann("literal", points=2)},
        ["B2", "B3"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert res.stderr.strip() != ""


# ---------------------------------------------------------------- evaluation errors


def error_case(tmp_path, formula, mode=None, extra_sub=None):
    """B2: computed rule with a problematic formula; B3: passing computed rule worth 2."""
    key_cells = dict(DATA, B2=6, B3=3)
    sub_cells = dict(DATA, B2=Formula(formula, 6), B3=Formula("A1+A2", 3))
    if extra_sub:
        sub_cells.update(extra_sub)
    return make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("computed", points=5, mode=mode), "B3": ann("computed", points=2)},
        ["B2", "B3"],
    )


def test_unsupported_function_warns_with_name_and_cell(tmp_path):
    key, sub = error_case(tmp_path, "Median(A1:A3)")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert "Median" in res.stderr
    assert "B2" in res.stderr


def test_unsupported_function_name_preserves_case(tmp_path):
    key, sub = error_case(tmp_path, "A1+vLooKup(A1,A1:A3,1)")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert "vLooKup" in res.stderr
    assert "B2" in res.stderr


def test_unsupported_function_nested(tmp_path):
    key, sub = error_case(tmp_path, "SUM(A1,SQRT(A4))")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert "SQRT" in res.stderr


def test_unsupported_function_penalty_scores_zero(tmp_path):
    key, sub = error_case(tmp_path, "MEDIAN(A1:A3)", mode="penalty")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert "MEDIAN" in res.stderr


def test_unsupported_function_warning_quieted(tmp_path):
    key, sub = error_case(tmp_path, "MEDIAN(A1:A3)")
    res = run_cli(key, sub, "--quiet-warnings")
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert res.stderr == ""


@pytest.mark.parametrize("formula", ["SUM(A1:A3", "A1+*A2", "A1+", "(A1+A2))", "SUM(A1,,"])
def test_malformed_formula_warns_and_scores_zero(tmp_path, formula):
    key, sub = error_case(tmp_path, formula)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2", (formula, res)
    assert res.stderr.strip() != ""


def test_malformed_formula_penalty_scores_zero(tmp_path):
    key, sub = error_case(tmp_path, "SUM(A1:A3", mode="penalty")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert res.stderr.strip() != ""


def test_self_reference_circular_warns_and_scores_zero(tmp_path):
    key, sub = error_case(tmp_path, "B2+1")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert res.stderr.strip() != ""


def test_indirect_circular_reference(tmp_path):
    key, sub = error_case(
        tmp_path, "C1+1",
        extra_sub={"C1": Formula("C2*2", 0), "C2": Formula("B2-1", 0)},
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert res.stderr.strip() != ""


def test_circular_reference_via_range(tmp_path):
    key, sub = error_case(tmp_path, "SUM(A1:B3)")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert res.stderr.strip() != ""


def test_circular_reference_penalty_scores_zero(tmp_path):
    key, sub = error_case(tmp_path, "B2*2", mode="penalty")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "2"
    assert res.stderr.strip() != ""


def test_errors_do_not_affect_other_rules(tmp_path):
    key_cells = dict(DATA, B2=6, B3=3, B4=10, B5=Formula("A1+A2", 3))
    sub_cells = dict(
        DATA,
        B2=Formula("FOO(A1)", 0),
        B3=Formula("A1+A2", 3),
        B4=Formula("MAX(A1:A5", 0),
        B5=Formula("a1 + a2", 3),
    )
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {
            "B2": ann("computed", points=1),
            "B3": ann("computed", points=2),
            "B4": ann("computed", points=4),
            "B5": ann("expression", points=8),
        },
        ["B2", "B3", "B4", "B5"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res)[0] == "10"
    assert "FOO" in res.stderr


def test_deterministic_output(tmp_path):
    key, sub = error_case(tmp_path, "MEDIAN(A1:A3)")
    first = run_cli(key, sub)
    second = run_cli(key, sub)
    assert first.stdout == second.stdout
    assert first.stderr == second.stderr
