"""Acceptance tests: prerequisite gating, fatal/concealed flags, per-sheet min-score thresholds."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_sheeteval import checklist_cells, make, manifest_cells, run, simple  # noqa: E402


def ann(points=5, kind="literal", mode=None, depends=None):
    text = "rule:\n  kind: %s\n  points: %s\n" % (kind, points)
    if mode is not None:
        text += "  mode: %s\n" % mode
    if depends is not None:
        text += "  depends: [%s]\n" % ", ".join('"%s"' % d for d in depends)
    return text


def nonblank(text):
    return [l for l in text.splitlines() if l.strip()]


def score(res):
    lines = [l for l in res.stdout.splitlines() if l.startswith("Assignment Score:")]
    assert len(lines) == 1, res.stdout + res.stderr
    return lines[0]


def report(tmp_path, key, sub, *extra):
    rpt = tmp_path / "report.txt"
    res = run(key, sub, "--report-file", rpt, *extra)
    assert res.returncode == 0, res.stderr
    return res, nonblank(rpt.read_text(encoding="utf-8"))


def line_re(outcome, coord, earned, possible, suffix=""):
    return re.compile(
        r"^  \[%s\] \S+ %s: %s / %s%s$"
        % (outcome, re.escape(coord), re.escape(earned), re.escape(possible), re.escape(suffix))
    )


def concealed_re(outcome, earned, possible, suffix=""):
    return line_re(outcome, "[concealed]", earned, possible, suffix)


def assert_match(pattern, line):
    assert pattern.match(line), line


def manifest_with_threshold(rows):
    """rows: list of (name, min_score, message); None means leave the cell empty."""
    cells = {"A1": "name", "B1": "min-score", "C1": "threshold-message"}
    for i, (name, mn, msg) in enumerate(rows, start=2):
        cells["A%d" % i] = name
        if mn is not None:
            cells["B%d" % i] = mn
        if msg is not None:
            cells["C%d" % i] = msg
    return cells


def threshold_fixture(tmp_path, min_score, message, key_cells, sub_cells, comments,
                      coords=None, flags=None, sheet="Budget"):
    if coords is None:
        coords = list(comments.keys())
    key_sheets = [
        ("EvalManifest", manifest_with_threshold([(sheet, min_score, message)]), None),
        (sheet + "_Checklist", checklist_cells(coords, flags=flags), None),
        (sheet, key_cells, comments),
    ]
    return make(tmp_path, key_sheets, [(sheet, sub_cells, None)])


# ================================================================ prerequisites


def test_prereq_met_rule_evaluated(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2},
        {"A1": ann(3), "A2": ann(4, depends=["A1"])},
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 7 / 7"
    assert_match(line_re("CORRECT", "A1", "3", "3"), lines[1])
    assert_match(line_re("CORRECT", "A2", "4", "4"), lines[2])


def test_prereq_unmet_rule_gated(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 9, "A2": 2},
        {"A1": ann(3), "A2": ann(4, depends=["A1"])},
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 7"
    assert_match(line_re("INCORRECT", "A1", "0", "3"), lines[1])
    assert_match(line_re("PREREQ", "A2", "0", "4", " (requires A1)"), lines[2])
    assert lines[3] == "Sheet 'Budget': 0 / 7"
    assert lines[4] == "Total: 0 / 7"


def test_prereq_multiple_deps_one_unmet(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "B1": 2, "C1": 3}, {"A1": 1, "B1": 0, "C1": 3},
        {"A1": ann(1), "B1": ann(2), "C1": ann(5, depends=["A1", "B1"])},
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 1 / 8"
    assert_match(line_re("PREREQ", "C1", "0", "5", " (requires B1)"), lines[3])


def test_prereq_multiple_deps_all_met(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "B1": 2, "C1": 3}, {"A1": 1, "B1": 2, "C1": 3},
        {"A1": ann(1), "B1": ann(2), "C1": ann(5, depends=["A1", "B1"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 8 / 8"


def test_prereq_later_rule_does_not_satisfy(tmp_path):
    # A1 depends on A2, but A2 comes later in the checklist order.
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2},
        {"A1": ann(3, depends=["A2"]), "A2": ann(4)},
        coords=["A1", "A2"],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 4 / 7"
    assert_match(line_re("PREREQ", "A1", "0", "3", " (requires A2)"), lines[1])
    assert_match(line_re("CORRECT", "A2", "4", "4"), lines[2])


def test_prereq_cell_without_rule_is_unmet(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "Z9": 5}, {"A1": 1, "Z9": 5},
        {"A1": ann(3, depends=["Z9"])},
    )
    res, lines = report(tmp_path, key, sub, "--quiet-warnings")
    assert score(res) == "Assignment Score: 0 / 3"
    assert_match(line_re("PREREQ", "A1", "0", "3", " (requires Z9)"), lines[1])


def test_prereq_on_gated_rule_is_unmet(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2, "A3": 3}, {"A1": 0, "A2": 2, "A3": 3},
        {"A1": ann(1), "A2": ann(2, depends=["A1"]), "A3": ann(4, depends=["A2"])},
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 7"
    assert_match(line_re("PREREQ", "A2", "0", "2", " (requires A1)"), lines[2])
    assert_match(line_re("PREREQ", "A3", "0", "4", " (requires A2)"), lines[3])


def test_prereq_on_correct_penalty_rule_is_met(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2},
        {"A1": ann(3, mode="penalty"), "A2": ann(4, depends=["A1"])},
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 4 / 4"
    assert_match(line_re("CORRECT", "A1", "0", "3"), lines[1])
    assert_match(line_re("CORRECT", "A2", "4", "4"), lines[2])


def test_prereq_on_failed_penalty_rule_is_unmet(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(3, mode="penalty"), "A2": ann(4, depends=["A1"])},
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: -3 / 4"
    assert_match(line_re("INCORRECT", "A1", "-3", "3"), lines[1])
    assert_match(line_re("PREREQ", "A2", "0", "4", " (requires A1)"), lines[2])


def test_prereq_gated_penalty_rule_counts_abs_points_in_max(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(3), "A2": ann(-4, mode="penalty", depends=["A1"])},
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 7"
    assert_match(line_re("PREREQ", "A2", "0", "4", " (requires A1)"), lines[2])
    assert lines[3] == "Sheet 'Budget': 0 / 7"


def test_prereq_gated_rule_not_evaluated_even_if_correct(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(1), "A2": ann(9, depends=["A1"])},
    )
    sf = tmp_path / "score.txt"
    res = run(key, sub, "--score-file", sf)
    assert res.returncode == 0, res.stderr
    assert sf.read_text() == "0\n"
    assert score(res) == "Assignment Score: 0 / 10"


def test_prereq_other_sheet_reference_warns_and_is_unmet(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2},
        {"A1": ann(1), "A2": ann(4, depends=["Income!A1"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 1 / 5"
    assert res.stderr.strip() != ""


def test_prereq_log_line_reflects_gated(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(1), "A2": ann(4, depends=["A1"])},
    )
    res = run(key, sub, "--log")
    assert res.returncode == 0, res.stderr
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert "LOG Budget.A1: literal INCORRECT" in logs
    a2 = [l for l in logs if l.startswith("LOG Budget.A2:")]
    assert len(a2) == 1, logs
    assert "PREREQ" in a2[0].upper()
    assert "INCORRECT" not in a2[0] and not a2[0].endswith(" CORRECT")


# ================================================================ fatal flag


def test_fatal_failure_skips_remaining(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2, "A3": 3, "A4": 4}, {"A1": 1, "A2": 0, "A3": 3, "A4": 4},
        {"A1": ann(1), "A2": ann(2), "A3": ann(3), "A4": ann(4)},
        flags=[None, "F", None, None],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 1 / 10"
    assert_match(line_re("CORRECT", "A1", "1", "1"), lines[1])
    assert_match(line_re("INCORRECT", "A2", "0", "2"), lines[2])
    assert_match(line_re("SKIPPED", "A3", "0", "3"), lines[3])
    assert_match(line_re("SKIPPED", "A4", "0", "4"), lines[4])
    assert lines[5] == "Sheet 'Budget': 1 / 10"
    assert lines[6] == "Total: 1 / 10"


def test_fatal_correct_does_not_halt(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2, "A3": 3}, {"A1": 1, "A2": 2, "A3": 3},
        {"A1": ann(1), "A2": ann(2), "A3": ann(3)},
        flags=[None, "F", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 6 / 6"
    assert not any("SKIPPED" in l for l in lines)


def test_fatal_lowercase_flag(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(1), "A2": ann(2)},
        flags=["f", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 3"
    assert_match(line_re("SKIPPED", "A2", "0", "2"), lines[2])


def test_fatal_only_affects_its_sheet(tmp_path):
    key_sheets = [
        ("EvalManifest", manifest_cells(["Budget", "Income"]), None),
        ("Budget_Checklist", checklist_cells(["A1", "A2"], flags=["F", None]), None),
        ("Income_Checklist", checklist_cells(["B1"]), None),
        ("Budget", {"A1": 1, "A2": 2}, {"A1": ann(1), "A2": ann(2)}),
        ("Income", {"B1": 5}, {"B1": ann(5)}),
    ]
    sub_sheets = [("Budget", {"A1": 0, "A2": 2}, None), ("Income", {"B1": 5}, None)]
    key, sub = make(tmp_path, key_sheets, sub_sheets)
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 5 / 8"
    assert "Sheet 'Budget': 0 / 3" in lines
    assert "Sheet 'Income': 5 / 5" in lines
    assert any(line_re("CORRECT", "B1", "5", "5").match(l) for l in lines)


def test_fatal_penalty_failure_halts(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(2, mode="penalty"), "A2": ann(5)},
        flags=["F", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: -2 / 5"
    assert_match(line_re("INCORRECT", "A1", "-2", "2"), lines[1])
    assert_match(line_re("SKIPPED", "A2", "0", "5"), lines[2])


def test_fatal_penalty_correct_does_not_halt(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2},
        {"A1": ann(2, mode="penalty"), "A2": ann(5)},
        flags=["F", None],
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 5 / 5"


def test_fatal_skipped_penalty_rule_counts_abs_in_max(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 0},
        {"A1": ann(3), "A2": ann(-4, mode="penalty")},
        flags=["F", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 7"
    assert_match(line_re("SKIPPED", "A2", "0", "4"), lines[2])


def test_fatal_skips_dependent_rules_too(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(1), "A2": ann(2, depends=["A1"])},
        flags=["F", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 3"
    assert_match(line_re("SKIPPED", "A2", "0", "2"), lines[2])


def test_fatal_skipped_log_line(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(1), "A2": ann(2)},
        flags=["F", None],
    )
    res = run(key, sub, "--log")
    assert res.returncode == 0, res.stderr
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert "LOG Budget.A1: literal INCORRECT" in logs
    a2 = [l for l in logs if l.startswith("LOG Budget.A2:")]
    assert len(a2) == 1, logs
    assert "SKIP" in a2[0].upper()
    assert "INCORRECT" not in a2[0] and not a2[0].endswith(" CORRECT")


# ================================================================ concealed flag


def test_concealed_correct_line(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2},
        {"A1": ann(5), "A2": ann(2)},
        flags=["C", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 7 / 7"
    assert_match(concealed_re("CORRECT", "5", "5"), lines[1])
    assert_match(line_re("CORRECT", "A2", "2", "2"), lines[2])


def test_concealed_incorrect_line(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1}, {"A1": 0}, {"A1": ann(5)}, flags=["c"],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 5"
    assert_match(concealed_re("INCORRECT", "0", "5"), lines[1])


def test_concealed_detailed_stdout(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1}, {"A1": 1}, {"A1": ann(5)}, flags=["C"])
    res = run(key, sub, "--detailed")
    assert res.returncode == 0, res.stderr
    lines = nonblank(res.stdout)
    assert_match(concealed_re("CORRECT", "5", "5"), lines[1])
    assert lines[-1] == "Assignment Score: 5 / 5"


def test_concealed_prereq_shows_actual_dependency(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(1), "A2": ann(4, depends=["A1"])},
        flags=["C", "C"],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 5"
    assert_match(concealed_re("INCORRECT", "0", "1"), lines[1])
    assert_match(concealed_re("PREREQ", "0", "4", " (requires A1)"), lines[2])


def test_concealed_skipped_line(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(1), "A2": ann(3)},
        flags=["F", "C"],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 4"
    assert_match(line_re("INCORRECT", "A1", "0", "1"), lines[1])
    assert_match(concealed_re("SKIPPED", "0", "3"), lines[2])


def test_combined_cf_flag(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(1), "A2": ann(3)},
        flags=["CF", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 4"
    assert_match(concealed_re("INCORRECT", "0", "1"), lines[1])
    assert_match(line_re("SKIPPED", "A2", "0", "3"), lines[2])


def test_combined_fc_lowercase_flag(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(1), "A2": ann(3)},
        flags=["fc", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 0 / 4"
    assert_match(concealed_re("INCORRECT", "0", "1"), lines[1])
    assert_match(line_re("SKIPPED", "A2", "0", "3"), lines[2])


def test_unrecognized_flag_chars_warn_but_apply_recognized(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(1), "A2": ann(3)},
        flags=["FX", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert res.stderr.strip() != ""
    assert score(res) == "Assignment Score: 0 / 4"
    assert_match(line_re("SKIPPED", "A2", "0", "3"), lines[2])


def test_unrecognized_flag_only_warns_and_grades_normally(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(1), "A2": ann(3)},
        flags=["Q", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert res.stderr.strip() != ""
    assert score(res) == "Assignment Score: 3 / 4"
    assert_match(line_re("INCORRECT", "A1", "0", "1"), lines[1])
    assert_match(line_re("CORRECT", "A2", "3", "3"), lines[2])


def test_manual_m_flag_excluded(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2},
        {"A1": ann(1), "A2": ann(3)},
        flags=["M", None],
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 3 / 3"


# ================================================================ thresholds


def test_threshold_triggered_zeroes_sheet(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 5, "Please revisit the budget.",
        {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
        {"A1": ann(3), "A2": ann(4)},
    )
    sf = tmp_path / "score.txt"
    res, lines = report(tmp_path, key, sub, "--score-file", sf)
    assert lines == [
        "Sheet 'Budget':",
        "  Please revisit the budget.",
        "Sheet 'Budget': 0 / 7",
        "Total: 0 / 7",
    ]
    assert score(res) == "Assignment Score: 0 / 7"
    assert sf.read_text() == "0\n"


def test_threshold_met_exactly_not_triggered(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 3, "Nope",
        {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
        {"A1": ann(3), "A2": ann(4)},
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 3 / 7"
    assert_match(line_re("CORRECT", "A1", "3", "3"), lines[1])
    assert_match(line_re("INCORRECT", "A2", "0", "4"), lines[2])
    assert "  Nope" not in lines


def test_threshold_default_message(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 5, None, {"A1": 1}, {"A1": 0}, {"A1": ann(3)},
    )
    res, lines = report(tmp_path, key, sub)
    assert lines == [
        "Sheet 'Budget':",
        "  Minimum score not met.",
        "Sheet 'Budget': 0 / 3",
        "Total: 0 / 3",
    ]


def test_threshold_blank_message_uses_default(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 5, "   ", {"A1": 1}, {"A1": 0}, {"A1": ann(3)},
    )
    res, lines = report(tmp_path, key, sub)
    assert lines[1] == "  Minimum score not met."


def test_threshold_omitted_not_applied(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, None, "Never shown", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
        {"A1": ann(1), "A2": ann(4)},
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 1 / 5"
    assert "  Never shown" not in lines
    assert res.stderr.strip() == ""


def test_threshold_non_numeric_warns_and_ignored(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, "lots", "Never shown", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
        {"A1": ann(1), "A2": ann(4)},
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 1 / 5"
    assert "  Never shown" not in lines
    assert res.stderr.strip() != ""


def test_threshold_detailed_output(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 10, "Too low.", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2},
        {"A1": ann(3), "A2": ann(4)},
    )
    res = run(key, sub, "--detailed")
    assert res.returncode == 0, res.stderr
    assert nonblank(res.stdout) == [
        "Sheet 'Budget':",
        "  Too low.",
        "Sheet 'Budget': 0 / 7",
        "Total: 0 / 7",
        "Assignment Score: 0 / 7",
    ]


def test_threshold_detailed_not_triggered_shows_rules(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 2, "Too low.", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
        {"A1": ann(3), "A2": ann(4)},
    )
    res = run(key, sub, "--detailed")
    assert res.returncode == 0, res.stderr
    lines = nonblank(res.stdout)
    assert lines[0] == "Sheet 'Budget':"
    assert_match(line_re("CORRECT", "A1", "3", "3"), lines[1])
    assert_match(line_re("INCORRECT", "A2", "0", "4"), lines[2])
    assert lines[3] == "Sheet 'Budget': 3 / 7"
    assert lines[-1] == "Assignment Score: 3 / 7"


def test_threshold_per_sheet_independent(tmp_path):
    key_sheets = [
        ("EvalManifest", manifest_with_threshold([("Budget", 4, "Budget low"),
                                                  ("Income", None, None)]), None),
        ("Budget_Checklist", checklist_cells(["A1", "A2"]), None),
        ("Income_Checklist", checklist_cells(["B1"]), None),
        ("Budget", {"A1": 1, "A2": 2}, {"A1": ann(3), "A2": ann(4)}),
        ("Income", {"B1": 5}, {"B1": ann(2)}),
    ]
    sub_sheets = [("Budget", {"A1": 1, "A2": 0}, None), ("Income", {"B1": 5}, None)]
    key, sub = make(tmp_path, key_sheets, sub_sheets)
    sf = tmp_path / "score.txt"
    res, lines = report(tmp_path, key, sub, "--score-file", sf)
    assert lines[0] == "Sheet 'Budget':"
    assert lines[1] == "  Budget low"
    assert lines[2] == "Sheet 'Budget': 0 / 7"
    assert lines[3] == "Sheet 'Income':"
    assert_match(line_re("CORRECT", "B1", "2", "2"), lines[4])
    assert lines[5] == "Sheet 'Income': 2 / 2"
    assert lines[6] == "Total: 2 / 9"
    assert score(res) == "Assignment Score: 2 / 9"
    assert sf.read_text() == "2\n"


def test_threshold_with_penalty_negative_total(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 0, "Negative", {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2},
        {"A1": ann(3, mode="penalty"), "A2": ann(2)},
    )
    sf = tmp_path / "score.txt"
    res, lines = report(tmp_path, key, sub, "--score-file", sf)
    # earned = -3 + 2 = -1 < 0 -> zeroed
    assert lines[1] == "  Negative"
    assert lines[2] == "Sheet 'Budget': 0 / 2"
    assert score(res) == "Assignment Score: 0 / 2"
    assert sf.read_text() == "0\n"


def test_threshold_after_fatal_partial_score_meets(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 3, "Low", {"A1": 1, "A2": 2, "A3": 3}, {"A1": 1, "A2": 0, "A3": 3},
        {"A1": ann(3), "A2": ann(2), "A3": ann(5)},
        flags=[None, "F", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert score(res) == "Assignment Score: 3 / 10"
    assert_match(line_re("SKIPPED", "A3", "0", "5"), lines[3])
    assert "  Low" not in lines


def test_threshold_after_fatal_partial_score_misses(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 4, "Low", {"A1": 1, "A2": 2, "A3": 3}, {"A1": 1, "A2": 0, "A3": 3},
        {"A1": ann(3), "A2": ann(2), "A3": ann(5)},
        flags=[None, "F", None],
    )
    res, lines = report(tmp_path, key, sub)
    assert lines == ["Sheet 'Budget':", "  Low", "Sheet 'Budget': 0 / 10", "Total: 0 / 10"]
    assert score(res) == "Assignment Score: 0 / 10"


def test_threshold_manual_rule_ignored(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 3, "Low", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2},
        {"A1": ann(2), "A2": ann(10)},
        flags=[None, "M"],
    )
    res, lines = report(tmp_path, key, sub)
    assert lines == ["Sheet 'Budget':", "  Low", "Sheet 'Budget': 0 / 2", "Total: 0 / 2"]
    assert score(res) == "Assignment Score: 0 / 2"


def test_threshold_decimal_min_score(tmp_path):
    key, sub = threshold_fixture(
        tmp_path, 2.5, "Low", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2},
        {"A1": ann(1.5), "A2": ann(1)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 2.5 / 2.5"
