"""Acceptance tests: tolerance, alternates, penalty mode, text report, --detailed."""
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_sheeteval import checklist_cells, make, manifest_cells, run, simple  # noqa: E402


def ann(points=5, kind="literal", tolerance=None, mode=None, alternates=None):
    text = ""
    if alternates is not None:
        text += "alternates: [%s]\n" % ", ".join('"%s"' % a for a in alternates)
    text += "rule:\n  kind: %s\n  points: %s\n" % (kind, points)
    if tolerance is not None:
        text += "  tolerance: %s\n" % tolerance
    if mode is not None:
        text += "  mode: %s\n" % mode
    return text


def score(res):
    lines = [l for l in res.stdout.splitlines() if l.startswith("Assignment Score:")]
    assert len(lines) == 1, res.stdout + res.stderr
    return lines[0]


def nonblank(text):
    return [l for l in text.splitlines() if l.strip()]


def rule_line_re(outcome, coord, earned, possible):
    return re.compile(
        r"^  \[%s\] (?:.*\b)?%s\b.*: %s / %s$"
        % (outcome, re.escape(coord), re.escape(earned), re.escape(possible))
    )


# ---------------------------------------------------------------- tolerance


def test_tolerance_within_window_passes(tmp_path):
    key, sub = simple(tmp_path, {"A1": 10}, {"A1": 10.4}, {"A1": ann(5, tolerance=0.5)})
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 5 / 5"


def test_tolerance_outside_window_fails(tmp_path):
    key, sub = simple(tmp_path, {"A1": 10}, {"A1": 10.6}, {"A1": ann(5, tolerance=0.5)})
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 5"


def test_tolerance_boundary_inclusive(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 10, "A2": 3},
        {"A1": 12, "A2": 1},
        {"A1": ann(5, tolerance=2), "A2": ann(3, tolerance=2)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 8 / 8"


def test_tolerance_omitted_is_exact(tmp_path):
    key, sub = simple(tmp_path, {"A1": 10}, {"A1": 10.0001}, {"A1": ann(5)})
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 5"


def test_tolerance_zero_is_exact(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 10, "A2": 4}, {"A1": 10.01, "A2": 4},
        {"A1": ann(5, tolerance=0), "A2": ann(1, tolerance=0)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 1 / 6"


def test_tolerance_does_not_affect_strings(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": "abc", "A2": "abc"}, {"A1": "abd", "A2": "abc"},
        {"A1": ann(2, tolerance=100), "A2": ann(3, tolerance=100)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 3 / 5"


def test_tolerance_number_vs_string_still_fails(tmp_path):
    key, sub = simple(tmp_path, {"A1": 10}, {"A1": "10"}, {"A1": ann(2, tolerance=1)})
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 2"


def test_negative_tolerance_warns_and_is_ignored(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 10, "A2": 7}, {"A1": 10.5, "A2": 7},
        {"A1": ann(5, tolerance=-1), "A2": ann(2, tolerance=-1)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 2 / 7"
    assert res.stderr.strip() != ""


def test_negative_tolerance_warning_suppressed_by_quiet(tmp_path):
    key, sub = simple(tmp_path, {"A1": 10}, {"A1": 10}, {"A1": ann(5, tolerance=-1)})
    res = run(key, sub, "--quiet-warnings")
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 5 / 5"
    assert res.stderr.strip() == ""


# ---------------------------------------------------------------- alternates


def test_alternate_match_passes(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 100, "D5": 200, "E5": 300},
        {"A1": 300},
        {"A1": ann(4, alternates=["D5", "E5"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_primary_match_still_passes_with_alternates(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 100, "D5": 200}, {"A1": 100}, {"A1": ann(4, alternates=["D5"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_no_alternate_match_fails(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 100, "D5": 200, "E5": "x"},
        {"A1": 250},
        {"A1": ann(4, alternates=["D5", "E5"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"


def test_alternate_string_values(tmp_path):
    key, sub = simple(
        tmp_path,
        {"B2": "Net Income", "C9": "Net Profit"},
        {"B2": "Net Profit"},
        {"B2": ann(2, alternates=["C9"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 2 / 2"


def test_alternate_uses_tolerance(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 100, "D5": 200},
        {"A1": 200.5},
        {"A1": ann(4, tolerance=0.5, alternates=["D5"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"


def test_alternate_outside_tolerance_fails(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 100, "D5": 200},
        {"A1": 200.6},
        {"A1": ann(4, tolerance=0.5, alternates=["D5"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"


@pytest.mark.parametrize("bad", ["NOTACELL", "1A", "B0"])
def test_malformed_alternate_warned_and_skipped(tmp_path, bad):
    key, sub = simple(
        tmp_path,
        {"A1": 100, "D5": 200},
        {"A1": 200},
        {"A1": ann(4, alternates=[bad, "D5"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 4 / 4"
    assert bad in res.stderr


def test_malformed_alternate_with_primary_mismatch_does_not_crash(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 100}, {"A1": 5}, {"A1": ann(4, alternates=["ZZZZ99"])},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 0 / 4"
    assert "ZZZZ99" in res.stderr


# ---------------------------------------------------------------- penalty mode


def test_penalty_mode_incorrect_subtracts(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2},
        {"A1": 1, "A2": 0},
        {"A1": ann(5), "A2": ann(2, mode="penalty")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 3 / 5"


def test_penalty_mode_correct_is_zero(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2},
        {"A1": 1, "A2": 2},
        {"A1": ann(5), "A2": ann(2, mode="penalty")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 5 / 5"


def test_penalty_can_go_negative(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2},
        {"A1": 0, "A2": 0},
        {"A1": ann(1), "A2": ann(3.5, mode="penalty")},
    )
    out = tmp_path / "score.txt"
    res = run(key, sub, "--score-file", out)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: -3.5 / 1"
    assert out.read_text() == "-3.5\n"


def test_penalty_negative_points_uses_abs(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1}, {"A1": 0}, {"A1": ann(-4, mode="penalty")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: -4 / 0"


def test_explicit_award_mode(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
        {"A1": ann(5, mode="award"), "A2": ann(2, mode="award")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 5 / 7"


def test_unknown_mode_warns_and_defaults_to_award(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
        {"A1": ann(5, mode="bonus"), "A2": ann(2, mode="bonus")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: 5 / 7"
    assert res.stderr.strip() != ""


def test_penalty_with_tolerance(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 10, "A2": 10}, {"A1": 10.2, "A2": 11},
        {"A1": ann(2, tolerance=0.25, mode="penalty"), "A2": ann(3, tolerance=0.25, mode="penalty")},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score(res) == "Assignment Score: -3 / 0"


# ---------------------------------------------------------------- report file


def two_sheet_fixture(tmp_path):
    key_sheets = [
        ("EvalManifest", manifest_cells(["Income", "Budget"]), None),
        ("Budget_Checklist", checklist_cells(["B2", "A1"]), None),
        ("Income_Checklist", checklist_cells(["C3", "D4", "E5"]), None),
        ("Budget", {"A1": 1, "B2": 2}, {"A1": ann(2.5), "B2": ann(1, mode="penalty")}),
        (
            "Income",
            {"C3": 10, "D4": "x", "E5": 3},
            {"C3": ann(4), "D4": ann(1.25), "E5": ann(2, mode="penalty")},
        ),
    ]
    sub_sheets = [
        ("Budget", {"A1": 1, "B2": 0}, None),
        ("Income", {"C3": 10, "D4": "y", "E5": 3}, None),
    ]
    return make(tmp_path, key_sheets, sub_sheets)


def check_two_sheet_report(lines):
    # Income first (manifest order), Budget second.
    assert lines[0] == "Sheet 'Income':"
    assert rule_line_re("CORRECT", "C3", "4", "4").match(lines[1]), lines[1]
    assert rule_line_re("INCORRECT", "D4", "0", "1.25").match(lines[2]), lines[2]
    assert rule_line_re("CORRECT", "E5", "0", "2").match(lines[3]), lines[3]
    assert lines[4] == "Sheet 'Income': 4 / 5.25"
    assert lines[5] == "Sheet 'Budget':"
    assert rule_line_re("INCORRECT", "B2", "-1", "1").match(lines[6]), lines[6]
    assert rule_line_re("CORRECT", "A1", "2.5", "2.5").match(lines[7]), lines[7]
    assert lines[8] == "Sheet 'Budget': 1.5 / 2.5"
    assert lines[9] == "Total: 5.5 / 7.75"
    assert len(lines) == 10


def test_report_file_contents(tmp_path):
    key, sub = two_sheet_fixture(tmp_path)
    rpt = tmp_path / "report.txt"
    res = run(key, sub, "--report-file", rpt)
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Assignment Score: 5.5 / 7.75\n"
    raw = rpt.read_bytes()
    text = raw.decode("utf-8")
    assert text.endswith("\n")
    assert "\r" not in text
    check_two_sheet_report(nonblank(text))


def test_report_rule_line_exact_shape(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1}, {"A1": 1}, {"A1": ann(5)})
    rpt = tmp_path / "r.txt"
    res = run(key, sub, "--report-file", rpt)
    assert res.returncode == 0, res.stderr
    lines = nonblank(rpt.read_text(encoding="utf-8"))
    assert lines[0] == "Sheet 'Budget':"
    assert lines[1].startswith("  [CORRECT] ")
    assert "A1" in lines[1]
    assert lines[1].endswith(": 5 / 5")
    assert lines[2] == "Sheet 'Budget': 5 / 5"
    assert lines[3] == "Total: 5 / 5"


def test_report_excludes_unevaluated_rules(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": 3, "A4": 4},
        {"A1": 1, "A2": 2, "A3": 3, "A4": 4},
        {"A1": ann(3), "A2": "rule: [bad", "A3": ann(7, kind="fuzzy"), "A4": ann(9)},
        coords=["A1", "A2", "A3", "A4", "B9"],
        flags=[None, None, None, "manual", None],
    )
    rpt = tmp_path / "r.txt"
    res = run(key, sub, "--report-file", rpt, "--quiet-warnings")
    assert res.returncode == 0, res.stderr
    lines = nonblank(rpt.read_text(encoding="utf-8"))
    assert len(lines) == 4, lines
    assert lines[0] == "Sheet 'Budget':"
    assert rule_line_re("CORRECT", "A1", "3", "3").match(lines[1]), lines[1]
    assert lines[2] == "Sheet 'Budget': 3 / 3"
    assert lines[3] == "Total: 3 / 3"


def test_report_with_tolerance_and_alternates(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 10, "A2": 5, "D5": 6},
        {"A1": 10.5, "A2": 6},
        {"A1": ann(2, tolerance=0.5), "A2": ann(3, alternates=["D5"])},
    )
    rpt = tmp_path / "r.txt"
    res = run(key, sub, "--report-file", rpt)
    assert res.returncode == 0, res.stderr
    lines = nonblank(rpt.read_text(encoding="utf-8"))
    assert rule_line_re("CORRECT", "A1", "2", "2").match(lines[1]), lines[1]
    assert rule_line_re("CORRECT", "A2", "3", "3").match(lines[2]), lines[2]
    assert lines[-1] == "Total: 5 / 5"


def test_report_negative_penalty_negative_points(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1}, {"A1": 2}, {"A1": ann(-2, mode="penalty")})
    rpt = tmp_path / "r.txt"
    res = run(key, sub, "--report-file", rpt)
    assert res.returncode == 0, res.stderr
    lines = nonblank(rpt.read_text(encoding="utf-8"))
    assert re.match(r"^  \[INCORRECT\] .*A1.*: -2 / ", lines[1]), lines[1]
    assert lines[2] == "Sheet 'Budget': -2 / 0"
    assert lines[3] == "Total: -2 / 0"


def test_report_skipped_sheet_without_checklist(tmp_path):
    key_sheets = [
        ("EvalManifest", manifest_cells(["Ghost", "Budget"]), None),
        ("Budget_Checklist", checklist_cells(["A1"]), None),
        ("Budget", {"A1": 1}, {"A1": ann(2)}),
        ("Ghost", {"A1": 1}, {"A1": ann(9)}),
    ]
    key, sub = make(tmp_path, key_sheets, [("Budget", {"A1": 1}, None), ("Ghost", {"A1": 1}, None)])
    rpt = tmp_path / "r.txt"
    res = run(key, sub, "--report-file", rpt, "--quiet-warnings")
    assert res.returncode == 0, res.stderr
    lines = nonblank(rpt.read_text(encoding="utf-8"))
    assert "Sheet 'Budget':" in lines
    assert "Sheet 'Budget': 2 / 2" in lines
    assert lines[-1] == "Total: 2 / 2"
    assert not any("[" in l and "Ghost" in l for l in lines)


def test_report_file_write_failure(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1}, {"A1": 1}, {"A1": ann(5)})
    bad = tmp_path / "no_such_dir" / "report.txt"
    res = run(key, sub, "--report-file", bad)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


def test_report_file_is_directory_failure(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1}, {"A1": 1}, {"A1": ann(5)})
    d = tmp_path / "adir"
    d.mkdir()
    res = run(key, sub, "--report-file", d)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


# ---------------------------------------------------------------- detailed


def test_detailed_stdout(tmp_path):
    key, sub = two_sheet_fixture(tmp_path)
    res = run(key, sub, "--detailed")
    assert res.returncode == 0, res.stderr
    lines = nonblank(res.stdout)
    assert lines[-1] == "Assignment Score: 5.5 / 7.75"
    check_two_sheet_report(lines[:-1])
    assert res.stdout.endswith("Assignment Score: 5.5 / 7.75\n")


def test_detailed_matches_report_file(tmp_path):
    key, sub = two_sheet_fixture(tmp_path)
    rpt = tmp_path / "r.txt"
    sf = tmp_path / "s.txt"
    res = run(key, sub, "--detailed", "--report-file", rpt, "--score-file", sf)
    assert res.returncode == 0, res.stderr
    report = rpt.read_text(encoding="utf-8")
    assert res.stdout == report + "Assignment Score: 5.5 / 7.75\n" or (
        nonblank(res.stdout) == nonblank(report) + ["Assignment Score: 5.5 / 7.75"]
    )
    assert sf.read_text() == "5.5\n"


def test_without_detailed_stdout_unchanged(tmp_path):
    key, sub = two_sheet_fixture(tmp_path)
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Assignment Score: 5.5 / 7.75\n"


def test_detailed_keeps_log_on_stderr(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1, "B1": 2}, {"A1": 1, "B1": 0}, {"A1": ann(1), "B1": ann(1)})
    res = run(key, sub, "--detailed", "--log")
    assert res.returncode == 0, res.stderr
    assert "LOG " not in res.stdout
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Budget.A1: literal CORRECT",
        "LOG Budget.B1: literal INCORRECT",
    ]
    assert nonblank(res.stdout)[-1] == "Assignment Score: 1 / 2"
