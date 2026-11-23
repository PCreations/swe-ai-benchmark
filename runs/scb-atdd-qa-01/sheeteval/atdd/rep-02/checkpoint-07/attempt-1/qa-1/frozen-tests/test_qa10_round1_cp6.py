"""QA round 1 (checkpoint 6).

1. check_mode_report_file_exact_output / scenario cases follow definition
   order: the check-mode report file holds exactly the per-check lines, the
   per-sheet summaries and the assignment summary -- no blank separator lines.
2. missing_placeholder_warning: the warning says
   "placeholder '$Z9' not found in submission".
3. scenario_invalid_cases_do_not_count_checks: the warning for a case
   lacking input/output says 'missing input/output'.
4. scenario_key_formula_missing_warns: when the answer key has no formula,
   every scenario case still produces its own FAIL check line.
5. operator_precedence_matrix (checkpoint 3): numbers concatenated as text
   use 15 significant digits, as spreadsheets do.
"""
from conftest import run_cli
from test_checkpoint3 import computed_case
from test_checkpoint6 import ann, make, row
from xlsx_builder import Formula

SCEN = (
    "scenarios:\n"
    "  zeta:\n    input:\n      A1: 5\n    output: 10\n"
    "  alpha:\n    input:\n      A1: 1\n    output: 3\n"
    "  mid:\n    input:\n      A1: 2\n    output: 4\n"
)


def test_check_mode_report_file_exact(tmp_path):
    key, sub = make(
        tmp_path,
        [
            ("Alpha", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 3},
             {"A1": ann(), "A2": ann()}, [row("A1"), row("A2")]),
            ("Beta", {"B1": 2}, {"B1": 2}, {"B1": ann()}, [row("B1", name="bee")]),
        ],
    )
    report = tmp_path / "report.txt"
    res = run_cli(key, sub, "-C", "--report-file", report)
    assert res.returncode == 0, res
    assert res.stdout == "Total: 2 / 3 passed\n"
    assert report.read_text(encoding="utf-8").rstrip("\n").split("\n") == [
        "PASS: Alpha.A1",
        "FAIL: Alpha.A2",
        "Alpha: 1 / 2 passed",
        "PASS: bee",
        "Beta: 1 / 1 passed",
        "Total: 2 / 3 passed",
    ]


def test_scenario_definition_order_report_exact(tmp_path):
    key, sub = make(
        tmp_path,
        [("S", {"A1": 1, "B1": Formula("A1*2", 2)}, {"A1": 1, "B1": Formula("A1*2", 2)},
          {"B1": ann("scenario", extra=SCEN)}, [row("B1", name="dbl")])],
    )
    report = tmp_path / "report.txt"
    res = run_cli(key, sub, "-C", "--report-file", report)
    assert res.returncode == 0, res
    assert report.read_text(encoding="utf-8").rstrip("\n").split("\n") == [
        "PASS: dbl.zeta",
        "FAIL: dbl.alpha",
        "PASS: dbl.mid",
        "S: 2 / 3 passed",
        "Total: 2 / 3 passed",
    ]


def test_missing_placeholder_warning_text(tmp_path):
    key, sub = make(
        tmp_path,
        [("Sheet1", {"A1": 1}, {"A1": 2},
          {"A1": ann(fail_template="Got $actual, see $Z9")}, [row("A1")])],
    )
    res = run_cli(key, sub, "--detailed")
    assert res.returncode == 0, res
    assert "placeholder '$Z9' not found in submission" in res.stderr, res
    assert "    Feedback: Got 2, see " in res.stdout, res


def test_scenario_missing_input_output_warning_text(tmp_path):
    extra = (
        "scenarios:\n"
        "  good:\n    input:\n      A1: 2\n    output: 4\n"
        "  bad:\n    output: 4\n"
    )
    key, sub = make(
        tmp_path,
        [("S", {"A1": 1, "B1": Formula("A1*2", 2)}, {"A1": 1, "B1": Formula("A1*2", 2)},
          {"B1": ann("scenario", extra=extra)}, [row("B1", name="dbl")])],
    )
    res = run_cli(key, sub, "-C", "--detailed")
    assert res.returncode == 0, res
    assert "missing input/output" in res.stderr, res
    assert res.stdout.rstrip("\n").split("\n") == ["PASS: dbl.good", "S: 1 / 1 passed",
                                                   "Total: 1 / 1 passed"]


def test_scenario_key_formula_missing_fails_each_case(tmp_path):
    extra = (
        "scenarios:\n"
        "  case_a:\n    input:\n      A1: 2\n    output: 4\n"
        "  case_b:\n    input:\n      A1: 3\n    output: 6\n"
    )
    key, sub = make(
        tmp_path,
        [("S", {"A1": 1, "B1": 2}, {"A1": 1, "B1": Formula("A1*2", 2)},
          {"B1": ann("scenario", extra=extra)},
          [row("B1", name="Scenario Missing Formula")])],
    )
    res = run_cli(key, sub, "-C", "--detailed")
    assert res.returncode == 0, res
    assert "no formula" in res.stderr, res
    assert "FAIL: Scenario Missing Formula.case_a" in res.stdout, res
    assert "FAIL: Scenario Missing Formula.case_b" in res.stdout, res
    assert "Total: 0 / 2 passed" in res.stdout, res


def test_concatenated_numbers_use_15_significant_digits(tmp_path):
    for i, (formula, expected) in enumerate([
        ('A5/A3&""', "3.33333333333333"),
        ('(0.1+0.2)&"x"', "0.3x"),
        ('A5/A4&A1', "2.51"),
    ]):
        d = tmp_path / f"c{i}"
        d.mkdir()
        key, sub = computed_case(d, formula, expected)
        res = run_cli(key, sub)
        assert res.returncode == 0, res
        assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)
