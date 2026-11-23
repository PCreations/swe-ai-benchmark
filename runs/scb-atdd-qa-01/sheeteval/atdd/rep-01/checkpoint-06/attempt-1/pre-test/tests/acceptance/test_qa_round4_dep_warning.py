"""QA round 2 (checkpoint 4): warning text for a dependency not on the current sheet.

Spec error table: "`rule.depends` references a cell not on the current sheet ->
Treat as unmet dependency; emit warning to stderr". QA checks the stderr
warning contains the fragment 'not on current sheet'.
"""

from test_gating_flags_threshold import ann, make_key, run_report, score


def test_fatal_prereq_cross_sheet_dependency_warns_not_on_current_sheet(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3},
                   {"B2": ann(1), "B3": ann(2, depends=["Other!B2"]), "B4": ann(3)},
                   ["B2", "B3", "B4"], flags=[None, "F", None],
                   extra_sheets=[("Other", {"B2": 1})])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2, "B4": 3})
    assert "not on current sheet" in res.stderr
    assert rep[2].startswith("  [PREREQ] B3 B3: 0 / 2 (requires ")
    assert rep[3] == "  [SKIPPED] B4 B4: 0 / 3"
    assert score(res) == "Assignment Score: 1 / 6"


def test_prereq_cross_sheet_dependency_warns_not_on_current_sheet(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2},
                   {"B2": ann(1), "B3": ann(2, depends=["Other!B2"])},
                   ["B2", "B3"],
                   extra_sheets=[("Other", {"B2": 1})])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2})
    assert "not on current sheet" in res.stderr
    assert rep[2].startswith("  [PREREQ] B3 B3: 0 / 2 (requires ")
    assert score(res) == "Assignment Score: 1 / 3"


def test_prereq_invalid_cell_dependency_warns_not_on_current_sheet(runner, tmp_path):
    key = make_key(runner, {"B2": 1, "B3": 2, "B4": 3},
                   {"B2": ann(1), "B3": ann(2, depends=["NOTACELL"]), "B4": ann(3)},
                   ["B2", "B3", "B4"], flags=[None, "F", None])
    res, rep = run_report(runner, tmp_path, key, {"B2": 1, "B3": 2, "B4": 3})
    assert "not on current sheet" in res.stderr
    assert rep[2] == "  [PREREQ] B3 B3: 0 / 2 (requires NOTACELL)"
    assert rep[3] == "  [SKIPPED] B4 B4: 0 / 3"
    assert score(res) == "Assignment Score: 1 / 6"
