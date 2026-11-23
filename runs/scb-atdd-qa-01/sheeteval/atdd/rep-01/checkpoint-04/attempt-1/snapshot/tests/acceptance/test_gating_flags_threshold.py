"""Acceptance tests: prerequisite gating, fatal/concealed flags, min-score thresholds."""


def ann(points, kind="literal", mode=None, depends=None):
    text = "rule:\n  kind: %s\n  points: %s\n" % (kind, points)
    if mode is not None:
        text += "  mode: %s\n" % mode
    if depends is not None:
        text += "  depends: [%s]\n" % ", ".join('"%s"' % d for d in depends)
    return text


def make_key(runner, key_cells, comments, rows, flags=None, sheet="Budget",
             min_score=None, message=None, extra_sheets=()):
    """rows: list of coords; flags: parallel list (or None)."""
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
    sheets = [
        ("EvalManifest", manifest),
        (sheet + "_Checklist", checklist),
        (sheet, key_cells, comments),
    ]
    sheets.extend(extra_sheets)
    return runner.make("key.xlsx", sheets)


def nonblank(text):
    return [l.rstrip() for l in text.splitlines() if l.strip()]


def run_report(runner, tmp_path, key, sub_cells, *extra, sheet="Budget"):
    s = runner.make("sub.xlsx", [(sheet, sub_cells)])
    out = tmp_path / "report.txt"
    res = runner.run(key, s, "--report-file", out, *extra)
    assert res.returncode == 0, res.stderr
    return res, nonblank(out.read_text(encoding="utf-8"))


def score(res):
    lines = res.stdout.splitlines()
    return lines[-1]


def log_lines(res):
    return [l for l in res.stderr.splitlines() if l.startswith("LOG ")]


# ---------------------------------------------------------------- prerequisites


def test_prereq_met(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(3), "B3": ann(2, depends=["B2"])}, ["B2", "B3"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2})
    assert score(res) == "Assignment Score: 5 / 5"
    assert rep == [
        "Sheet 'Budget':",
        "  [CORRECT] B2 B2: 3 / 3",
        "  [CORRECT] B3 B3: 2 / 2",
        "Sheet 'Budget': 5 / 5",
        "Total: 5 / 5",
    ]


def test_prereq_unmet_incorrect_dependency(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(3), "B3": ann(2, depends=["B2"])}, ["B2", "B3"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 9, "B3": 2})
    assert score(res) == "Assignment Score: 0 / 5"
    assert rep == [
        "Sheet 'Budget':",
        "  [INCORRECT] B2 B2: 0 / 3",
        "  [PREREQ] B3 B3: 0 / 2 (requires B2)",
        "Sheet 'Budget': 0 / 5",
        "Total: 0 / 5",
    ]


def test_prereq_multiple_dependencies_one_unmet(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "C3": 5, "D4": 7},
                   {"B2": ann(1), "C3": ann(1), "D4": ann(4, depends=["B2", "C3"])},
                   ["B2", "C3", "D4"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "C3": 6, "D4": 7})
    assert score(res) == "Assignment Score: 1 / 6"
    assert "  [PREREQ] D4 D4: 0 / 4 (requires C3)" in rep


def test_prereq_all_dependencies_met(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "C3": 5, "D4": 7},
                   {"B2": ann(1), "C3": ann(1), "D4": ann(4, depends=["B2", "C3"])},
                   ["B2", "C3", "D4"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "C3": 5, "D4": 7})
    assert score(res) == "Assignment Score: 6 / 6"


def test_prereq_dependency_later_in_checklist_is_unmet(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(3, depends=["B3"]), "B3": ann(2)}, ["B2", "B3"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2})
    assert score(res) == "Assignment Score: 2 / 5"
    assert rep[1] == "  [PREREQ] B2 B2: 0 / 3 (requires B3)"
    assert rep[2] == "  [CORRECT] B3 B3: 2 / 2"


def test_prereq_dependency_without_rule_is_unmet(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "Z9": 4},
                   {"B2": ann(3), "B3": ann(2, depends=["Z9"])}, ["B2", "B3"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2, "Z9": 4})
    assert score(res) == "Assignment Score: 3 / 5"
    assert rep[2] == "  [PREREQ] B3 B3: 0 / 2 (requires Z9)"


def test_prereq_chain_gated_dependency_is_unmet(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3},
                   {"B2": ann(1), "B3": ann(2, depends=["B2"]), "B4": ann(4, depends=["B3"])},
                   ["B2", "B3", "B4"])
    # B4 matches, but B3 is gated, so B4 is gated too.
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2, "B4": 3})
    assert score(res) == "Assignment Score: 0 / 7"
    assert rep[2] == "  [PREREQ] B3 B3: 0 / 2 (requires B2)"
    assert rep[3] == "  [PREREQ] B4 B4: 0 / 4 (requires B3)"


def test_prereq_cross_sheet_reference_warns_unmet(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(3), "B3": ann(2, depends=["Other!B2"])}, ["B2", "B3"],
                   extra_sheets=[("Other", {"B2": 1})])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2})
    assert score(res) == "Assignment Score: 3 / 5"
    assert rep[2].startswith("  [PREREQ] B3 B3: 0 / 2 (requires ")
    assert res.stderr.strip() != ""


def test_prereq_on_penalty_rule_correct_satisfies(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(3, mode="penalty"), "B3": ann(2, depends=["B2"])}, ["B2", "B3"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2})
    assert score(res) == "Assignment Score: 2 / 2"
    assert rep[1] == "  [CORRECT] B2 B2: 0 / 3"
    assert rep[2] == "  [CORRECT] B3 B3: 2 / 2"


def test_prereq_on_penalty_rule_incorrect_unmet(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(3, mode="penalty"), "B3": ann(2, depends=["B2"])}, ["B2", "B3"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 5, "B3": 2})
    assert score(res) == "Assignment Score: -3 / 2"
    assert rep[2] == "  [PREREQ] B3 B3: 0 / 2 (requires B2)"


def test_prereq_gated_penalty_rule_counts_abs_in_max(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(4), "B3": ann(3, mode="penalty", depends=["B2"])}, ["B2", "B3"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 9})
    assert score(res) == "Assignment Score: 0 / 7"
    assert rep[2] == "  [PREREQ] B3 B3: 0 / 3 (requires B2)"


def test_prereq_computed_kind(runner, tmp_path):
    from xlsx_builder import Formula
    key = make_key(runner, {"B2": 2, "B3": Formula("B2*2", 4)},
                   {"B2": ann(1), "B3": ann(2, kind="computed", depends=["B2"])}, ["B2", "B3"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 3, "B3": Formula("B2*2", 6)})
    assert score(res) == "Assignment Score: 0 / 3"
    assert rep[2] == "  [PREREQ] B3 B3: 0 / 2 (requires B2)"


def test_prereq_log_line(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(3), "B3": ann(2, depends=["B2"])}, ["B2", "B3"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 9, "B3": 2}, "--log")
    logs = log_lines(res)
    assert logs[0] == "LOG Budget.B2: literal INCORRECT"
    assert len(logs) == 2
    assert logs[1].startswith("LOG Budget.B3")
    assert "PREREQ" in logs[1].upper()
    assert " CORRECT" not in logs[1] and "INCORRECT" not in logs[1]


# ---------------------------------------------------------------- fatal


def test_fatal_failure_skips_remaining(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
                   {"B2": ann(1), "B3": ann(2), "B4": ann(3), "B5": ann(4)},
                   ["B2", "B3", "B4", "B5"], flags=[None, "F", None, None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 0, "B4": 3, "B5": 4})
    assert score(res) == "Assignment Score: 1 / 10"
    assert rep == [
        "Sheet 'Budget':",
        "  [CORRECT] B2 B2: 1 / 1",
        "  [INCORRECT] B3 B3: 0 / 2",
        "  [SKIPPED] B4 B4: 0 / 3",
        "  [SKIPPED] B5 B5: 0 / 4",
        "Sheet 'Budget': 1 / 10",
        "Total: 1 / 10",
    ]


def test_fatal_correct_does_not_halt(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2)}, ["B2", "B3"], flags=["F", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2})
    assert score(res) == "Assignment Score: 3 / 3"
    assert "SKIPPED" not in "\n".join(rep)


def test_fatal_lowercase_flag(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2)}, ["B2", "B3"], flags=["f", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2})
    assert score(res) == "Assignment Score: 0 / 3"
    assert rep[2] == "  [SKIPPED] B3 B3: 0 / 2"


def test_fatal_skipped_penalty_rule_counts_abs_in_max(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(4), "B3": ann(3, mode="penalty")}, ["B2", "B3"], flags=["F", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 9})
    assert score(res) == "Assignment Score: 0 / 7"
    assert rep[2] == "  [SKIPPED] B3 B3: 0 / 3"


def test_fatal_penalty_rule_failure_halts(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(2, mode="penalty"), "B3": ann(5)}, ["B2", "B3"], flags=["F", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2})
    assert score(res) == "Assignment Score: -2 / 5"
    assert rep[1] == "  [INCORRECT] B2 B2: -2 / 2"
    assert rep[2] == "  [SKIPPED] B3 B3: 0 / 5"


def test_fatal_halt_only_affects_its_sheet(runner, tmp_path):
    key = runner.make("key.xlsx", [
        ("EvalManifest", {"A1": "name", "A2": "One", "A3": "Two"}),
        ("One_Checklist", {"A1": "number", "B1": "flags", "A2": "A1", "B2": "F", "A3": "A2"}),
        ("Two_Checklist", {"A1": "number", "A2": "A1"}),
        ("One", {"A1": 1, "A2": 2}, {"A1": ann(1), "A2": ann(2)}),
        ("Two", {"A1": 3}, {"A1": ann(4)}),
    ])
    s = runner.make("sub.xlsx", [("One", {"A1": 0, "A2": 2}), ("Two", {"A1": 3})])
    out = tmp_path / "r.txt"
    res = runner.run(key, s, "--report-file", out)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 7"
    rep = nonblank(out.read_text(encoding="utf-8"))
    assert "  [SKIPPED] A2 A2: 0 / 2" in rep
    assert "  [CORRECT] A1 A1: 4 / 4" in rep


def test_fatal_skips_dependent_rule_as_skipped(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2, depends=["B2"])}, ["B2", "B3"], flags=["F", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2})
    assert rep[2] == "  [SKIPPED] B3 B3: 0 / 2"


def test_fatal_skipped_log_line(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2)}, ["B2", "B3"], flags=["F", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2}, "--log")
    logs = log_lines(res)
    assert logs[0] == "LOG Budget.B2: literal INCORRECT"
    assert len(logs) == 2
    assert logs[1].startswith("LOG Budget.B3")
    assert "SKIPPED" in logs[1].upper()
    assert " CORRECT" not in logs[1] and "INCORRECT" not in logs[1]


# ---------------------------------------------------------------- concealed


def test_concealed_correct_and_incorrect(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2)}, ["B2", "B3"], flags=["C", "c"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 0})
    assert score(res) == "Assignment Score: 1 / 3"
    assert rep == [
        "Sheet 'Budget':",
        "  [CORRECT] B2 [concealed]: 1 / 1",
        "  [INCORRECT] B3 [concealed]: 0 / 2",
        "Sheet 'Budget': 1 / 3",
        "Total: 1 / 3",
    ]


def test_concealed_prereq_shows_actual_dependency(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2, depends=["B2"])}, ["B2", "B3"], flags=["C", "C"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2})
    assert rep[1] == "  [INCORRECT] B2 [concealed]: 0 / 1"
    assert rep[2] == "  [PREREQ] B3 [concealed]: 0 / 2 (requires B2)"


def test_concealed_skipped(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2)}, ["B2", "B3"], flags=["F", "C"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2})
    assert rep[1] == "  [INCORRECT] B2 B2: 0 / 1"
    assert rep[2] == "  [SKIPPED] B3 [concealed]: 0 / 2"


def test_combined_cf_and_fc(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3},
                   {"B2": ann(1), "B3": ann(2), "B4": ann(3)}, ["B2", "B3", "B4"],
                   flags=["CF", "fc", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 0, "B4": 3})
    assert score(res) == "Assignment Score: 1 / 6"
    assert rep[1:4] == [
        "  [CORRECT] B2 [concealed]: 1 / 1",
        "  [INCORRECT] B3 [concealed]: 0 / 2",
        "  [SKIPPED] B4 B4: 0 / 3",
    ]


def test_concealed_detailed_stdout(runner, tmp_path):
    key = make_key(runner, {"B2": 1}, {"B2": ann(1)}, ["B2"], flags=["C"])
    s = runner.make("sub.xlsx", [("Budget", {"B2": 1})])
    res = runner.run(key, s, "--detailed")
    assert res.returncode == 0, res.stderr
    assert "  [CORRECT] B2 [concealed]: 1 / 1" in res.stdout.splitlines()


def test_unrecognized_flag_warns_and_applies_known(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2)}, ["B2", "B3"], flags=["FX", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2})
    assert res.stderr.strip() != ""
    assert score(res) == "Assignment Score: 0 / 3"
    assert rep[2] == "  [SKIPPED] B3 B3: 0 / 2"


def test_unrecognized_flag_only_warns(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2)}, ["B2", "B3"], flags=["Q", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2})
    assert res.stderr.strip() != ""
    assert score(res) == "Assignment Score: 2 / 3"
    assert rep[1] == "  [INCORRECT] B2 B2: 0 / 1"


def test_m_flag_is_manual(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2)}, ["B2", "B3"], flags=[None, "M"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2})
    assert score(res) == "Assignment Score: 1 / 1"


def test_known_flags_no_warning(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2)}, ["B2", "B3"], flags=["C", "CF"])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2})
    assert res.stderr.strip() == ""


# ---------------------------------------------------------------- min-score threshold


def test_threshold_triggers_with_message(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(3), "B3": ann(2)}, ["B2", "B3"],
                   min_score=4, message="Please revisit the budget basics.")
    sc = tmp_path / "score.txt"
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 0}, "--score-file", sc)
    assert score(res) == "Assignment Score: 0 / 5"
    assert sc.read_text(encoding="utf-8") == "0\n"
    assert rep == [
        "Sheet 'Budget':",
        "  Please revisit the budget basics.",
        "Sheet 'Budget': 0 / 5",
        "Total: 0 / 5",
    ]


def test_threshold_met_exactly_not_triggered(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(3), "B3": ann(2)}, ["B2", "B3"], min_score=3, message="nope")
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 0})
    assert score(res) == "Assignment Score: 3 / 5"
    assert "  nope" not in rep
    assert "  [CORRECT] B2 B2: 3 / 3" in rep


def test_threshold_default_message(runner, tmp_path):
    key = make_key(runner, {"B2": 1}, {"B2": ann(3)}, ["B2"], min_score=1)
    res, rep = run_report(runner, tmp_path, key, {"B2": 0})
    assert rep == [
        "Sheet 'Budget':",
        "  Minimum score not met.",
        "Sheet 'Budget': 0 / 3",
        "Total: 0 / 3",
    ]


def test_threshold_blank_message_uses_default(runner, tmp_path):
    key = make_key(runner, {"B2": 1}, {"B2": ann(3)}, ["B2"], min_score=1, message="   ")
    res, rep = run_report(runner, tmp_path, key, {"B2": 0})
    assert rep[1] == "  Minimum score not met."


def test_threshold_blank_min_score_no_threshold(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2}, {"B2": ann(3), "B3": ann(2)}, ["B2", "B3"],
                   min_score="", message="msg")
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2})
    assert score(res) == "Assignment Score: 2 / 5"
    assert "  msg" not in rep


def test_threshold_non_numeric_warns_and_ignored(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2}, {"B2": ann(3), "B3": ann(2)}, ["B2", "B3"],
                   min_score="lots", message="msg")
    res, rep = run_report(runner, tmp_path, key, {"B2": 0, "B3": 2})
    assert score(res) == "Assignment Score: 2 / 5"
    assert "  msg" not in rep
    assert res.stderr.strip() != ""


def test_threshold_fractional(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2}, {"B2": ann(2.5), "B3": ann(2)}, ["B2", "B3"],
                   min_score=2.75)
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 0})
    assert score(res) == "Assignment Score: 0 / 4.5"


def test_threshold_only_affects_its_sheet(runner, tmp_path):
    key = runner.make("key.xlsx", [
        ("EvalManifest", {"A1": "name", "B1": "min-score", "C1": "threshold-message",
                          "A2": "One", "B2": 5, "C2": "One failed",
                          "A3": "Two"}),
        ("One_Checklist", {"A1": "number", "A2": "A1", "A3": "A2"}),
        ("Two_Checklist", {"A1": "number", "A2": "A1"}),
        ("One", {"A1": 1, "A2": 2}, {"A1": ann(3), "A2": ann(4)}),
        ("Two", {"A1": 3}, {"A1": ann(2)}),
    ])
    s = runner.make("sub.xlsx", [("One", {"A1": 1, "A2": 0}), ("Two", {"A1": 3})])
    out = tmp_path / "r.txt"
    res = runner.run(key, s, "--report-file", out)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 2 / 9"
    assert nonblank(out.read_text(encoding="utf-8")) == [
        "Sheet 'One':",
        "  One failed",
        "Sheet 'One': 0 / 7",
        "Sheet 'Two':",
        "  [CORRECT] A1 A1: 2 / 2",
        "Sheet 'Two': 2 / 2",
        "Total: 2 / 9",
    ]


def test_threshold_detailed_suppresses_rule_lines(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(3), "B3": ann(2)}, ["B2", "B3"], min_score=4, message="Too low")
    s = runner.make("sub.xlsx", [("Budget", {"B2": 1, "B3": 0})])
    res = runner.run(key, s, "--detailed")
    assert res.returncode == 0, res.stderr
    assert nonblank(res.stdout) == [
        "Sheet 'Budget':",
        "  Too low",
        "Sheet 'Budget': 0 / 5",
        "Total: 0 / 5",
        "Assignment Score: 0 / 5",
    ]


def test_threshold_detailed_not_triggered_shows_rules(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(3), "B3": ann(2)}, ["B2", "B3"], min_score=1, message="Too low")
    s = runner.make("sub.xlsx", [("Budget", {"B2": 1, "B3": 0})])
    res = runner.run(key, s, "--detailed")
    assert res.returncode == 0, res.stderr
    assert nonblank(res.stdout) == [
        "Sheet 'Budget':",
        "  [CORRECT] B2 B2: 3 / 3",
        "  [INCORRECT] B3 B3: 0 / 2",
        "Sheet 'Budget': 3 / 5",
        "Total: 3 / 5",
        "Assignment Score: 3 / 5",
    ]


def test_threshold_with_penalties(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(2), "B3": ann(5, mode="penalty")}, ["B2", "B3"], min_score=0)
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 0})
    # 2 - 5 = -3 < 0 -> zeroed
    assert score(res) == "Assignment Score: 0 / 2"
    assert rep[1] == "  Minimum score not met."


def test_threshold_manual_rules_ignored(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(2), "B3": ann(5)}, ["B2", "B3"], flags=[None, "manual"], min_score=2)
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2})
    assert score(res) == "Assignment Score: 2 / 2"


def test_fatal_then_threshold_met(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3},
                   {"B2": ann(3), "B3": ann(1), "B4": ann(4)}, ["B2", "B3", "B4"],
                   flags=[None, "F", None], min_score=3)
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 0, "B4": 3})
    assert score(res) == "Assignment Score: 3 / 8"
    assert rep[3] == "  [SKIPPED] B4 B4: 0 / 4"


def test_fatal_then_threshold_missed(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3},
                   {"B2": ann(3), "B3": ann(1), "B4": ann(4)}, ["B2", "B3", "B4"],
                   flags=[None, "F", None], min_score=4, message="Halted")
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 0, "B4": 3})
    assert score(res) == "Assignment Score: 0 / 8"
    assert rep == [
        "Sheet 'Budget':",
        "  Halted",
        "Sheet 'Budget': 0 / 8",
        "Total: 0 / 8",
    ]
