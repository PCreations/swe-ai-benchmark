"""Acceptance tests for sheeteval checkpoint 6: check mode (--check-mode / -C),
_Checklist check columns, `scenario` rule kind and `fail-template` feedback."""
import re

import pytest

from conftest import build_key, build_submission, run_cli
from xlsx_builder import Formula

HEADER = ["number", "flags", "check-name", "expected-outcome", "fail-message", "expected-points"]


def ann(kind="literal", points=5, tolerance=None, mode=None, fail_template=None, extra=""):
    text = f"rule:\n  kind: {kind}\n  points: {points}\n"
    if tolerance is not None:
        text += f"  tolerance: {tolerance}\n"
    if mode is not None:
        text += f"  mode: {mode}\n"
    if fail_template is not None:
        text += f"fail-template: \"{fail_template}\"\n"
    return text + extra


def row(coord, flags=None, name=None, outcome=None, message=None, points=None):
    return [coord, flags, name, outcome, message, points]


def make(tmp_path, sheets, manifest=None):
    """sheets: list of (name, key_cells, sub_cells or None, comments, checklist_rows)."""
    graded = [(n, kc, cm) for n, kc, _, cm, _ in sheets]
    checklists = {n: [HEADER] + rows for n, _, _, _, rows in sheets}
    key = build_key(tmp_path / "key.xlsx", graded=graded, checklists=checklists, manifest=manifest)
    sub = build_submission(
        tmp_path / "sub.xlsx", [(n, sc) for n, _, sc, _, _ in sheets if sc is not None]
    )
    return key, sub


CHECK_RE = re.compile(r"^(PASS|FAIL): (.+)$")
SUMMARY_RE = re.compile(r"^(.+): (\d+) / (\d+) passed$")


def checks(text):
    return [l.strip() for l in text.splitlines() if CHECK_RE.match(l.strip())]


def structural(text):
    """Per-check lines, per-sheet summaries and total, in order."""
    out = []
    for l in text.splitlines():
        s = l.strip()
        if CHECK_RE.match(s) or SUMMARY_RE.match(s):
            out.append(s)
    return out


def ok(res):
    assert res.returncode == 0, res
    return res


def simple(tmp_path, rows, key_cells=None, sub_cells=None, comments=None):
    key_cells = key_cells or {"A1": 1, "A2": 2, "A3": 3}
    sub_cells = sub_cells or {"A1": 1, "A2": 99, "A3": 3}
    comments = comments or {"A1": ann(), "A2": ann(), "A3": ann()}
    return make(tmp_path, [("Sheet1", key_cells, sub_cells, comments, rows)])


# ================================================================ basic output


def test_check_mode_stdout_only_summary(tmp_path):
    key, sub = simple(tmp_path, [row("A1"), row("A2"), row("A3")])
    res = ok(run_cli(key, sub, "--check-mode"))
    assert res.stdout == "Total: 2 / 3 passed\n"


def test_check_mode_short_flag(tmp_path):
    key, sub = simple(tmp_path, [row("A1"), row("A2"), row("A3")])
    res = ok(run_cli(key, sub, "-C"))
    assert res.stdout == "Total: 2 / 3 passed\n"


def test_check_mode_detailed_default_names(tmp_path):
    key, sub = simple(tmp_path, [row("A1"), row("A2"), row("A3")])
    res = ok(run_cli(key, sub, "--check-mode", "--detailed"))
    assert structural(res.stdout) == [
        "PASS: Sheet1.A1",
        "FAIL: Sheet1.A2",
        "PASS: Sheet1.A3",
        "Sheet1: 2 / 3 passed",
        "Total: 2 / 3 passed",
    ]
    assert res.stdout.rstrip("\n").splitlines()[-1] == "Total: 2 / 3 passed"
    assert "Assignment Score" not in res.stdout
    assert "[CORRECT]" not in res.stdout


def test_check_mode_custom_check_names_and_checklist_order(tmp_path):
    key, sub = simple(tmp_path, [row("A3", name="third"), row("A1", name="first"), row("A2")])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["PASS: third", "PASS: first", "FAIL: Sheet1.A2"]


def test_check_mode_sheets_in_manifest_order(tmp_path):
    key, sub = make(
        tmp_path,
        [
            ("Alpha", {"A1": 1}, {"A1": 1}, {"A1": ann()}, [row("A1")]),
            ("Beta", {"B1": 2}, {"B1": 3}, {"B1": ann()}, [row("B1")]),
        ],
        manifest=[["name"], ["Beta"], ["Alpha"]],
    )
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert structural(res.stdout) == [
        "FAIL: Beta.B1",
        "Beta: 0 / 1 passed",
        "PASS: Alpha.A1",
        "Alpha: 1 / 1 passed",
        "Total: 1 / 2 passed",
    ]


def test_check_mode_report_file_full_without_detailed(tmp_path):
    key, sub = simple(tmp_path, [row("A1"), row("A2"), row("A3")])
    report = tmp_path / "report.txt"
    res = ok(run_cli(key, sub, "-C", "--report-file", report))
    assert res.stdout == "Total: 2 / 3 passed\n"
    text = report.read_text(encoding="utf-8")
    assert structural(text) == [
        "PASS: Sheet1.A1",
        "FAIL: Sheet1.A2",
        "PASS: Sheet1.A3",
        "Sheet1: 2 / 3 passed",
        "Total: 2 / 3 passed",
    ]
    assert "Assignment Score" not in text


def test_check_mode_score_file_contains_pass_count(tmp_path):
    key, sub = simple(tmp_path, [row("A1"), row("A2"), row("A3")])
    score = tmp_path / "score.txt"
    res = ok(run_cli(key, sub, "-C", "--score-file", score))
    assert res.stdout == "Total: 2 / 3 passed\n"
    assert score.read_text(encoding="utf-8").strip() == "2"


def test_check_mode_all_outputs_combined(tmp_path):
    key, sub = simple(tmp_path, [row("A1"), row("A2"), row("A3")])
    score = tmp_path / "score.txt"
    report = tmp_path / "report.txt"
    res = ok(run_cli(key, sub, "-C", "--detailed", "--score-file", score, "--report-file", report))
    assert structural(res.stdout) == structural(report.read_text(encoding="utf-8"))
    assert score.read_text(encoding="utf-8").strip() == "2"


def test_non_check_mode_unchanged_with_new_columns(tmp_path):
    key, sub = simple(tmp_path, [row("A1", name="x", outcome="fail", points=0), row("A2"), row("A3")])
    res = ok(run_cli(key, sub))
    assert res.stdout == "Assignment Score: 10 / 15\n"


# ================================================================ expected-outcome / points


def test_expected_outcome_fail_inverts(tmp_path):
    key, sub = simple(tmp_path, [row("A1", outcome="fail"), row("A2", outcome="fail"), row("A3", outcome="pass")])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["FAIL: Sheet1.A1", "PASS: Sheet1.A2", "PASS: Sheet1.A3"]
    assert res.stdout.splitlines()[-1] == "Total: 2 / 3 passed"


def test_expected_outcome_unrecognized_warns_defaults_to_pass(tmp_path):
    key, sub = simple(tmp_path, [row("A1", outcome="maybe"), row("A2", outcome="bogus"), row("A3")])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["PASS: Sheet1.A1", "FAIL: Sheet1.A2", "PASS: Sheet1.A3"]
    assert res.stderr.strip() != ""


def test_expected_points_match_and_mismatch(tmp_path):
    key, sub = simple(tmp_path, [row("A1", points=5), row("A2"), row("A3", points=3)])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["PASS: Sheet1.A1", "FAIL: Sheet1.A2", "FAIL: Sheet1.A3"]
    assert res.stdout.splitlines()[-1] == "Total: 1 / 3 passed"


def test_expected_points_as_string_number(tmp_path):
    key, sub = simple(tmp_path, [row("A1", points="5"), row("A2"), row("A3", points="5.0")])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["PASS: Sheet1.A1", "FAIL: Sheet1.A2", "PASS: Sheet1.A3"]


def test_expected_points_no_tolerance(tmp_path):
    key, sub = simple(tmp_path, [row("A1", points=4.999), row("A2"), row("A3")])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout)[0] == "FAIL: Sheet1.A1"


def test_expected_points_with_expected_fail(tmp_path):
    # A2 is incorrect: inverted base -> PASS, and earned 0 == 0.
    key, sub = simple(tmp_path, [row("A1"), row("A2", outcome="fail", points=0), row("A3")])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["PASS: Sheet1.A1", "PASS: Sheet1.A2", "PASS: Sheet1.A3"]


def test_expected_points_mismatch_with_expected_fail(tmp_path):
    key, sub = simple(tmp_path, [row("A1"), row("A2", outcome="fail", points=5), row("A3")])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout)[1] == "FAIL: Sheet1.A2"


def test_expected_points_penalty_mode(tmp_path):
    comments = {"A1": ann(), "A2": ann(points=-4, mode="penalty"), "A3": ann()}
    key, sub = simple(
        tmp_path, [row("A1"), row("A2", outcome="fail", points=-4), row("A3")], comments=comments
    )
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["PASS: Sheet1.A1", "PASS: Sheet1.A2", "PASS: Sheet1.A3"]


def test_expected_points_non_numeric_warns_and_ignored(tmp_path):
    key, sub = simple(tmp_path, [row("A1", points="lots"), row("A2"), row("A3")])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["PASS: Sheet1.A1", "FAIL: Sheet1.A2", "PASS: Sheet1.A3"]
    assert res.stderr.strip() != ""


# ================================================================ fatal / threshold / concealed


def test_fatal_failure_skips_rest_counted_as_failed(tmp_path):
    key, sub = simple(tmp_path, [row("A2", flags="F"), row("A1"), row("A3")])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert structural(res.stdout) == [
        "FAIL: Sheet1.A2",
        "FAIL: Sheet1.A1",
        "FAIL: Sheet1.A3",
        "Sheet1: 0 / 3 passed",
        "Total: 0 / 3 passed",
    ]


def test_prereq_failure_is_failed_check(tmp_path):
    comments = {
        "A1": ann(),
        "A2": ann(),
        "A3": 'rule:\n  kind: literal\n  points: 5\n  depends: ["A2"]\n',
    }
    key, sub = simple(tmp_path, [row("A1"), row("A2"), row("A3")], comments=comments)
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["PASS: Sheet1.A1", "FAIL: Sheet1.A2", "FAIL: Sheet1.A3"]


def test_threshold_zeroes_sheet_pass_count(tmp_path):
    key, sub = make(
        tmp_path,
        [
            ("Sheet1", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 99}, {"A1": ann(), "A2": ann()},
             [row("A1"), row("A2")]),
            ("Other", {"B1": 1}, {"B1": 1}, {"B1": ann()}, [row("B1")]),
        ],
        manifest=[["name", "min-score", "threshold-message"], ["Sheet1", 8, "Too low!"], ["Other", None, None]],
    )
    report = tmp_path / "report.txt"
    res = ok(run_cli(key, sub, "-C", "--report-file", report))
    assert res.stdout == "Total: 1 / 3 passed\n"
    lines = [l.strip() for l in report.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert "Sheet1: 0 / 2 passed" in lines
    assert "Too low!" in lines
    assert lines.index("Too low!") < lines.index("Sheet1: 0 / 2 passed")
    sheet1_checks = [l for l in lines[: lines.index("Sheet1: 0 / 2 passed")] if CHECK_RE.match(l)]
    assert len(sheet1_checks) == 2
    assert lines[-1] == "Total: 1 / 3 passed"


def test_threshold_met_counts_normally(tmp_path):
    key, sub = make(
        tmp_path,
        [("Sheet1", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 99}, {"A1": ann(), "A2": ann()},
          [row("A1"), row("A2")])],
        manifest=[["name", "min-score"], ["Sheet1", 5]],
    )
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert structural(res.stdout) == [
        "PASS: Sheet1.A1", "FAIL: Sheet1.A2", "Sheet1: 1 / 2 passed", "Total: 1 / 2 passed",
    ]


def test_concealed_uses_actual_cell_ref_in_default_name(tmp_path):
    key, sub = simple(tmp_path, [row("A1", flags="C"), row("A2", flags="C"), row("A3", flags="C", name="hidden")])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["PASS: Sheet1.A1", "FAIL: Sheet1.A2", "PASS: hidden"]
    assert "[concealed]" not in res.stdout


# ================================================================ scenario


def scen(cases, points=5, tolerance=None, fail_template=None):
    text = ann("scenario", points=points, tolerance=tolerance, fail_template=fail_template)
    text += "scenarios:\n"
    for name, body in cases:
        text += f"  {name}:\n"
        for k, v in body.items():
            text += f"    {k}: {v}\n"
    return text


def scen_case(tmp_path, comment, sub_c1=Formula("A1+B1", 3), key_c1=Formula("A1+B1", 3), rows=None,
              extra_key=None, extra_sub=None, extra_comments=None):
    key_cells = {"A1": 1, "B1": 2, "C1": key_c1}
    sub_cells = {"A1": 1, "B1": 2, "C1": sub_c1}
    key_cells.update(extra_key or {})
    sub_cells.update(extra_sub or {})
    comments = {"C1": comment}
    comments.update(extra_comments or {})
    return make(tmp_path, [("Sheet1", key_cells, sub_cells, comments, rows or [row("C1")])])


def test_scenario_each_case_is_a_check(tmp_path):
    comment = scen([
        ("small", {"input": "{A1: 2, B1: 3}", "output": 5}),
        ("big", {"input": "{A1: 10, B1: 20}", "output": 30}),
        ("wrong", {"input": "{A1: 1, B1: 1}", "output": 7}),
    ])
    key, sub = scen_case(tmp_path, comment)
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert structural(res.stdout) == [
        "PASS: Sheet1.C1.small",
        "PASS: Sheet1.C1.big",
        "FAIL: Sheet1.C1.wrong",
        "Sheet1: 2 / 3 passed",
        "Total: 2 / 3 passed",
    ]


def test_scenario_uses_check_name_prefix(tmp_path):
    comment = scen([("a", {"input": "{A1: 2, B1: 3}", "output": 5})])
    key, sub = scen_case(tmp_path, comment, rows=[row("C1", name="adder")])
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["PASS: adder.a"]


def test_scenario_evaluates_submission_formula_not_key(tmp_path):
    # Submission formula multiplies; case expects sum -> fails, product case passes.
    comment = scen([
        ("sum", {"input": "{A1: 2, B1: 3}", "output": 5}),
        ("prod", {"input": "{A1: 4, B1: 3}", "output": 12}),
    ])
    key, sub = scen_case(tmp_path, comment, sub_c1=Formula("A1*B1", 2))
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["FAIL: Sheet1.C1.sum", "PASS: Sheet1.C1.prod"]


def test_scenario_cases_isolated(tmp_path):
    # Second case only overrides A1; B1 must revert to the submission value 2.
    comment = scen([
        ("first", {"input": "{A1: 10, B1: 100}", "output": 110}),
        ("second", {"input": "{A1: 10}", "output": 12}),
    ])
    key, sub = scen_case(tmp_path, comment)
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["PASS: Sheet1.C1.first", "PASS: Sheet1.C1.second"]


def test_scenario_case_tolerance_overrides_rule(tmp_path):
    comment = scen([
        ("rule_tol", {"input": "{A1: 1, B1: 1}", "output": 2.05}),
        ("case_tol", {"input": "{A1: 1, B1: 1}", "output": 2.5, "tolerance": 0.6}),
        ("case_tight", {"input": "{A1: 1, B1: 1}", "output": 2.05, "tolerance": 0.01}),
    ], tolerance=0.1)
    key, sub = scen_case(tmp_path, comment)
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == [
        "PASS: Sheet1.C1.rule_tol", "PASS: Sheet1.C1.case_tol", "FAIL: Sheet1.C1.case_tight",
    ]


def test_scenario_no_tolerance_exact(tmp_path):
    comment = scen([("x", {"input": "{A1: 1, B1: 1}", "output": 2.001})])
    key, sub = scen_case(tmp_path, comment)
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["FAIL: Sheet1.C1.x"]


def test_scenario_case_missing_input_or_output_skipped(tmp_path):
    comment = scen([
        ("good", {"input": "{A1: 2, B1: 3}", "output": 5}),
        ("noout", {"input": "{A1: 2, B1: 3}"}),
        ("noin", {"output": 3}),
    ])
    key, sub = scen_case(tmp_path, comment)
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert structural(res.stdout) == [
        "PASS: Sheet1.C1.good",
        "Sheet1: 1 / 1 passed",
        "Total: 1 / 1 passed",
    ]
    assert res.stderr.strip() != ""


def test_scenario_submission_without_formula_cases_fail(tmp_path):
    comment = scen([
        ("a", {"input": "{A1: 2, B1: 3}", "output": 5}),
        ("b", {"input": "{A1: 1, B1: 2}", "output": 3}),
    ])
    key, sub = scen_case(tmp_path, comment, sub_c1=3)
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert checks(res.stdout) == ["FAIL: Sheet1.C1.a", "FAIL: Sheet1.C1.b"]
    assert res.stdout.splitlines()[-1] == "Total: 0 / 2 passed"


def test_scenario_key_without_formula_warns(tmp_path):
    comment = scen([("a", {"input": "{A1: 2, B1: 3}", "output": 5})])
    key, sub = scen_case(
        tmp_path, comment, key_c1=3, rows=[row("C1"), row("D1")],
        extra_key={"D1": 7}, extra_sub={"D1": 7}, extra_comments={"D1": ann()},
    )
    res = ok(run_cli(key, sub, "-C", "--detailed"))
    assert "PASS: Sheet1.D1" in checks(res.stdout)
    assert not any(c.startswith("PASS: Sheet1.C1") for c in checks(res.stdout))
    assert re.fullmatch(r"Total: 1 / \d+ passed", res.stdout.splitlines()[-1])
    assert res.stderr.strip() != ""


def test_scenario_mixed_with_other_rules_counts(tmp_path):
    comment = scen([
        ("a", {"input": "{A1: 2, B1: 3}", "output": 5}),
        ("b", {"input": "{A1: 2, B1: 3}", "output": 6}),
    ])
    key, sub = scen_case(
        tmp_path, comment, rows=[row("D1"), row("C1"), row("E1")],
        extra_key={"D1": 7, "E1": 8}, extra_sub={"D1": 7, "E1": 0},
        extra_comments={"D1": ann(), "E1": ann()},
    )
    score = tmp_path / "score.txt"
    res = ok(run_cli(key, sub, "-C", "--detailed", "--score-file", score))
    assert structural(res.stdout) == [
        "PASS: Sheet1.D1",
        "PASS: Sheet1.C1.a",
        "FAIL: Sheet1.C1.b",
        "FAIL: Sheet1.E1",
        "Sheet1: 2 / 4 passed",
        "Total: 2 / 4 passed",
    ]
    assert score.read_text(encoding="utf-8").strip() == "2"


# ================================================================ fail-template (non-check mode)


def feedback_case(tmp_path, template, sub_a2=99, sub_extra=None, key_a2=2):
    sub_cells = {"A1": 1, "A2": sub_a2}
    sub_cells.update(sub_extra or {})
    return make(tmp_path, [(
        "Sheet1", {"A1": 1, "A2": key_a2}, sub_cells,
        {"A1": ann(fail_template="never shown"), "A2": ann(fail_template=template)},
        [row("A1"), row("A2")],
    )])


def report_lines(tmp_path, key, sub, *extra):
    report = tmp_path / "report.txt"
    res = ok(run_cli(key, sub, "--report-file", report, *extra))
    return res, [l for l in report.read_text(encoding="utf-8").splitlines() if l.strip()]


def test_fail_template_feedback_in_report(tmp_path):
    key, sub = feedback_case(tmp_path, "Expected $expected but got $actual")
    res, lines = report_lines(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 5 / 10\n"
    assert lines == [
        "Sheet 'Sheet1':",
        "  [CORRECT] A1 A1: 5 / 5",
        "  [INCORRECT] A2 A2: 0 / 5",
        "    Feedback: Expected 2 but got 99",
        "Sheet 'Sheet1': 5 / 10",
        "Total: 5 / 10",
    ]


def test_fail_template_feedback_in_detailed_stdout(tmp_path):
    key, sub = feedback_case(tmp_path, "Expected $expected but got $actual")
    res = ok(run_cli(key, sub, "--detailed"))
    lines = res.stdout.splitlines()
    i = lines.index("  [INCORRECT] A2 A2: 0 / 5")
    assert lines[i + 1] == "    Feedback: Expected 2 but got 99"
    assert "never shown" not in res.stdout


def test_fail_template_not_in_plain_stdout(tmp_path):
    key, sub = feedback_case(tmp_path, "Expected $expected but got $actual")
    res = ok(run_cli(key, sub))
    assert res.stdout == "Assignment Score: 5 / 10\n"


def test_fail_template_numeric_rendering(tmp_path):
    key, sub = feedback_case(tmp_path, "want $expected have $actual", sub_a2=3.14159, key_a2=2.0)
    _, lines = report_lines(tmp_path, key, sub)
    assert "    Feedback: want 2 have 3.14" in lines


def test_fail_template_cell_placeholder(tmp_path):
    key, sub = feedback_case(tmp_path, "A1 is $A1, B5 is $B5", sub_extra={"B5": "hello"})
    res, lines = report_lines(tmp_path, key, sub)
    assert "    Feedback: A1 is 1, B5 is hello" in lines


def test_fail_template_missing_cell_placeholder_warns_empty(tmp_path):
    key, sub = feedback_case(tmp_path, "[$Z9]")
    res, lines = report_lines(tmp_path, key, sub)
    assert "    Feedback: []" in lines
    assert res.stderr.strip() != ""


def test_fail_template_single_pass_substitution(tmp_path):
    key, sub = feedback_case(tmp_path, "got $actual", sub_a2="$A1")
    _, lines = report_lines(tmp_path, key, sub)
    assert "    Feedback: got $A1" in lines


def test_fail_template_absent_no_feedback_line(tmp_path):
    key, sub = make(tmp_path, [(
        "Sheet1", {"A1": 1}, {"A1": 2}, {"A1": ann()}, [row("A1")],
    )])
    _, lines = report_lines(tmp_path, key, sub)
    assert not any("Feedback:" in l for l in lines)
