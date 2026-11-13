"""Acceptance tests: `reference`, `reference_expr`, `result` and `boolean` rule kinds.

Fixture formulas are written as stored inside .xlsx files (without the leading
'='). Submission formulas are written WITHOUT cached values unless stated, so
their results must come from the tool's own evaluation.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_sheeteval import checklist_cells, make, manifest_cells, run, simple  # noqa: E402
from test_gating_flags_threshold import threshold_fixture  # noqa: E402
from xlsxbuild import Formula  # noqa: E402


def F(text, cached=None):
    return Formula(text, cached)


def ann(kind, points=5, tolerance=None, mode=None, alternates=None, target=None,
        depends=None):
    text = ""
    if alternates is not None:
        text += "alternates: [%s]\n" % ", ".join('"%s"' % a for a in alternates)
    text += "rule:\n  kind: %s\n  points: %s\n" % (kind, points)
    if tolerance is not None:
        text += "  tolerance: %s\n" % tolerance
    if mode is not None:
        text += "  mode: %s\n" % mode
    if target is not None:
        text += '  target: "%s"\n' % target
    if depends is not None:
        text += "  depends: [%s]\n" % ", ".join('"%s"' % d for d in depends)
    return text


def score(res):
    lines = [l for l in res.stdout.splitlines() if l.startswith("Assignment Score:")]
    assert len(lines) == 1, res.stdout + res.stderr
    return lines[0]


def nonblank(text):
    return [l for l in text.splitlines() if l.strip()]


def graded(tmp_path, key, sub, *extra):
    """Run with score and report files; return (result, earned text, report lines)."""
    sf = tmp_path / "score.txt"
    rpt = tmp_path / "report.txt"
    res = run(key, sub, "--score-file", sf, "--report-file", rpt, *extra)
    assert res.returncode == 0, res.stderr
    return res, sf.read_text(), nonblank(rpt.read_text(encoding="utf-8"))


def line_re(outcome, coord, earned, possible, suffix=""):
    return re.compile(
        r"^  \[%s\] \S+ %s: %s / %s%s$"
        % (outcome, re.escape(coord), re.escape(earned), re.escape(possible), re.escape(suffix))
    )


def assert_match(pattern, line):
    assert pattern.match(line), line


def with_sibling(key_cells, sub_cells, comments, kind):
    """Add a correct 1-point rule of `kind` at Z9 (proves the kind is graded, not skipped)."""
    key_cells, sub_cells, comments = dict(key_cells), dict(sub_cells), dict(comments)
    if kind == "boolean":
        key_cells["Z9"] = True
        sub_cells["Z9"] = True
        comments["Z9"] = ann("boolean", 1)
    elif kind == "result":
        key_cells["Z9"] = 0
        key_cells["Z10"] = 77
        sub_cells["Z9"] = 77
        comments["Z9"] = ann("result", 1, target="Z10")
    else:  # reference / reference_expr
        key_cells["Z8"] = 3
        key_cells["Z9"] = F("Z8*2", 6)
        sub_cells["Z8"] = 5
        sub_cells["Z9"] = F("Z8+Z8")
        comments["Z9"] = ann(kind, 1)
    return key_cells, sub_cells, comments


def sib(tmp_path, key_cells, sub_cells, comments, kind, **kw):
    k, s, c = with_sibling(key_cells, sub_cells, comments, kind)
    return simple(tmp_path, k, s, c, **kw)


# ======================================================== reference kind


def test_reference_plain_value_consistent_with_own_inputs_passes(tmp_path):
    # Key formula A1+A2 evaluated with submission values 10+20 = 30.
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3)},
        {"A1": 10, "A2": 20, "A3": 30},
        {"A3": ann("reference", 4)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"
    assert res.stderr.strip() == ""


def test_reference_answer_key_value_is_not_the_expectation(tmp_path):
    # Submission copies the key's value (3) but its own inputs give 30.
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3)},
        {"A1": 10, "A2": 20, "A3": 3},
        {"A3": ann("reference", 4)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"


def test_reference_submission_formula_is_evaluated(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("SUM(A1:A2)", 3), "B1": F("A1*A2", 2)},
        {"A1": 4, "A2": 5, "A3": F("A2+A1"), "B1": F("A1*A2+1")},
        {"A3": ann("reference", 4), "B1": ann("reference", 2)},
    )
    res, got, lines = graded(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 4 / 6"
    assert_match(line_re("CORRECT", "A3", "4", "4"), lines[1])
    assert_match(line_re("INCORRECT", "B1", "0", "2"), lines[2])


def test_reference_inputs_that_are_formulas_are_resolved(tmp_path):
    # Submission A2 is itself a formula (no cached value): A2 = A1*10 = 20; A3 = A1+A2 = 22.
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3)},
        {"A1": 2, "A2": F("A1*10"), "A3": 22},
        {"A3": ann("reference", 4)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_reference_tolerance(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1/A2", 0.5), "B1": F("A1/A2", 0.5)},
        {"A1": 1, "A2": 3, "A3": 0.33, "B1": 0.3},
        {"A3": ann("reference", 4, tolerance=0.01), "B1": ann("reference", 2, tolerance=0.01)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 6"


def test_reference_alternate_formula_matches(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3), "D1": F("A1-A2", -1), "D2": F("A1*A2", 2)},
        {"A1": 3, "A2": 4, "A3": 12},
        {"A3": ann("reference", 4, alternates=["D1", "D2"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_reference_no_alternate_matches(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3), "D1": F("A1*A2", 2)},
        {"A1": 3, "A2": 4, "A3": 13},
        {"A3": ann("reference", 4, alternates=["D1"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"


def test_reference_answer_key_without_formula_warns_and_scores_zero(tmp_path):
    key, sub = sib(
        tmp_path,
        {"A1": 1, "A3": 2},
        {"A1": 1, "A3": 2},
        {"A3": ann("reference", 4)},
        "reference",
    )
    res, got, _ = graded(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_reference_unsupported_function_warns_and_scores_zero(tmp_path):
    key, sub = sib(
        tmp_path,
        {"A1": 4, "A3": F("FOOBARFN(A1)", 2)},
        {"A1": 4, "A3": 2},
        {"A3": ann("reference", 4)},
        "reference",
    )
    res, got, _ = graded(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_reference_parse_error_warns_and_scores_zero(tmp_path):
    key, sub = sib(
        tmp_path,
        {"A1": 4, "A3": F("A1+*(", 2)},
        {"A1": 4, "A3": 4},
        {"A3": ann("reference", 4)},
        "reference",
    )
    res, got, _ = graded(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_reference_circular_submission_inputs_warn_and_score_zero(tmp_path):
    key, sub = sib(
        tmp_path,
        {"B1": 1, "B2": 1, "A3": F("B1+1", 2)},
        {"B1": F("B2"), "B2": F("B1"), "A3": 2},
        {"A3": ann("reference", 4)},
        "reference",
    )
    res, got, _ = graded(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_reference_failure_in_penalty_mode_scores_zero(tmp_path):
    key, sub = sib(
        tmp_path,
        {"A1": 1, "A3": 2},
        {"A1": 1, "A3": 99},
        {"A3": ann("reference", 4, mode="penalty")},
        "reference",
    )
    res, got, _ = graded(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_reference_penalty_mode(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3), "B1": F("A1*A2", 2), "C1": 10},
        {"A1": 3, "A2": 4, "A3": 7, "B1": 13, "C1": 10},
        {"A3": ann("reference", 2, mode="penalty"), "B1": ann("reference", -3, mode="penalty"),
         "C1": ann("literal", 10)},
    )
    res, got, lines = graded(tmp_path, key, sub)
    assert got == "7\n"
    assert_match(line_re("CORRECT", "A3", "0", "2"), lines[1])
    assert_match(line_re("INCORRECT", "B1", "-3", "3"), lines[2])


# ======================================================== reference_expr kind


def test_reference_expr_equivalent_formula_passes(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3)},
        {"A1": 10, "A2": 20, "A3": F("SUM(A1:A2)")},
        {"A3": ann("reference_expr", 4)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"
    assert res.stderr.strip() == ""


def test_reference_expr_wrong_formula_fails(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3)},
        {"A1": 10, "A2": 20, "A3": F("A1*A2")},
        {"A3": ann("reference_expr", 4)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"


def test_reference_expr_plain_value_fails_without_warning(tmp_path):
    key, sub = sib(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3)},
        {"A1": 10, "A2": 20, "A3": 30},
        {"A3": ann("reference_expr", 4)},
        "reference_expr",
    )
    res, got, lines = graded(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 1 / 5"
    assert res.stderr.strip() == ""
    assert_match(line_re("INCORRECT", "A3", "0", "4"), lines[1])


def test_reference_plain_value_passes_where_reference_expr_fails(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3), "B3": F("A1+A2", 3)},
        {"A1": 10, "A2": 20, "A3": 30, "B3": 30},
        {"A3": ann("reference", 4), "B3": ann("reference_expr", 2)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 6"


def test_reference_expr_tolerance(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1/A2", 0.5)},
        {"A1": 1, "A2": 3, "A3": F("ROUND(A1/A2,2)")},
        {"A3": ann("reference_expr", 4, tolerance=0.01)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_reference_expr_alternate_formula_matches(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3), "D1": F("A1*A2", 2)},
        {"A1": 3, "A2": 4, "A3": F("A2*A1")},
        {"A3": ann("reference_expr", 4, alternates=["D1"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_reference_expr_answer_key_without_formula_warns(tmp_path):
    key, sub = sib(
        tmp_path,
        {"A1": 1, "A3": 2},
        {"A1": 1, "A3": F("A1+1")},
        {"A3": ann("reference_expr", 4)},
        "reference_expr",
    )
    res, got, _ = graded(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_reference_expr_unsupported_function_warns(tmp_path):
    key, sub = sib(
        tmp_path,
        {"A1": 4, "A3": F("FOOBARFN(A1)", 2)},
        {"A1": 4, "A3": F("A1/2")},
        {"A3": ann("reference_expr", 4)},
        "reference_expr",
    )
    res, got, _ = graded(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


# ======================================================== boolean kind


def test_boolean_truthy_values_pass(tmp_path):
    cells = {"A1": True, "A2": 1, "A3": -2.5, "A4": "TRUE", "A5": "true", "A6": "Yes",
             "A7": "yes"}
    key, sub = simple(
        tmp_path,
        {c: False for c in cells},
        cells,
        {c: ann("boolean", 1) for c in cells},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 7 / 7"
    assert res.stderr.strip() == ""


def test_boolean_falsy_values_fail_without_warning(tmp_path):
    cells = {"A1": False, "A2": 0, "A3": "false", "A4": "no", "A5": "y", "A6": "maybe",
             "A7": 0.0}
    comments = {c: ann("boolean", 1) for c in list(cells) + ["A8"]}  # A8 empty
    key, sub = sib(
        tmp_path,
        {c: True for c in comments},
        cells,
        comments,
        "boolean",
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 1 / 9"
    assert res.stderr.strip() == ""


def test_boolean_ignores_answer_key_value(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": True, "A2": False},
        {"A1": False, "A2": True},
        {"A1": ann("boolean", 2), "A2": ann("boolean", 3)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 3 / 5"


def test_boolean_formula_cell_uses_displayed_value(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 5, "A2": F("A1>3", True), "A3": F("A1<3", False)},
        {"A1": 5, "A2": F("A1>3", True), "A3": F("A1<3", False)},
        {"A2": ann("boolean", 2), "A3": ann("boolean", 3)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 2 / 5"


def test_boolean_tolerance_not_applicable(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": True},
        {"A1": 0},
        {"A1": ann("boolean", 2, tolerance=5)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 2"


def test_boolean_penalty_mode(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": True, "A2": True, "C1": 10},
        {"A1": "yes", "A2": "no", "C1": 10},
        {"A1": ann("boolean", 2, mode="penalty"), "A2": ann("boolean", 3, mode="penalty"),
         "C1": ann("literal", 10)},
    )
    res, got, lines = graded(tmp_path, key, sub)
    assert got == "7\n"
    assert_match(line_re("CORRECT", "A1", "0", "2"), lines[1])
    assert_match(line_re("INCORRECT", "A2", "-3", "3"), lines[2])


# ======================================================== result kind


def test_result_matches_target_value(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 0, "D10": 42},
        {"A1": 42},
        {"A1": ann("result", 4, target="D10")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"
    assert res.stderr.strip() == ""


def test_result_graded_cell_key_value_not_used(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 7, "D10": 42},
        {"A1": 7},
        {"A1": ann("result", 4, target="D10")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"


def test_result_target_lowercase_coordinate(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 0, "D10": 42},
        {"A1": 42},
        {"A1": ann("result", 4, target="d10")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_result_target_formula_uses_its_value(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 0, "D9": 21, "D10": F("D9*2", 42)},
        {"A1": 42},
        {"A1": ann("result", 4, target="D10")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_result_numeric_tolerance(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 0, "B1": 0, "D10": 100},
        {"A1": 100.5, "B1": 101},
        {"A1": ann("result", 4, tolerance=0.5, target="D10"),
         "B1": ann("result", 2, tolerance=0.5, target="D10")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 6"


def test_result_exact_numeric_without_tolerance(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 0, "B1": 0, "D10": 100},
        {"A1": 100, "B1": 100.001},
        {"A1": ann("result", 4, target="D10"), "B1": ann("result", 2, target="D10")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 6"


def test_result_string_exact_equality(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": "", "B1": "", "D10": "Profit"},
        {"A1": "Profit", "B1": "profit"},
        {"A1": ann("result", 4, tolerance=5, target="D10"),
         "B1": ann("result", 2, tolerance=5, target="D10")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 6"


def test_result_alternate_targets(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 0, "B1": 0, "C1": 0, "D10": 1, "D11": 2, "D12": 3},
        {"A1": 3, "B1": 2, "C1": 4},
        {"A1": ann("result", 4, target="D10", alternates=["D11", "D12"]),
         "B1": ann("result", 2, target="D10", alternates=["D11", "D12"]),
         "C1": ann("result", 1, target="D10", alternates=["D11", "D12"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 6 / 7"


def test_result_missing_target_warns_and_is_excluded_from_max(tmp_path):
    key, sub = sib(
        tmp_path,
        {"A1": 5, "D10": 5},
        {"A1": 5},
        {"A1": ann("result", 4)},
        "result",
    )
    res, got, _ = graded(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 1 / 1"
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_result_invalid_target_warns_and_scores_zero(tmp_path):
    key, sub = sib(
        tmp_path,
        {"A1": 5},
        {"A1": 5},
        {"A1": ann("result", 4, target="not a cell")},
        "result",
    )
    res, got, _ = graded(tmp_path, key, sub)
    assert got == "1\n"
    assert res.stderr.strip() != ""


def test_result_penalty_mode(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 0, "A2": 0, "D10": 9, "C1": 10},
        {"A1": 9, "A2": 8, "C1": 10},
        {"A1": ann("result", 2, mode="penalty", target="D10"),
         "A2": ann("result", 3, mode="penalty", target="D10"),
         "C1": ann("literal", 10)},
    )
    res, got, lines = graded(tmp_path, key, sub)
    assert got == "7\n"
    assert_match(line_re("CORRECT", "A1", "0", "2"), lines[1])
    assert_match(line_re("INCORRECT", "A2", "-3", "3"), lines[2])


# ======================================================== interactions


def test_new_kinds_report_lines_and_log(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": F("A1+A2", 3), "B3": F("A1+A2", 3), "C1": True,
         "D1": 0, "D10": 8},
        {"A1": 3, "A2": 4, "A3": 7, "B3": F("A1+A2"), "C1": "no", "D1": 8},
        {"A3": ann("reference", 1), "B3": ann("reference_expr", 2),
         "C1": ann("boolean", 3), "D1": ann("result", 4, target="D10")},
    )
    res, got, lines = graded(tmp_path, key, sub, "--log")
    assert score(res) == "Assignment Score: 7 / 10"
    assert lines[0] == "Sheet 'Budget':"
    assert_match(line_re("CORRECT", "A3", "1", "1"), lines[1])
    assert_match(line_re("CORRECT", "B3", "2", "2"), lines[2])
    assert_match(line_re("INCORRECT", "C1", "0", "3"), lines[3])
    assert_match(line_re("CORRECT", "D1", "4", "4"), lines[4])
    assert lines[5] == "Sheet 'Budget': 7 / 10"
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert "LOG Budget.A3: reference CORRECT" in logs
    assert "LOG Budget.B3: reference_expr CORRECT" in logs
    assert "LOG Budget.C1: boolean INCORRECT" in logs
    assert "LOG Budget.D1: result CORRECT" in logs


def test_new_kinds_prereq_gating(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": True, "A2": 0, "D10": 5, "A3": F("A2*2", 0)},
        {"A1": "no", "A2": 5, "A3": 10},
        {"A1": ann("boolean", 1), "A2": ann("result", 2, target="D10", depends=["A1"]),
         "A3": ann("reference", 3, depends=["A1"])},
    )
    res, got, lines = graded(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 6"
    assert_match(line_re("INCORRECT", "A1", "0", "1"), lines[1])
    assert_match(line_re("PREREQ", "A2", "0", "2", " (requires A1)"), lines[2])
    assert_match(line_re("PREREQ", "A3", "0", "3", " (requires A1)"), lines[3])


def test_new_kinds_prereq_met(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": True, "A2": 0, "D10": 5, "A3": F("A2*2", 0)},
        {"A1": "yes", "A2": 5, "A3": F("A2+A2")},
        {"A1": ann("boolean", 1), "A2": ann("result", 2, target="D10", depends=["A1"]),
         "A3": ann("reference_expr", 3, depends=["A2"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 6 / 6"


def test_new_kinds_fatal_failure_halts_sheet(tmp_path):
    for kind_cells in [
        ({"A1": True}, {"A1": 0}, ann("boolean", 2)),
        ({"A1": 0, "D10": 3}, {"A1": 4}, ann("result", 2, target="D10")),
        ({"B1": 1, "A1": F("B1+1", 2)}, {"B1": 5, "A1": 2}, ann("reference", 2)),
        ({"B1": 1, "A1": F("B1+1", 2)}, {"B1": 5, "A1": 6}, ann("reference_expr", 2)),
    ]:
        key_cells, sub_cells, comment = kind_cells
        key_cells = dict(key_cells, A2=1)
        sub_cells = dict(sub_cells, A2=1)
        d = tmp_path / comment.split()[2]  # directory named after the kind
        d.mkdir()
        key, sub = simple(
            d, key_cells, sub_cells,
            {"A1": comment, "A2": ann("literal", 3)},
            flags=["F", None],
        )
        res, got, lines = graded(d, key, sub)
        assert score(res) == "Assignment Score: 0 / 5", comment
        assert_match(line_re("INCORRECT", "A1", "0", "2"), lines[1])
        assert_match(line_re("SKIPPED", "A2", "0", "3"), lines[2])


def test_new_kinds_concealed_labels(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": True, "B1": 0, "D10": 5, "A3": F("C1*2", 2), "C1": 1, "C2": F("C1+1", 2)},
        {"A1": True, "B1": 5, "A3": 2, "C1": 1, "C2": F("C1*2")},
        {"A1": ann("boolean", 1), "B1": ann("result", 2, target="D10"),
         "A3": ann("reference", 3), "C2": ann("reference_expr", 4)},
        coords=["A1", "B1", "A3", "C2"],
        flags=["C", "C", "C", "C"],
    )
    res, got, lines = graded(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 10 / 10"
    for i, pts in enumerate(["1", "2", "3", "4"], start=1):
        assert_match(line_re("CORRECT", "[concealed]", pts, pts), lines[i])


def test_new_kinds_count_toward_min_score(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 5, "Not enough.",
        {"A1": True, "B1": 0, "D10": 5},
        {"A1": True, "B1": 4},
        {"A1": ann("boolean", 3), "B1": ann("result", 4, target="D10")},
    )
    res, got, lines = graded(tmp_path, key, sub)
    assert lines == [
        "Sheet 'Budget':",
        "  Not enough.",
        "Sheet 'Budget': 0 / 7",
        "Total: 0 / 7",
    ]


def test_new_kinds_meet_min_score(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 5, "Not enough.",
        {"A1": True, "B1": 0, "D10": 5},
        {"A1": True, "B1": 5},
        {"A1": ann("boolean", 3), "B1": ann("result", 4, target="D10")},
    )
    res, got, lines = graded(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 7 / 7"
    assert "  Not enough." not in lines
