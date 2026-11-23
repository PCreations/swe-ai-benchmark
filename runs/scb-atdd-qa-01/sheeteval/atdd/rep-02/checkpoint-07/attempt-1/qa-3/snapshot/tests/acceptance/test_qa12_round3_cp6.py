"""QA round 3 (checkpoint 6).

1. missing_placeholder_warning: a `$<CellRef>` placeholder that does not
   exist in the submission must be warned about on every path where a
   fail-template applies to a failing rule/check -- including scenario rules
   that are not evaluated (answer key without formula, skipped after a fatal
   failure, prerequisite unmet), case-level templates in non-check mode, and
   checks that fail through expected-outcome / expected-points.
2. operator_precedence_matrix (checkpoint 3): see test_qa2_precedence
   (superseded in checkpoint-7 QA round 2: ^ binds tighter than unary minus).
"""
from conftest import run_cli
from test_checkpoint6 import ann, make, row
from xlsx_builder import Formula

WARNING = "placeholder '$Z9' not found in submission"
T = "see $Z9"
CASE = "scenarios:\n  a:\n    input:\n      A1: 3\n    output: 7\n"


def _scen(tmp_path, key_b1, extra, fail_template=None, sub_a1=1, pre=None):
    key = {"A1": 1, "B1": key_b1}
    subc = {"A1": sub_a1, "B1": Formula("A1*2", 2)}
    comments = {"B1": ann("scenario", fail_template=fail_template, extra=extra)}
    rows = [row("B1", name="dbl")]
    if pre is not None:
        key["A2"] = 5
        subc["A2"] = 6
        comments["A2"] = ann()
        rows = [row("A2", flags=pre)] + rows
    return make(tmp_path, [("S", key, subc, comments, rows)])


def test_check_mode_scenario_key_without_formula_warns(tmp_path):
    key, sub = _scen(tmp_path, 2, CASE, fail_template=T)
    res = run_cli(key, sub, "-C")
    assert res.returncode == 0, res
    assert WARNING in res.stderr, res
    assert res.stdout == "Total: 0 / 1 passed\n", res


def test_check_mode_skipped_scenario_warns(tmp_path):
    key, sub = _scen(tmp_path, Formula("A1*2", 2), CASE, fail_template=T, pre="F")
    res = run_cli(key, sub, "-C", "--detailed")
    assert res.returncode == 0, res
    assert WARNING in res.stderr, res
    assert res.stdout.rstrip("\n").split("\n") == [
        "FAIL: S.A2", "FAIL: dbl.a", "S: 0 / 2 passed", "Total: 0 / 2 passed"]


def test_non_check_scenario_case_template_warns_and_feeds_back(tmp_path):
    extra = CASE + '    fail-template: "want $expected see $Z9"\n'
    key, sub = _scen(tmp_path, Formula("A1*2", 2), extra)
    res = run_cli(key, sub, "--detailed")
    assert res.returncode == 0, res
    assert WARNING in res.stderr, res
    assert "    Feedback: want 7 see " in res.stdout.split("\n"), res


def test_check_mode_expected_outcome_failure_warns(tmp_path):
    key, sub = make(tmp_path, [("S", {"A1": 1}, {"A1": 1}, {"A1": ann(fail_template=T)},
                                [row("A1", outcome="fail")])])
    res = run_cli(key, sub, "-C")
    assert res.returncode == 0, res
    assert WARNING in res.stderr, res
    assert res.stdout == "Total: 0 / 1 passed\n", res
