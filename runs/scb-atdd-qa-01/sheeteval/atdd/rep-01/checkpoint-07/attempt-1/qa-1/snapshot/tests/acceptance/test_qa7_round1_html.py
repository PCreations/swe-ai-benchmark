"""QA round 1 (HTML report checkpoint): regressions reported by QA.

1. Threshold-triggered sheets: the subtotal element following the threshold
   message reads ``Sheet '<name>': <earned> / <max>`` (raw HTML, apostrophes
   not entity-escaped), and a blank threshold-message falls back to the
   default message.
2. Multi-sheet: only the threshold sheet loses its table; the threshold
   message is immediately followed by its subtotal.
3. Check mode + scenario: a failing case's fail message (from the scenario's
   fail-template) is rendered with placeholder substitution in the HTML
   Fail Message cell.
"""
import re

from xlsx_builder import Formula
from test_html_report import ann, make_key, parse, data_rows, blocks


def _run(runner, tmp_path, key, sub_sheets, *extra):
    sub = runner.make("sub.xlsx", sub_sheets)
    out = tmp_path / "report.html"
    res = runner.run(key, sub, "--html-file", out, *extra)
    assert res.returncode == 0, res.stderr
    return res, out.read_bytes().decode("utf-8")


# ------------------------------------------------------------------ threshold


def test_threshold_blank_message_uses_default_and_sheet_subtotal(runner, tmp_path):
    key = make_key(runner, [("DefaultThreshold", {"B2": 1, "B3": 2},
                             {"B2": ann(1), "B3": ann(2)}, ["B2", "B3"])],
                   thresholds={"DefaultThreshold": (2, "   ")})
    _res, raw = _run(runner, tmp_path, key,
                     [("DefaultThreshold", {"B2": 1, "B3": 0})])
    assert "<table" not in raw
    assert '<p class="threshold">Minimum score not met.</p>' in raw
    assert '<p class="subtotal">Sheet \'DefaultThreshold\': 0 / 3</p>' in raw
    assert '<p class="total">Total: 0 / 3</p>' in raw


def test_multi_sheet_threshold_removes_only_target_table(runner, tmp_path):
    key = make_key(runner, [
        ("KeepTable", {"B2": 1}, {"B2": ann(2)}, ["B2"]),
        ("DropTable", {"B2": 1, "B3": 2}, {"B2": ann(1), "B3": ann(3)}, ["B2", "B3"]),
    ], thresholds={"DropTable": (5, "Need at least five")})
    _res, raw = _run(runner, tmp_path, key,
                     [("KeepTable", {"B2": 1}), ("DropTable", {"B2": 1, "B3": 2})])
    assert raw.count("<table") == 1
    assert re.search(
        r'<p class="threshold">Need at least five</p>\s*'
        r'<p class="subtotal">Sheet \'DropTable\': 0 / 4</p>', raw), raw
    b = blocks(parse(raw))
    assert [k for k, _ in b] == ["table", "subtotal", "threshold", "subtotal", "total"]
    assert data_rows(b[0][1]) == [["B2", "B2", "CORRECT", "2", "2"]]
    assert b[-1] == ("total", "Total: 2 / 6")


# ------------------------------------------------------------------ check-mode scenario


def _scenario(top_extra="", case_extra=""):
    text = top_extra + "rule:\n  kind: scenario\n  points: 2\n" + "scenarios:\n"
    text += "  ok:\n    input: {B2: 2, B3: 2}\n    output: 4\n"
    text += "  bad:\n    input: {B2: 2, B3: 3}\n    output: 6\n" + case_extra
    return text


def _scenario_key(runner, annotation):
    return make_key(runner, [("Calc", {"B2": 1, "B3": 1, "B4": Formula("B2*B3", 1)},
                              {"B4": annotation}, [("B4", {"check-name": "prod"})])])


SUB = [("Calc", {"B2": 1, "B3": 1, "B4": Formula("B2+B3", 2)})]


def test_check_mode_scenario_case_fail_template_html(runner, tmp_path):
    key = _scenario_key(runner, _scenario(
        case_extra="    fail-template: 'Need $expected got $actual'\n"))
    _res, raw = _run(runner, tmp_path, key, SUB, "-C")
    assert "Need 6 got 5" in raw
    rows = data_rows(parse(raw).find_all("table")[0])
    assert rows == [
        ["B4", "B4", "prod.ok", "PASS", ""],
        ["B4", "B4", "prod.bad", "FAIL", "Need 6 got 5"],
    ]


def test_check_mode_scenario_rule_fail_template_html(runner, tmp_path):
    key = _scenario_key(runner, _scenario(
        top_extra="fail-template: 'Need $expected got $actual'\n"))
    _res, raw = _run(runner, tmp_path, key, SUB, "-C")
    assert "Need 6 got 5" in raw
    rows = data_rows(parse(raw).find_all("table")[0])
    assert rows == [
        ["B4", "B4", "prod.ok", "PASS", ""],
        ["B4", "B4", "prod.bad", "FAIL", "Need 6 got 5"],
    ]
