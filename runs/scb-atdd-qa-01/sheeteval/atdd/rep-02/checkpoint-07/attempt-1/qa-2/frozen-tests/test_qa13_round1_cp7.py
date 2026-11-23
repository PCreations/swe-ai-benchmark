"""QA round 1 (checkpoint 7): HTML report fixes.

1. Table header cells read "Rule ID" (normal and check mode).
2. Normal-mode HTML subtotals match the text report: `Sheet '<name>': e / m`,
   with the quote rendered literally (not as an entity).
3. Check-mode Fail Message column falls back to the rendered fail-template
   (rule- or case-level) when the _Checklist fail-message column is empty,
   including per-case scenario rows.
4. missing_placeholder_warning (checkpoint 6): a `$<CellRef>` placeholder in
   the _Checklist fail-message column that does not exist in the submission
   is warned about in check mode.
"""
import re

from conftest import run_cli
from test_checkpoint7 import ann, make, row
from xlsx_builder import Formula

WARNING = "placeholder '$Z9' not found in submission"


def _html(tmp_path, key, sub, *args):
    out = tmp_path / "report.html"
    res = run_cli(key, sub, *args, "--html-file", out)
    assert res.returncode == 0, res
    return res, out.read_text(encoding="utf-8")


def _three(tmp_path, rows=None):
    return make(tmp_path, [(
        "Sheet1", {"A1": 1, "A2": 2, "A3": 3}, {"A1": 1, "A2": 99, "A3": 3},
        {"A1": ann(), "A2": ann(), "A3": ann()}, rows or [row("A1"), row("A2"), row("A3")],
    )])


def test_normal_header_row_exact(tmp_path):
    key, sub = _three(tmp_path)
    _, html = _html(tmp_path, key, sub)
    assert "<tr><th>Rule ID</th><th>Cell</th><th>Outcome</th><th>Earned</th><th>Possible</th></tr>" in html


def test_check_mode_header_row_exact(tmp_path):
    key, sub = _three(tmp_path, rows=[row("A1"), row("A2", flags="C"), row("A3")])
    _, html = _html(tmp_path, key, sub, "-C")
    assert ("<th>Rule ID</th><th>Cell</th><th>Check Name</th><th>Result</th>"
            "<th>Fail Message</th>") in html
    assert '<span class="hint" style="display:none">A2</span>' in html


def test_normal_subtotal_uses_sheet_prefix(tmp_path):
    key, sub = _three(tmp_path)
    _, html = _html(tmp_path, key, sub)
    assert "<p class=\"subtotal\">Sheet 'Sheet1': 10 / 15</p>" in html
    assert '<p class="total">Total: 10 / 15</p>' in html


def test_threshold_default_message_subtotal(tmp_path):
    key, sub = make(
        tmp_path,
        [("DefaultThreshold", {"A1": 1, "A2": 2, "A3": 3}, {"A1": 1, "A2": 0, "A3": 0},
          {"A1": ann(points=1), "A2": ann(points=1), "A3": ann(points=1)},
          [row("A1"), row("A2"), row("A3")])],
        manifest=[["name", "min-score", "threshold-message"], ["DefaultThreshold", 2, None]],
    )
    _, html = _html(tmp_path, key, sub)
    assert re.search(r'<p class="threshold">Minimum score not met\.</p>\s*'
                     r"<p class=\"subtotal\">Sheet 'DefaultThreshold': 0 / 3</p>", html), html
    assert "<table>" not in html


def test_multi_sheet_threshold_removes_only_target_table(tmp_path):
    key, sub = make(
        tmp_path,
        [("Keep", {"A1": 1}, {"A1": 1}, {"A1": ann(points=2)}, [row("A1")]),
         ("DropTable", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
          {"A1": ann(points=2), "A2": ann(points=2)}, [row("A1"), row("A2")])],
        manifest=[["name", "min-score", "threshold-message"],
                  ["Keep", None, None], ["DropTable", 5, "Need at least five"]],
    )
    _, html = _html(tmp_path, key, sub)
    assert html.count("<table>") == 1
    assert re.search(r'<p class="threshold">Need at least five</p>\s*'
                     r"<p class=\"subtotal\">Sheet 'DropTable': 0 / 4</p>", html), html


def _scenario(tmp_path, comment, message=None):
    return make(tmp_path, [(
        "S", {"A1": 1, "C1": Formula("A1*3", 3)}, {"A1": 1, "C1": Formula("A1+3", 4)},
        {"C1": comment}, [row("C1", name="trip", message=message)],
    )])


CASES = "scenarios:\n  low:\n    input: {A1: 2}\n    output: 6\n  ok:\n    input: {A1: 0}\n    output: 3\n"


def test_check_mode_scenario_rule_template_fail_message(tmp_path):
    comment = ann("scenario", fail_template="Need $expected got $actual") + CASES
    key, sub = _scenario(tmp_path, comment)
    res, html = _html(tmp_path, key, sub, "-C")
    assert res.stdout == "Total: 1 / 2 passed\n", res
    assert re.search(r"<td>trip\.low</td><td>FAIL</td><td>Need 6 got 5</td>", html), html
    assert re.search(r"<td>trip\.ok</td><td>PASS</td><td></td>", html), html


def test_check_mode_scenario_case_template_fail_message(tmp_path):
    comment = ann("scenario") + (
        "scenarios:\n  low:\n    input: {A1: 2}\n    output: 6\n"
        '    fail-template: "Need $expected got $actual"\n'
    )
    key, sub = _scenario(tmp_path, comment)
    _, html = _html(tmp_path, key, sub, "-C")
    assert "Need 6 got 5" in html


def test_check_mode_fail_message_column_takes_precedence(tmp_path):
    comment = ann("scenario", fail_template="template text") + CASES
    key, sub = _scenario(tmp_path, comment, message="Need $expected got $actual")
    _, html = _html(tmp_path, key, sub, "-C")
    assert "Need 6 got 5" in html
    assert "template text" not in html


def test_check_mode_fail_message_column_missing_placeholder_warns(tmp_path):
    key, sub = make(tmp_path, [("S", {"A1": 1}, {"A1": 2}, {"A1": ann()},
                                [row("A1", message="see $Z9")])])
    res = run_cli(key, sub, "-C")
    assert res.returncode == 0, res
    assert WARNING in res.stderr, res
    assert res.stdout == "Total: 0 / 1 passed\n", res
