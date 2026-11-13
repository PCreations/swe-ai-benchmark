"""Acceptance tests: check mode (--check-mode / -C), scenario rules, fail-template feedback."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_sheeteval import make, manifest_cells, run  # noqa: E402
from xlsxbuild import Formula  # noqa: E402

COLUMNS = ("number", "flags", "check-name", "expected-outcome", "fail-message", "expected-points")
LETTERS = "ABCDEF"


def ann(points=5, kind="literal", mode=None, extra=""):
    text = "rule:\n  kind: %s\n  points: %s\n" % (kind, points)
    if mode is not None:
        text += "  mode: %s\n" % mode
    return text + extra


def checklist(rows):
    """rows: list of dicts keyed by checklist column names (missing -> blank)."""
    cells = {}
    for j, col in enumerate(COLUMNS):
        cells["%s1" % LETTERS[j]] = col
    for i, row in enumerate(rows, start=2):
        for j, col in enumerate(COLUMNS):
            if row.get(col) is not None:
                cells["%s%d" % (LETTERS[j], i)] = row[col]
    return cells


def build(tmp_path, sheets, manifest=None, sub_missing=()):
    """sheets: list of (name, rows, key_cells, sub_cells, comments)."""
    names = [s[0] for s in sheets]
    key_sheets = [("EvalManifest", manifest or manifest_cells(names), None)]
    sub_sheets = []
    for name, rows, key_cells, sub_cells, comments in sheets:
        key_sheets.append((name + "_Checklist", checklist(rows), None))
        key_sheets.append((name, key_cells, comments))
        if name not in sub_missing:
            sub_sheets.append((name, sub_cells, None))
    if not sub_sheets:
        sub_sheets.append(("Other", {"A1": 1}, None))
    return make(tmp_path, key_sheets, sub_sheets)


def one(tmp_path, rows, key_cells, sub_cells, comments, sheet="Budget"):
    return build(tmp_path, [(sheet, rows, key_cells, sub_cells, comments)])


def nonblank(text):
    return [l.strip() for l in text.splitlines() if l.strip()]


def detailed(key, sub, *extra):
    res = run(key, sub, "--check-mode", "--detailed", *extra)
    assert res.returncode == 0, res.stderr
    return res, nonblank(res.stdout)


def check_lines(lines):
    return [l for l in lines if l.startswith("PASS: ") or l.startswith("FAIL: ")]


# ================================================================ output contract


def test_check_mode_stdout_only_summary(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}, {"number": "A2"}, {"number": "A3"}],
        {"A1": 1, "A2": 2, "A3": 3}, {"A1": 1, "A2": 9, "A3": 3},
        {"A1": ann(), "A2": ann(), "A3": ann()},
    )
    res = run(key, sub, "--check-mode")
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Total: 2 / 3 passed\n"


def test_check_mode_short_flag(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}, {"number": "A2"}],
        {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2}, {"A1": ann(), "A2": ann()},
    )
    res = run(key, sub, "-C")
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Total: 2 / 2 passed\n"


def test_check_mode_detailed_lines_default_names(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "B2"}, {"number": "A1"}],
        {"A1": 1, "B2": 2}, {"A1": 1, "B2": 7}, {"A1": ann(), "B2": ann()},
    )
    res, lines = detailed(key, sub)
    assert lines == [
        "FAIL: Budget.B2",
        "PASS: Budget.A1",
        "Budget: 1 / 2 passed",
        "Total: 1 / 2 passed",
    ]


def test_check_mode_custom_check_names(tmp_path):
    key, sub = one(
        tmp_path,
        [{"number": "A1", "check-name": "income-total"}, {"number": "A2", "check-name": "  "},
         {"number": "A3", "check-name": "rate"}],
        {"A1": 1, "A2": 2, "A3": 3}, {"A1": 1, "A2": 2, "A3": 0},
        {"A1": ann(), "A2": ann(), "A3": ann()},
    )
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["PASS: income-total", "PASS: Budget.A2", "FAIL: rate"]
    assert lines[-1] == "Total: 2 / 3 passed"


def test_check_mode_sheets_in_manifest_order(tmp_path):
    key, sub = build(tmp_path, [
        ("Zeta", [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann()}),
        ("Alpha", [{"number": "A1"}, {"number": "B1"}], {"A1": 1, "B1": 2}, {"A1": 0, "B1": 2},
         {"A1": ann(), "B1": ann()}),
    ])
    res, lines = detailed(key, sub)
    assert lines == [
        "PASS: Zeta.A1",
        "Zeta: 1 / 1 passed",
        "FAIL: Alpha.A1",
        "PASS: Alpha.B1",
        "Alpha: 1 / 2 passed",
        "Total: 2 / 3 passed",
    ]


def test_check_mode_score_file_pass_count(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}, {"number": "A2"}, {"number": "A3"}],
        {"A1": 1, "A2": 2, "A3": 3}, {"A1": 1, "A2": 2, "A3": 0},
        {"A1": ann(points=10), "A2": ann(points=10), "A3": ann(points=10)},
    )
    sf = tmp_path / "score.txt"
    res = run(key, sub, "--check-mode", "--score-file", sf)
    assert res.returncode == 0, res.stderr
    assert sf.read_text(encoding="utf-8").strip() == "2"
    assert res.stdout == "Total: 2 / 3 passed\n"


def test_check_mode_report_file_full_without_detailed(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}, {"number": "A2"}],
        {"A1": 1, "A2": 2}, {"A1": 1, "A2": 5}, {"A1": ann(), "A2": ann()},
    )
    rpt = tmp_path / "report.txt"
    sf = tmp_path / "score.txt"
    res = run(key, sub, "--check-mode", "--report-file", rpt, "--score-file", sf)
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Total: 1 / 2 passed\n"
    assert nonblank(rpt.read_text(encoding="utf-8")) == [
        "PASS: Budget.A1",
        "FAIL: Budget.A2",
        "Budget: 1 / 2 passed",
        "Total: 1 / 2 passed",
    ]
    assert sf.read_text(encoding="utf-8").strip() == "1"


def test_check_mode_report_matches_detailed_stdout(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}, {"number": "A2"}],
        {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2}, {"A1": ann(), "A2": ann()},
    )
    rpt = tmp_path / "report.txt"
    res, lines = detailed(key, sub, "--report-file", rpt)
    assert nonblank(rpt.read_text(encoding="utf-8")) == lines


def test_non_check_mode_unchanged_with_new_columns(tmp_path):
    key, sub = one(
        tmp_path,
        [{"number": "A1", "check-name": "x", "expected-outcome": "fail", "expected-points": 0},
         {"number": "A2", "fail-message": "nope"}],
        {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0}, {"A1": ann(3), "A2": ann(4)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Assignment Score: 3 / 7\n"


# ================================================================ expected-outcome / expected-points


def test_expected_outcome_fail_inverts(tmp_path):
    key, sub = one(
        tmp_path,
        [{"number": "A1", "expected-outcome": "fail"}, {"number": "A2", "expected-outcome": "fail"},
         {"number": "A3", "expected-outcome": "pass"}],
        {"A1": 1, "A2": 2, "A3": 3}, {"A1": 0, "A2": 2, "A3": 3},
        {"A1": ann(), "A2": ann(), "A3": ann()},
    )
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["PASS: Budget.A1", "FAIL: Budget.A2", "PASS: Budget.A3"]
    assert lines[-1] == "Total: 2 / 3 passed"


def test_expected_outcome_unrecognized_warns_defaults_pass(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1", "expected-outcome": "maybe"}, {"number": "A2", "expected-outcome": "maybe"}],
        {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0}, {"A1": ann(), "A2": ann()},
    )
    res, lines = detailed(key, sub)
    assert "Warning" in res.stderr
    assert check_lines(lines) == ["PASS: Budget.A1", "FAIL: Budget.A2"]


def test_expected_points_match_and_mismatch(tmp_path):
    key, sub = one(
        tmp_path,
        [{"number": "A1", "expected-points": 5}, {"number": "A2", "expected-points": 3},
         {"number": "A3", "expected-points": "2.0"}, {"number": "A4", "expected-points": 4.99}],
        {"A1": 1, "A2": 2, "A3": 3, "A4": 4}, {"A1": 1, "A2": 2, "A3": 3, "A4": 4},
        {"A1": ann(5), "A2": ann(5), "A3": ann(2), "A4": ann(5)},
    )
    res, lines = detailed(key, sub)
    assert check_lines(lines) == [
        "PASS: Budget.A1", "FAIL: Budget.A2", "PASS: Budget.A3", "FAIL: Budget.A4"]
    assert lines[-1] == "Total: 2 / 4 passed"


def test_expected_points_with_expected_fail_and_penalty(tmp_path):
    key, sub = one(
        tmp_path,
        [{"number": "A1", "expected-outcome": "fail", "expected-points": -2},
         {"number": "A2", "expected-outcome": "fail", "expected-points": 0},
         {"number": "A3", "expected-outcome": "fail", "expected-points": 0}],
        {"A1": 1, "A2": 2, "A3": 3}, {"A1": 0, "A2": 0, "A3": 0},
        {"A1": ann(2, mode="penalty"), "A2": ann(2, mode="penalty"), "A3": ann(4)},
    )
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["PASS: Budget.A1", "FAIL: Budget.A2", "PASS: Budget.A3"]


def test_expected_points_non_numeric_warns_and_ignored(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1", "expected-points": "lots"}],
        {"A1": 1}, {"A1": 1}, {"A1": ann(5)},
    )
    res, lines = detailed(key, sub)
    assert "Warning" in res.stderr
    assert check_lines(lines) == ["PASS: Budget.A1"]


# ================================================================ fatal / threshold / concealed


def test_fatal_failure_skips_rest_as_failed(tmp_path):
    key, sub = one(
        tmp_path,
        [{"number": "A1", "flags": "F"}, {"number": "A2"}, {"number": "A3", "expected-outcome": "pass"}],
        {"A1": 1, "A2": 2, "A3": 3}, {"A1": 0, "A2": 2, "A3": 3},
        {"A1": ann(), "A2": ann(), "A3": ann()},
    )
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["FAIL: Budget.A1", "FAIL: Budget.A2", "FAIL: Budget.A3"]
    assert lines[-2:] == ["Budget: 0 / 3 passed", "Total: 0 / 3 passed"]


def test_threshold_zeroes_sheet_pass_count(tmp_path):
    manifest = {"A1": "name", "B1": "min-score", "C1": "threshold-message",
                "A2": "Budget", "B2": 4, "C2": "Too low.",
                "A3": "Extra"}
    key, sub = build(tmp_path, [
        ("Budget", [{"number": "A1"}, {"number": "A2"}], {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
         {"A1": ann(1), "A2": ann(5)}),
        ("Extra", [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann(1)}),
    ], manifest=manifest)
    rpt = tmp_path / "report.txt"
    sf = tmp_path / "score.txt"
    res = run(key, sub, "--check-mode", "--report-file", rpt, "--score-file", sf)
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Total: 1 / 3 passed\n"
    lines = nonblank(rpt.read_text(encoding="utf-8"))
    idx = lines.index("Budget: 0 / 2 passed")
    budget_checks = [l for l in lines[:idx] if l.startswith(("PASS: ", "FAIL: "))]
    assert [l.split(" ", 1)[1] for l in budget_checks] == ["Budget.A1", "Budget.A2"]
    assert any("Too low." in l for l in lines[:idx])
    msg_idx = max(i for i, l in enumerate(lines[:idx]) if "Too low." in l)
    assert msg_idx > max(i for i, l in enumerate(lines[:idx]) if l.startswith(("PASS: ", "FAIL: ")))
    assert "Extra: 1 / 1 passed" in lines
    assert lines[-1] == "Total: 1 / 3 passed"
    assert sf.read_text(encoding="utf-8").strip() == "1"


def test_threshold_met_counts_normally(tmp_path):
    manifest = {"A1": "name", "B1": "min-score", "A2": "Budget", "B2": 1}
    key, sub = build(tmp_path, [
        ("Budget", [{"number": "A1"}, {"number": "A2"}], {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
         {"A1": ann(1), "A2": ann(5)}),
    ], manifest=manifest)
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["PASS: Budget.A1", "FAIL: Budget.A2"]
    assert lines[-2:] == ["Budget: 1 / 2 passed", "Total: 1 / 2 passed"]


def test_concealed_uses_actual_cell_ref_in_default_name(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1", "flags": "C"}, {"number": "B3", "flags": "C", "check-name": "hidden"}],
        {"A1": 1, "B3": 2}, {"A1": 1, "B3": 0}, {"A1": ann(), "B3": ann()},
    )
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["PASS: Budget.A1", "FAIL: hidden"]
    assert not any("[concealed]" in l for l in lines)


def test_manual_rule_not_counted(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1", "flags": "manual"}, {"number": "A2"}],
        {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2}, {"A1": ann(), "A2": ann()},
    )
    res = run(key, sub, "--check-mode")
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Total: 1 / 1 passed\n"


def test_prereq_counts_as_failed_check(tmp_path):
    dep = ann(3).replace("  points: 3\n", "  points: 3\n  depends: [\"A1\"]\n")
    key, sub = one(
        tmp_path, [{"number": "A1"}, {"number": "A2"}, {"number": "A3", "expected-outcome": "fail"}],
        {"A1": 1, "A2": 2, "A3": 3}, {"A1": 0, "A2": 2, "A3": 3},
        {"A1": ann(), "A2": dep, "A3": dep},
    )
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["FAIL: Budget.A1", "FAIL: Budget.A2", "PASS: Budget.A3"]


# ================================================================ scenario rules


SCEN = """\
scenarios:
  small:
    input: {A1: 2, B1: 3}
    output: 5
  big:
    input: {A1: 10, B1: 20}
    output: 30
"""


def scen_fixture(tmp_path, sub_c1, extra=SCEN, rows=None, key_c1=None, sub_extra=None):
    key_cells = {"A1": 1, "B1": 1, "C1": key_c1 if key_c1 is not None else Formula("A1+B1", 2)}
    sub_cells = {"A1": 1, "B1": 1, "C1": sub_c1}
    sub_cells.update(sub_extra or {})
    return one(tmp_path, rows or [{"number": "C1"}], key_cells, sub_cells,
               {"C1": ann(4, kind="scenario", extra=extra)})


def test_scenario_all_cases_pass(tmp_path):
    key, sub = scen_fixture(tmp_path, Formula("A1+B1", 2))
    res, lines = detailed(key, sub)
    assert lines == [
        "PASS: Budget.C1.small",
        "PASS: Budget.C1.big",
        "Budget: 2 / 2 passed",
        "Total: 2 / 2 passed",
    ]


def test_scenario_case_failure_and_custom_name(tmp_path):
    # formula is right only for the "big" case (small yields 6, not 5)
    key, sub = scen_fixture(tmp_path, Formula("A1+B1+IF(A1=2,1,0)", 2),
                            rows=[{"number": "C1", "check-name": "sum"}])
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["FAIL: sum.small", "PASS: sum.big"]
    assert lines[-1] == "Total: 1 / 2 passed"


def test_scenario_cases_in_definition_order(tmp_path):
    extra = """\
scenarios:
  zz:
    input: {A1: 1, B1: 1}
    output: 2
  aa:
    input: {A1: 3, B1: 1}
    output: 4
  mm:
    input: {A1: 0, B1: 0}
    output: 99
"""
    key, sub = scen_fixture(tmp_path, Formula("A1+B1", 2), extra=extra)
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["PASS: Budget.C1.zz", "PASS: Budget.C1.aa", "FAIL: Budget.C1.mm"]


def test_scenario_cases_isolated(tmp_path):
    # second case overrides only A1; B1 must revert to submission's own value (100)
    extra = """\
scenarios:
  first:
    input: {A1: 1, B1: 5}
    output: 6
  second:
    input: {A1: 2}
    output: 102
"""
    key, sub = scen_fixture(tmp_path, Formula("A1+B1", 2), extra=extra, sub_extra={"B1": 100})
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["PASS: Budget.C1.first", "PASS: Budget.C1.second"]


def test_scenario_case_tolerance(tmp_path):
    extra = """\
scenarios:
  loose:
    input: {A1: 1, B1: 3}
    output: 0.33
    tolerance: 0.01
  strict:
    input: {A1: 1, B1: 3}
    output: 0.33
"""
    key, sub = scen_fixture(tmp_path, Formula("A1/B1", 1), extra=extra,
                            key_c1=Formula("A1/B1", 1))
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["PASS: Budget.C1.loose", "FAIL: Budget.C1.strict"]


def test_scenario_submission_without_formula_fails_cases(tmp_path):
    key, sub = scen_fixture(tmp_path, 5)
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["FAIL: Budget.C1.small", "FAIL: Budget.C1.big"]
    assert lines[-1] == "Total: 0 / 2 passed"


def test_scenario_expected_fail_inverts_per_case(tmp_path):
    key, sub = scen_fixture(tmp_path, Formula("A1*B1", 1),
                            rows=[{"number": "C1", "expected-outcome": "fail"}])
    res, lines = detailed(key, sub)
    assert check_lines(lines) == ["PASS: Budget.C1.small", "PASS: Budget.C1.big"]


def test_scenario_case_missing_output_skipped(tmp_path):
    extra = """\
scenarios:
  good:
    input: {A1: 2, B1: 3}
    output: 5
  nooutput:
    input: {A1: 2, B1: 3}
  noinput:
    output: 5
"""
    key, sub = scen_fixture(tmp_path, Formula("A1+B1", 2), extra=extra)
    res, lines = detailed(key, sub)
    assert "Warning" in res.stderr
    assert check_lines(lines) == ["PASS: Budget.C1.good"]
    assert lines[-2:] == ["Budget: 1 / 1 passed", "Total: 1 / 1 passed"]


def test_scenario_all_cases_skipped_contribute_nothing(tmp_path):
    extra = """\
scenarios:
  a:
    output: 5
  b:
    input: {A1: 1}
"""
    key, sub = one(
        tmp_path, [{"number": "A1"}, {"number": "C1"}],
        {"A1": 1, "B1": 1, "C1": Formula("A1+B1", 2)},
        {"A1": 1, "B1": 1, "C1": Formula("A1+B1", 2)},
        {"A1": ann(), "C1": ann(4, kind="scenario", extra=extra)},
    )
    res, lines = detailed(key, sub)
    assert "Warning" in res.stderr
    assert check_lines(lines) == ["PASS: Budget.A1"]
    assert lines[-1] == "Total: 1 / 1 passed"


def test_scenario_key_without_formula_warns(tmp_path):
    key, sub = scen_fixture(tmp_path, Formula("A1+B1", 2), key_c1=2)
    res = run(key, sub, "--check-mode")
    assert res.returncode == 0, res.stderr
    assert "Warning" in res.stderr
    assert res.stdout.startswith("Total: 0 / ")


def test_scenario_mixed_with_regular_rules_counts(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}, {"number": "C1"}, {"number": "D1"}],
        {"A1": 1, "B1": 1, "C1": Formula("A1+B1", 2), "D1": 7},
        {"A1": 1, "B1": 1, "C1": Formula("A1+B1", 2), "D1": 8},
        {"A1": ann(), "C1": ann(4, kind="scenario", extra=SCEN), "D1": ann()},
    )
    sf = tmp_path / "score.txt"
    res = run(key, sub, "--check-mode", "--score-file", sf)
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Total: 3 / 4 passed\n"
    assert sf.read_text(encoding="utf-8").strip() == "3"


# ================================================================ fail-template (non-check mode)


def tmpl(template, points=5):
    return ann(points, extra="fail-template: %s\n" % template)


def report_lines(tmp_path, key, sub, *extra):
    rpt = tmp_path / "report.txt"
    res = run(key, sub, "--report-file", rpt, *extra)
    assert res.returncode == 0, res.stderr
    return res, rpt.read_text(encoding="utf-8").splitlines()


def test_fail_template_feedback_beneath_failing_rule(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}, {"number": "A2"}],
        {"A1": 10, "A2": 3}, {"A1": 7, "A2": 3},
        {"A1": tmpl("'Expected $expected but got $actual'"),
         "A2": tmpl("'Expected $expected but got $actual'")},
    )
    res, lines = report_lines(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 5 / 10\n"
    i = next(i for i, l in enumerate(lines) if l.startswith("  [INCORRECT]") and "A1" in l)
    assert lines[i + 1] == "    Feedback: Expected 10 but got 7"
    feedback = [l for l in lines if "Feedback:" in l]
    assert feedback == ["    Feedback: Expected 10 but got 7"]


def test_fail_template_in_detailed_stdout(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}], {"A1": 10}, {"A1": 7},
        {"A1": tmpl("'Got $actual'")},
    )
    res = run(key, sub, "--detailed")
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    i = next(i for i, l in enumerate(lines) if l.startswith("  [INCORRECT]"))
    assert lines[i + 1] == "    Feedback: Got 7"
    assert lines[-1] == "Assignment Score: 0 / 5"


def test_fail_template_not_on_stdout_without_detailed(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}], {"A1": 10}, {"A1": 7}, {"A1": tmpl("'Got $actual'")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Assignment Score: 0 / 5\n"


def test_fail_template_numeric_rendering(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}], {"A1": 2.5}, {"A1": 1.256},
        {"A1": tmpl("'want $expected have $actual'")},
    )
    res, lines = report_lines(tmp_path, key, sub)
    assert "    Feedback: want 2.5 have 1.26" in lines


def test_fail_template_cell_placeholder(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}], {"A1": 10, "B1": 0}, {"A1": 7, "B1": 42},
        {"A1": tmpl("'B1 is $B1'")},
    )
    res, lines = report_lines(tmp_path, key, sub)
    assert "    Feedback: B1 is 42" in lines


def test_fail_template_single_pass_substitution(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}], {"A1": 10}, {"A1": 7, "B1": "$C1", "C1": 99},
        {"A1": tmpl("'see $B1'")},
    )
    res, lines = report_lines(tmp_path, key, sub)
    assert "    Feedback: see $C1" in lines


def test_fail_template_missing_submission_sheet_placeholder(tmp_path):
    key, sub = build(tmp_path, [
        ("Budget", [{"number": "A1"}], {"A1": 10}, {}, {"A1": tmpl("'[$B1]'")}),
    ], sub_missing=("Budget",))
    res, lines = report_lines(tmp_path, key, sub)
    assert "Warning" in res.stderr
    assert "    Feedback: []" in lines
