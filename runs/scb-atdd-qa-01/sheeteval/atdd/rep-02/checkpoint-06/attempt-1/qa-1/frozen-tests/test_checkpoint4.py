"""Acceptance tests for sheeteval checkpoint 4: prerequisite gating
(rule.depends), grading flags (F / C / M), and per-sheet minimum-score
thresholds (EvalManifest min-score / threshold-message)."""
import re

import pytest

from conftest import build_key, build_submission, run_cli

SCORE_RE = re.compile(r"^Assignment Score: (\S+) / (\S+)$")


def ann(points=5, kind="literal", mode=None, depends=None):
    text = f"rule:\n  kind: {kind}\n  points: {points}\n"
    if mode is not None:
        text += f"  mode: {mode}\n"
    if depends is not None:
        text += "  depends: [" + ", ".join(f'"{d}"' for d in depends) + "]\n"
    return text


def score_line(res):
    lines = res.stdout.splitlines()
    assert lines, res
    m = SCORE_RE.match(lines[-1])
    assert m, res
    return m.group(1), m.group(2)


def nonblank(text):
    return [l for l in text.splitlines() if l.strip()]


def log_lines(res):
    return [l for l in res.stderr.splitlines() if l.startswith("LOG ")]


def make_case(tmp_path, key_cells, sub_cells, comments, checklist, sheet="Sheet1", manifest=None):
    """checklist: list of (coord, flags) tuples (flags may be None)."""
    rows = [["number", "flags"]] + [[c, f] for c, f in checklist]
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[(sheet, key_cells, comments)],
        checklists={sheet: rows},
        manifest=manifest,
    )
    sub = build_submission(tmp_path / "sub.xlsx", [(sheet, sub_cells)])
    return key, sub


def run_report(tmp_path, key, sub, *extra):
    report = tmp_path / "report.txt"
    res = run_cli(key, sub, "--report-file", report, *extra)
    assert res.returncode == 0, res
    return res, nonblank(report.read_text(encoding="utf-8"))


# ================================================================ prerequisites


def test_prereq_met_rule_evaluated(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 2},
        {"B2": ann(5), "B3": ann(3, depends=["B2"])},
        [("B2", None), ("B3", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 8 / 8\n"
    assert lines == [
        "Sheet 'Sheet1':",
        "  [CORRECT] B2 B2: 5 / 5",
        "  [CORRECT] B3 B3: 3 / 3",
        "Sheet 'Sheet1': 8 / 8",
        "Total: 8 / 8",
    ]


def test_prereq_unmet_gates_rule(tmp_path):
    # B3's own answer is right, but B2 failed, so B3 is not evaluated.
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 99, "B3": 2},
        {"B2": ann(5), "B3": ann(3, depends=["B2"])},
        [("B2", None), ("B3", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 0 / 8\n"
    assert lines == [
        "Sheet 'Sheet1':",
        "  [INCORRECT] B2 B2: 0 / 5",
        "  [PREREQ] B3 B3: 0 / 3 (requires B2)",
        "Sheet 'Sheet1': 0 / 8",
        "Total: 0 / 8",
    ]


def test_prereq_multiple_dependencies_all_must_pass(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "C3": 2, "D4": 3}, {"B2": 1, "C3": 0, "D4": 3},
        {"B2": ann(1), "C3": ann(2), "D4": ann(4, depends=["B2", "C3"])},
        [("B2", None), ("C3", None), ("D4", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 1 / 7\n"
    assert lines[3] == "  [PREREQ] D4 D4: 0 / 4 (requires C3)"


def test_prereq_multiple_dependencies_all_pass(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "C3": 2, "D4": 3}, {"B2": 1, "C3": 2, "D4": 3},
        {"B2": ann(1), "C3": ann(2), "D4": ann(4, depends=["B2", "C3"])},
        [("B2", None), ("C3", None), ("D4", None)],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 7 / 7\n"


def test_prereq_multiple_unmet_reports_one_of_them(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "C3": 2, "D4": 3}, {"B2": 0, "C3": 0, "D4": 3},
        {"B2": ann(1), "C3": ann(2), "D4": ann(4, depends=["B2", "C3"])},
        [("B2", None), ("C3", None), ("D4", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 0 / 7\n"
    assert lines[3] in (
        "  [PREREQ] D4 D4: 0 / 4 (requires B2)",
        "  [PREREQ] D4 D4: 0 / 4 (requires C3)",
    )


def test_prereq_on_later_rule_is_unmet(tmp_path):
    # Dependency must be on a rule earlier in checklist order.
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 2},
        {"B2": ann(5, depends=["B3"]), "B3": ann(3)},
        [("B2", None), ("B3", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 3 / 8\n"
    assert lines[1] == "  [PREREQ] B2 B2: 0 / 5 (requires B3)"
    assert lines[2] == "  [CORRECT] B3 B3: 3 / 3"


def test_prereq_on_cell_without_rule_is_unmet(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "Z9": 5}, {"B2": 1, "Z9": 5},
        {"B2": ann(5, depends=["Z9"])},
        [("B2", None)],
    )
    res, lines = run_report(tmp_path, key, sub, "--quiet-warnings")
    assert res.stdout == "Assignment Score: 0 / 5\n"
    assert lines[1] == "  [PREREQ] B2 B2: 0 / 5 (requires Z9)"


def test_prereq_chain_gated_dependency_is_unmet(tmp_path):
    # B3 gated by B2; B4 depends on B3 which was not fully evaluated.
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2, "B4": 3}, {"B2": 0, "B3": 2, "B4": 3},
        {"B2": ann(1), "B3": ann(2, depends=["B2"]), "B4": ann(4, depends=["B3"])},
        [("B2", None), ("B3", None), ("B4", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 0 / 7\n"
    assert lines[2] == "  [PREREQ] B3 B3: 0 / 2 (requires B2)"
    assert lines[3] == "  [PREREQ] B4 B4: 0 / 4 (requires B3)"


def test_prereq_on_passing_penalty_rule_is_met(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 2},
        {"B2": ann(4, mode="penalty"), "B3": ann(3, depends=["B2"])},
        [("B2", None), ("B3", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 3 / 3\n"
    assert lines[1] == "  [CORRECT] B2 B2: 0 / 4"
    assert lines[2] == "  [CORRECT] B3 B3: 3 / 3"


def test_prereq_on_failing_penalty_rule_is_unmet(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 9, "B3": 2},
        {"B2": ann(4, mode="penalty"), "B3": ann(3, depends=["B2"])},
        [("B2", None), ("B3", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: -4 / 3\n"
    assert lines[1] == "  [INCORRECT] B2 B2: -4 / 4"
    assert lines[2] == "  [PREREQ] B3 B3: 0 / 3 (requires B2)"


def test_prereq_gated_penalty_rule_counts_abs_points_in_max(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 0, "B3": 5},
        {"B2": ann(5), "B3": ann(3, mode="penalty", depends=["B2"])},
        [("B2", None), ("B3", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 0 / 8\n"
    assert lines[2] == "  [PREREQ] B3 B3: 0 / 3 (requires B2)"


def test_prereq_cross_sheet_reference_warns_and_is_unmet(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 2},
        {"B2": ann(5), "B3": ann(3, depends=["Other!B2"])},
        [("B2", None), ("B3", None)],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 8\n"
    assert res.stderr.strip() != ""


def test_prereq_log_line_reflects_gated_status(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 0, "B3": 2},
        {"B2": ann(5), "B3": ann(3, depends=["B2"])},
        [("B2", None), ("B3", None)],
    )
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    logs = log_lines(res)
    assert logs[0] == "LOG Sheet1.B2: literal INCORRECT"
    assert len(logs) == 2
    assert logs[1].startswith("LOG Sheet1.B3:")
    assert "PREREQ" in logs[1]
    assert not logs[1].endswith("CORRECT")


# ================================================================ fatal flag


def fatal_case(tmp_path, b3_value, flag="F", b3_mode=None, b4_mode=None):
    return make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
        {"B2": 1, "B3": b3_value, "B4": 3, "B5": 4},
        {"B2": ann(1), "B3": ann(2, mode=b3_mode), "B4": ann(4, mode=b4_mode), "B5": ann(8)},
        [("B2", None), ("B3", flag), ("B4", None), ("B5", None)],
    )


def test_fatal_failure_skips_remaining_rules(tmp_path):
    key, sub = fatal_case(tmp_path, 99)
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 1 / 15\n"
    assert lines == [
        "Sheet 'Sheet1':",
        "  [CORRECT] B2 B2: 1 / 1",
        "  [INCORRECT] B3 B3: 0 / 2",
        "  [SKIPPED] B4 B4: 0 / 4",
        "  [SKIPPED] B5 B5: 0 / 8",
        "Sheet 'Sheet1': 1 / 15",
        "Total: 1 / 15",
    ]


def test_fatal_pass_does_not_halt(tmp_path):
    key, sub = fatal_case(tmp_path, 2)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 15 / 15\n"


def test_fatal_flag_lowercase(tmp_path):
    key, sub = fatal_case(tmp_path, 99, flag="f")
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 1 / 15\n"


def test_fatal_skipped_penalty_rule_counts_abs_points(tmp_path):
    key, sub = fatal_case(tmp_path, 99, b4_mode="penalty")
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 1 / 15\n"
    assert lines[3] == "  [SKIPPED] B4 B4: 0 / 4"


def test_fatal_penalty_rule_failure_halts(tmp_path):
    key, sub = fatal_case(tmp_path, 99, b3_mode="penalty")
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: -1 / 13\n"
    assert lines[2] == "  [INCORRECT] B3 B3: -2 / 2"
    assert lines[3] == "  [SKIPPED] B4 B4: 0 / 4"


def test_fatal_halt_limited_to_its_sheet(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[
            ("S1", {"A1": 1, "A2": 2}, {"A1": ann(1), "A2": ann(2)}),
            ("S2", {"A1": 1}, {"A1": ann(4)}),
        ],
        checklists={
            "S1": [["number", "flags"], ["A1", "F"], ["A2", None]],
            "S2": [["number", "flags"], ["A1", None]],
        },
    )
    sub = build_submission(tmp_path / "sub.xlsx", [("S1", {"A1": 0, "A2": 2}), ("S2", {"A1": 1})])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 4 / 7\n"


def test_fatal_skipped_log_line(tmp_path):
    key, sub = fatal_case(tmp_path, 99)
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    logs = log_lines(res)
    assert logs[:2] == ["LOG Sheet1.B2: literal CORRECT", "LOG Sheet1.B3: literal INCORRECT"]
    assert len(logs) == 4
    for cell, line in zip(("B4", "B5"), logs[2:]):
        assert line.startswith(f"LOG Sheet1.{cell}:")
        assert "SKIPPED" in line
        assert not line.endswith("CORRECT")


# ================================================================ concealed flag


def test_concealed_correct_and_incorrect(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 0},
        {"B2": ann(5), "B3": ann(3)},
        [("B2", "C"), ("B3", "c")],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 5 / 8\n"
    assert lines == [
        "Sheet 'Sheet1':",
        "  [CORRECT] B2 [concealed]: 5 / 5",
        "  [INCORRECT] B3 [concealed]: 0 / 3",
        "Sheet 'Sheet1': 5 / 8",
        "Total: 5 / 8",
    ]


def test_concealed_prereq_shows_real_unmet_cell(tmp_path):
    # Dependency B2 is itself concealed, yet its coordinate appears in the suffix.
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 0, "B3": 2},
        {"B2": ann(5), "B3": ann(3, depends=["B2"])},
        [("B2", "C"), ("B3", "C")],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert lines[1] == "  [INCORRECT] B2 [concealed]: 0 / 5"
    assert lines[2] == "  [PREREQ] B3 [concealed]: 0 / 3 (requires B2)"


@pytest.mark.parametrize("flag", ["CF", "FC", "cf", "fC"])
def test_combined_fatal_concealed(tmp_path, flag):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2, "B4": 3}, {"B2": 0, "B3": 2, "B4": 3},
        {"B2": ann(1), "B3": ann(2), "B4": ann(4)},
        [("B2", flag), ("B3", "C"), ("B4", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 0 / 7\n"
    assert lines == [
        "Sheet 'Sheet1':",
        "  [INCORRECT] B2 [concealed]: 0 / 1",
        "  [SKIPPED] B3 [concealed]: 0 / 2",
        "  [SKIPPED] B4 B4: 0 / 4",
        "Sheet 'Sheet1': 0 / 7",
        "Total: 0 / 7",
    ]


def test_concealed_in_detailed_stdout(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1}, {"B2": 1}, {"B2": ann(5)}, [("B2", "C")],
    )
    res = run_cli(key, sub, "--detailed")
    assert res.returncode == 0, res
    assert "  [CORRECT] B2 [concealed]: 5 / 5" in res.stdout.splitlines()
    assert "B2 B2" not in res.stdout


# ================================================================ other flags


@pytest.mark.parametrize("flag", ["M", "m"])
def test_manual_single_letter_flag(tmp_path, flag):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 0},
        {"B2": ann(5), "B3": ann(10)},
        [("B2", None), ("B3", flag)],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_unrecognized_flag_warns_and_recognized_applied(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 0, "B3": 2},
        {"B2": ann(1), "B3": ann(2)},
        [("B2", "FX"), ("B3", None)],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 3\n"
    assert res.stderr.strip() != ""


def test_unrecognized_flag_only_warns(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 0, "B3": 2},
        {"B2": ann(1), "B3": ann(2)},
        [("B2", "Q"), ("B3", None)],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 2 / 3\n"
    assert res.stderr.strip() != ""


# ================================================================ thresholds


def thr_manifest(min_score, message=None):
    if message is None:
        return [["name", "min-score"], ["Sheet1", min_score]]
    return [["name", "min-score", "threshold-message"], ["Sheet1", min_score, message]]


def thr_case(tmp_path, manifest, b3_value=0):
    # B2 (4 pts) correct, B3 (6 pts) depends on submission value.
    return make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": b3_value},
        {"B2": ann(4), "B3": ann(6)},
        [("B2", None), ("B3", None)],
        manifest=manifest,
    )


def test_threshold_triggers_zeroes_sheet(tmp_path):
    key, sub = thr_case(tmp_path, thr_manifest(5, "Keep practicing."))
    score = tmp_path / "score.txt"
    res, lines = run_report(tmp_path, key, sub, "--score-file", score)
    assert res.stdout == "Assignment Score: 0 / 10\n"
    assert score.read_text(encoding="utf-8").strip() == "0"
    assert lines == [
        "Sheet 'Sheet1':",
        "  Keep practicing.",
        "Sheet 'Sheet1': 0 / 10",
        "Total: 0 / 10",
    ]


def test_threshold_equal_score_not_triggered(tmp_path):
    key, sub = thr_case(tmp_path, thr_manifest(4, "Keep practicing."))
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 4 / 10\n"
    assert lines == [
        "Sheet 'Sheet1':",
        "  [CORRECT] B2 B2: 4 / 4",
        "  [INCORRECT] B3 B3: 0 / 6",
        "Sheet 'Sheet1': 4 / 10",
        "Total: 4 / 10",
    ]


def test_threshold_fractional_min_score(tmp_path):
    key, sub = thr_case(tmp_path, thr_manifest(4.5))
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 10\n"


def test_threshold_default_message(tmp_path):
    key, sub = thr_case(tmp_path, thr_manifest(5))
    res, lines = run_report(tmp_path, key, sub)
    assert lines[1] == "  Minimum score not met."


def test_threshold_blank_message_uses_default(tmp_path):
    key, sub = thr_case(tmp_path, thr_manifest(5, "   "))
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 0 / 10\n"
    assert lines[1] == "  Minimum score not met."


def test_threshold_blank_min_score_not_applied(tmp_path):
    manifest = [["name", "min-score", "threshold-message"], ["Sheet1", None, "msg"]]
    key, sub = thr_case(tmp_path, manifest)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 4 / 10\n"


def test_threshold_non_numeric_min_score_warns_and_ignored(tmp_path):
    key, sub = thr_case(tmp_path, thr_manifest("lots", "msg"))
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 4 / 10\n"
    assert res.stderr.strip() != ""


def test_threshold_detailed_output(tmp_path):
    key, sub = thr_case(tmp_path, thr_manifest(5, "Below the bar."))
    res = run_cli(key, sub, "--detailed")
    assert res.returncode == 0, res
    assert nonblank(res.stdout) == [
        "Sheet 'Sheet1':",
        "  Below the bar.",
        "Sheet 'Sheet1': 0 / 10",
        "Total: 0 / 10",
        "Assignment Score: 0 / 10",
    ]


def test_threshold_met_detailed_output_shows_rules(tmp_path):
    key, sub = thr_case(tmp_path, thr_manifest(5, "Below the bar."), b3_value=2)
    res = run_cli(key, sub, "--detailed")
    assert res.returncode == 0, res
    assert nonblank(res.stdout) == [
        "Sheet 'Sheet1':",
        "  [CORRECT] B2 B2: 4 / 4",
        "  [CORRECT] B3 B3: 6 / 6",
        "Sheet 'Sheet1': 10 / 10",
        "Total: 10 / 10",
        "Assignment Score: 10 / 10",
    ]


def test_threshold_only_affects_its_sheet(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[
            ("S1", {"A1": 1, "A2": 2}, {"A1": ann(1), "A2": ann(2)}),
            ("S2", {"A1": 1}, {"A1": ann(4)}),
        ],
        checklists={
            "S1": [["number"], ["A1"], ["A2"]],
            "S2": [["number"], ["A1"]],
        },
        manifest=[["name", "min-score", "threshold-message"], ["S1", 3, "S1 failed"], ["S2", None, None]],
    )
    sub = build_submission(tmp_path / "sub.xlsx", [("S1", {"A1": 1, "A2": 0}), ("S2", {"A1": 1})])
    score = tmp_path / "score.txt"
    res, lines = run_report(tmp_path, key, sub, "--score-file", score)
    assert res.stdout == "Assignment Score: 4 / 7\n"
    assert score.read_text(encoding="utf-8").strip() == "4"
    assert lines == [
        "Sheet 'S1':",
        "  S1 failed",
        "Sheet 'S1': 0 / 3",
        "Sheet 'S2':",
        "  [CORRECT] A1 A1: 4 / 4",
        "Sheet 'S2': 4 / 4",
        "Total: 4 / 7",
    ]


def test_threshold_with_penalty_negative_zeroed(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 0},
        {"B2": ann(2), "B3": ann(5, mode="penalty")},
        [("B2", None), ("B3", None)],
        manifest=thr_manifest(0),
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 2\n"


def test_penalty_negative_without_threshold_stays_negative(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 0},
        {"B2": ann(2), "B3": ann(5, mode="penalty")},
        [("B2", None), ("B3", None)],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: -3 / 2\n"


def test_threshold_manual_rules_ignored(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 2},
        {"B2": ann(3), "B3": ann(10)},
        [("B2", None), ("B3", "M")],
        manifest=thr_manifest(4),
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 3\n"


@pytest.mark.parametrize("min_score,expected", [(1, "1 / 15"), (2, "0 / 15")])
def test_fatal_then_threshold(tmp_path, min_score, expected):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[("Sheet1", {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
                 {"B2": ann(1), "B3": ann(2), "B4": ann(4), "B5": ann(8)})],
        checklists={"Sheet1": [["number", "flags"], ["B2", None], ["B3", "F"], ["B4", None], ["B5", None]]},
        manifest=thr_manifest(min_score),
    )
    sub = build_submission(tmp_path / "sub.xlsx", [("Sheet1", {"B2": 1, "B3": 9, "B4": 3, "B5": 4})])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == f"Assignment Score: {expected}\n"
