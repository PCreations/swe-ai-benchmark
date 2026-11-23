"""QA round (check mode checkpoint): exact report content, warning wording."""
from xlsx_builder import Formula

from test_check_mode import BASIC, SCEN_CASES, ann, make_key, run, scen


def report_lines(runner, tmp_path, key, sub_sheets, *extra):
    out = tmp_path / "report.txt"
    res = run(runner, tmp_path, key, sub_sheets, "--report-file", out, *extra)
    return res, out.read_text(encoding="utf-8").splitlines()


# --------------------------------------------- check_mode_report_file_exact_output


def test_check_mode_report_file_exact_output(runner, tmp_path):
    """The check-mode report holds exactly per-check lines, per-sheet summaries
    and the assignment summary -- nothing else (no blank separator lines)."""
    calc = ("Calc", {"C2": 5}, {"C2": ann(1)}, ["C2"])
    key = make_key(runner, [BASIC, calc])
    res, rep = report_lines(runner, tmp_path, key,
                            [("Budget", {"B2": 1, "B3": 9}), ("Calc", {"C2": 5})], "-C")
    assert rep == [
        "PASS: Budget.B2",
        "FAIL: Budget.B3",
        "Budget: 1 / 2 passed",
        "PASS: Calc.C2",
        "Calc: 1 / 1 passed",
        "Total: 2 / 3 passed",
    ]
    assert res.stdout.strip() == "Total: 2 / 3 passed"


def test_check_mode_report_file_exact_output_single_sheet_detailed(runner, tmp_path):
    key = make_key(runner, [BASIC])
    _res, rep = report_lines(runner, tmp_path, key, [("Budget", {"B2": 7, "B3": 2})],
                             "-C", "--detailed")
    assert rep == [
        "FAIL: Budget.B2",
        "PASS: Budget.B3",
        "Budget: 1 / 2 passed",
        "Total: 1 / 2 passed",
    ]


# --------------------------------------------- scenario cases follow definition order


def test_scenario_cases_follow_definition_order_report(runner, tmp_path):
    cases = [
        ("zeta", ["input: {B2: 3, B3: 3}", "output: 9"]),
        ("alpha", ["input: {B2: 10, B3: 10}", "output: 100"]),
        ("mid", ["input: {B2: 2, B3: 2}", "output: 4"]),
    ]
    key = make_key(runner, [("Calc", {"B2": 1, "B3": 1, "B4": Formula("B2*B3", 1)},
                             {"B4": scen(3, cases)}, ["B4"])])
    _res, rep = report_lines(runner, tmp_path, key,
                             [("Calc", {"B2": 0, "B3": 0, "B4": Formula("B2+B3", 0)})], "-C")
    assert rep == [
        "FAIL: Calc.B4.zeta",
        "FAIL: Calc.B4.alpha",
        "PASS: Calc.B4.mid",
        "Calc: 1 / 3 passed",
        "Total: 1 / 3 passed",
    ]


# --------------------------------------------- scenario_invalid_cases_do_not_count_checks


def test_scenario_invalid_cases_do_not_count_checks(runner, tmp_path):
    cases = SCEN_CASES + [
        ("noout", ["input: {B2: 1, B3: 1}"]),
        ("noin", ["output: 4"]),
    ]
    key = make_key(runner, [("Calc", {"B2": 1, "B3": 1, "B4": Formula("B2*B3", 1)},
                             {"B4": scen(3, cases)}, ["B4"])])
    res, rep = report_lines(runner, tmp_path, key,
                            [("Calc", {"B2": 0, "B3": 0, "B4": Formula("B2*B3", 0)})], "-C")
    assert res.stdout.strip() == "Total: 2 / 2 passed"
    warn_lines = [l for l in res.stderr.splitlines() if "missing input/output" in l]
    assert len(warn_lines) == 2, res.stderr
    assert [l for l in rep if l.strip()] == [
        "PASS: Calc.B4.small",
        "PASS: Calc.B4.big",
        "Calc: 2 / 2 passed",
        "Total: 2 / 2 passed",
    ]


# --------------------------------------------- missing_placeholder_warning


def tmpl_ann(template):
    return ann(2) + "fail-template: '%s'\n" % template


def test_missing_placeholder_warning(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": tmpl_ann("Got $actual, note [$Z9]")},
                             ["B2"])])
    res, rep = report_lines(runner, tmp_path, key, [("Budget", {"B2": 5})])
    assert "placeholder '$Z9' not found in submission" in res.stderr
    assert "    Feedback: Got 5, note []" in rep


def test_missing_placeholder_warning_missing_submission_sheet(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": tmpl_ann("See [$C7]")}, ["B2"])])
    res, rep = report_lines(runner, tmp_path, key, [("Other", {"C7": 3})])
    assert "placeholder '$C7' not found in submission" in res.stderr
    assert "    Feedback: See []" in rep


def test_existing_placeholder_cell_no_warning(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": tmpl_ann("See [$C7]")}, ["B2"])])
    res, rep = report_lines(runner, tmp_path, key, [("Budget", {"B2": 5, "C7": 3})])
    assert "not found in submission" not in res.stderr
    assert "    Feedback: See [3]" in rep
