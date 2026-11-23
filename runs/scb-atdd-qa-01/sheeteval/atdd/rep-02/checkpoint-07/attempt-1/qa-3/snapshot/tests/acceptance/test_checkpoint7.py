"""Acceptance tests for sheeteval checkpoint 7: HTML report output (--html-file)."""
import re
from html.parser import HTMLParser

from conftest import build_key, build_submission, run_cli
from xlsx_builder import Formula

HEADER = ["number", "flags", "check-name", "expected-outcome", "fail-message", "expected-points"]


def ann(kind="literal", points=5, fail_template=None, extra=""):
    text = f"rule:\n  kind: {kind}\n  points: {points}\n"
    if fail_template is not None:
        text += f"fail-template: \"{fail_template}\"\n"
    return text + extra


def row(coord, flags=None, name=None, outcome=None, message=None, points=None):
    return [coord, flags, name, outcome, message, points]


def make(tmp_path, sheets, manifest=None):
    """sheets: list of (name, key_cells, sub_cells, comments, checklist_rows)."""
    graded = [(n, kc, cm) for n, kc, _, cm, _ in sheets]
    checklists = {n: [HEADER] + rows for n, _, _, _, rows in sheets}
    key = build_key(tmp_path / "key.xlsx", graded=graded, checklists=checklists, manifest=manifest)
    sub = build_submission(tmp_path / "sub.xlsx", [(n, sc) for n, _, sc, _, _ in sheets])
    return key, sub


def simple(tmp_path, rows=None, comments=None, sub_cells=None, key_cells=None):
    key_cells = key_cells or {"A1": 1, "A2": 2, "A3": 3}
    sub_cells = sub_cells or {"A1": 1, "A2": 99, "A3": 3}
    comments = comments or {"A1": ann(), "A2": ann(), "A3": ann()}
    rows = rows or [row("A1"), row("A2"), row("A3")]
    return make(tmp_path, [("Sheet1", key_cells, sub_cells, comments, rows)])


def ok(res):
    assert res.returncode == 0, res
    return res


def norm(s):
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------- HTML parsing


class Doc(HTMLParser):
    """Collects tables/rows/cells and the document-order sequence of blocks."""

    VOID = {"meta", "br", "hr", "img", "link", "input", "col", "wbr", "base", "source"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []  # list of (tag, attrs)
        self.blocks = []  # ("table", Table) | ("subtotal"/"total"/"threshold", text)
        self.tables = []
        self.metas = []
        self.cur_table = None
        self.cur_row = None
        self.cur_cell = None
        self.hidden_depth = 0
        self.hint = None
        self.capture = []  # list of [cls, tag, depth, textparts]

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            self.metas.append(a)
        if tag in self.VOID:
            return
        self.stack.append((tag, a))
        classes = (a.get("class") or "").split()
        style = (a.get("style") or "").replace(" ", "").lower()
        if tag == "table":
            self.cur_table = []
            self.tables.append(self.cur_table)
            self.blocks.append(("table", self.cur_table))
        elif tag == "tr" and self.cur_table is not None:
            self.cur_row = {"classes": classes, "cells": []}
            self.cur_table.append(self.cur_row)
        elif tag in ("td", "th") and self.cur_row is not None:
            self.cur_cell = {"tag": tag, "text": [], "hints": []}
            self.cur_row["cells"].append(self.cur_cell)
        if tag == "span" and "hint" in classes:
            self.hint = {"style": style, "text": [], "depth": len(self.stack)}
            if self.cur_cell is not None:
                self.cur_cell["hints"].append(self.hint)
        if "display:none" in style:
            self.hidden_depth += 1
            self._mark_hidden = True
        for cls in ("subtotal", "total", "threshold"):
            if cls in classes:
                self.capture.append([cls, tag, len(self.stack), []])

    def handle_endtag(self, tag):
        if tag in self.VOID or not self.stack:
            return
        # pop to the matching tag
        while self.stack:
            t, a = self.stack.pop()
            depth = len(self.stack) + 1
            style = (a.get("style") or "").replace(" ", "").lower()
            if "display:none" in style:
                self.hidden_depth -= 1
            if self.hint is not None and self.hint["depth"] == depth:
                self.hint["text"] = norm("".join(self.hint["text"]))
                self.hint = None
            for cap in list(self.capture):
                if cap[2] == depth:
                    self.capture.remove(cap)
                    self.blocks.append((cap[0], norm("".join(cap[3]))))
            if t in ("td", "th") and self.cur_cell is not None:
                self.cur_cell["text"] = norm("".join(self.cur_cell["text"]))
                self.cur_cell = None
            elif t == "tr":
                self.cur_row = None
            elif t == "table":
                self.cur_table = None
            if t == tag:
                break

    def handle_data(self, data):
        if self.hint is not None:
            self.hint["text"].append(data)
        if self.hidden_depth == 0:
            if self.cur_cell is not None:
                self.cur_cell["text"].append(data)
            for cap in self.capture:
                cap[3].append(data)


def parse(path):
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    assert text.lstrip("\ufeff").lstrip().lower().startswith("<!doctype html>")
    d = Doc()
    d.feed(text)
    d.close()
    d.raw = text
    return d


def data_rows(table):
    """Rows made of <td> cells (excludes header rows and feedback rows)."""
    return [r for r in table if r["cells"] and all(c["tag"] == "td" for c in r["cells"])
            and "feedback" not in r["classes"]]


def texts(r):
    return [c["text"] for c in r["cells"]]


def header(table):
    first = table[0]
    assert first["cells"] and all(c["tag"] == "th" for c in first["cells"]), first
    return first


def structure(doc):
    """Simplified block sequence: tables as lists of row-text-lists."""
    out = []
    for kind, val in doc.blocks:
        if kind == "table":
            out.append(("table", [texts(r) for r in data_rows(val)]))
        else:
            out.append((kind, val))
    return out


def run_html(tmp_path, key, sub, *extra, name="report.html"):
    html = tmp_path / name
    res = ok(run_cli(key, sub, "--html-file", html, *extra))
    assert html.exists()
    return res, parse(html)


# ================================================================ normal mode


def test_basic_document_structure(tmp_path):
    key, sub = simple(tmp_path)
    res, doc = run_html(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 10 / 15\n"
    assert any((m.get("charset") or "").lower() == "utf-8"
               or "utf-8" in (m.get("content") or "").lower() for m in doc.metas)
    assert len(doc.tables) == 1
    assert len(header(doc.tables[0])["cells"]) == 5
    assert structure(doc) == [
        ("table", [
            ["A1", "A1", "CORRECT", "5", "5"],
            ["A2", "A2", "INCORRECT", "0", "5"],
            ["A3", "A3", "CORRECT", "5", "5"],
        ]),
        ("subtotal", "Sheet 'Sheet1': 10 / 15"),
        ("total", "Total: 10 / 15"),
    ]


def test_subtotal_and_total_are_p_elements(tmp_path):
    key, sub = simple(tmp_path)
    _, doc = run_html(tmp_path, key, sub)
    assert re.search(r"<p[^>]*class=\"subtotal\"[^>]*>\s*Sheet 'Sheet1': 10 / 15\s*</p>", doc.raw)
    assert re.search(r"<p[^>]*class=\"total\"[^>]*>\s*Total: 10 / 15\s*</p>", doc.raw)


def test_sheets_in_manifest_order_and_rows_in_checklist_order(tmp_path):
    key, sub = make(
        tmp_path,
        [
            ("Alpha", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0}, {"A1": ann(), "A2": ann(points=3)},
             [row("A2"), row("A1")]),
            ("Beta", {"B1": 2}, {"B1": 2}, {"B1": ann(points=4)}, [row("B1")]),
        ],
        manifest=[["name"], ["Beta"], ["Alpha"]],
    )
    _, doc = run_html(tmp_path, key, sub)
    assert structure(doc) == [
        ("table", [["B1", "B1", "CORRECT", "4", "4"]]),
        ("subtotal", "Sheet 'Beta': 4 / 4"),
        ("table", [["A2", "A2", "INCORRECT", "0", "3"], ["A1", "A1", "CORRECT", "5", "5"]]),
        ("subtotal", "Sheet 'Alpha': 5 / 8"),
        ("total", "Total: 9 / 12"),
    ]


def test_manual_rules_have_no_rows(tmp_path):
    key, sub = simple(tmp_path, rows=[row("A1"), row("A2", flags="M"), row("A3")])
    _, doc = run_html(tmp_path, key, sub)
    assert structure(doc) == [
        ("table", [["A1", "A1", "CORRECT", "5", "5"], ["A3", "A3", "CORRECT", "5", "5"]]),
        ("subtotal", "Sheet 'Sheet1': 10 / 10"),
        ("total", "Total: 10 / 10"),
    ]


def test_skipped_after_fatal_and_prereq_outcomes(tmp_path):
    comments = {
        "A1": ann(),
        "A2": ann(),
        "A3": 'rule:\n  kind: literal\n  points: 5\n  depends: ["A2"]\n',
        "A4": ann(),
    }
    key, sub = simple(
        tmp_path,
        rows=[row("A1"), row("A2"), row("A3", flags="F"), row("A4")],
        comments=comments,
        key_cells={"A1": 1, "A2": 2, "A3": 3, "A4": 4},
        sub_cells={"A1": 1, "A2": 99, "A3": 3, "A4": 4},
    )
    _, doc = run_html(tmp_path, key, sub)
    assert structure(doc) == [
        ("table", [
            ["A1", "A1", "CORRECT", "5", "5"],
            ["A2", "A2", "INCORRECT", "0", "5"],
            ["A3", "A3", "PREREQ", "0", "5"],
            ["A4", "A4", "SKIPPED", "0", "5"],
        ]),
        ("subtotal", "Sheet 'Sheet1': 5 / 20"),
        ("total", "Total: 5 / 20"),
    ]


def test_decimal_number_rendering(tmp_path):
    comments = {"A1": ann(points=2.5), "A2": ann(points=1.25), "A3": ann(points=0.1)}
    key, sub = simple(tmp_path, comments=comments)
    res, doc = run_html(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 2.6 / 3.85\n"
    assert structure(doc) == [
        ("table", [
            ["A1", "A1", "CORRECT", "2.5", "2.5"],
            ["A2", "A2", "INCORRECT", "0", "1.25"],
            ["A3", "A3", "CORRECT", "0.1", "0.1"],
        ]),
        ("subtotal", "Sheet 'Sheet1': 2.6 / 3.85"),
        ("total", "Total: 2.6 / 3.85"),
    ]


def test_feedback_row_follows_failing_rule(tmp_path):
    comments = {
        "A1": ann(fail_template="never shown"),
        "A2": ann(fail_template="Expected $expected but got $actual"),
        "A3": ann(),
    }
    key, sub = simple(tmp_path, comments=comments)
    _, doc = run_html(tmp_path, key, sub)
    table = doc.tables[0]
    rows = [r for r in table if r["cells"] and r["cells"][0]["tag"] == "td"]
    idx = [i for i, r in enumerate(rows) if texts(r)[:1] == ["A2"]][0]
    fb = rows[idx + 1]
    assert "feedback" in fb["classes"]
    assert "Expected 2 but got 99" in " ".join(texts(fb))
    feedback_rows = [r for r in table if "feedback" in r["classes"]]
    assert len(feedback_rows) == 1
    assert "never shown" not in doc.raw


def test_no_feedback_row_without_template(tmp_path):
    key, sub = simple(tmp_path)
    _, doc = run_html(tmp_path, key, sub)
    assert not any("feedback" in r["classes"] for t in doc.tables for r in t)


# ================================================================ concealed


def test_concealed_hint_in_html(tmp_path):
    key, sub = simple(tmp_path, rows=[row("A1", flags="C"), row("A2", flags="C"), row("A3")])
    _, doc = run_html(tmp_path, key, sub)
    rows = data_rows(doc.tables[0])
    for r, ref in ((rows[0], "A1"), (rows[1], "A2")):
        cell = r["cells"][1]
        assert cell["text"] == "[concealed]"
        assert len(cell["hints"]) == 1
        assert cell["hints"][0]["text"] == ref
        assert "display:none" in cell["hints"][0]["style"]
    assert rows[2]["cells"][1]["text"] == "A3"
    assert rows[2]["cells"][1]["hints"] == []
    assert [texts(r)[2:] for r in rows] == [["CORRECT", "5", "5"], ["INCORRECT", "0", "5"],
                                           ["CORRECT", "5", "5"]]


def test_concealed_hint_span_markup(tmp_path):
    key, sub = simple(tmp_path, rows=[row("A1"), row("A2", flags="C"), row("A3")])
    _, doc = run_html(tmp_path, key, sub)
    m = re.search(r"<span([^>]*)>\s*A2\s*</span>", doc.raw)
    assert m, doc.raw
    attrs = m.group(1)
    assert re.search(r"class=\"hint\"", attrs)
    assert re.search(r"style=\"display:\s*none;?\"", attrs)


def test_text_outputs_have_no_hint(tmp_path):
    key, sub = simple(tmp_path, rows=[row("A1", flags="C"), row("A2", flags="C"), row("A3")])
    plain_report = tmp_path / "plain.txt"
    plain = ok(run_cli(key, sub, "--detailed", "--report-file", plain_report))
    report = tmp_path / "report.txt"
    res, doc = run_html(tmp_path, key, sub, "--detailed", "--report-file", report)
    assert res.stdout == plain.stdout
    assert report.read_text(encoding="utf-8") == plain_report.read_text(encoding="utf-8")
    assert "[concealed]" in res.stdout
    assert "hint" not in res.stdout
    assert "display:none" not in report.read_text(encoding="utf-8")


def test_concealed_fatal_combo(tmp_path):
    for i, flag in enumerate(("CF", "FC")):
        d = tmp_path / str(i)
        d.mkdir()
        key, sub = simple(d, rows=[row("A2", flags=flag), row("A1"), row("A3")])
        _, doc = run_html(d, key, sub)
        rows = data_rows(doc.tables[0])
        assert [texts(r) for r in rows] == [
            ["A2", "[concealed]", "INCORRECT", "0", "5"],
            ["A1", "A1", "SKIPPED", "0", "5"],
            ["A3", "A3", "SKIPPED", "0", "5"],
        ]
        assert [h["text"] for h in rows[0]["cells"][1]["hints"]] == ["A2"]
        assert ("subtotal", "Sheet 'Sheet1': 0 / 15") in structure(doc)


# ================================================================ threshold


def threshold_case(tmp_path, message=True):
    header_row = ["name", "min-score"] + (["threshold-message"] if message else [])
    first = ["Sheet1", 8] + (["Too low!"] if message else [])
    other = ["Other", None] + ([None] if message else [])
    return make(
        tmp_path,
        [
            ("Sheet1", {"A1": 1, "A2": 2}, {"A1": 1, "A2": 99}, {"A1": ann(), "A2": ann()},
             [row("A1"), row("A2")]),
            ("Other", {"B1": 1}, {"B1": 1}, {"B1": ann()}, [row("B1")]),
        ],
        manifest=[header_row, first, other],
    )


def test_threshold_replaces_table_with_message(tmp_path):
    key, sub = threshold_case(tmp_path)
    res, doc = run_html(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 5 / 15\n"
    assert structure(doc) == [
        ("threshold", "Too low!"),
        ("subtotal", "Sheet 'Sheet1': 0 / 10"),
        ("table", [["B1", "B1", "CORRECT", "5", "5"]]),
        ("subtotal", "Sheet 'Other': 5 / 5"),
        ("total", "Total: 5 / 15"),
    ]
    assert len(doc.tables) == 1


def test_threshold_default_message(tmp_path):
    key, sub = threshold_case(tmp_path, message=False)
    _, doc = run_html(tmp_path, key, sub)
    assert structure(doc)[:2] == [
        ("threshold", "Minimum score not met."),
        ("subtotal", "Sheet 'Sheet1': 0 / 10"),
    ]


def test_threshold_check_mode(tmp_path):
    key, sub = threshold_case(tmp_path)
    res, doc = run_html(tmp_path, key, sub, "-C")
    assert res.stdout == "Total: 1 / 3 passed\n"
    s = structure(doc)
    assert s[:2] == [("threshold", "Too low!"), ("subtotal", "Sheet1: 0 / 2 passed")]
    assert s[3:] == [("subtotal", "Other: 1 / 1 passed"), ("total", "Total: 1 / 3 passed")]
    assert len(doc.tables) == 1


# ================================================================ check mode


def test_check_mode_table(tmp_path):
    rows = [
        row("A1", message="never shown"),
        row("A2", name="second", message="bad: want $expected got $actual"),
        row("A3", flags="C", name="third"),
    ]
    key, sub = simple(tmp_path, rows=rows)
    res, doc = run_html(tmp_path, key, sub, "--check-mode")
    assert res.stdout == "Total: 2 / 3 passed\n"
    assert len(header(doc.tables[0])["cells"]) == 5
    s = structure(doc)
    assert s[1:] == [("subtotal", "Sheet1: 2 / 3 passed"), ("total", "Total: 2 / 3 passed")]
    table_rows = s[0][1]
    assert [r[:4] for r in table_rows] == [
        ["A1", "A1", "Sheet1.A1", "PASS"],
        ["A2", "A2", "second", "FAIL"],
        ["A3", "[concealed]", "third", "PASS"],
    ]
    assert all(len(r) == 5 for r in table_rows)
    assert table_rows[0][4] == ""
    assert table_rows[1][4] == "bad: want 2 got 99"
    assert table_rows[2][4] == ""
    hints = data_rows(doc.tables[0])[2]["cells"][1]["hints"]
    assert [h["text"] for h in hints] == ["A3"]
    assert "never shown" not in doc.raw


def test_check_mode_expected_fail_inverts(tmp_path):
    key, sub = simple(tmp_path, rows=[row("A1", outcome="fail"), row("A2", outcome="fail"), row("A3")])
    _, doc = run_html(tmp_path, key, sub, "-C")
    s = structure(doc)
    assert [r[3] for r in s[0][1]] == ["FAIL", "PASS", "PASS"]
    assert s[-1] == ("total", "Total: 2 / 3 passed")


def test_check_mode_scenario_rows(tmp_path):
    comment = ann("scenario") + (
        "scenarios:\n"
        "  small:\n    input: {A1: 2, B1: 3}\n    output: 5\n"
        "  wrong:\n    input: {A1: 1, B1: 1}\n    output: 7\n"
    )
    key, sub = make(tmp_path, [(
        "Sheet1",
        {"A1": 1, "B1": 2, "C1": Formula("A1+B1", 3), "D1": 4},
        {"A1": 1, "B1": 2, "C1": Formula("A1+B1", 3), "D1": 4},
        {"C1": comment, "D1": ann()},
        [row("D1"), row("C1", name="adder"), ],
    )])
    _, doc = run_html(tmp_path, key, sub, "-C")
    s = structure(doc)
    assert [r[:4] for r in s[0][1]] == [
        ["D1", "D1", "Sheet1.D1", "PASS"],
        ["C1", "C1", "adder.small", "PASS"],
        ["C1", "C1", "adder.wrong", "FAIL"],
    ]
    assert s[1:] == [("subtotal", "Sheet1: 2 / 3 passed"), ("total", "Total: 2 / 3 passed")]


def test_check_mode_scenario_default_name(tmp_path):
    comment = ann("scenario") + "scenarios:\n  a:\n    input: {A1: 2, B1: 3}\n    output: 5\n"
    key, sub = make(tmp_path, [(
        "Sheet1", {"A1": 1, "B1": 2, "C1": Formula("A1+B1", 3)},
        {"A1": 1, "B1": 2, "C1": Formula("A1+B1", 3)}, {"C1": comment}, [row("C1")],
    )])
    _, doc = run_html(tmp_path, key, sub, "-C")
    assert [r[2:4] for r in structure(doc)[0][1]] == [["Sheet1.C1.a", "PASS"]]


# ================================================================ combination / files


def test_combined_outputs_unchanged(tmp_path):
    key, sub = simple(tmp_path)
    r1, s1 = tmp_path / "r1.txt", tmp_path / "s1.txt"
    base = ok(run_cli(key, sub, "--detailed", "--report-file", r1, "--score-file", s1))
    r2, s2 = tmp_path / "r2.txt", tmp_path / "s2.txt"
    res, doc = run_html(tmp_path, key, sub, "--detailed", "--report-file", r2, "--score-file", s2)
    assert res.stdout == base.stdout
    assert r2.read_text(encoding="utf-8") == r1.read_text(encoding="utf-8")
    assert s2.read_text(encoding="utf-8") == s1.read_text(encoding="utf-8")
    assert structure(doc)[-1] == ("total", "Total: 10 / 15")


def test_check_mode_combined_outputs(tmp_path):
    key, sub = simple(tmp_path)
    score = tmp_path / "score.txt"
    res, doc = run_html(tmp_path, key, sub, "-C", "--score-file", score)
    assert res.stdout == "Total: 2 / 3 passed\n"
    assert score.read_text(encoding="utf-8").strip() == "2"
    assert structure(doc)[-1] == ("total", "Total: 2 / 3 passed")


def test_html_deterministic(tmp_path):
    key, sub = simple(tmp_path, rows=[row("A1", flags="C"), row("A2"), row("A3")])
    a, b = tmp_path / "a.html", tmp_path / "b.html"
    ok(run_cli(key, sub, "--html-file", a))
    ok(run_cli(key, sub, "--html-file", b))
    assert a.read_bytes() == b.read_bytes()


def test_html_escapes_special_characters(tmp_path):
    key, sub = simple(tmp_path, rows=[row("A1", name="a<b> & c"), row("A2"), row("A3")])
    _, doc = run_html(tmp_path, key, sub, "-C")
    assert structure(doc)[0][1][0][2] == "a<b> & c"


def test_html_write_failure(tmp_path):
    key, sub = simple(tmp_path)
    res = run_cli(key, sub, "--html-file", tmp_path / "missing" / "dir" / "r.html")
    assert res.returncode == 1
    assert "Error" in res.stderr


def test_html_failure_after_report_and_score_written(tmp_path):
    key, sub = simple(tmp_path)
    report, score = tmp_path / "report.txt", tmp_path / "score.txt"
    res = run_cli(key, sub, "--report-file", report, "--score-file", score,
                  "--html-file", tmp_path / "missing" / "r.html")
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert report.exists()
    assert score.read_text(encoding="utf-8").strip() == "10"


def test_report_failure_prevents_html(tmp_path):
    key, sub = simple(tmp_path)
    html = tmp_path / "r.html"
    res = run_cli(key, sub, "--report-file", tmp_path / "missing" / "report.txt", "--html-file", html)
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert not html.exists()


def test_score_failure_prevents_html(tmp_path):
    key, sub = simple(tmp_path)
    html = tmp_path / "r.html"
    res = run_cli(key, sub, "--score-file", tmp_path / "missing" / "score.txt", "--html-file", html)
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert not html.exists()
