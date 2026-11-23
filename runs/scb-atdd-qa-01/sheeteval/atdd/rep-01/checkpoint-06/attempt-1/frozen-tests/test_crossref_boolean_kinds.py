"""Acceptance tests: `reference`, `reference_expr`, `result` and `boolean` rule kinds."""
import pytest

from xlsx_builder import Formula


def F(text, cached=0):
    return Formula(text[1:] if text.startswith("=") else text, cached)


def ann(points, kind, tolerance=None, mode=None, alternates=None, depends=None, target=None):
    text = "rule:\n  kind: %s\n  points: %s\n" % (kind, points)
    if tolerance is not None:
        text += "  tolerance: %s\n" % tolerance
    if mode is not None:
        text += "  mode: %s\n" % mode
    if depends is not None:
        text += "  depends: [%s]\n" % ", ".join('"%s"' % d for d in depends)
    if target is not None:
        text += '  target: "%s"\n' % target
    if alternates is not None:
        text += "alternates: [%s]\n" % ", ".join('"%s"' % a for a in alternates)
    return text


def make_key(runner, key_cells, comments, rows, flags=None, sheet="Budget",
             min_score=None, message=None):
    manifest = {"A1": "name", "A2": sheet}
    if min_score is not None:
        manifest["B1"] = "min-score"
        manifest["B2"] = min_score
    if message is not None:
        manifest["C1"] = "threshold-message"
        manifest["C2"] = message
    checklist = {"A1": "number", "B1": "flags"}
    for i, coord in enumerate(rows, start=2):
        checklist["A%d" % i] = coord
        if flags is not None and flags[i - 2] is not None:
            checklist["B%d" % i] = flags[i - 2]
    return runner.make("key.xlsx", [
        ("EvalManifest", manifest),
        (sheet + "_Checklist", checklist),
        (sheet, key_cells, comments),
    ])


def nonblank(text):
    return [l.rstrip() for l in text.splitlines() if l.strip()]


def run(runner, key_cells, comments, rows, sub_cells, *extra, flags=None,
        min_score=None, message=None):
    key = make_key(runner, key_cells, comments, rows, flags=flags,
                   min_score=min_score, message=message)
    s = runner.make("sub.xlsx", [("Budget", sub_cells)])
    out = runner.tmp / "report.txt"
    res = runner.run(key, s, "--report-file", out, *extra)
    assert res.returncode == 0, res.stdout + res.stderr
    res.report = nonblank(out.read_text(encoding="utf-8"))
    return res


def score(res):
    lines = res.stdout.splitlines()
    assert len(lines) == 1, res.stdout + res.stderr
    return lines[0]


def warnings(res):
    lines = [l for l in res.stderr.splitlines() if l.strip() and not l.startswith("LOG ")]
    assert not any("unknown rule kind" in l.lower() for l in lines), res.stderr
    return lines


# ---------------------------------------------------------------- reference


def test_reference_uses_submission_values_plain_submission_value(runner):
    # Key cached values differ from submission: formula must be evaluated
    # using the submission's A1/A2 (3*4 = 12).
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2)},
              {"B2": ann(5, "reference")}, ["B2"],
              {"A1": 3, "A2": 4, "B2": 12})
    assert score(res) == "Assignment Score: 5 / 5"
    assert warnings(res) == []


def test_reference_mismatch_fails(runner):
    # Submission value equals the key's own value (2) but not the formula
    # evaluated with submission values (12).
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2)},
              {"B2": ann(5, "reference")}, ["B2"],
              {"A1": 3, "A2": 4, "B2": 2})
    assert score(res) == "Assignment Score: 0 / 5"
    assert res.report[1] == "  [INCORRECT] B2 B2: 0 / 5"
    assert warnings(res) == []


def test_reference_submission_formula_is_evaluated(runner):
    # Submission formula evaluates to 12 (cached value is stale).
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2)},
              {"B2": ann(4, "reference")}, ["B2"],
              {"A1": 3, "A2": 4, "B2": F("=A2*A1", 999)})
    assert score(res) == "Assignment Score: 4 / 4"


def test_reference_submission_formula_wrong_result_fails(runner):
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2)},
              {"B2": ann(4, "reference")}, ["B2"],
              {"A1": 3, "A2": 4, "B2": F("=A1+A2", 12)})
    assert score(res) == "Assignment Score: 0 / 4"


def test_reference_with_function_and_range(runner):
    res = run(runner,
              {"A1": 1, "A2": 1, "A3": 1, "B2": F("=SUM(A1:A3)", 3)},
              {"B2": ann(3, "reference")}, ["B2"],
              {"A1": 10, "A2": 20, "A3": 30, "B2": 60})
    assert score(res) == "Assignment Score: 3 / 3"


def test_reference_tolerance(runner):
    res = run(runner,
              {"A1": 1, "B2": F("=A1/3", 0.33), "B3": F("=A1/3", 0.33)},
              {"B2": ann(2, "reference", tolerance=0.01),
               "B3": ann(3, "reference", tolerance=0.001)},
              ["B2", "B3"],
              {"A1": 10, "B2": 3.33, "B3": 3.33})
    assert score(res) == "Assignment Score: 2 / 5"


def test_reference_key_without_formula_warns_and_scores_zero(runner):
    res = run(runner,
              {"A1": 1, "B2": 12, "B3": 7},
              {"B2": ann(5, "reference"), "B3": ann(2, "literal")},
              ["B2", "B3"],
              {"A1": 1, "B2": 12, "B3": 7})
    assert score(res) == "Assignment Score: 2 / 7"
    assert warnings(res), res.stderr


def test_reference_key_without_formula_quiet_warnings(runner):
    res = run(runner,
              {"A1": 1, "B2": 12},
              {"B2": ann(5, "reference")}, ["B2"],
              {"A1": 1, "B2": 12}, "--quiet-warnings")
    assert score(res) == "Assignment Score: 0 / 5"
    assert res.stderr.strip() == ""


def test_reference_alternate_formula_matches(runner):
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2), "D2": F("=A1+A2", 3)},
              {"B2": ann(3, "reference", alternates=["D2"])}, ["B2"],
              {"A1": 3, "A2": 4, "B2": 7})
    assert score(res) == "Assignment Score: 3 / 3"


def test_reference_second_alternate_matches(runner):
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2), "D2": F("=A1+A2", 3),
               "D3": F("=A2-A1", 1)},
              {"B2": ann(3, "reference", alternates=["D2", "D3"])}, ["B2"],
              {"A1": 3, "A2": 4, "B2": 1})
    assert score(res) == "Assignment Score: 3 / 3"


def test_reference_alternates_no_match_fails(runner):
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2), "D2": F("=A1+A2", 3)},
              {"B2": ann(3, "reference", alternates=["D2"])}, ["B2"],
              {"A1": 3, "A2": 4, "B2": 3})
    assert score(res) == "Assignment Score: 0 / 3"


def test_reference_unsupported_function_warns_scores_zero(runner):
    res = run(runner,
              {"A1": 1, "B2": F("=FROBNICATE(A1)", 1), "B3": 7},
              {"B2": ann(5, "reference"), "B3": ann(2, "literal")},
              ["B2", "B3"],
              {"A1": 1, "B2": 1, "B3": 7})
    assert score(res) == "Assignment Score: 2 / 7"
    assert warnings(res), res.stderr


def test_reference_circular_reference_warns_scores_zero(runner):
    res = run(runner,
              {"A1": 1, "B2": F("=A1+1", 2)},
              {"B2": ann(5, "reference")}, ["B2"],
              {"A1": F("=A2", 0), "A2": F("=A1", 0), "B2": 1})
    assert score(res) == "Assignment Score: 0 / 5"
    assert warnings(res), res.stderr


def test_reference_penalty_mode(runner):
    res = run(runner,
              {"A1": 1, "B2": F("=A1*2", 2), "B3": F("=A1*3", 3)},
              {"B2": ann(4, "reference", mode="penalty"),
               "B3": ann(2, "reference", mode="penalty")},
              ["B2", "B3"],
              {"A1": 5, "B2": 10, "B3": 99})
    assert score(res) == "Assignment Score: -2 / 0"


# ---------------------------------------------------------------- reference_expr


def test_reference_expr_submission_formula_passes(runner):
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2)},
              {"B2": ann(5, "reference_expr")}, ["B2"],
              {"A1": 3, "A2": 4, "B2": F("=A1*A2", 12)})
    assert score(res) == "Assignment Score: 5 / 5"
    assert warnings(res) == []


def test_reference_expr_structurally_different_formula_same_value_passes(runner):
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2)},
              {"B2": ann(5, "reference_expr")}, ["B2"],
              {"A1": 3, "A2": 4, "B2": F("=A2*A1+0", 12)})
    assert score(res) == "Assignment Score: 5 / 5"


def test_reference_expr_plain_value_fails_without_warning(runner):
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2)},
              {"B2": ann(5, "reference_expr")}, ["B2"],
              {"A1": 3, "A2": 4, "B2": 12})
    assert score(res) == "Assignment Score: 0 / 5"
    assert res.report[1] == "  [INCORRECT] B2 B2: 0 / 5"
    assert warnings(res) == []


def test_reference_expr_plain_value_penalty(runner):
    res = run(runner,
              {"A1": 1, "B2": F("=A1*2", 2)},
              {"B2": ann(3, "reference_expr", mode="penalty")}, ["B2"],
              {"A1": 3, "B2": 6})
    assert score(res) == "Assignment Score: -3 / 0"


def test_reference_expr_formula_evaluated_not_cached(runner):
    # Cached value says 12 but the formula evaluates to 7.
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2)},
              {"B2": ann(5, "reference_expr")}, ["B2"],
              {"A1": 3, "A2": 4, "B2": F("=A1+A2", 12)})
    assert score(res) == "Assignment Score: 0 / 5"


def test_reference_expr_alternate(runner):
    res = run(runner,
              {"A1": 1, "A2": 2, "B2": F("=A1*A2", 2), "D2": F("=A1+A2", 3)},
              {"B2": ann(3, "reference_expr", alternates=["D2"])}, ["B2"],
              {"A1": 3, "A2": 4, "B2": F("=A1+A2", 7)})
    assert score(res) == "Assignment Score: 3 / 3"


def test_reference_expr_tolerance(runner):
    res = run(runner,
              {"A1": 1, "B2": F("=A1/3", 0.3)},
              {"B2": ann(2, "reference_expr", tolerance=0.01)}, ["B2"],
              {"A1": 10, "B2": F("=ROUND(A1/3,2)", 3.33)})
    assert score(res) == "Assignment Score: 2 / 2"


def test_reference_expr_key_without_formula_warns(runner):
    res = run(runner,
              {"A1": 1, "B2": 2, "B3": 7},
              {"B2": ann(5, "reference_expr"), "B3": ann(2, "literal")},
              ["B2", "B3"],
              {"A1": 1, "B2": F("=A1*2", 2), "B3": 7})
    assert score(res) == "Assignment Score: 2 / 7"
    assert warnings(res), res.stderr


def test_reference_expr_unsupported_function_warns(runner):
    res = run(runner,
              {"A1": 1, "B2": F("=FROBNICATE(A1)", 1)},
              {"B2": ann(5, "reference_expr")}, ["B2"],
              {"A1": 1, "B2": F("=A1", 1)})
    assert score(res) == "Assignment Score: 0 / 5"
    assert warnings(res), res.stderr


# ---------------------------------------------------------------- boolean


@pytest.mark.parametrize("value", [True, 1, -2.5, 0.001, "true", "TRUE", "Yes", "YES", "yes"])
def test_boolean_truthy_values_pass(runner, value):
    res = run(runner, {"B2": "x"}, {"B2": ann(3, "boolean")}, ["B2"], {"B2": value})
    assert score(res) == "Assignment Score: 3 / 3"
    assert warnings(res) == []


@pytest.mark.parametrize("value", [False, 0, 0.0, "false", "no", "y", "1", "truthy", "", None])
def test_boolean_falsy_values_fail_without_warning(runner, value):
    res = run(runner, {"B2": "x"}, {"B2": ann(3, "boolean")}, ["B2"], {"B2": value})
    assert score(res) == "Assignment Score: 0 / 3"
    assert warnings(res) == []


def test_boolean_independent_of_key_value(runner):
    # Answer-key value at the cell is irrelevant; only the submission is asserted.
    res = run(runner, {"B2": False, "B3": True},
              {"B2": ann(2, "boolean"), "B3": ann(5, "boolean")}, ["B2", "B3"],
              {"B2": True, "B3": False})
    assert score(res) == "Assignment Score: 2 / 7"
    assert res.report == [
        "Sheet 'Budget':",
        "  [CORRECT] B2 B2: 2 / 2",
        "  [INCORRECT] B3 B3: 0 / 5",
        "Sheet 'Budget': 2 / 7",
        "Total: 2 / 7",
    ]


def test_boolean_penalty_mode(runner):
    res = run(runner, {"B2": 1, "B3": 1},
              {"B2": ann(2, "boolean", mode="penalty"), "B3": ann(5, "boolean", mode="penalty")},
              ["B2", "B3"], {"B2": "yes", "B3": "nope"})
    assert score(res) == "Assignment Score: -5 / 0"


# ---------------------------------------------------------------- result


def test_result_matches_target(runner):
    res = run(runner, {"B2": 0, "D10": 42},
              {"B2": ann(4, "result", target="D10")}, ["B2"],
              {"B2": 42, "D10": 0})
    assert score(res) == "Assignment Score: 4 / 4"
    assert warnings(res) == []


def test_result_mismatch_fails(runner):
    # Matches the key's own graded cell, but not the target.
    res = run(runner, {"B2": 7, "D10": 42},
              {"B2": ann(4, "result", target="D10")}, ["B2"],
              {"B2": 7, "D10": 42})
    assert score(res) == "Assignment Score: 0 / 4"
    assert res.report[1] == "  [INCORRECT] B2 B2: 0 / 4"


def test_result_target_lowercase_and_formula_target(runner):
    res = run(runner, {"A1": 5, "B2": 0, "D10": F("=A1*2", 10)},
              {"B2": ann(4, "result", target="d10")}, ["B2"],
              {"A1": 5, "B2": 10})
    assert score(res) == "Assignment Score: 4 / 4"


def test_result_tolerance(runner):
    res = run(runner, {"B2": 0, "B3": 0, "D10": 100},
              {"B2": ann(2, "result", target="D10", tolerance=0.5),
               "B3": ann(3, "result", target="D10", tolerance=0.5)},
              ["B2", "B3"], {"B2": 100.5, "B3": 100.6})
    assert score(res) == "Assignment Score: 2 / 5"


def test_result_string_exact_equality(runner):
    res = run(runner, {"B2": "", "B3": "", "D10": "Profit"},
              {"B2": ann(2, "result", target="D10", tolerance=1),
               "B3": ann(3, "result", target="D10", tolerance=1)},
              ["B2", "B3"], {"B2": "Profit", "B3": "profit"})
    assert score(res) == "Assignment Score: 2 / 5"


def test_result_alternates_in_order(runner):
    res = run(runner, {"B2": 0, "B3": 0, "B4": 0, "D10": 1, "E10": 2, "F10": 3},
              {"B2": ann(1, "result", target="D10", alternates=["E10", "F10"]),
               "B3": ann(2, "result", target="D10", alternates=["E10", "F10"]),
               "B4": ann(4, "result", target="D10", alternates=["E10", "F10"])},
              ["B2", "B3", "B4"], {"B2": 2, "B3": 3, "B4": 4})
    assert score(res) == "Assignment Score: 3 / 7"


def test_result_missing_target_warns_and_excluded_from_max(runner):
    res = run(runner, {"B2": 5, "B3": 7},
              {"B2": ann(4, "result"), "B3": ann(2, "literal")}, ["B2", "B3"],
              {"B2": 5, "B3": 7})
    assert score(res) == "Assignment Score: 2 / 2"
    assert warnings(res), res.stderr


def test_result_invalid_target_warns_scores_zero(runner):
    res = run(runner, {"B2": 5, "B3": 7},
              {"B2": ann(4, "result", target="NotACell"), "B3": ann(2, "literal")},
              ["B2", "B3"], {"B2": 5, "B3": 7})
    assert score(res).startswith("Assignment Score: 2 / ")
    assert warnings(res), res.stderr


def test_result_penalty_mode(runner):
    res = run(runner, {"B2": 0, "B3": 0, "D10": 9},
              {"B2": ann(2, "result", target="D10", mode="penalty"),
               "B3": ann(3, "result", target="D10", mode="penalty")},
              ["B2", "B3"], {"B2": 9, "B3": 8})
    assert score(res) == "Assignment Score: -3 / 0"


# ---------------------------------------------------------------- interactions


def test_new_kinds_report_lines(runner):
    res = run(runner,
              {"A1": 1, "B2": F("=A1*2", 2), "B3": F("=A1+1", 2), "B4": 0,
               "B5": 0, "D10": 6},
              {"B2": ann(1, "reference"), "B3": ann(2, "reference_expr"),
               "B4": ann(3, "boolean"), "B5": ann(4, "result", target="D10")},
              ["B2", "B3", "B4", "B5"],
              {"A1": 3, "B2": 6, "B3": 4, "B4": "Yes", "B5": 6})
    assert score(res) == "Assignment Score: 8 / 10"
    assert res.report == [
        "Sheet 'Budget':",
        "  [CORRECT] B2 B2: 1 / 1",
        "  [INCORRECT] B3 B3: 0 / 2",
        "  [CORRECT] B4 B4: 3 / 3",
        "  [CORRECT] B5 B5: 4 / 4",
        "Sheet 'Budget': 8 / 10",
        "Total: 8 / 10",
    ]


def test_dependency_gating_with_new_kinds(runner):
    res = run(runner,
              {"A1": 1, "B2": F("=A1*2", 2), "B3": 0, "B4": 0, "D10": 5},
              {"B2": ann(2, "reference"),
               "B3": ann(3, "boolean", depends=["B2"]),
               "B4": ann(4, "result", target="D10", depends=["B3"])},
              ["B2", "B3", "B4"],
              {"A1": 3, "B2": 5, "B3": True, "B4": 5})
    assert score(res) == "Assignment Score: 0 / 9"
    assert res.report == [
        "Sheet 'Budget':",
        "  [INCORRECT] B2 B2: 0 / 2",
        "  [PREREQ] B3 B3: 0 / 3 (requires B2)",
        "  [PREREQ] B4 B4: 0 / 4 (requires B3)",
        "Sheet 'Budget': 0 / 9",
        "Total: 0 / 9",
    ]


def test_dependency_met_with_new_kinds(runner):
    res = run(runner,
              {"A1": 1, "B2": F("=A1*2", 2), "B3": 0, "B4": 0, "D10": 5},
              {"B2": ann(2, "reference"),
               "B3": ann(3, "boolean", depends=["B2"]),
               "B4": ann(4, "result", target="D10", depends=["B3"])},
              ["B2", "B3", "B4"],
              {"A1": 3, "B2": 6, "B3": True, "B4": 5})
    assert score(res) == "Assignment Score: 9 / 9"


def test_fatal_boolean_failure_halts_sheet(runner):
    res = run(runner, {"B2": 0, "B3": 1, "D10": 1},
              {"B2": ann(2, "boolean"), "B3": ann(3, "result", target="D10")},
              ["B2", "B3"], {"B2": "no", "B3": 1}, flags=["F", None])
    assert score(res) == "Assignment Score: 0 / 5"
    assert res.report == [
        "Sheet 'Budget':",
        "  [INCORRECT] B2 B2: 0 / 2",
        "  [SKIPPED] B3 B3: 0 / 3",
        "Sheet 'Budget': 0 / 5",
        "Total: 0 / 5",
    ]


def test_fatal_reference_expr_plain_value_halts_sheet(runner):
    res = run(runner, {"A1": 1, "B2": F("=A1*2", 2), "B3": 1},
              {"B2": ann(2, "reference_expr"), "B3": ann(3, "boolean")},
              ["B2", "B3"], {"A1": 1, "B2": 2, "B3": True}, flags=["F", None])
    assert score(res) == "Assignment Score: 0 / 5"
    assert res.report[2] == "  [SKIPPED] B3 B3: 0 / 3"


def test_fatal_result_pass_does_not_halt(runner):
    res = run(runner, {"B2": 0, "B3": 1, "D10": 8},
              {"B2": ann(2, "result", target="D10"), "B3": ann(3, "boolean")},
              ["B2", "B3"], {"B2": 8, "B3": True}, flags=["F", None])
    assert score(res) == "Assignment Score: 5 / 5"


def test_concealed_new_kinds(runner):
    res = run(runner, {"A1": 1, "B2": F("=A1+1", 2), "B3": 0, "D10": 3},
              {"B2": ann(2, "reference"), "B3": ann(3, "result", target="D10")},
              ["B2", "B3"], {"A1": 4, "B2": 5, "B3": 4}, flags=["C", "C"])
    assert score(res) == "Assignment Score: 2 / 5"
    assert res.report == [
        "Sheet 'Budget':",
        "  [CORRECT] B2 [concealed]: 2 / 2",
        "  [INCORRECT] B3 [concealed]: 0 / 3",
        "Sheet 'Budget': 2 / 5",
        "Total: 2 / 5",
    ]


def test_min_score_threshold_counts_new_kinds_met(runner):
    res = run(runner, {"B2": 0, "B3": 0, "D10": 3},
              {"B2": ann(3, "boolean"), "B3": ann(2, "result", target="D10")},
              ["B2", "B3"], {"B2": 1, "B3": 0}, min_score=3)
    assert score(res) == "Assignment Score: 3 / 5"
    assert res.report[1] == "  [CORRECT] B2 B2: 3 / 3"


def test_min_score_threshold_counts_new_kinds_not_met(runner):
    res = run(runner, {"B2": 0, "B3": 0, "D10": 3},
              {"B2": ann(3, "boolean"), "B3": ann(2, "result", target="D10")},
              ["B2", "B3"], {"B2": 0, "B3": 3}, min_score=3, message="Too low")
    assert score(res) == "Assignment Score: 0 / 5"
    assert res.report == [
        "Sheet 'Budget':",
        "  Too low",
        "Sheet 'Budget': 0 / 5",
        "Total: 0 / 5",
    ]


def test_log_lines_for_new_kinds(runner):
    res = run(runner, {"A1": 1, "B2": F("=A1*2", 2), "B3": 0},
              {"B2": ann(2, "reference"), "B3": ann(3, "boolean")},
              ["B2", "B3"], {"A1": 2, "B2": 4, "B3": 0}, "--log")
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert logs == [
        "LOG Budget.B2: reference CORRECT",
        "LOG Budget.B3: boolean INCORRECT",
    ]
