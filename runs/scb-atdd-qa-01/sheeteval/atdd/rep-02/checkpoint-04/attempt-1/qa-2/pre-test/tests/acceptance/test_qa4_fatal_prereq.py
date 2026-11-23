"""QA round 1 (checkpoint 4): fatal flag interacting with prerequisite gating.

A fatal-flagged rule whose prerequisites are unmet does not reach a CORRECT
outcome (it is reported as PREREQ).  Because it did not pass, the fatal halt
still fires: every remaining unevaluated rule on the sheet is SKIPPED.  The
PREREQ line itself keeps identifying the actual unmet dependency cell.
"""
from test_checkpoint4 import ann, log_lines, make_case, run_report


def test_fatal_rule_gated_by_prereq_skips_remaining(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
        {"B2": 99, "B3": 2, "B4": 3, "B5": 4},
        {"B2": ann(1), "B3": ann(2, depends=["B2"]), "B4": ann(4), "B5": ann(8)},
        [("B2", None), ("B3", "F"), ("B4", None), ("B5", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 0 / 15\n", res
    assert lines == [
        "Sheet 'Sheet1':",
        "  [INCORRECT] B2 B2: 0 / 1",
        "  [PREREQ] B3 B3: 0 / 2 (requires B2)",
        "  [SKIPPED] B4 B4: 0 / 4",
        "  [SKIPPED] B5 B5: 0 / 8",
        "Sheet 'Sheet1': 0 / 15",
        "Total: 0 / 15",
    ]


def test_fatal_prereq_skipped_rules_logged_as_skipped(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": 99, "B3": 2, "B4": 3},
        {"B2": ann(1), "B3": ann(2, depends=["B2"]), "B4": ann(4)},
        [("B2", None), ("B3", "f"), ("B4", None)],
    )
    res, lines = run_report(tmp_path, key, sub, "--log")
    assert lines[3] == "  [SKIPPED] B4 B4: 0 / 4", lines
    logs = log_lines(res)
    assert len(logs) == 3, res
    assert "PREREQ" in logs[1], logs
    assert "SKIPPED" in logs[2], logs


def test_fatal_prereq_concealed_combo(tmp_path):
    # B3 is CF and gated on concealed B2; B4 (concealed) and B5 are skipped.
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
        {"B2": 0, "B3": 2, "B4": 3, "B5": 4},
        {"B2": ann(1), "B3": ann(2, depends=["B2"]), "B4": ann(4), "B5": ann(8)},
        [("B2", "C"), ("B3", "CF"), ("B4", "c"), ("B5", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 0 / 15\n", res
    assert lines == [
        "Sheet 'Sheet1':",
        "  [INCORRECT] B2 [concealed]: 0 / 1",
        "  [PREREQ] B3 [concealed]: 0 / 2 (requires B2)",
        "  [SKIPPED] B4 [concealed]: 0 / 4",
        "  [SKIPPED] B5 B5: 0 / 8",
        "Sheet 'Sheet1': 0 / 15",
        "Total: 0 / 15",
    ]


def test_fatal_prereq_uses_unmet_dependency_among_several(tmp_path):
    # B2 passes, C3 fails: the fatal rule D4 is gated on C3 and halts the sheet.
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "C3": 2, "D4": 3, "E5": 4},
        {"B2": 1, "C3": 0, "D4": 3, "E5": 4},
        {"B2": ann(1), "C3": ann(2), "D4": ann(4, depends=["B2", "C3"]), "E5": ann(8)},
        [("B2", None), ("C3", None), ("D4", "FC"), ("E5", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 1 / 15\n", res
    assert lines[1:5] == [
        "  [CORRECT] B2 B2: 1 / 1",
        "  [INCORRECT] C3 C3: 0 / 2",
        "  [PREREQ] D4 [concealed]: 0 / 4 (requires C3)",
        "  [SKIPPED] E5 E5: 0 / 8",
    ], lines


def test_fatal_prereq_cross_sheet_dependency_warns_and_halts(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": ann(1), "B3": ann(2, depends=["Other!B2"]), "B4": ann(4)},
        [("B2", None), ("B3", "F"), ("B4", None)],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 1 / 7\n", res
    assert res.stderr.strip(), res
    assert lines[2].startswith("  [PREREQ] B3 B3: 0 / 2 (requires "), lines
    assert lines[3] == "  [SKIPPED] B4 B4: 0 / 4", lines


def test_fatal_prereq_then_threshold(tmp_path):
    manifest = [["name", "min-score", "threshold-message"], ["Sheet1", 2, "Too low."]]
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": ann(1), "B3": ann(2, depends=["Z9"]), "B4": ann(4)},
        [("B2", None), ("B3", "F"), ("B4", None)],
        manifest=manifest,
    )
    res, lines = run_report(tmp_path, key, sub)
    # Only B2 (1 point) is earned before the halt: below min-score 2.
    assert res.stdout == "Assignment Score: 0 / 7\n", res
    assert lines == [
        "Sheet 'Sheet1':",
        "  Too low.",
        "Sheet 'Sheet1': 0 / 7",
        "Total: 0 / 7",
    ]
