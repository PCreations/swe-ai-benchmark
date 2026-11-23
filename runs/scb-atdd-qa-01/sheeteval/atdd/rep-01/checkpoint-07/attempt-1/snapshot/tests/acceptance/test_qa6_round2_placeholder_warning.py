"""QA round 2 (check mode checkpoint): missing_placeholder_warning.

A `$<CellRef>` placeholder in a `fail-template` that references a cell absent
from the submission must produce a stderr warning containing
"placeholder '$Z9' not found in submission" whenever the template belongs to a
failing rule. Rules that fail because of an unmet dependency (PREREQ) or
because an earlier fatal rule failed (SKIPPED) are failing rules too (spec:
base FAIL covers INCORRECT, PREREQ and SKIPPED), yet the current code never
renders their template, so no warning is emitted.
"""
from test_check_mode import ann, make_key, run

FRAGMENT = "placeholder '$Z9' not found in submission"
TEMPLATE = 'fail-template: "Note [$Z9]"\n'


def prereq_key(runner):
    return make_key(runner, [(
        "Budget", {"B2": 1, "B3": 2},
        {"B2": ann(1), "B3": ann(2, depends=["B2"], extra=TEMPLATE)},
        ["B2", "B3"])])


def skipped_key(runner):
    return make_key(runner, [(
        "Budget", {"B2": 1, "B3": 2},
        {"B2": ann(1), "B3": ann(2, extra=TEMPLATE)},
        [("B2", {"flags": "F"}), "B3"])])


SUB = [("Budget", {"B2": 9, "B3": 0})]


def test_placeholder_warning_for_prereq_rule(runner, tmp_path):
    res = run(runner, tmp_path, prereq_key(runner), SUB, "--detailed")
    assert "[PREREQ] B3" in res.stdout
    assert FRAGMENT in res.stderr


def test_placeholder_warning_for_prereq_rule_check_mode(runner, tmp_path):
    res = run(runner, tmp_path, prereq_key(runner), SUB, "--check-mode", "--detailed")
    assert "FAIL: Budget.B3" in res.stdout
    assert FRAGMENT in res.stderr


def test_placeholder_warning_for_fatal_skipped_rule(runner, tmp_path):
    res = run(runner, tmp_path, skipped_key(runner), SUB, "--detailed")
    assert "[SKIPPED] B3" in res.stdout
    assert FRAGMENT in res.stderr


def test_placeholder_warning_for_fatal_skipped_rule_check_mode(runner, tmp_path):
    res = run(runner, tmp_path, skipped_key(runner), SUB, "-C", "--detailed")
    assert "FAIL: Budget.B3" in res.stdout
    assert FRAGMENT in res.stderr
