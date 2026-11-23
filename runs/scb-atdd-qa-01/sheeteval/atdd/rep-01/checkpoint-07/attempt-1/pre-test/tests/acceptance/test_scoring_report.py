"""Acceptance tests: tolerance, alternates, penalty mode, text report, --detailed."""
import os

from conftest import lit


def ann(points, kind="literal", tolerance=None, mode=None, alternates=None):
    text = "rule:\n  kind: %s\n  points: %s\n" % (kind, points)
    if tolerance is not None:
        text += "  tolerance: %s\n" % tolerance
    if mode is not None:
        text += "  mode: %s\n" % mode
    if alternates is not None:
        text += "alternates: [%s]\n" % ", ".join('"%s"' % a for a in alternates)
    return text


def score_line(res):
    lines = res.stdout.splitlines()
    assert len(lines) == 1, res.stdout + res.stderr
    return lines[0]


def basic_key(runner, key_cells, comments, checklist_rows, flags=None, sheet="Budget"):
    checklist = {"A1": "number"}
    if flags is not None:
        checklist["B1"] = "flags"
    for i, coord in enumerate(checklist_rows, start=2):
        checklist["A%d" % i] = coord
        if flags is not None and flags[i - 2] is not None:
            checklist["B%d" % i] = flags[i - 2]
    return runner.make(
        "key.xlsx",
        [
            ("EvalManifest", {"A1": "name", "A2": sheet}),
            (sheet + "_Checklist", checklist),
            (sheet, key_cells, comments),
        ],
    )


def sub(runner, cells, sheet="Budget", name="sub.xlsx"):
    return runner.make(name, [(sheet, cells)])


def nonblank(text):
    return [l.rstrip() for l in text.splitlines() if l.strip()]


def run_score(runner, key_cells, comments, rows, sub_cells, *extra):
    key = basic_key(runner, key_cells, comments, rows)
    s = sub(runner, sub_cells)
    res = runner.run(key, s, *extra)
    assert res.returncode == 0, res.stderr
    return res


# ---------------------------------------------------------------- tolerance


def test_tolerance_within_window(runner):
    res = run_score(runner, {"B2": 10.0}, {"B2": ann(5, tolerance=0.5)}, ["B2"], {"B2": 10.3})
    assert score_line(res) == "Assignment Score: 5 / 5"


def test_tolerance_boundary_inclusive(runner):
    res = run_score(
        runner,
        {"B2": 10, "B3": 10},
        {"B2": ann(2, tolerance=2), "B3": ann(3, tolerance=2)},
        ["B2", "B3"],
        {"B2": 12, "B3": 8},
    )
    assert score_line(res) == "Assignment Score: 5 / 5"


def test_tolerance_outside_window(runner):
    res = run_score(runner, {"B2": 10}, {"B2": ann(5, tolerance=0.5)}, ["B2"], {"B2": 10.75})
    assert score_line(res) == "Assignment Score: 0 / 5"


def test_no_tolerance_exact_match_required(runner):
    res = run_score(runner, {"B2": 10, "B3": 7}, {"B2": lit(5), "B3": lit(1)}, ["B2", "B3"], {"B2": 10.001, "B3": 7})
    assert score_line(res) == "Assignment Score: 1 / 6"


def test_tolerance_zero_is_exact(runner):
    res = run_score(
        runner, {"B2": 10, "B3": 4}, {"B2": ann(5, tolerance=0), "B3": ann(2, tolerance=0)},
        ["B2", "B3"], {"B2": 10.25, "B3": 4},
    )
    assert score_line(res) == "Assignment Score: 2 / 7"


def test_tolerance_not_applied_to_strings(runner):
    res = run_score(runner, {"B2": 10}, {"B2": ann(5, tolerance=1)}, ["B2"], {"B2": "10"})
    assert score_line(res) == "Assignment Score: 0 / 5"


def test_tolerance_string_values_still_exact(runner):
    res = run_score(
        runner, {"B2": "abc", "B3": "abc"}, {"B2": ann(1, tolerance=1), "B3": ann(2, tolerance=1)},
        ["B2", "B3"], {"B2": "abc", "B3": "abd"},
    )
    assert score_line(res) == "Assignment Score: 1 / 3"


def test_negative_tolerance_warns_and_ignored(runner):
    res = run_score(
        runner, {"B2": 10, "B3": 10}, {"B2": ann(5, tolerance=-1), "B3": ann(2, tolerance=-1)},
        ["B2", "B3"], {"B2": 10.5, "B3": 10},
    )
    assert score_line(res) == "Assignment Score: 2 / 7"
    assert res.stderr.strip() != ""


# ---------------------------------------------------------------- alternates


def test_alternate_matches(runner):
    res = run_score(
        runner, {"B2": 10, "D5": 20, "E5": 30}, {"B2": ann(4, alternates=["D5", "E5"])},
        ["B2"], {"B2": 30},
    )
    assert score_line(res) == "Assignment Score: 4 / 4"


def test_alternate_first_listed_matches(runner):
    res = run_score(
        runner, {"B2": 10, "D5": "yes", "E5": 30}, {"B2": ann(4, alternates=["D5", "E5"])},
        ["B2"], {"B2": "yes"},
    )
    assert score_line(res) == "Assignment Score: 4 / 4"


def test_primary_still_matches_with_alternates(runner):
    res = run_score(
        runner, {"B2": 10, "D5": 20}, {"B2": ann(4, alternates=["D5"])}, ["B2"], {"B2": 10},
    )
    assert score_line(res) == "Assignment Score: 4 / 4"


def test_no_alternate_matches(runner):
    res = run_score(
        runner, {"B2": 10, "D5": 20, "E5": 30}, {"B2": ann(4, alternates=["D5", "E5"])},
        ["B2"], {"B2": 25},
    )
    assert score_line(res) == "Assignment Score: 0 / 4"


def test_alternate_uses_tolerance(runner):
    res = run_score(
        runner, {"B2": 10, "D5": 20}, {"B2": ann(4, tolerance=0.5, alternates=["D5"])},
        ["B2"], {"B2": 20.5},
    )
    assert score_line(res) == "Assignment Score: 4 / 4"


def test_alternate_outside_tolerance(runner):
    res = run_score(
        runner, {"B2": 10, "D5": 20}, {"B2": ann(4, tolerance=0.5, alternates=["D5"])},
        ["B2"], {"B2": 20.75},
    )
    assert score_line(res) == "Assignment Score: 0 / 4"


def test_alternate_type_sensitive(runner):
    res = run_score(
        runner, {"B2": 10, "D5": 20}, {"B2": ann(4, alternates=["D5"])}, ["B2"], {"B2": "20"},
    )
    assert score_line(res) == "Assignment Score: 0 / 4"


def test_malformed_alternate_warned_and_skipped(runner):
    res = run_score(
        runner, {"B2": 10, "E5": 30}, {"B2": ann(4, alternates=["NOTACELL", "E5"])},
        ["B2"], {"B2": 30},
    )
    assert score_line(res) == "Assignment Score: 4 / 4"
    assert "NOTACELL" in res.stderr


def test_malformed_alternate_does_not_fail_rule(runner):
    res = run_score(
        runner, {"B2": 10}, {"B2": ann(4, alternates=["??"])}, ["B2"], {"B2": 10},
    )
    assert score_line(res) == "Assignment Score: 4 / 4"


def test_malformed_alternate_no_match(runner):
    res = run_score(
        runner, {"B2": 10}, {"B2": ann(4, alternates=["Q0"])}, ["B2"], {"B2": 11},
    )
    assert score_line(res) == "Assignment Score: 0 / 4"
    assert "Q0" in res.stderr


# ---------------------------------------------------------------- penalty mode


def test_penalty_incorrect_negative(runner):
    res = run_score(
        runner, {"B2": 10, "B3": 5}, {"B2": lit(5), "B3": ann(3, mode="penalty")},
        ["B2", "B3"], {"B2": 10, "B3": 6},
    )
    assert score_line(res) == "Assignment Score: 2 / 5"


def test_penalty_correct_zero(runner):
    res = run_score(
        runner, {"B2": 10, "B3": 5}, {"B2": lit(5), "B3": ann(3, mode="penalty")},
        ["B2", "B3"], {"B2": 10, "B3": 5},
    )
    assert score_line(res) == "Assignment Score: 5 / 5"


def test_penalty_total_can_go_negative(runner):
    res = run_score(
        runner, {"B2": 10, "B3": 5}, {"B2": lit(1), "B3": ann(3, mode="penalty")},
        ["B2", "B3"], {"B2": 11, "B3": 6},
    )
    assert score_line(res) == "Assignment Score: -3 / 1"


def test_penalty_negative_points_still_subtract(runner):
    res = run_score(
        runner, {"B2": 10, "B3": 5}, {"B2": lit(4), "B3": ann(-2, mode="penalty")},
        ["B2", "B3"], {"B2": 10, "B3": 6},
    )
    assert score_line(res) == "Assignment Score: 2 / 4"


def test_explicit_award_mode(runner):
    res = run_score(
        runner, {"B2": 10, "B3": 5}, {"B2": ann(4, mode="award"), "B3": ann(2, mode="award")},
        ["B2", "B3"], {"B2": 10, "B3": 6},
    )
    assert score_line(res) == "Assignment Score: 4 / 6"


def test_unknown_mode_warns_defaults_award(runner):
    res = run_score(
        runner, {"B2": 10, "B3": 5}, {"B2": ann(4, mode="bonus"), "B3": ann(2, mode="bonus")},
        ["B2", "B3"], {"B2": 10, "B3": 6},
    )
    assert score_line(res) == "Assignment Score: 4 / 6"
    assert res.stderr.strip() != ""


def test_penalty_with_tolerance_and_alternates(runner):
    res = run_score(
        runner, {"B2": 10, "D5": 20}, {"B2": ann(3, mode="penalty", tolerance=0.5, alternates=["D5"])},
        ["B2"], {"B2": 19.5},
    )
    assert score_line(res) == "Assignment Score: 0 / 0"


def test_penalty_score_file_negative(runner, tmp_path):
    out = tmp_path / "score.txt"
    res = run_score(
        runner, {"B2": 5}, {"B2": ann(2.5, mode="penalty")}, ["B2"], {"B2": 6}, "--score-file", out,
    )
    assert score_line(res) == "Assignment Score: -2.5 / 0"
    assert out.read_text(encoding="utf-8") == "-2.5\n"


# ---------------------------------------------------------------- report


def two_sheet_key(runner):
    return runner.make(
        "key.xlsx",
        [
            ("EvalManifest", {"A1": "name", "A2": "Second", "A3": "First"}),
            ("First_Checklist", {"A1": "number", "A2": "A1", "A3": "B2"}),
            (
                "Second_Checklist",
                {"A1": "number", "A2": "C3", "A3": "C1", "A4": "C2", "A5": "C4", "B1": "flags", "B5": "manual"},
            ),
            ("First", {"A1": 1, "B2": 2}, {"A1": lit(2), "B2": lit(1.5)}),
            (
                "Second",
                {"C1": 5, "C2": "x", "C3": 7, "C4": 9},
                {"C1": ann(3, mode="penalty"), "C2": lit(2.25), "C3": "not: [valid", "C4": lit(10)},
            ),
        ],
    )


def two_sheet_sub(runner):
    return runner.make(
        "sub.xlsx",
        [("First", {"A1": 1, "B2": 3}), ("Second", {"C1": 4, "C2": "x", "C3": 7, "C4": 9})],
    )


EXPECTED_REPORT = [
    "Sheet 'Second':",
    "  [INCORRECT] C1 C1: -3 / 3",
    "  [CORRECT] C2 C2: 2.25 / 2.25",
    "Sheet 'Second': -0.75 / 2.25",
    "Sheet 'First':",
    "  [CORRECT] A1 A1: 2 / 2",
    "  [INCORRECT] B2 B2: 0 / 1.5",
    "Sheet 'First': 2 / 3.5",
    "Total: 1.25 / 5.75",
]


def test_report_file_content(runner, tmp_path):
    key = two_sheet_key(runner)
    s = two_sheet_sub(runner)
    out = tmp_path / "report.txt"
    res = runner.run(key, s, "--report-file", out)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 1.25 / 5.75"
    raw = out.read_bytes()
    text = raw.decode("utf-8")
    assert text.endswith("\n")
    assert nonblank(text) == EXPECTED_REPORT


def test_report_sections_separated(runner, tmp_path):
    key = two_sheet_key(runner)
    s = two_sheet_sub(runner)
    out = tmp_path / "report.txt"
    res = runner.run(key, s, "--report-file", out)
    assert res.returncode == 0, res.stderr
    lines = out.read_text(encoding="utf-8").splitlines()
    i = lines.index("Sheet 'Second': -0.75 / 2.25")
    j = lines.index("Sheet 'First':")
    assert j > i + 1  # something visually separates the sections


def test_report_single_sheet_simple(runner, tmp_path):
    out = tmp_path / "r.txt"
    res = run_score(
        runner, {"B2": 10, "B3": "t"}, {"B2": lit(5), "B3": lit(3)}, ["B2", "B3"],
        {"B2": 10, "B3": "u"}, "--report-file", out,
    )
    assert score_line(res) == "Assignment Score: 5 / 8"
    assert nonblank(out.read_text(encoding="utf-8")) == [
        "Sheet 'Budget':",
        "  [CORRECT] B2 B2: 5 / 5",
        "  [INCORRECT] B3 B3: 0 / 3",
        "Sheet 'Budget': 5 / 8",
        "Total: 5 / 8",
    ]


def test_report_penalty_correct_and_unknown_kind(runner, tmp_path):
    out = tmp_path / "r.txt"
    res = run_score(
        runner,
        {"B2": 10, "B3": 1, "B4": 2},
        {"B2": ann(4, mode="penalty"), "B3": lit(2, kind="mystery"), "B4": lit(1)},
        ["B2", "B3", "B4"],
        {"B2": 10, "B3": 1, "B4": 2},
        "--report-file", out,
    )
    assert score_line(res) == "Assignment Score: 1 / 1"
    assert nonblank(out.read_text(encoding="utf-8")) == [
        "Sheet 'Budget':",
        "  [CORRECT] B2 B2: 0 / 4",
        "  [CORRECT] B4 B4: 1 / 1",
        "Sheet 'Budget': 1 / 1",
        "Total: 1 / 1",
    ]


def test_report_utf8_sheet_name(runner, tmp_path):
    out = tmp_path / "r.txt"
    key = basic_key(runner, {"A1": 1}, {"A1": lit(1)}, ["A1"], sheet="Café")
    s = sub(runner, {"A1": 1}, sheet="Café")
    res = runner.run(key, s, "--report-file", out)
    assert res.returncode == 0, res.stderr
    assert nonblank(out.read_bytes().decode("utf-8"))[0] == "Sheet 'Café':"


def test_report_file_write_failure(runner, tmp_path):
    key = basic_key(runner, {"B2": 1}, {"B2": lit(1)}, ["B2"])
    s = sub(runner, {"B2": 1})
    bad = tmp_path / "no_such_dir" / "deeper" / "report.txt"
    res = runner.run(key, s, "--report-file", bad)
    assert res.returncode == 1
    assert res.stderr.strip() != ""
    assert not bad.exists()


def test_report_file_is_directory_fails(runner, tmp_path):
    key = basic_key(runner, {"B2": 1}, {"B2": lit(1)}, ["B2"])
    s = sub(runner, {"B2": 1})
    d = tmp_path / "adir"
    d.mkdir()
    res = runner.run(key, s, "--report-file", d)
    assert res.returncode == 1
    assert res.stderr.strip() != ""


# ---------------------------------------------------------------- detailed


def test_detailed_stdout_matches_report(runner, tmp_path):
    key = two_sheet_key(runner)
    s = two_sheet_sub(runner)
    out = tmp_path / "report.txt"
    res = runner.run(key, s, "--detailed", "--report-file", out)
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    assert lines[-1] == "Assignment Score: 1.25 / 5.75"
    assert nonblank("\n".join(lines[:-1])) == EXPECTED_REPORT
    assert nonblank(out.read_text(encoding="utf-8")) == EXPECTED_REPORT


def test_detailed_without_report_file(runner):
    key = two_sheet_key(runner)
    s = two_sheet_sub(runner)
    res = runner.run(key, s, "--detailed")
    assert res.returncode == 0, res.stderr
    assert nonblank(res.stdout) == EXPECTED_REPORT + ["Assignment Score: 1.25 / 5.75"]


def test_all_output_flags_together(runner, tmp_path):
    key = two_sheet_key(runner)
    s = two_sheet_sub(runner)
    rep = tmp_path / "report.txt"
    sc = tmp_path / "score.txt"
    res = runner.run(key, s, "--detailed", "--report-file", rep, "--score-file", sc)
    assert res.returncode == 0, res.stderr
    assert nonblank(res.stdout) == EXPECTED_REPORT + ["Assignment Score: 1.25 / 5.75"]
    assert nonblank(rep.read_text(encoding="utf-8")) == EXPECTED_REPORT
    assert sc.read_text(encoding="utf-8") == "1.25\n"


def test_no_detailed_output_by_default(runner, tmp_path):
    key = two_sheet_key(runner)
    s = two_sheet_sub(runner)
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 1.25 / 5.75"
