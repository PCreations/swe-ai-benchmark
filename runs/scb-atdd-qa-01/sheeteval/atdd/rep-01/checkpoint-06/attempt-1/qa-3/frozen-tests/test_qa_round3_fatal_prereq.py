"""QA round (checkpoint 4): a fatal-flagged rule that is prerequisite-gated.

Spec: a fatal rule halts the sheet when its outcome is "INCORRECT (not CORRECT)".
A prerequisite-gated fatal rule never reaches a CORRECT outcome, so it must
also halt the sheet: every remaining rule is reported as SKIPPED.
"""

from test_gating_flags_threshold import ann, make_key, run_report, score, log_lines


def test_fatal_prereq_interaction_skips_remaining(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
                   {"B2": ann(1), "B3": ann(2, depends=["B2"]), "B4": ann(3), "B5": ann(4)},
                   ["B2", "B3", "B4", "B5"], flags=[None, "F", None, None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2, "B4": 3, "B5": 4})
    assert rep == [
        "Sheet 'Budget':",
        "  [INCORRECT] B2 B2: 0 / 1",
        "  [PREREQ] B3 B3: 0 / 2 (requires B2)",
        "  [SKIPPED] B4 B4: 0 / 3",
        "  [SKIPPED] B5 B5: 0 / 4",
        "Sheet 'Budget': 0 / 10",
        "Total: 0 / 10",
    ]
    assert score(res) == "Assignment Score: 0 / 10"


def test_fatal_prereq_interaction_log_lines(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3},
                   {"B2": ann(1), "B3": ann(2, depends=["B2"]), "B4": ann(3)},
                   ["B2", "B3", "B4"], flags=[None, "F", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2, "B4": 3}, "--log")
    logs = log_lines(res)
    assert len(logs) == 3
    assert "SKIPPED" in logs[2].upper()
    assert " CORRECT" not in logs[2] and "INCORRECT" not in logs[2]


def test_fatal_prereq_concealed_combo(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3},
                   {"B2": ann(1), "B3": ann(2, depends=["B2"]), "B4": ann(3)},
                   ["B2", "B3", "B4"], flags=["C", "CF", "c"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2, "B4": 3})
    assert rep == [
        "Sheet 'Budget':",
        "  [INCORRECT] B2 [concealed]: 0 / 1",
        "  [PREREQ] B3 [concealed]: 0 / 2 (requires B2)",
        "  [SKIPPED] B4 [concealed]: 0 / 3",
        "Sheet 'Budget': 0 / 6",
        "Total: 0 / 6",
    ]
    assert score(res) == "Assignment Score: 0 / 6"


def test_fatal_prereq_uses_unmet_dependency_cross_sheet(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3},
                   {"B2": ann(1), "B3": ann(2, depends=["Other!B2"]), "B4": ann(3)},
                   ["B2", "B3", "B4"], flags=[None, "F", None],
                   extra_sheets=[("Other", {"B2": 1})])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2, "B4": 3})
    assert res.stderr.strip() != ""  # warning for the cross-sheet dependency
    assert rep[1] == "  [CORRECT] B2 B2: 1 / 1"
    assert rep[2].startswith("  [PREREQ] B3 B3: 0 / 2 (requires ")
    assert rep[3] == "  [SKIPPED] B4 B4: 0 / 3"
    assert score(res) == "Assignment Score: 1 / 6"


def test_fatal_prereq_uses_unmet_dependency_without_rule(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3, "Z9": 4},
                   {"B2": ann(1), "B3": ann(2, depends=["B2", "Z9"]), "B4": ann(3)},
                   ["B2", "B3", "B4"], flags=[None, "f", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2, "B4": 3, "Z9": 4})
    assert rep[2] == "  [PREREQ] B3 B3: 0 / 2 (requires Z9)"
    assert rep[3] == "  [SKIPPED] B4 B4: 0 / 3"
    assert score(res) == "Assignment Score: 1 / 6"
