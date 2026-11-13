"""Acceptance tests: standalone HTML report (--html-file)."""
import os
import sys
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_sheeteval import run  # noqa: E402
from test_check_mode import ann, build, one, nonblank  # noqa: E402
from xlsxbuild import Formula  # noqa: E402


def norm(text):
    return " ".join(text.split())


class Cell:
    def __init__(self, tag):
        self.tag = tag
        self.text = ""          # visible text (excluding hint spans)
        self.hints = []         # (text, attrs) of class="hint" spans
        self.all_text = ""


class Row:
    def __init__(self, attrs):
        self.attrs = attrs
        self.cells = []

    @property
    def classes(self):
        return (self.attrs.get("class") or "").split()

    @property
    def is_feedback(self):
        return "feedback" in self.classes

    @property
    def is_header(self):
        return bool(self.cells) and all(c.tag == "th" for c in self.cells)

    def texts(self):
        return [norm(c.text) for c in self.cells]


class ReportParser(HTMLParser):
    """Collects a flat sequence of blocks: ("table", [Row]), ("subtotal"|"total"|"threshold", text)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self.table = None
        self.row = None
        self.cell = None
        self.hint_depth = 0
        self.hint_buf = None
        self.hint_attrs = None
        self.classed = []  # stack of [tag, cls, buf, depth]
        self.all_hints = []

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        cls = a.get("class", "").split()
        if tag == "table":
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = Row(a)
            self.table.append(self.row)
        elif tag in ("td", "th") and self.row is not None:
            self.cell = Cell(tag)
            self.row.cells.append(self.cell)
        if self.hint_depth:
            self.hint_depth += 1
        elif "hint" in cls:
            self.hint_depth = 1
            self.hint_buf = ""
            self.hint_attrs = (tag, a)
        for entry in self.classed:
            entry[3] += 1
        for name in ("subtotal", "total", "threshold"):
            if name in cls:
                self.classed.append([tag, name, "", 1])
                break

    def handle_endtag(self, tag):
        if self.hint_depth:
            self.hint_depth -= 1
            if self.hint_depth == 0:
                rec = (self.hint_buf, self.hint_attrs[0], self.hint_attrs[1])
                self.all_hints.append(rec)
                if self.cell is not None:
                    self.cell.hints.append(rec)
        for entry in list(self.classed):
            entry[3] -= 1
        while self.classed and self.classed[-1][3] <= 0:
            _, name, buf, _ = self.classed.pop()
            self.blocks.append((name, norm(buf)))
        if tag in ("td", "th"):
            self.cell = None
        elif tag == "tr":
            self.row = None
        elif tag == "table" and self.table is not None:
            self.blocks.append(("table", self.table))
            self.table = None

    def handle_data(self, data):
        if self.hint_depth:
            self.hint_buf += data
        elif self.cell is not None:
            self.cell.text += data
        if self.cell is not None:
            self.cell.all_text += data
        for entry in self.classed:
            entry[2] += data


def parse(path):
    raw = path.read_text(encoding="utf-8")
    p = ReportParser()
    p.feed(raw)
    p.close()
    return raw, p


def html_run(tmp_path, key, sub, *extra):
    hf = tmp_path / "report.html"
    res = run(key, sub, "--html-file", hf, *extra)
    assert res.returncode == 0, res.stderr
    assert hf.exists()
    raw, p = parse(hf)
    return res, raw, p


def tables(p):
    return [b[1] for b in p.blocks if b[0] == "table"]


def body_rows(table):
    return [r for r in table if not r.is_header]


def rule_rows(table):
    return [r for r in body_rows(table) if not r.is_feedback]


def kinds(p):
    return [b[0] for b in p.blocks]


def texts_of(p, kind):
    return [b[1] for b in p.blocks if b[0] == kind]


# ================================================================ document structure


def test_html_doctype_and_utf8(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann()})
    res, raw, p = html_run(tmp_path, key, sub)
    assert raw.lstrip().lower().startswith("<!doctype html>")
    assert "utf-8" in raw.lower()
    assert "<html" in raw.lower() and "</html>" in raw.lower()


def test_html_stdout_unchanged(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}, {"number": "A2"}],
                   {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0}, {"A1": ann(3), "A2": ann(4)})
    res, raw, p = html_run(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 3 / 7\n"


def test_html_normal_table_rows(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "B2"}, {"number": "A1"}, {"number": "C3"}],
        {"A1": 1, "B2": 2, "C3": 3}, {"A1": 1, "B2": 9, "C3": 3},
        {"A1": ann(3), "B2": ann(4), "C3": ann(2)},
    )
    res, raw, p = html_run(tmp_path, key, sub)
    assert kinds(p) == ["table", "subtotal", "total"]
    t = tables(p)[0]
    assert t[0].is_header
    assert len(t[0].cells) == 5
    assert [r.texts() for r in rule_rows(t)] == [
        ["B2", "B2", "INCORRECT", "0", "4"],
        ["A1", "A1", "CORRECT", "3", "3"],
        ["C3", "C3", "CORRECT", "2", "2"],
    ]
    assert texts_of(p, "subtotal") == ["Budget: 5 / 9"]
    assert texts_of(p, "total") == ["Total: 5 / 9"]


def test_html_subtotal_and_total_are_p_elements(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann()})
    res, raw, p = html_run(tmp_path, key, sub)
    assert '<p class="subtotal">' in raw
    assert '<p class="total">' in raw


def test_html_multiple_sheets_manifest_order(tmp_path):
    key, sub = build(tmp_path, [
        ("Zeta", [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann(2)}),
        ("Alpha", [{"number": "A1"}, {"number": "B1"}], {"A1": 1, "B1": 2}, {"A1": 0, "B1": 2},
         {"A1": ann(1), "B1": ann(5)}),
    ])
    res, raw, p = html_run(tmp_path, key, sub)
    assert kinds(p) == ["table", "subtotal", "table", "subtotal", "total"]
    assert texts_of(p, "subtotal") == ["Zeta: 2 / 2", "Alpha: 5 / 6"]
    assert texts_of(p, "total") == ["Total: 7 / 8"]
    t1, t2 = tables(p)
    assert [r.texts()[2] for r in rule_rows(t1)] == ["CORRECT"]
    assert [r.texts()[2] for r in rule_rows(t2)] == ["INCORRECT", "CORRECT"]


def test_html_numeric_rendering(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}, {"number": "A2"}],
        {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
        {"A1": ann(2.5), "A2": ann(1.256)},
    )
    res, raw, p = html_run(tmp_path, key, sub)
    rows = rule_rows(tables(p)[0])
    assert rows[0].texts()[3:] == ["2.5", "2.5"]
    assert rows[1].texts()[3:] == ["0", "1.26"]
    assert texts_of(p, "subtotal") == ["Budget: 2.5 / 3.76"]
    assert texts_of(p, "total") == ["Total: 2.5 / 3.76"]


def test_html_whole_float_points_render_as_integer(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann("4.0")})
    res, raw, p = html_run(tmp_path, key, sub)
    assert rule_rows(tables(p)[0])[0].texts()[3:] == ["4", "4"]
    assert texts_of(p, "total") == ["Total: 4 / 4"]


def test_html_prereq_and_skipped_outcomes(tmp_path):
    dep = ann(3).replace("  points: 3\n", "  points: 3\n  depends: [\"A1\"]\n")
    key, sub = one(
        tmp_path,
        [{"number": "A1"}, {"number": "A2"}, {"number": "A3", "flags": "F"}, {"number": "A4"}],
        {"A1": 1, "A2": 2, "A3": 3, "A4": 4}, {"A1": 0, "A2": 2, "A3": 0, "A4": 4},
        {"A1": ann(1), "A2": dep, "A3": ann(2), "A4": ann(5)},
    )
    res, raw, p = html_run(tmp_path, key, sub)
    rows = rule_rows(tables(p)[0])
    assert [r.texts()[2:] for r in rows] == [
        ["INCORRECT", "0", "1"],
        ["PREREQ", "0", "3"],
        ["INCORRECT", "0", "2"],
        ["SKIPPED", "0", "5"],
    ]
    assert texts_of(p, "total") == ["Total: 0 / 11"]


def test_html_manual_rule_has_no_row(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1", "flags": "M"}, {"number": "A2"}],
        {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2}, {"A1": ann(1), "A2": ann(3)},
    )
    res, raw, p = html_run(tmp_path, key, sub)
    rows = rule_rows(tables(p)[0])
    assert [r.texts()[0] for r in rows] == ["A2"]
    assert texts_of(p, "total") == ["Total: 3 / 3"]


# ================================================================ feedback rows


def tmpl(template, points=5):
    return ann(points, extra="fail-template: %s\n" % template)


def test_html_feedback_row_follows_failing_rule(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1"}, {"number": "A2"}, {"number": "A3"}],
        {"A1": 10, "A2": 3, "A3": 4}, {"A1": 7, "A2": 3, "A3": 4},
        {"A1": tmpl("'Expected $expected but got $actual'"),
         "A2": tmpl("'Expected $expected but got $actual'"),
         "A3": ann()},
    )
    res, raw, p = html_run(tmp_path, key, sub)
    rows = body_rows(tables(p)[0])
    assert len(rows) == 4
    assert rows[0].texts()[0] == "A1"
    assert rows[1].is_feedback
    assert "Expected 10 but got 7" in norm("".join(c.all_text for c in rows[1].cells))
    assert not rows[2].is_feedback and rows[2].texts()[0] == "A2"
    assert not rows[3].is_feedback and rows[3].texts()[0] == "A3"
    assert '<tr class="feedback">' in raw


def test_html_no_feedback_row_without_template(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}], {"A1": 10}, {"A1": 7}, {"A1": ann()})
    res, raw, p = html_run(tmp_path, key, sub)
    rows = body_rows(tables(p)[0])
    assert len(rows) == 1
    assert not rows[0].is_feedback


def test_html_feedback_is_escaped(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}], {"A1": 10}, {"A1": 7},
                   {"A1": tmpl("'a <b> & c'")})
    res, raw, p = html_run(tmp_path, key, sub)
    rows = body_rows(tables(p)[0])
    assert rows[1].is_feedback
    assert "a <b> & c" in norm("".join(c.all_text for c in rows[1].cells))
    assert "a <b> & c" not in raw


# ================================================================ concealed hints


def test_html_concealed_hint(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "B2", "flags": "C"}, {"number": "A1"}],
        {"A1": 1, "B2": 2}, {"A1": 1, "B2": 2}, {"A1": ann(2), "B2": ann(5)},
    )
    res, raw, p = html_run(tmp_path, key, sub)
    rows = rule_rows(tables(p)[0])
    cell = rows[0].cells[1]
    assert norm(cell.text) == "[concealed]"
    assert len(cell.hints) == 1
    text, tag, attrs = cell.hints[0]
    assert tag == "span"
    assert text.strip() == "B2"
    assert attrs.get("style", "").replace(" ", "").rstrip(";") == "display:none"
    assert rows[0].texts()[2:] == ["CORRECT", "5", "5"]
    # the non-concealed row carries no hint
    assert rows[1].cells[1].hints == []
    assert norm(rows[1].cells[1].text) == "A1"
    assert len(p.all_hints) == 1


def test_html_concealed_hint_not_in_text_outputs(tmp_path):
    key, sub = one(tmp_path, [{"number": "B2", "flags": "C"}], {"B2": 2}, {"B2": 2},
                   {"B2": ann(5)})
    rpt = tmp_path / "report.txt"
    res, raw, p = html_run(tmp_path, key, sub, "--report-file", rpt, "--detailed")
    text = rpt.read_text(encoding="utf-8")
    assert "[concealed]" in text
    assert "hint" not in text and "display" not in text
    assert "[concealed]" in res.stdout
    assert "hint" not in res.stdout and "<" not in res.stdout
    assert len(p.all_hints) == 1


def test_html_concealed_fatal_combined(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1", "flags": "CF"}, {"number": "A2"}],
        {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2}, {"A1": ann(1), "A2": ann(3)},
    )
    res, raw, p = html_run(tmp_path, key, sub)
    rows = rule_rows(tables(p)[0])
    assert norm(rows[0].cells[1].text) == "[concealed]"
    assert [h[0].strip() for h in rows[0].cells[1].hints] == ["A1"]
    assert rows[0].texts()[2:] == ["INCORRECT", "0", "1"]
    assert rows[1].texts()[1:] == ["A2", "SKIPPED", "0", "3"]
    assert texts_of(p, "total") == ["Total: 0 / 4"]


def test_html_concealed_fc_lowercase(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "A1", "flags": "fc"}, {"number": "A2"}],
        {"A1": 1, "A2": 2}, {"A1": 0, "A2": 2}, {"A1": ann(1), "A2": ann(3)},
    )
    res, raw, p = html_run(tmp_path, key, sub)
    rows = rule_rows(tables(p)[0])
    assert [h[0].strip() for h in rows[0].cells[1].hints] == ["A1"]
    assert rows[1].texts()[2] == "SKIPPED"


# ================================================================ thresholds


def threshold_manifest(rows):
    cells = {"A1": "name", "B1": "min-score", "C1": "threshold-message"}
    for i, (name, mn, msg) in enumerate(rows, start=2):
        cells["A%d" % i] = name
        if mn is not None:
            cells["B%d" % i] = mn
        if msg is not None:
            cells["C%d" % i] = msg
    return cells


def test_html_threshold_replaces_table(tmp_path):
    manifest = threshold_manifest([("Budget", 5, "Please revisit the budget."), ("Extra", None, None)])
    key, sub = build(tmp_path, [
        ("Budget", [{"number": "A1"}, {"number": "A2"}], {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
         {"A1": ann(3), "A2": ann(4)}),
        ("Extra", [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann(2)}),
    ], manifest=manifest)
    res, raw, p = html_run(tmp_path, key, sub)
    assert kinds(p) == ["threshold", "subtotal", "table", "subtotal", "total"]
    assert texts_of(p, "threshold") == ["Please revisit the budget."]
    assert texts_of(p, "subtotal") == ["Budget: 0 / 7", "Extra: 2 / 2"]
    assert texts_of(p, "total") == ["Total: 2 / 9"]
    assert res.stdout == "Assignment Score: 2 / 9\n"


def test_html_threshold_default_message(tmp_path):
    manifest = threshold_manifest([("Budget", 5, None)])
    key, sub = build(tmp_path, [
        ("Budget", [{"number": "A1"}], {"A1": 1}, {"A1": 0}, {"A1": ann(3)}),
    ], manifest=manifest)
    res, raw, p = html_run(tmp_path, key, sub)
    assert kinds(p) == ["threshold", "subtotal", "total"]
    assert texts_of(p, "threshold") == ["Minimum score not met."]
    assert texts_of(p, "subtotal") == ["Budget: 0 / 3"]


def test_html_threshold_met_shows_table(tmp_path):
    manifest = threshold_manifest([("Budget", 3, "Too low")])
    key, sub = build(tmp_path, [
        ("Budget", [{"number": "A1"}, {"number": "A2"}], {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
         {"A1": ann(3), "A2": ann(4)}),
    ], manifest=manifest)
    res, raw, p = html_run(tmp_path, key, sub)
    assert kinds(p) == ["table", "subtotal", "total"]
    assert texts_of(p, "subtotal") == ["Budget: 3 / 7"]
    assert "Too low" not in raw


# ================================================================ check mode


def test_html_check_mode_table(tmp_path):
    key, sub = one(
        tmp_path,
        [{"number": "A1", "check-name": "income"}, {"number": "B2"}, {"number": "A3", "check-name": "  "}],
        {"A1": 1, "B2": 2, "A3": 3}, {"A1": 1, "B2": 9, "A3": 3},
        {"A1": ann(), "B2": ann(), "A3": ann()},
    )
    res, raw, p = html_run(tmp_path, key, sub, "--check-mode")
    assert res.stdout == "Total: 2 / 3 passed\n"
    assert kinds(p) == ["table", "subtotal", "total"]
    t = tables(p)[0]
    assert t[0].is_header and len(t[0].cells) == 5
    rows = body_rows(t)
    assert [r.texts()[:4] for r in rows] == [
        ["A1", "A1", "income", "PASS"],
        ["B2", "B2", "Budget.B2", "FAIL"],
        ["A3", "A3", "Budget.A3", "PASS"],
    ]
    assert texts_of(p, "subtotal") == ["Budget: 2 / 3 passed"]
    assert texts_of(p, "total") == ["Total: 2 / 3 passed"]


def test_html_check_mode_fail_message(tmp_path):
    key, sub = one(
        tmp_path,
        [{"number": "A1", "fail-message": "Income is wrong"},
         {"number": "A2", "fail-message": "Should not show"},
         {"number": "A3", "fail-message": "Got $actual not $expected"}],
        {"A1": 1, "A2": 2, "A3": 3}, {"A1": 0, "A2": 2, "A3": 8},
        {"A1": ann(), "A2": ann(), "A3": ann()},
    )
    res, raw, p = html_run(tmp_path, key, sub, "--check-mode")
    rows = body_rows(tables(p)[0])
    assert [r.texts()[3:] for r in rows] == [
        ["FAIL", "Income is wrong"],
        ["PASS", ""],
        ["FAIL", "Got 8 not 3"],
    ]
    assert "Should not show" not in raw


def test_html_check_mode_scenario_rows(tmp_path):
    scen = """\
scenarios:
  small:
    input: {A1: 2, B1: 3}
    output: 5
  big:
    input: {A1: 10, B1: 20}
    output: 30
"""
    key, sub = one(
        tmp_path, [{"number": "C1", "check-name": "sum"}, {"number": "D1"}],
        {"A1": 1, "B1": 1, "C1": Formula("A1+B1", 2), "D1": 4},
        {"A1": 1, "B1": 1, "C1": Formula("A1+B1+IF(A1=2,1,0)", 2), "D1": 4},
        {"C1": ann(4, kind="scenario", extra=scen), "D1": ann()},
    )
    res, raw, p = html_run(tmp_path, key, sub, "--check-mode")
    rows = body_rows(tables(p)[0])
    assert [r.texts()[2:4] for r in rows] == [
        ["sum.small", "FAIL"],
        ["sum.big", "PASS"],
        ["Budget.D1", "PASS"],
    ]
    assert texts_of(p, "subtotal") == ["Budget: 2 / 3 passed"]
    assert texts_of(p, "total") == ["Total: 2 / 3 passed"]


def test_html_check_mode_scenario_default_name(tmp_path):
    scen = """\
scenarios:
  small:
    input: {A1: 2, B1: 3}
    output: 5
"""
    key, sub = one(
        tmp_path, [{"number": "C1"}],
        {"A1": 1, "B1": 1, "C1": Formula("A1+B1", 2)},
        {"A1": 1, "B1": 1, "C1": Formula("A1+B1", 2)},
        {"C1": ann(4, kind="scenario", extra=scen)},
    )
    res, raw, p = html_run(tmp_path, key, sub, "--check-mode")
    rows = body_rows(tables(p)[0])
    assert [r.texts()[2:4] for r in rows] == [["Budget.C1.small", "PASS"]]


def test_html_check_mode_concealed_hint(tmp_path):
    key, sub = one(
        tmp_path, [{"number": "B3", "flags": "C"}], {"B3": 2}, {"B3": 2}, {"B3": ann()},
    )
    res, raw, p = html_run(tmp_path, key, sub, "--check-mode")
    row = body_rows(tables(p)[0])[0]
    assert norm(row.cells[1].text) == "[concealed]"
    assert [h[0].strip() for h in row.cells[1].hints] == ["B3"]
    assert row.texts()[2:4] == ["Budget.B3", "PASS"]


def test_html_check_mode_threshold(tmp_path):
    manifest = threshold_manifest([("Budget", 4, "Too low."), ("Extra", None, None)])
    key, sub = build(tmp_path, [
        ("Budget", [{"number": "A1"}, {"number": "A2"}], {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
         {"A1": ann(1), "A2": ann(5)}),
        ("Extra", [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann(1)}),
    ], manifest=manifest)
    res, raw, p = html_run(tmp_path, key, sub, "--check-mode")
    assert kinds(p) == ["threshold", "subtotal", "table", "subtotal", "total"]
    assert texts_of(p, "threshold") == ["Too low."]
    assert texts_of(p, "subtotal") == ["Budget: 0 / 2 passed", "Extra: 1 / 1 passed"]
    assert texts_of(p, "total") == ["Total: 1 / 3 passed"]


# ================================================================ combination & errors


def test_html_combined_with_report_and_score(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}, {"number": "A2"}],
                   {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0}, {"A1": ann(3), "A2": ann(4)})
    rpt = tmp_path / "report.txt"
    sf = tmp_path / "score.txt"
    res, raw, p = html_run(tmp_path, key, sub, "--report-file", rpt, "--score-file", sf, "--detailed")
    assert sf.read_text(encoding="utf-8").strip() == "3"
    lines = nonblank(rpt.read_text(encoding="utf-8"))
    assert lines[-1] == "Total: 3 / 7"
    assert nonblank(res.stdout)[-1] == "Assignment Score: 3 / 7"
    assert texts_of(p, "total") == ["Total: 3 / 7"]


def test_html_deterministic_across_runs(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1", "flags": "C"}, {"number": "A2"}],
                   {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
                   {"A1": ann(3), "A2": tmpl("'got $actual'")})
    h1 = tmp_path / "a.html"
    h2 = tmp_path / "b.html"
    r1 = run(key, sub, "--html-file", h1)
    r2 = run(key, sub, "--html-file", h2)
    assert r1.returncode == 0 and r2.returncode == 0
    assert h1.read_bytes() == h2.read_bytes()


def test_html_write_failure_invalid_path(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann()})
    bad = tmp_path / "no_such_dir" / "r.html"
    res = run(key, sub, "--html-file", bad)
    assert res.returncode == 1
    assert "Error" in res.stderr


def test_html_write_failure_path_is_directory(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann()})
    d = tmp_path / "adir"
    d.mkdir()
    res = run(key, sub, "--html-file", d)
    assert res.returncode == 1
    assert "Error" in res.stderr


def test_report_write_failure_precedes_html(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann()})
    hf = tmp_path / "r.html"
    res = run(key, sub, "--report-file", tmp_path / "missing" / "r.txt", "--html-file", hf)
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert not hf.exists()


def test_score_write_failure_precedes_html(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann()})
    hf = tmp_path / "r.html"
    rpt = tmp_path / "r.txt"
    res = run(key, sub, "--report-file", rpt, "--score-file", tmp_path / "missing" / "s.txt",
              "--html-file", hf)
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert rpt.exists()
    assert not hf.exists()


def test_html_failure_after_report_and_score_written(tmp_path):
    key, sub = one(tmp_path, [{"number": "A1"}], {"A1": 1}, {"A1": 1}, {"A1": ann()})
    rpt = tmp_path / "r.txt"
    sf = tmp_path / "s.txt"
    res = run(key, sub, "--report-file", rpt, "--score-file", sf,
              "--html-file", tmp_path / "missing" / "r.html")
    assert res.returncode == 1
    assert "Error" in res.stderr
    assert rpt.exists() and sf.exists()
