"""Acceptance tests for sheeteval checkpoint 2: tolerance, alternates, penalty
mode, text report (--report-file) and detailed stdout (--detailed)."""
import re

from conftest import build_key, build_submission, run_cli

SCORE_RE = re.compile(r"^Assignment Score: (\S+) / (\S+)$")


def ann(kind="literal", points=5, tolerance=None, mode=None, alternates=None, extra=""):
    text = ""
    if alternates is not None:
        text += "alternates: [" + ", ".join(f'"{a}"' for a in alternates) + "]\n"
    text += f"rule:\n  kind: {kind}\n  points: {points}\n"
    if tolerance is not None:
        text += f"  tolerance: {tolerance}\n"
    if mode is not None:
        text += f"  mode: {mode}\n"
    return text + extra


def score_line(res):
    lines = res.stdout.splitlines()
    assert len(lines) == 1, res
    m = SCORE_RE.match(lines[0])
    assert m, res
    return m.group(1), m.group(2)


def make_case(tmp_path, key_cells, sub_cells, comments, checklist, sheet="Sheet1"):
    has_flags = any(len(r) > 1 for r in checklist)
    header = ["number", "flags"] if has_flags else ["number"]
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[(sheet, key_cells, comments)],
        checklists={sheet: [header] + [list(r) for r in checklist]},
    )
    sub = build_submission(tmp_path / "sub.xlsx", [(sheet, sub_cells)])
    return key, sub


def nonblank(text):
    return [l for l in text.splitlines() if l.strip()]


# ---------------------------------------------------------------- tolerance


def test_tolerance_within_window_passes(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 10}, {"B2": 10.25}, {"B2": ann(tolerance=0.5)}, [["B2"]])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_tolerance_boundary_inclusive(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 10, "B3": 10}, {"B2": 10.5, "B3": 9.5},
        {"B2": ann(points=2, tolerance=0.5), "B3": ann(points=3, tolerance=0.5)},
        [["B2"], ["B3"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("5", "5")


def test_tolerance_outside_window_fails(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 10}, {"B2": 10.75}, {"B2": ann(tolerance=0.5)}, [["B2"]])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("0", "5")


def test_no_tolerance_means_exact(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 10}, {"B2": 10.25}, {"B2": ann()}, [["B2"]])
    res = run_cli(key, sub)
    assert score_line(res) == ("0", "5")


def test_tolerance_zero_is_exact(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 10, "B3": 10}, {"B2": 10, "B3": 10.25},
        {"B2": ann(points=1, tolerance=0), "B3": ann(points=2, tolerance=0)},
        [["B2"], ["B3"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("1", "3")


def test_tolerance_does_not_apply_to_strings(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 10}, {"B2": "10"}, {"B2": ann(tolerance=5)}, [["B2"]],
    )
    res = run_cli(key, sub, "--quiet-warnings")
    assert res.returncode == 0, res
    assert score_line(res) == ("0", "5")


def test_negative_tolerance_warns_and_is_ignored(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 10, "B3": 10}, {"B2": 10.25, "B3": 10},
        {"B2": ann(points=2, tolerance=-1), "B3": ann(points=3, tolerance=-1)},
        [["B2"], ["B3"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("3", "5")
    assert res.stderr.strip() != ""
    quiet = run_cli(key, sub, "--quiet-warnings")
    assert quiet.stderr == ""
    assert score_line(quiet) == ("3", "5")


# ---------------------------------------------------------------- alternates


def test_alternate_match_passes(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 100, "D5": 200, "E5": 300},
        {"B2": 300},
        {"B2": ann(points=4, alternates=["D5", "E5"])},
        [["B2"]],
    )
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    assert score_line(res) == ("4", "4")
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Sheet1.B2: literal CORRECT"
    ]


def test_primary_match_with_alternates(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": "yes", "D5": "no"}, {"B2": "yes"},
        {"B2": ann(points=4, alternates=["D5"])}, [["B2"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("4", "4")


def test_no_alternate_matches_fails(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "D5": 2, "E5": 3}, {"B2": 4},
        {"B2": ann(points=4, alternates=["D5", "E5"])}, [["B2"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("0", "4")


def test_alternates_use_tolerance(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 100, "D5": 200}, {"B2": 200.5},
        {"B2": ann(points=4, tolerance=1, alternates=["D5"])}, [["B2"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("4", "4")


def test_alternates_are_type_sensitive(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "D5": "2"}, {"B2": 2},
        {"B2": ann(points=4, alternates=["D5"])}, [["B2"]],
    )
    res = run_cli(key, sub)
    assert score_line(res) == ("0", "4")


def test_malformed_alternate_warned_and_skipped(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "E5": 7}, {"B2": 7},
        {"B2": ann(points=4, alternates=["NOTACELL", "E5"])}, [["B2"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("4", "4")
    assert "NOTACELL" in res.stderr


def test_malformed_alternate_does_not_fail_primary_match(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1}, {"B2": 1},
        {"B2": ann(points=4, alternates=["1ZZ"])}, [["B2"]],
    )
    res = run_cli(key, sub, "--quiet-warnings")
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 4 / 4\n"


def test_malformed_alternate_warned_when_no_match(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1}, {"B2": 2},
        {"B2": ann(points=4, alternates=["BAD!REF"])}, [["B2"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("0", "4")
    assert "BAD!REF" in res.stderr


# ---------------------------------------------------------------- penalty mode


def test_penalty_incorrect_goes_negative(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1}, {"B2": 2}, {"B2": ann(points=3, mode="penalty")}, [["B2"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: -3 / 0\n"


def test_penalty_correct_earns_zero_and_no_max(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 5}, {"B2": 1, "B3": 5},
        {"B2": ann(points=3, mode="penalty"), "B3": ann(points=5)},
        [["B2"], ["B3"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_penalty_uses_absolute_points(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 5}, {"B2": 2, "B3": 5},
        {"B2": ann(points=-2.5, mode="penalty"), "B3": ann(points=10)},
        [["B2"], ["B3"]],
    )
    res = run_cli(key, sub, "--quiet-warnings")
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 7.5 / 10\n"


def test_explicit_award_mode(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 1}, {"B2": 1, "B3": 2},
        {"B2": ann(points=2, mode="award"), "B3": ann(points=3, mode="award")},
        [["B2"], ["B3"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 2 / 5\n"
    assert res.stderr == ""


def test_unknown_mode_warns_and_defaults_to_award(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 1}, {"B2": 1, "B3": 2},
        {"B2": ann(points=2, mode="bonus"), "B3": ann(points=3, mode="bonus")},
        [["B2"], ["B3"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("2", "5")
    assert res.stderr.strip() != ""


def test_penalty_negative_score_file(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 1}, {"B2": 2, "B3": 2},
        {"B2": ann(points=1.25, mode="penalty"), "B3": ann(points=1, mode="penalty")},
        [["B2"], ["B3"]],
    )
    score_file = tmp_path / "score.txt"
    res = run_cli(key, sub, "--score-file", score_file)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: -2.25 / 0\n"
    assert score_file.read_text() == "-2.25\n"


# ---------------------------------------------------------------- report file


def two_sheet_case(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[
            ("Budget", {"B2": 100, "B3": 200, "B4": 3, "B5": 9},
             {"B2": ann(points=5), "B3": ann(points=2.5), "B4": ann(points=2, mode="penalty"),
              "B5": ann(points=4)}),
            ("Report", {"C1": "ok", "C2": 1}, {"C1": ann(points=10), "C2": ann(points=1.25)}),
        ],
        checklists={
            "Budget": [["number", "flags"], ["B3", ""], ["B2", ""], ["B4", ""], ["B5", "manual"]],
            "Report": [["number"], ["C1"], ["C2"]],
        },
        manifest=[["name"], ["Report"], ["Budget"]],
    )
    sub = build_submission(
        tmp_path / "sub.xlsx",
        [("Budget", {"B2": 100, "B3": 999, "B4": 4, "B5": 9}), ("Report", {"C1": "ok", "C2": 1})],
    )
    return key, sub


EXPECTED_REPORT_LINES = [
    "Sheet 'Report':",
    "  [CORRECT] C1 C1: 10 / 10",
    "  [CORRECT] C2 C2: 1.25 / 1.25",
    "Sheet 'Report': 11.25 / 11.25",
    "Sheet 'Budget':",
    "  [INCORRECT] B3 B3: 0 / 2.5",
    "  [CORRECT] B2 B2: 5 / 5",
    "  [INCORRECT] B4 B4: -2 / 2",
    "Sheet 'Budget': 3 / 7.5",
    "Total: 14.25 / 18.75",
]


def test_report_file_content(tmp_path):
    key, sub = two_sheet_case(tmp_path)
    report = tmp_path / "report.txt"
    res = run_cli(key, sub, "--report-file", report)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 14.25 / 18.75\n"
    data = report.read_bytes()
    text = data.decode("utf-8")
    assert text.endswith("\n")
    assert "\r" not in text
    assert nonblank(text) == EXPECTED_REPORT_LINES


def test_report_sections_visually_separated(tmp_path):
    key, sub = two_sheet_case(tmp_path)
    report = tmp_path / "report.txt"
    res = run_cli(key, sub, "--report-file", report)
    assert res.returncode == 0, res
    lines = report.read_text(encoding="utf-8").splitlines()
    end_first = lines.index("Sheet 'Report': 11.25 / 11.25")
    start_second = lines.index("Sheet 'Budget':")
    assert start_second > end_first + 1
    assert all(not l.strip() or set(l.strip()) <= set("-=*_") for l in lines[end_first + 1:start_second])


def test_report_skips_unevaluated_rules(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
        {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
        {"B2": ann(points=5), "B3": "rule: [bad", "B4": ann(kind="fuzzy", points=9),
         "B5": ann(points=7)},
        [["B2", ""], ["B3", ""], ["B4", ""], ["B5", "manual"]],
    )
    report = tmp_path / "report.txt"
    res = run_cli(key, sub, "--report-file", report, "--quiet-warnings")
    assert res.returncode == 0, res
    assert nonblank(report.read_text(encoding="utf-8")) == [
        "Sheet 'Sheet1':",
        "  [CORRECT] B2 B2: 5 / 5",
        "Sheet 'Sheet1': 5 / 5",
        "Total: 5 / 5",
    ]


def test_report_with_tolerance_alternates_penalty(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"A1": 3.0, "A2": 10, "A3": "x", "D9": "y", "A4": 1},
        {"A1": 3.1, "A2": 11, "A3": "y", "A4": 1},
        {
            "A1": ann(points=2, tolerance=0.25),
            "A2": ann(points=1.5, tolerance=0.5),
            "A3": ann(points=4, alternates=["D9"]),
            "A4": ann(points=3, mode="penalty"),
        },
        [["A1"], ["A2"], ["A3"], ["A4"]],
    )
    report = tmp_path / "report.txt"
    res = run_cli(key, sub, "--report-file", report)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 6 / 7.5\n"
    assert nonblank(report.read_text(encoding="utf-8")) == [
        "Sheet 'Sheet1':",
        "  [CORRECT] A1 A1: 2 / 2",
        "  [INCORRECT] A2 A2: 0 / 1.5",
        "  [CORRECT] A3 A3: 4 / 4",
        "  [CORRECT] A4 A4: 0 / 3",
        "Sheet 'Sheet1': 6 / 7.5",
        "Total: 6 / 7.5",
    ]


def test_report_write_failure_exits_1(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": 1}, {"B2": ann()}, [["B2"]])
    bad = tmp_path / "no_such_dir" / "deeper" / "report.txt"
    res = run_cli(key, sub, "--report-file", bad)
    assert res.returncode == 1, res
    assert res.stderr.strip() != ""
    assert not bad.exists()


def test_report_write_failure_on_directory_path(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": 1}, {"B2": ann()}, [["B2"]])
    target = tmp_path / "adir"
    target.mkdir()
    res = run_cli(key, sub, "--report-file", target)
    assert res.returncode == 1, res
    assert res.stderr.strip() != ""


def test_no_report_without_flag(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": 1}, {"B2": ann()}, [["B2"]])
    before = sorted(p.name for p in tmp_path.iterdir())
    res = run_cli(key, sub, cwd=tmp_path)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == before


# ---------------------------------------------------------------- detailed stdout


def test_detailed_stdout(tmp_path):
    key, sub = two_sheet_case(tmp_path)
    res = run_cli(key, sub, "--detailed")
    assert res.returncode == 0, res
    lines = nonblank(res.stdout)
    assert lines[-1] == "Assignment Score: 14.25 / 18.75"
    assert lines[:-1] == EXPECTED_REPORT_LINES


def test_detailed_matches_report_file(tmp_path):
    key, sub = two_sheet_case(tmp_path)
    report = tmp_path / "report.txt"
    res = run_cli(key, sub, "--detailed", "--report-file", report)
    assert res.returncode == 0, res
    out = res.stdout
    assert out.endswith("Assignment Score: 14.25 / 18.75\n")
    detailed_part = out[: -len("Assignment Score: 14.25 / 18.75\n")]
    assert detailed_part.rstrip("\n") == report.read_text(encoding="utf-8").rstrip("\n")


def test_all_output_flags_together(tmp_path):
    key, sub = two_sheet_case(tmp_path)
    report = tmp_path / "report.txt"
    score = tmp_path / "score.txt"
    res = run_cli(key, sub, "--detailed", "--report-file", report, "--score-file", score, "--log")
    assert res.returncode == 0, res
    assert nonblank(res.stdout) == EXPECTED_REPORT_LINES + ["Assignment Score: 14.25 / 18.75"]
    assert nonblank(report.read_text(encoding="utf-8")) == EXPECTED_REPORT_LINES
    assert score.read_text() == "14.25\n"
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Report.C1: literal CORRECT",
        "LOG Report.C2: literal CORRECT",
        "LOG Budget.B3: literal INCORRECT",
        "LOG Budget.B2: literal CORRECT",
        "LOG Budget.B4: literal INCORRECT",
    ]


def test_without_detailed_stdout_is_single_line(tmp_path):
    key, sub = two_sheet_case(tmp_path)
    report = tmp_path / "report.txt"
    res = run_cli(key, sub, "--report-file", report)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 14.25 / 18.75\n"
