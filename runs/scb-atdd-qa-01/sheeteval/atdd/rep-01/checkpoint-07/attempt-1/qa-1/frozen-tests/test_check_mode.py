"""Acceptance tests: check mode (--check-mode / -C), scenarios, fail-template feedback."""
import re

from xlsx_builder import Formula

COLS = {"flags": "B", "check-name": "C", "expected-outcome": "D",
        "fail-message": "E", "expected-points": "F"}


def ann(points, kind="literal", mode=None, depends=None, tolerance=None, extra=""):
    text = "rule:\n  kind: %s\n  points: %s\n" % (kind, points)
    if mode is not None:
        text += "  mode: %s\n" % mode
    if tolerance is not None:
        text += "  tolerance: %s\n" % tolerance
    if depends is not None:
        text += "  depends: [%s]\n" % ", ".join('"%s"' % d for d in depends)
    return text + extra


def checklist(rows):
    """rows: list of coord or (coord, {column-name: value})."""
    cells = {"A1": "number"}
    for name, col in COLS.items():
        cells[col + "1"] = name
    for i, row in enumerate(rows, start=2):
        coord, opts = (row, {}) if isinstance(row, str) else row
        cells["A%d" % i] = coord
        for name, value in opts.items():
            cells["%s%d" % (COLS[name], i)] = value
    return cells


def make_key(runner, sheets, min_score=None, message=None):
    """sheets: list of (sheet_name, key_cells, comments, checklist_rows)."""
    manifest = {"A1": "name"}
    if min_score is not None:
        manifest["B1"] = "min-score"
    if message is not None:
        manifest["C1"] = "threshold-message"
    wb = []
    for i, (name, _cells, _comments, _rows) in enumerate(sheets, start=2):
        manifest["A%d" % i] = name
        if min_score is not None:
            manifest["B%d" % i] = min_score
        if message is not None:
            manifest["C%d" % i] = message
    wb.append(("EvalManifest", manifest))
    for name, cells, comments, rows in sheets:
        wb.append((name + "_Checklist", checklist(rows)))
        wb.append((name, cells, comments))
    return runner.make("key.xlsx", wb)


def nonblank(text):
    return [l.rstrip() for l in text.splitlines() if l.strip()]


CHECK_RE = re.compile(r"^(PASS|FAIL): |^.+: \d+ / \d+ passed$|^Total: \d+ / \d+ passed$")


def check_lines(text):
    """Only the check-mode contract lines (per-check, per-sheet, total)."""
    return [l.strip() for l in text.splitlines() if CHECK_RE.match(l.strip())]


def run(runner, tmp_path, key, sub_sheets, *extra):
    sub = runner.make("sub.xlsx", sub_sheets)
    res = runner.run(key, sub, *extra)
    assert res.returncode == 0, res.stderr
    return res


def run_report(runner, tmp_path, key, sub_sheets, *extra):
    out = tmp_path / "report.txt"
    res = run(runner, tmp_path, key, sub_sheets, "--report-file", out, *extra)
    return res, out.read_text(encoding="utf-8")


def warnings(res):
    return [l for l in res.stderr.splitlines() if "warning" in l.lower()]


BASIC = ("Budget", {"B2": 1, "B3": 2}, {"B2": ann(3), "B3": ann(2)}, ["B2", "B3"])


# ------------------------------------------------------------------ stdout contract


def test_check_mode_stdout_only_summary(runner, tmp_path):
    key = make_key(runner, [BASIC])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 9})], "--check-mode")
    assert nonblank(res.stdout) == ["Total: 1 / 2 passed"]


def test_short_flag_C(runner, tmp_path):
    key = make_key(runner, [BASIC])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 2})], "-C")
    assert nonblank(res.stdout) == ["Total: 2 / 2 passed"]


def test_check_mode_detailed_lines(runner, tmp_path):
    key = make_key(runner, [BASIC])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 9})], "--check-mode", "--detailed")
    assert check_lines(res.stdout) == [
        "PASS: Budget.B2",
        "FAIL: Budget.B3",
        "Budget: 1 / 2 passed",
        "Total: 1 / 2 passed",
    ]
    assert nonblank(res.stdout)[-1] == "Total: 1 / 2 passed"
    assert "Assignment Score" not in res.stdout


def test_check_mode_report_file_without_detailed(runner, tmp_path):
    key = make_key(runner, [BASIC])
    res, rep = run_report(runner, tmp_path, key, [("Budget", {"B2": 7, "B3": 2})], "--check-mode")
    assert nonblank(res.stdout) == ["Total: 1 / 2 passed"]
    assert check_lines(rep) == [
        "FAIL: Budget.B2",
        "PASS: Budget.B3",
        "Budget: 1 / 2 passed",
        "Total: 1 / 2 passed",
    ]


def test_check_mode_score_file_pass_count(runner, tmp_path):
    key = make_key(runner, [BASIC])
    score = tmp_path / "score.txt"
    run(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 9})], "--check-mode", "--score-file", score)
    assert score.read_text(encoding="utf-8").strip() == "1"


def test_check_mode_all_outputs_combined(runner, tmp_path):
    key = make_key(runner, [BASIC])
    score = tmp_path / "score.txt"
    res, rep = run_report(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 2})],
                          "-C", "--detailed", "--score-file", score)
    expected = ["PASS: Budget.B2", "PASS: Budget.B3", "Budget: 2 / 2 passed", "Total: 2 / 2 passed"]
    assert check_lines(res.stdout) == expected
    assert check_lines(rep) == expected
    assert score.read_text(encoding="utf-8").strip() == "2"


def test_sheets_in_manifest_order_rules_in_checklist_order(runner, tmp_path):
    key = make_key(runner, [
        ("Zeta", {"B2": 1, "B3": 2}, {"B2": ann(1), "B3": ann(1)}, ["B3", "B2"]),
        ("Alpha", {"C5": "x"}, {"C5": ann(1)}, ["C5"]),
    ])
    res = run(runner, tmp_path, key,
              [("Alpha", {"C5": "x"}), ("Zeta", {"B2": 1, "B3": 0})], "-C", "--detailed")
    assert check_lines(res.stdout) == [
        "FAIL: Zeta.B3",
        "PASS: Zeta.B2",
        "Zeta: 1 / 2 passed",
        "PASS: Alpha.C5",
        "Alpha: 1 / 1 passed",
        "Total: 2 / 3 passed",
    ]


def test_non_check_mode_unchanged(runner, tmp_path):
    key = make_key(runner, [BASIC])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 9})])
    assert nonblank(res.stdout) == ["Assignment Score: 3 / 5"]


# ------------------------------------------------------------------ check names


def test_custom_check_name(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2}, {"B2": ann(3), "B3": ann(2)},
                             [("B2", {"check-name": "income-total"}), ("B3", {"check-name": ""})])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 2})], "-C", "--detailed")
    assert check_lines(res.stdout)[:2] == ["PASS: income-total", "PASS: Budget.B3"]


def test_concealed_rule_uses_actual_cell_ref(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": ann(3)}, [("B2", {"flags": "C"})])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1})], "-C", "--detailed")
    assert check_lines(res.stdout) == ["PASS: Budget.B2", "Budget: 1 / 1 passed", "Total: 1 / 1 passed"]
    assert "concealed" not in res.stdout


# ------------------------------------------------------------------ expected-outcome


def test_expected_outcome_fail_inverts(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2}, {"B2": ann(3), "B3": ann(2)},
                             [("B2", {"expected-outcome": "fail"}),
                              ("B3", {"expected-outcome": "fail"})])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 99, "B3": 2})], "-C", "--detailed")
    assert check_lines(res.stdout) == [
        "PASS: Budget.B2",
        "FAIL: Budget.B3",
        "Budget: 1 / 2 passed",
        "Total: 1 / 2 passed",
    ]


def test_expected_outcome_pass_explicit(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": ann(3)},
                             [("B2", {"expected-outcome": "pass"})])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1})], "-C")
    assert nonblank(res.stdout) == ["Total: 1 / 1 passed"]


def test_expected_outcome_unrecognized_warns_defaults_pass(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": ann(3)},
                             [("B2", {"expected-outcome": "maybe"})])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1})], "-C", "--detailed")
    assert check_lines(res.stdout)[0] == "PASS: Budget.B2"
    assert warnings(res)


def test_prereq_counts_as_base_fail(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2},
                             {"B2": ann(3), "B3": ann(2, depends=["B2"])},
                             ["B2", ("B3", {"expected-outcome": "fail"})])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 5, "B3": 2})], "-C", "--detailed")
    # B3 would be correct, but its prerequisite fails -> PREREQ -> base FAIL -> inverted PASS
    assert check_lines(res.stdout) == [
        "FAIL: Budget.B2",
        "PASS: Budget.B3",
        "Budget: 1 / 2 passed",
        "Total: 1 / 2 passed",
    ]


# ------------------------------------------------------------------ expected-points


def test_expected_points_match_and_mismatch(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2}, {"B2": ann(3), "B3": ann(2)},
                             [("B2", {"expected-points": 3}), ("B3", {"expected-points": 1})])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 2})], "-C", "--detailed")
    assert check_lines(res.stdout) == [
        "PASS: Budget.B2",
        "FAIL: Budget.B3",
        "Budget: 1 / 2 passed",
        "Total: 1 / 2 passed",
    ]


def test_expected_points_text_numeric_parsed(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": ann(3)},
                             [("B2", {"expected-points": "3.0"})])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1})], "-C")
    assert nonblank(res.stdout) == ["Total: 1 / 1 passed"]


def test_expected_points_with_expected_fail(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2},
                             {"B2": ann(3), "B3": ann(2, mode="penalty")},
                             [("B2", {"expected-outcome": "fail", "expected-points": 0}),
                              ("B3", {"expected-outcome": "fail", "expected-points": -2})])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 9, "B3": 9})], "-C", "--detailed")
    assert check_lines(res.stdout)[:2] == ["PASS: Budget.B2", "PASS: Budget.B3"]


def test_expected_points_exact_no_tolerance(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": ann(3)},
                             [("B2", {"expected-points": 2.999})])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1})], "-C")
    assert nonblank(res.stdout) == ["Total: 0 / 1 passed"]


def test_expected_points_non_numeric_warns_and_ignored(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": ann(3)},
                             [("B2", {"expected-points": "lots"})])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1})], "-C", "--detailed")
    assert check_lines(res.stdout)[0] == "PASS: Budget.B2"
    assert warnings(res)


# ------------------------------------------------------------------ fatal / threshold


def test_fatal_failure_skips_rest_as_failed(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2, "B4": 3},
                             {"B2": ann(1), "B3": ann(1), "B4": ann(1)},
                             [("B2", {"flags": "F"}), "B3", "B4"])])
    res = run(runner, tmp_path, key, [("Budget", {"B2": 0, "B3": 2, "B4": 3})], "-C", "--detailed")
    assert check_lines(res.stdout) == [
        "FAIL: Budget.B2",
        "FAIL: Budget.B3",
        "FAIL: Budget.B4",
        "Budget: 0 / 3 passed",
        "Total: 0 / 3 passed",
    ]


def test_threshold_zeroes_sheet_pass_count(runner, tmp_path):
    key = make_key(runner, [BASIC], min_score=5, message="Not enough points.")
    res, rep = run_report(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 9})], "-C")
    assert nonblank(res.stdout) == ["Total: 0 / 2 passed"]
    lines = nonblank(rep)
    assert "PASS: Budget.B2" in [l.strip() for l in lines]
    assert "FAIL: Budget.B3" in [l.strip() for l in lines]
    stripped = [l.strip() for l in lines]
    msg = stripped.index("Not enough points.")
    summ = stripped.index("Budget: 0 / 2 passed")
    assert msg < summ
    assert stripped.index("FAIL: Budget.B3") < summ
    assert stripped[-1] == "Total: 0 / 2 passed"


def test_threshold_met_keeps_counts(runner, tmp_path):
    key = make_key(runner, [BASIC], min_score=3)
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 9})], "-C")
    assert nonblank(res.stdout) == ["Total: 1 / 2 passed"]


# ------------------------------------------------------------------ scenario


def scen(points, cases, tolerance=None):
    text = ann(points, kind="scenario", tolerance=tolerance)
    text += "scenarios:\n"
    for name, body in cases:
        text += "  %s:\n" % name
        for line in body:
            text += "    %s\n" % line
    return text


SCEN_CASES = [
    ("small", ["input: {B2: 2, B3: 2}", "output: 4"]),
    ("big", ["input: {B2: 10, B3: 10}", "output: 100"]),
]


def scen_key(runner, comment, rows=("B4",)):
    return make_key(runner, [("Calc", {"B2": 1, "B3": 1, "B4": Formula("B2*B3", 1)},
                              {"B4": comment}, list(rows))])


def test_scenario_cases_pass(runner, tmp_path):
    key = scen_key(runner, scen(3, SCEN_CASES))
    res = run(runner, tmp_path, key,
              [("Calc", {"B2": 0, "B3": 0, "B4": Formula("B2*B3", 0)})], "-C", "--detailed")
    assert check_lines(res.stdout) == [
        "PASS: Calc.B4.small",
        "PASS: Calc.B4.big",
        "Calc: 2 / 2 passed",
        "Total: 2 / 2 passed",
    ]


def test_scenario_partial_fail_definition_order(runner, tmp_path):
    key = scen_key(runner, scen(3, SCEN_CASES))
    res = run(runner, tmp_path, key,
              [("Calc", {"B2": 0, "B3": 0, "B4": Formula("B2+B3", 0)})], "-C", "--detailed")
    assert check_lines(res.stdout) == [
        "PASS: Calc.B4.small",
        "FAIL: Calc.B4.big",
        "Calc: 1 / 2 passed",
        "Total: 1 / 2 passed",
    ]


def test_scenario_custom_check_name(runner, tmp_path):
    key = make_key(runner, [("Calc", {"B2": 1, "B3": 1, "B4": Formula("B2*B3", 1)},
                             {"B4": scen(3, SCEN_CASES)},
                             [("B4", {"check-name": "product"})])])
    res = run(runner, tmp_path, key,
              [("Calc", {"B2": 0, "B3": 0, "B4": Formula("B2*B3", 0)})], "-C", "--detailed")
    assert check_lines(res.stdout)[:2] == ["PASS: product.small", "PASS: product.big"]


def test_scenario_overrides_isolated_between_cases(runner, tmp_path):
    cases = [
        ("first", ["input: {B2: 5, B3: 5}", "output: 25"]),
        ("second", ["input: {B2: 3}", "output: 21"]),  # B3 from submission (7)
    ]
    key = scen_key(runner, scen(2, cases))
    res = run(runner, tmp_path, key,
              [("Calc", {"B2": 1, "B3": 7, "B4": Formula("B2*B3", 7)})], "-C", "--detailed")
    assert check_lines(res.stdout)[:2] == ["PASS: Calc.B4.first", "PASS: Calc.B4.second"]


def test_scenario_case_tolerance(runner, tmp_path):
    cases = [
        ("loose", ["input: {B2: 2, B3: 3}", "output: 6.05", "tolerance: 0.1"]),
        ("strict", ["input: {B2: 2, B3: 3}", "output: 6.05"]),
    ]
    key = scen_key(runner, scen(2, cases))
    res = run(runner, tmp_path, key,
              [("Calc", {"B2": 0, "B3": 0, "B4": Formula("B2*B3", 0)})], "-C", "--detailed")
    assert check_lines(res.stdout)[:2] == ["PASS: Calc.B4.loose", "FAIL: Calc.B4.strict"]


def test_scenario_rule_tolerance_used_when_case_has_none(runner, tmp_path):
    cases = [("approx", ["input: {B2: 2, B3: 3}", "output: 6.05"])]
    key = scen_key(runner, scen(2, cases, tolerance=0.1))
    res = run(runner, tmp_path, key,
              [("Calc", {"B2": 0, "B3": 0, "B4": Formula("B2*B3", 0)})], "-C")
    assert nonblank(res.stdout) == ["Total: 1 / 1 passed"]


def test_scenario_submission_without_formula_fails_each_case(runner, tmp_path):
    key = scen_key(runner, scen(3, SCEN_CASES))
    res = run(runner, tmp_path, key, [("Calc", {"B2": 2, "B3": 2, "B4": 4})], "-C", "--detailed")
    assert check_lines(res.stdout) == [
        "FAIL: Calc.B4.small",
        "FAIL: Calc.B4.big",
        "Calc: 0 / 2 passed",
        "Total: 0 / 2 passed",
    ]


def test_scenario_case_missing_output_skipped(runner, tmp_path):
    cases = [
        ("good", ["input: {B2: 2, B3: 2}", "output: 4"]),
        ("broken", ["input: {B2: 1, B3: 1}"]),
        ("noinput", ["output: 4"]),
    ]
    key = make_key(runner, [("Calc", {"B2": 1, "B3": 1, "B4": Formula("B2*B3", 1), "C2": 5},
                             {"B4": scen(2, cases), "C2": ann(1)}, ["B4", "C2"])])
    res = run(runner, tmp_path, key,
              [("Calc", {"B2": 0, "B3": 0, "B4": Formula("B2*B3", 0), "C2": 5})], "-C", "--detailed")
    assert check_lines(res.stdout) == [
        "PASS: Calc.B4.good",
        "PASS: Calc.C2",
        "Calc: 2 / 2 passed",
        "Total: 2 / 2 passed",
    ]
    assert len(warnings(res)) >= 2
    assert "broken" not in res.stdout
    assert "noinput" not in res.stdout


def test_scenario_key_without_formula_warns(runner, tmp_path):
    key = make_key(runner, [("Calc", {"B2": 1, "B3": 1, "B4": 1, "C2": 5},
                             {"B4": scen(3, SCEN_CASES), "C2": ann(1)}, ["B4", "C2"])])
    res = run(runner, tmp_path, key,
              [("Calc", {"B2": 0, "B3": 0, "B4": Formula("B2*B3", 0), "C2": 5})], "-C", "--detailed")
    assert warnings(res)
    lines = check_lines(res.stdout)
    assert "PASS: Calc.C2" in lines
    assert not any(l.startswith("PASS: Calc.B4") for l in lines)


# ------------------------------------------------------------------ fail-template (non-check mode)


def tmpl_key(runner, key_cells, template, rows=("B2", "B3")):
    extra = 'fail-template: "%s"\n' % template
    comments = {"B2": ann(2, extra=extra), "B3": ann(1)}
    return make_key(runner, [("Budget", key_cells, comments, list(rows))])


def test_fail_template_feedback_in_report(runner, tmp_path):
    key = tmpl_key(runner, {"B2": 10, "B3": 1}, "Expected $expected but got $actual")
    res, rep = run_report(runner, tmp_path, key, [("Budget", {"B2": 7.5, "B3": 1})])
    assert nonblank(res.stdout) == ["Assignment Score: 1 / 3"]
    lines = nonblank(rep)
    i = lines.index("  [INCORRECT] B2 B2: 0 / 2")
    assert lines[i + 1] == "    Feedback: Expected 10 but got 7.5"
    assert lines[i + 2] == "  [CORRECT] B3 B3: 1 / 1"


def test_fail_template_feedback_in_detailed_stdout(runner, tmp_path):
    key = tmpl_key(runner, {"B2": 3.14159, "B3": 1}, "Want $expected, have $actual")
    res = run(runner, tmp_path, key, [("Budget", {"B2": 2, "B3": 1})], "--detailed")
    lines = nonblank(res.stdout)
    i = lines.index("  [INCORRECT] B2 B2: 0 / 2")
    assert lines[i + 1] == "    Feedback: Want 3.14, have 2"


def test_fail_template_not_shown_when_correct(runner, tmp_path):
    key = tmpl_key(runner, {"B2": 10, "B3": 1}, "Expected $expected")
    res, rep = run_report(runner, tmp_path, key, [("Budget", {"B2": 10, "B3": 1})], "--detailed")
    assert "Feedback:" not in rep
    assert "Feedback:" not in res.stdout


def test_fail_template_cell_placeholder(runner, tmp_path):
    key = tmpl_key(runner, {"B2": 10, "B3": 1}, "Your note: $C1")
    res, rep = run_report(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 1, "C1": "hello"})])
    lines = nonblank(rep)
    i = lines.index("  [INCORRECT] B2 B2: 0 / 2")
    assert lines[i + 1] == "    Feedback: Your note: hello"


def test_fail_template_single_pass_substitution(runner, tmp_path):
    key = tmpl_key(runner, {"B2": 10, "B3": 1}, "Got $C1")
    res, rep = run_report(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 1, "C1": "$expected"})])
    lines = nonblank(rep)
    i = lines.index("  [INCORRECT] B2 B2: 0 / 2")
    assert lines[i + 1] == "    Feedback: Got $expected"


def test_fail_template_missing_submission_sheet_placeholder_empty(runner, tmp_path):
    key = make_key(runner, [
        ("Budget", {"B2": 10}, {"B2": ann(2, extra='fail-template: "Note [$C1]"\n')}, ["B2"]),
        ("Other", {"A1": 1}, {"A1": ann(1)}, ["A1"]),
    ])
    res, rep = run_report(runner, tmp_path, key, [("Other", {"A1": 1})])
    lines = nonblank(rep)
    i = next(n for n, l in enumerate(lines) if l.startswith("  [INCORRECT] B2"))
    assert lines[i + 1] == "    Feedback: Note []"
    assert warnings(res)
