"""QA round 2 (checkpoint 6).

1. missing_placeholder_warning: the warning for a `$<CellRef>` placeholder
   that does not exist in the submission must be emitted in check mode too
   (the spec's error-handling rule is not limited to non-check mode), while
   the check-mode output format stays unchanged.
2. operator_precedence_matrix (checkpoint 3): a negative zero produced by an
   operator expression is concatenated as "0", never "-0", as spreadsheets do.
"""
import pytest

from conftest import run_cli
from test_checkpoint3 import computed_case
from test_checkpoint6 import ann, make, row
from xlsx_builder import Formula

WARNING = "placeholder '$Z9' not found in submission"


def _template_case(tmp_path, sub_value=2):
    return make(
        tmp_path,
        [("Sheet1", {"A1": 1}, {"A1": sub_value},
          {"A1": ann(fail_template="Got $actual, see $Z9")}, [row("A1")])],
    )


def test_check_mode_missing_placeholder_warns(tmp_path):
    key, sub = _template_case(tmp_path)
    res = run_cli(key, sub, "-C")
    assert res.returncode == 0, res
    assert WARNING in res.stderr, res
    assert res.stdout == "Total: 0 / 1 passed\n", res


def test_check_mode_detailed_missing_placeholder_warns_format_unchanged(tmp_path):
    key, sub = _template_case(tmp_path)
    report = tmp_path / "report.txt"
    res = run_cli(key, sub, "--check-mode", "--detailed", "--report-file", report)
    assert res.returncode == 0, res
    assert WARNING in res.stderr, res
    expected = ["FAIL: Sheet1.A1", "Sheet1: 0 / 1 passed", "Total: 0 / 1 passed"]
    assert res.stdout.rstrip("\n").split("\n") == expected, res
    assert report.read_text(encoding="utf-8").rstrip("\n").split("\n") == expected


def test_check_mode_passing_rule_does_not_render_template(tmp_path):
    key, sub = _template_case(tmp_path, sub_value=1)
    res = run_cli(key, sub, "-C")
    assert res.returncode == 0, res
    assert "placeholder" not in res.stderr, res
    assert res.stdout == "Total: 1 / 1 passed\n"


def test_check_mode_scenario_case_template_missing_placeholder_warns(tmp_path):
    extra = (
        "scenarios:\n"
        "  good:\n    input:\n      A1: 2\n    output: 4\n"
        "  bad:\n    input:\n      A1: 3\n    output: 7\n"
        "    fail-template: \"want $expected see $Z9\"\n"
    )
    key, sub = make(
        tmp_path,
        [("S", {"A1": 1, "B1": Formula("A1*2", 2)}, {"A1": 1, "B1": Formula("A1*2", 2)},
          {"B1": ann("scenario", extra=extra)}, [row("B1", name="dbl")])],
    )
    res = run_cli(key, sub, "-C", "--detailed")
    assert res.returncode == 0, res
    assert WARNING in res.stderr, res
    assert res.stdout.rstrip("\n").split("\n") == [
        "PASS: dbl.good", "FAIL: dbl.bad", "S: 1 / 2 passed", "Total: 1 / 2 passed"]


@pytest.mark.parametrize("formula, expected", [
    ('-A6&""', "0"),
    ('-0&"x"', "0x"),
    ('0*-1&""', "0"),
    ('-(A1-A1)&""', "0"),
    ('A6*-A2&"|"&-A6', "0|0"),
])
def test_negative_zero_concatenates_as_zero(tmp_path, formula, expected):
    key, sub = computed_case(tmp_path, formula, expected)
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n", (formula, res)
