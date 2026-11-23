"""QA round 3 (check mode checkpoint): missing_placeholder_warning.

QA still reports: Missing stderr fragment "placeholder '$Z9' not found in
submission". Rounds 1-2 covered rules whose template is rendered because the
graded rule is INCORRECT / PREREQ / SKIPPED. The remaining gap is rules whose
grading outcome is CORRECT but which carry a `fail-template` with a `$Z9`
placeholder referencing a submission cell that does not exist:

* in check mode the *check* fails (expected-outcome: fail, an expected-points
  mismatch, or a threshold-zeroed sheet), yet the template is never rendered
  and no warning is emitted;
* the spec's Error Handling rule ("A `$<CellRef>` placeholder referencing a
  cell that does not exist in the submission: emit a warning to stderr") is
  not conditioned on the rule outcome, so the warning is expected even then.
"""
from test_check_mode import ann, make_key, run

FRAGMENT = "placeholder '$Z9' not found in submission"
TEMPLATE = 'fail-template: "Note [$Z9]"\n'


def single_rule_key(runner, opts=None, min_score=None):
    rows = [("B2", opts)] if opts else ["B2"]
    return make_key(runner, [(
        "Budget", {"B2": 1}, {"B2": ann(1, extra=TEMPLATE)}, rows)], min_score=min_score)


CORRECT_SUB = [("Budget", {"B2": 1})]


def test_warning_when_check_fails_by_expected_outcome_fail(runner, tmp_path):
    key = single_rule_key(runner, {"expected-outcome": "fail"})
    res = run(runner, tmp_path, key, CORRECT_SUB, "--check-mode", "--detailed")
    assert "FAIL: Budget.B2" in res.stdout
    assert FRAGMENT in res.stderr


def test_warning_when_check_fails_by_expected_points_mismatch(runner, tmp_path):
    key = single_rule_key(runner, {"expected-points": 5})
    res = run(runner, tmp_path, key, CORRECT_SUB, "-C", "--detailed")
    assert "FAIL: Budget.B2" in res.stdout
    assert FRAGMENT in res.stderr


def test_warning_when_threshold_zeroes_check_mode_sheet(runner, tmp_path):
    key = make_key(runner, [(
        "Budget", {"B2": 1, "B3": 1},
        {"B2": ann(1, extra=TEMPLATE), "B3": ann(5)},
        ["B2", "B3"])], min_score=3)
    res = run(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 0})], "-C", "--detailed")
    assert "Budget: 0 / 2 passed" in res.stdout
    assert FRAGMENT in res.stderr


def test_warning_for_template_on_correct_rule(runner, tmp_path):
    key = single_rule_key(runner)
    res = run(runner, tmp_path, key, CORRECT_SUB, "--detailed")
    assert "Assignment Score: 1 / 1" in res.stdout
    assert FRAGMENT in res.stderr
