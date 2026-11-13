"""Acceptance tests: `expression` and `computed` rule kinds and the formula engine.

Fixture formulas are written as stored inside .xlsx files (without the leading
'='); spreadsheet readers expose them as '=...'. Submission formulas used for
`computed` are written WITHOUT cached values so the result must come from the
tool's own evaluation.
"""
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_sheeteval import make, manifest_cells, checklist_cells, run, simple  # noqa: E402
from xlsxbuild import Formula  # noqa: E402


def ann(kind, points=5, tolerance=None, mode=None, alternates=None):
    text = ""
    if alternates is not None:
        text += "alternates: [%s]\n" % ", ".join('"%s"' % a for a in alternates)
    text += "rule:\n  kind: %s\n  points: %s\n" % (kind, points)
    if tolerance is not None:
        text += "  tolerance: %s\n" % tolerance
    if mode is not None:
        text += "  mode: %s\n" % mode
    return text


def score(res):
    lines = [l for l in res.stdout.splitlines() if l.startswith("Assignment Score:")]
    assert len(lines) == 1, res.stdout + res.stderr
    return lines[0]


def earned(tmp_path, key, sub, *extra):
    """Run and return (result, earned-points text from the score file)."""
    sf = tmp_path / "score.txt"
    res = run(key, sub, "--score-file", sf, *extra)
    assert res.returncode == 0, res.stderr
    return res, sf.read_text()


def F(text, cached=None):
    return Formula(text, cached)


def simple_plus(tmp_path, key_cells, sub_cells, comments, sibling="computed"):
    """Like simple(), plus a correct 1-point sibling rule of the given formula kind at Y9.

    The sibling proves the formula kinds are actually graded (not skipped as unknown).
    """
    key_cells, sub_cells, comments = dict(key_cells), dict(sub_cells), dict(comments)
    if sibling == "computed":
        key_cells["Y9"] = 4
        sub_cells["Y9"] = F("2*2")
    else:
        key_cells["Y9"] = F("2*2", 4)
        sub_cells["Y9"] = F("2 * 2", 4)
    comments["Y9"] = ann(sibling, 1)
    return simple(tmp_path, key_cells, sub_cells, comments)


# ======================================================== expression kind


def test_expression_identical_formula_passes(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("SUM(A1:A2)", 3)},
        {"A1": 1, "A2": 2, "A3": F("SUM(A1:A2)", 3)},
        {"A3": ann("expression", 4)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"
    assert res.stderr.strip() == ""


def test_expression_case_insensitive(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("SUM(A1:A2)", 3)},
        {"A1": 1, "A2": 2, "A3": F("sum(a1:a2)", 3)},
        {"A3": ann("expression", 4)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_expression_whitespace_insensitive(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1*2+A2", 4), "B1": F("SUM(A1:A2)", 3)},
        {"A1": 1, "A2": 2, "A3": F("A1 * 2 +  A2", 4), "B1": F("SUM( A1:A2 )", 3)},
        {"A3": ann("expression", 4), "B1": ann("expression", 1)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 5 / 5"


def test_expression_structural_difference_fails(tmp_path):
    # Same computed value, different formula text.
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3), "B1": F("SUM(A1:A2)", 3)},
        {"A1": 1, "A2": 2, "A3": F("A2+A1", 3), "B1": F("A1+A2", 3)},
        {"A3": ann("expression", 4), "B1": ann("expression", 1)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 5"


def test_expression_different_reference_fails(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 5, "A2": 5, "A3": F("A1*2", 10)},
        {"A1": 5, "A2": 5, "A3": F("A2*2", 10)},
        {"A3": ann("expression", 4)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"


def test_expression_submission_plain_value_fails_without_warning(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("SUM(A1:A2)", 3)},
        {"A1": 1, "A2": 2, "A3": 3},
        {"A3": ann("expression", 4)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"
    assert res.stderr.strip() == ""


def test_expression_submission_empty_cell_fails(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A3": F("A1+1", 2)},
        {"A1": 1},
        {"A3": ann("expression", 4)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"


def test_expression_tolerance_has_no_effect(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A3": F("A1+1", 2)},
        {"A1": 1, "A3": F("A1+1.0001", 2.0001)},
        {"A3": ann("expression", 4, tolerance=100)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"


def test_expression_answer_key_without_formula_warns_and_scores_zero(tmp_path):
    key, sub = simple_plus(
        tmp_path,
        {"A1": 1, "A3": 2, "B1": 7},
        {"A1": 1, "A3": F("A1+1", 2), "B1": 7},
        {"A3": ann("expression", 4), "B1": ann("literal", 3)},
        sibling="expression",
    )
    res, got = earned(tmp_path, key, sub)
    assert got == "4\n"
    assert res.stderr.strip() != ""


def test_expression_answer_key_without_formula_penalty_scores_zero(tmp_path):
    key, sub = simple_plus(
        tmp_path,
        {"A1": 1, "A3": 2},
        {"A1": 1, "A3": F("A1+5", 6)},
        {"A3": ann("expression", 4, mode="penalty")},
        sibling="expression",
    )
    res, got = earned(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_expression_alternate_formula_matches(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("SUM(A1:A2)", 3), "D1": F("A1+A2", 3), "D2": F("A2+A1", 3)},
        {"A1": 1, "A2": 2, "A3": F("a2 + a1", 3)},
        {"A3": ann("expression", 4, alternates=["D1", "D2"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_expression_no_alternate_matches_fails(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("SUM(A1:A2)", 3), "D1": F("A1+A2", 3)},
        {"A1": 1, "A2": 2, "A3": F("A1*1+A2", 3)},
        {"A3": ann("expression", 4, alternates=["D1"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"


def test_expression_penalty_mode(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": F("A1*2", 2), "A3": F("A1*3", 3)},
        {"A1": 1, "A2": F("A1*2", 2), "A3": F("A1+A1+A1", 3)},
        {"A2": ann("expression", 2, mode="penalty"), "A3": ann("expression", 3, mode="penalty")},
    )
    res, got = earned(tmp_path, key, sub)
    assert score(res) == "Assignment Score: -3 / 0"
    assert got == "-3\n"


def test_expression_report_and_log(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": F("A1*2", 2), "A3": F("A1*3", 3)},
        {"A1": 1, "A2": F("a1*2", 2), "A3": F("A1*4", 4)},
        {"A2": ann("expression", 2), "A3": ann("expression", 3)},
    )
    rpt = tmp_path / "r.txt"
    res = run(key, sub, "--report-file", rpt, "--log")
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Assignment Score: 2 / 5\n"
    lines = [l for l in rpt.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert re.match(r"^  \[CORRECT\] .*A2.*: 2 / 2$", lines[1]), lines
    assert re.match(r"^  \[INCORRECT\] .*A3.*: 0 / 3$", lines[2]), lines
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert logs == ["LOG Budget.A2: expression CORRECT", "LOG Budget.A3: expression INCORRECT"]


# ======================================================== computed kind: basics


def test_computed_sum_range_passes(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A4": 60},
        {"A1": 10, "A2": 20, "A3": 30, "A4": F("SUM(A1:A3)")},
        {"A4": ann("computed", 5)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 5 / 5"
    assert res.stderr.strip() == ""


def test_computed_uses_submission_values(tmp_path):
    # Submission inputs differ from the key's, so the result differs: incorrect.
    key, sub = simple(
        tmp_path,
        {"A1": 10, "A2": 20, "A3": 30, "A4": 60},
        {"A1": 10, "A2": 20, "A3": 31, "A4": F("SUM(A1:A3)")},
        {"A4": ann("computed", 5)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 5"


def test_computed_different_formula_same_value_passes(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A4": F("SUM(A1:A3)", 60)},
        {"A1": 10, "A2": 20, "A3": 30, "A4": F("A1+A2+A3")},
        {"A4": ann("computed", 5)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 5 / 5"


def test_computed_plain_value_fails_without_warning(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A4": 60},
        {"A1": 10, "A2": 20, "A3": 30, "A4": 60},
        {"A4": ann("computed", 5)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 5"
    assert res.stderr.strip() == ""


def test_computed_plain_value_penalty_subtracts(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A4": 60},
        {"A4": 60},
        {"A4": ann("computed", 2.5, mode="penalty")},
    )
    res, got = earned(tmp_path, key, sub)
    assert score(res) == "Assignment Score: -2.5 / 0"
    assert got == "-2.5\n"


def test_computed_tolerance(tmp_path):
    key, sub = simple(
        tmp_path,
        {"B1": 3.33, "B2": 3.3},
        {"A1": 10, "B1": F("A1/3"), "B2": F("A1/3")},
        {"B1": ann("computed", 2, tolerance=0.01), "B2": ann("computed", 3, tolerance=0.01)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 2 / 5"


def test_computed_tolerance_boundary_inclusive(tmp_path):
    key, sub = simple(
        tmp_path,
        {"B1": 10},
        {"A1": 4, "B1": F("A1*3")},
        {"B1": ann("computed", 2, tolerance=2)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 2 / 2"


def test_computed_no_tolerance_is_exact(tmp_path):
    key, sub = simple(
        tmp_path,
        {"B1": 10},
        {"A1": 10.5, "B1": F("A1*1")},
        {"B1": ann("computed", 2)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 2"


def test_computed_alternates_first_match(tmp_path):
    key, sub = simple(
        tmp_path,
        {"B1": 100, "D1": 200, "D2": 21},
        {"A1": 7, "B1": F("A1*3")},
        {"B1": ann("computed", 4, alternates=["D1", "D2"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_computed_alternates_with_tolerance(tmp_path):
    key, sub = simple(
        tmp_path,
        {"B1": 100, "D1": 20.6, "B2": 100, "D2": 20.4},
        {"A1": 7, "B1": F("A1*3"), "B2": F("A1*3")},
        {
            "B1": ann("computed", 4, tolerance=0.5, alternates=["D1"]),
            "B2": ann("computed", 1, tolerance=0.5, alternates=["D2"]),
        },
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 5"


def test_computed_penalty_mode(tmp_path):
    key, sub = simple(
        tmp_path,
        {"B1": 21, "B2": 22},
        {"A1": 7, "B1": F("A1*3"), "B2": F("A1*3")},
        {"B1": ann("computed", 4, mode="penalty"), "B2": ann("computed", 1, mode="penalty")},
    )
    res, got = earned(tmp_path, key, sub)
    assert score(res) == "Assignment Score: -1 / 0"
    assert got == "-1\n"


def test_computed_report_and_log(tmp_path):
    key, sub = simple(
        tmp_path,
        {"B1": 21, "B2": 22},
        {"A1": 7, "B1": F("A1*3"), "B2": F("A1*3")},
        {"B1": ann("computed", 4), "B2": ann("computed", 1)},
    )
    rpt = tmp_path / "r.txt"
    res = run(key, sub, "--report-file", rpt, "--log")
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Assignment Score: 4 / 5\n"
    lines = [l for l in rpt.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert re.match(r"^  \[CORRECT\] .*B1.*: 4 / 4$", lines[1]), lines
    assert re.match(r"^  \[INCORRECT\] .*B2.*: 0 / 1$", lines[2]), lines
    assert lines[-1] == "Total: 4 / 5"
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert logs == ["LOG Budget.B1: computed CORRECT", "LOG Budget.B2: computed INCORRECT"]


def test_computed_mixed_with_literal(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 5, "B1": 25, "C1": F("A1*5", 25)},
        {"A1": 5, "B1": F("A1^2"), "C1": F("A1*5", 25)},
        {"A1": ann("literal", 1), "B1": ann("computed", 2), "C1": ann("expression", 3)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 6 / 6"


# ======================================================== evaluation engine


def computed_case(tmp_path, formula, expected, inputs=None, tolerance=None):
    sub_cells = dict(inputs or {})
    sub_cells["Z1"] = F(formula)
    key, sub = simple(
        tmp_path, {"Z1": expected}, sub_cells, {"Z1": ann("computed", 1, tolerance=tolerance)}
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    return res


EVAL_CASES = [
    # arithmetic & precedence
    ("1+2*3", 7, None),
    ("(1+2)*3", 9, None),
    ("10-4-3", 3, None),
    ("100/10/5", 2, None),
    ("2^10", 1024, None),
    ("2^3^2", 64, None),           # left-associative, spreadsheet style
    ("-2^2", 4, None),             # unary negation binds tighter than ^
    ("-A1+10", 7, {"A1": 3}),
    ("2*-3", -6, None),
    ("1+2*3^2", 19, None),
    ("A1/B1", 2.5, {"A1": 5, "B1": 2}),
    ("1.5*2", 3, None),
    # comparisons -> 1 / 0
    ("A1>5", 1, {"A1": 6}),
    ("A1>5", 0, {"A1": 5}),
    ("A1>=5", 1, {"A1": 5}),
    ("A1<5", 0, {"A1": 5}),
    ("A1<=5", 1, {"A1": 5}),
    ("A1=5", 1, {"A1": 5}),
    ("A1<>5", 0, {"A1": 5}),
    ("(A1>1)+(A1>2)+(A1>10)", 2, {"A1": 3}),
    ("1+2=3", 1, None),
    # concatenation
    ('IF("ab"&"cd"="abcd",1,0)', 1, None),
    ('IF(A1&B1="xy",5,6)', 5, {"A1": "x", "B1": "y"}),
    # case-insensitive refs and functions
    ("sum(a1:a3)", 6, {"A1": 1, "A2": 2, "A3": 3}),
    ("Sum(A1, a2)", 3, {"A1": 1, "A2": 2}),
    # multi-letter columns
    ("BC42*2", 14, {"BC42": 7}),
    # ranges
    ("SUM(A1:B2)", 10, {"A1": 1, "B1": 2, "A2": 3, "B2": 4}),
    ("SUM(A1:C1, A2, 100)", 112, {"A1": 1, "B1": 2, "C1": 3, "A2": 6}),
    ("SUM(A1:A5)", 4, {"A1": 1, "A2": "text", "A4": 3}),
    ("AVERAGE(A1:A4)", 2.5, {"A1": 1, "A2": 2, "A3": 3, "A4": 4}),
    ("AVERAGE(A1:A5)", 2, {"A1": 1, "A2": "text", "A3": 3}),
    ("MIN(A1:A3)", -2, {"A1": 5, "A2": -2, "A3": 9}),
    ("MAX(A1:A3, 20)", 20, {"A1": 5, "A2": -2, "A3": 9}),
    ("MAX(A1:A3)", 9, {"A1": 5, "A2": -2, "A3": 9}),
    ("COUNT(A1:A6)", 3, {"A1": 5, "A2": "x", "A3": 9, "A5": 0}),
    # COUNTIF
    ('COUNTIF(A1:A5,">5")', 2, {"A1": 1, "A2": 6, "A3": 5, "A4": 10, "A5": 3}),
    ('COUNTIF(A1:A5,"<>0")', 3, {"A1": 0, "A2": 6, "A3": 0, "A4": 10, "A5": 3}),
    ("COUNTIF(A1:A5,5)", 2, {"A1": 5, "A2": 6, "A3": 5, "A4": 10, "A5": 3}),
    ('COUNTIF(A1:A5,">=5")', 3, {"A1": 5, "A2": 6, "A3": 4, "A4": 10, "A5": 3}),
    ('COUNTIF(A1:A5,"<5")', 2, {"A1": 5, "A2": 6, "A3": 4, "A4": 10, "A5": 3}),
    ('COUNTIF(A1:A4,"apple")', 2, {"A1": "apple", "A2": "pear", "A3": "apple", "A4": 1}),
    # scalar functions
    ("ABS(A1)", 7.5, {"A1": -7.5}),
    ("ABS(3)", 3, None),
    ("ROUND(A1,2)", 3.14, {"A1": 3.14159}),
    ("ROUND(A1,0)", 4, {"A1": 3.7}),
    ("INT(A1)", 7, {"A1": 7.8}),
    ("MOD(10,3)", 1, None),
    ("MOD(A1,A2)", 2, {"A1": 17, "A2": 5}),
    ("IF(A1>5,10,20)", 10, {"A1": 6}),
    ("IF(A1>5,10,20)", 20, {"A1": 2}),
    ("IF(A1,1,2)", 2, {"A1": 0}),
    ("IF(A1,1,2)", 1, {"A1": -3}),
    # nesting
    ("ROUND(AVERAGE(A1:A3)*2,1)", 4.7, {"A1": 1, "A2": 2, "A3": 4.1}),
    ("IF(SUM(A1:A2)>MAX(A1:A2),ABS(-4),MOD(9,4))", 4, {"A1": 1, "A2": 2}),
]


@pytest.mark.parametrize(
    "formula,expected,inputs", EVAL_CASES, ids=["%d:%s" % (i, c[0]) for i, c in enumerate(EVAL_CASES)]
)
def test_evaluation_correct(tmp_path, formula, expected, inputs):
    res = computed_case(tmp_path, formula, expected, inputs, tolerance=1e-9)
    assert score(res) == "Assignment Score: 1 / 1", (formula, res.stderr)
    assert res.stderr.strip() == ""


@pytest.mark.parametrize(
    "formula,wrong,inputs",
    [
        ("1+2*3", 9, None),
        ("A1>5", 1, {"A1": 5}),
        ("SUM(A1:B2)", 3, {"A1": 1, "B1": 2, "A2": 3, "B2": 4}),
        ('COUNTIF(A1:A3,">5")', 3, {"A1": 1, "A2": 6, "A3": 5}),
        ("MIN(A1:A3)", 5, {"A1": 5, "A2": -2, "A3": 9}),
    ],
)
def test_evaluation_wrong_expected_fails(tmp_path, formula, wrong, inputs):
    res = computed_case(tmp_path, formula, wrong, inputs, tolerance=1e-9)
    assert score(res) == "Assignment Score: 0 / 1"


def test_reference_to_formula_cell_is_resolved(tmp_path):
    # A3 is itself an (uncached) formula in the submission.
    key, sub = simple(
        tmp_path,
        {"B1": 12},
        {"A1": 2, "A2": 4, "A3": F("A1+A2"), "B1": F("A3*2")},
        {"B1": ann("computed", 3)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 3 / 3"


def test_evaluation_other_sheet_independent(tmp_path):
    # References resolve on the same sheet: identical coords on another sheet are ignored.
    key_sheets = [
        ("EvalManifest", manifest_cells(["Budget"]), None),
        ("Budget_Checklist", checklist_cells(["B1"]), None),
        ("Budget", {"B1": 10}, {"B1": ann("computed", 2)}),
    ]
    sub_sheets = [
        ("Other", {"A1": 100}, None),
        ("Budget", {"A1": 5, "B1": F("A1*2")}, None),
    ]
    key, sub = make(tmp_path, key_sheets, sub_sheets)
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 2 / 2"


# ======================================================== evaluation failures


def test_unsupported_function_warns_and_scores_zero(tmp_path):
    key, sub = simple(
        tmp_path,
        {"B1": 3, "C1": 1},
        {"A1": 3, "B1": F("VLOOKUP(A1,A1:A2,1)"), "C1": F("A1-2")},
        {"B1": ann("computed", 4), "C1": ann("computed", 1)},
    )
    res, got = earned(tmp_path, key, sub)
    assert got == "1\n"
    assert "VLOOKUP" in res.stderr
    assert "B1" in res.stderr


def test_unsupported_function_name_keeps_original_case(tmp_path):
    key, sub = simple(
        tmp_path,
        {"C7": 3},
        {"A1": 3, "C7": F("MyFunc(A1)+1")},
        {"C7": ann("computed", 4)},
    )
    res, got = earned(tmp_path, key, sub)
    assert got == "0\n"
    assert "MyFunc" in res.stderr
    assert "C7" in res.stderr


def test_unsupported_function_nested_in_supported(tmp_path):
    key, sub = simple(
        tmp_path,
        {"B1": 3},
        {"A1": 3, "B1": F("SUM(A1, Sqrt(A1))")},
        {"B1": ann("computed", 4)},
    )
    res, got = earned(tmp_path, key, sub)
    assert got == "0\n"
    assert "Sqrt" in res.stderr


def test_unsupported_function_penalty_scores_zero(tmp_path):
    key, sub = simple_plus(
        tmp_path,
        {"B1": 3},
        {"A1": 3, "B1": F("TODAY()")},
        {"B1": ann("computed", 4, mode="penalty")},
    )
    res, got = earned(tmp_path, key, sub)
    assert got == "1\n"
    assert "TODAY" in res.stderr


def test_unsupported_function_warning_suppressed_by_quiet(tmp_path):
    key, sub = simple_plus(
        tmp_path,
        {"B1": 3},
        {"A1": 3, "B1": F("VLOOKUP(A1,A1:A2,1)")},
        {"B1": ann("computed", 4)},
    )
    res, got = earned(tmp_path, key, sub, "--quiet-warnings")
    assert got == "1\n"
    assert res.stderr.strip() == ""


@pytest.mark.parametrize("formula", ["SUM(A1,", "1+*2", "(A1+2", "A1+", "SUM(A1))"])
def test_malformed_formula_warns_and_scores_zero(tmp_path, formula):
    key, sub = simple(
        tmp_path,
        {"B1": 3, "C1": 1},
        {"A1": 3, "B1": F(formula), "C1": F("A1-2")},
        {"B1": ann("computed", 4), "C1": ann("computed", 1)},
    )
    res, got = earned(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_malformed_formula_penalty_scores_zero(tmp_path):
    key, sub = simple_plus(
        tmp_path,
        {"B1": 3},
        {"A1": 3, "B1": F("1+*2")},
        {"B1": ann("computed", 4, mode="penalty")},
    )
    res, got = earned(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_circular_reference_self(tmp_path):
    key, sub = simple(
        tmp_path,
        {"B1": 3, "C1": 1},
        {"A1": 3, "B1": F("B1+1"), "C1": F("A1-2")},
        {"B1": ann("computed", 4), "C1": ann("computed", 1)},
    )
    res, got = earned(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_circular_reference_chain(tmp_path):
    key, sub = simple_plus(
        tmp_path,
        {"B1": 3},
        {"A1": F("A2*2"), "A2": F("A3+1"), "A3": F("B1-1"), "B1": F("A1+1")},
        {"B1": ann("computed", 4)},
    )
    res, got = earned(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_circular_reference_through_range_penalty_scores_zero(tmp_path):
    key, sub = simple_plus(
        tmp_path,
        {"A4": 6},
        {"A1": 1, "A2": 2, "A3": 3, "A4": F("SUM(A1:A4)")},
        {"A4": ann("computed", 4, mode="penalty")},
    )
    res, got = earned(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_failures_do_not_affect_other_sheets(tmp_path):
    key_sheets = [
        ("EvalManifest", manifest_cells(["S1", "S2"]), None),
        ("S1_Checklist", checklist_cells(["A2"]), None),
        ("S2_Checklist", checklist_cells(["A2"]), None),
        ("S1", {"A2": 3}, {"A2": ann("computed", 4)}),
        ("S2", {"A2": 6}, {"A2": ann("computed", 2)}),
    ]
    sub_sheets = [
        ("S1", {"A1": 3, "A2": F("FOO(A1)")}, None),
        ("S2", {"A1": 3, "A2": F("A1*2")}, None),
    ]
    key, sub = make(tmp_path, key_sheets, sub_sheets)
    res, got = earned(tmp_path, key, sub)
    assert got == "2\n"
    assert "FOO" in res.stderr
