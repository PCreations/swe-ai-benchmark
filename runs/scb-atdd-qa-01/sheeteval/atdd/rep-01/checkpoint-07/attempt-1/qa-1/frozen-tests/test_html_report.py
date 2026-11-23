"""Acceptance tests: HTML report output (--html-file)."""
import re
from html.parser import HTMLParser

from xlsx_builder import Formula

COLS = {"flags": "B", "check-name": "C", "expected-outcome": "D",
        "fail-message": "E", "expected-points": "F"}

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
        "param", "source", "track", "wbr"}


# ------------------------------------------------------------------ tiny DOM


class Node:
    def __init__(self, tag, attrs, parent):
        self.tag = tag
        self.attrs = dict(attrs)
        self.parent = parent
        self.children = []

    @property
    def classes(self):
        return (self.attrs.get("class") or "").split()

    def iter(self):
        for c in self.children:
            if isinstance(c, Node):
                yield c
                yield from c.iter()

    def text(self, skip_hints=False):
        out = []
        for c in self.children:
            if isinstance(c, Node):
                if skip_hints and "hint" in c.classes:
                    continue
                out.append(c.text(skip_hints))
            else:
                out.append(c)
        return "".join(out)

    def find_all(self, tag=None, cls=None):
        return [n for n in self.iter()
                if (tag is None or n.tag == tag) and (cls is None or cls in n.classes)]


class DomBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", [], None)
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.cur)
        self.cur.children.append(node)
        if tag not in VOID:
            self.cur = node

    def handle_startendtag(self, tag, attrs):
        self.cur.children.append(Node(tag, attrs, self.cur))

    def handle_endtag(self, tag):
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.children.append(data)


def parse(html):
    b = DomBuilder()
    b.feed(html)
    b.close()
    return b.root


def norm(s):
    return " ".join(s.split())


def blocks(root):
    """Ordered sequence of structural items: tables, subtotal/total/threshold elements."""
    out = []
    for n in root.iter():
        if n.tag == "table":
            out.append(("table", n))
        elif n.tag == "p" and "subtotal" in n.classes:
            out.append(("subtotal", norm(n.text())))
        elif n.tag == "p" and "total" in n.classes:
            out.append(("total", norm(n.text())))
        elif "threshold" in n.classes:
            out.append(("threshold", norm(n.text())))
    return out


def rows(table):
    return table.find_all("tr")


def header(table):
    first = rows(table)[0]
    return [norm(c.text()) for c in first.children if isinstance(c, Node) and c.tag == "th"]


def tds(tr):
    return [c for c in tr.children if isinstance(c, Node) and c.tag == "td"]


def data_rows(table):
    """Visible text of td cells of non-feedback rows (hints excluded)."""
    return [[norm(c.text(skip_hints=True)) for c in tds(tr)]
            for tr in rows(table) if tds(tr) and "feedback" not in tr.classes]


def all_rows(table):
    """(is_feedback, visible-text-cells) for every row with td cells."""
    return [("feedback" in tr.classes, [norm(c.text(skip_hints=True)) for c in tds(tr)])
            for tr in rows(table) if tds(tr)]


def hint_spans(td):
    return [s for s in td.find_all("span", "hint")]


def hidden(span):
    style = (span.attrs.get("style") or "").replace(" ", "").lower()
    return "display:none" in style


# ------------------------------------------------------------------ workbook helpers


def ann(points, kind="literal", mode=None, depends=None, tolerance=None, extra=""):
    text = "rule:\n  kind: %s\n  points: %s\n" % (kind, points)
    if mode is not None:
        text += "  mode: %s\n" % mode
    if tolerance is not None:
        text += "  tolerance: %s\n" % tolerance
    if depends is not None:
        text += "  depends: [%s]\n" % ", ".join('"%s"' % d for d in depends)
    return text + extra


def checklist(rows_):
    cells = {"A1": "number"}
    for name, col in COLS.items():
        cells[col + "1"] = name
    for i, row in enumerate(rows_, start=2):
        coord, opts = (row, {}) if isinstance(row, str) else row
        cells["A%d" % i] = coord
        for name, value in opts.items():
            cells["%s%d" % (COLS[name], i)] = value
    return cells


def make_key(runner, sheets, thresholds=None):
    """sheets: list of (name, key_cells, comments, checklist_rows).
    thresholds: dict sheet -> (min_score, message_or_None)."""
    thresholds = thresholds or {}
    manifest = {"A1": "name", "B1": "min-score", "C1": "threshold-message"}
    for i, (name, _c, _a, _r) in enumerate(sheets, start=2):
        manifest["A%d" % i] = name
        if name in thresholds:
            ms, msg = thresholds[name]
            manifest["B%d" % i] = ms
            if msg is not None:
                manifest["C%d" % i] = msg
    wb = [("EvalManifest", manifest)]
    for name, cells, comments, rws in sheets:
        wb.append((name + "_Checklist", checklist(rws)))
        wb.append((name, cells, comments))
    return runner.make("key.xlsx", wb)


def run_html(runner, tmp_path, key, sub_sheets, *extra, name="report.html"):
    sub = runner.make("sub.xlsx", sub_sheets)
    out = tmp_path / name
    res = runner.run(key, sub, "--html-file", out, *extra)
    assert res.returncode == 0, res.stderr
    raw = out.read_bytes().decode("utf-8")
    return res, raw, parse(raw)


def nonblank(text):
    return [l.rstrip() for l in text.splitlines() if l.strip()]


BASIC = ("Budget", {"B2": 1, "B3": 2}, {"B2": ann(3), "B3": ann(2)}, ["B2", "B3"])


# ------------------------------------------------------------------ document


def test_html_document_doctype_and_utf8(runner, tmp_path):
    key = make_key(runner, [BASIC])
    _res, raw, _root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 2})])
    assert raw.lstrip().lower().startswith("<!doctype html>")
    assert re.search(r"charset\s*=\s*[\"']?utf-8", raw, re.I)
    assert re.search(r"<html[\s>]", raw, re.I)
    assert re.search(r"<body[\s>]", raw, re.I)


def test_html_non_ascii_sheet_name_utf8(runner, tmp_path):
    key = make_key(runner, [("Café", {"B2": 1}, {"B2": ann(2)}, ["B2"])])
    _res, _raw, root = run_html(runner, tmp_path, key, [("Café", {"B2": 1})])
    b = blocks(root)
    assert ("subtotal", "Café: 2 / 2") in b
    assert b[-1] == ("total", "Total: 2 / 2")


# ------------------------------------------------------------------ normal mode


def test_html_basic_table_rows_subtotal_total(runner, tmp_path):
    key = make_key(runner, [BASIC])
    res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 9})])
    assert nonblank(res.stdout) == ["Assignment Score: 3 / 5"]
    b = blocks(root)
    assert [k for k, _ in b] == ["table", "subtotal", "total"]
    table = b[0][1]
    assert len(header(table)) == 5
    assert "cell" in header(table)[1].lower()
    assert data_rows(table) == [
        ["B2", "B2", "CORRECT", "3", "3"],
        ["B3", "B3", "INCORRECT", "0", "2"],
    ]
    assert b[1] == ("subtotal", "Budget: 3 / 5")
    assert b[2] == ("total", "Total: 3 / 5")


def test_html_header_columns_normal_mode(runner, tmp_path):
    key = make_key(runner, [BASIC])
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 2})])
    table = root.find_all("table")[0]
    first = rows(table)[0]
    assert tds(first) == []
    h = [x.lower() for x in header(table)]
    assert "cell" in h[1]
    assert "outcome" in h[2]
    assert "earned" in h[3]
    assert "possible" in h[4]


def test_html_sheets_in_manifest_order_rules_in_checklist_order(runner, tmp_path):
    key = make_key(runner, [
        ("Zeta", {"B2": 1, "B3": 2}, {"B2": ann(1), "B3": ann(4)}, ["B3", "B2"]),
        ("Alpha", {"C5": "x"}, {"C5": ann(2)}, ["C5"]),
    ])
    _res, _raw, root = run_html(runner, tmp_path, key,
                                [("Alpha", {"C5": "x"}), ("Zeta", {"B2": 1, "B3": 0})])
    b = blocks(root)
    assert [k for k, _ in b] == ["table", "subtotal", "table", "subtotal", "total"]
    assert data_rows(b[0][1]) == [
        ["B3", "B3", "INCORRECT", "0", "4"],
        ["B2", "B2", "CORRECT", "1", "1"],
    ]
    assert b[1][1] == "Zeta: 1 / 5"
    assert data_rows(b[2][1]) == [["C5", "C5", "CORRECT", "2", "2"]]
    assert b[3][1] == "Alpha: 2 / 2"
    assert b[4][1] == "Total: 3 / 7"


def test_html_prereq_and_skipped_outcomes(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
                             {"B2": ann(1), "B3": ann(2, depends=["B2"]), "B4": ann(3),
                              "B5": ann(4)},
                             ["B2", "B3", ("B4", {"flags": "F"}), "B5"])])
    _res, _raw, root = run_html(runner, tmp_path, key,
                                [("Budget", {"B2": 0, "B3": 2, "B4": 0, "B5": 4})])
    table = root.find_all("table")[0]
    assert data_rows(table) == [
        ["B2", "B2", "INCORRECT", "0", "1"],
        ["B3", "B3", "PREREQ", "0", "2"],
        ["B4", "B4", "INCORRECT", "0", "3"],
        ["B5", "B5", "SKIPPED", "0", "4"],
    ]
    b = blocks(root)
    assert ("subtotal", "Budget: 0 / 10") in b
    assert b[-1] == ("total", "Total: 0 / 10")


def test_html_manual_rules_have_no_rows(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2, "B4": 3},
                             {"B2": ann(1), "B3": ann(2), "B4": ann(3)},
                             ["B2", ("B3", {"flags": "M"}), "B4"])])
    _res, _raw, root = run_html(runner, tmp_path, key,
                                [("Budget", {"B2": 1, "B3": 2, "B4": 3})])
    table = root.find_all("table")[0]
    assert data_rows(table) == [
        ["B2", "B2", "CORRECT", "1", "1"],
        ["B4", "B4", "CORRECT", "3", "3"],
    ]
    assert blocks(root)[-1] == ("total", "Total: 4 / 4")


def test_html_decimal_number_rendering(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2, "B4": 3},
                             {"B2": ann(1.25), "B3": ann(2.5), "B4": ann(3.0)},
                             ["B2", "B3", "B4"])])
    _res, _raw, root = run_html(runner, tmp_path, key,
                                [("Budget", {"B2": 1, "B3": 0, "B4": 3})])
    table = root.find_all("table")[0]
    assert data_rows(table) == [
        ["B2", "B2", "CORRECT", "1.25", "1.25"],
        ["B3", "B3", "INCORRECT", "0", "2.5"],
        ["B4", "B4", "CORRECT", "3", "3"],
    ]
    b = blocks(root)
    assert ("subtotal", "Budget: 4.25 / 6.75") in b
    assert b[-1] == ("total", "Total: 4.25 / 6.75")


def test_html_penalty_negative_earned(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2},
                             {"B2": ann(3, mode="penalty"), "B3": ann(2)}, ["B2", "B3"])])
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 5, "B3": 2})])
    table = root.find_all("table")[0]
    rws = data_rows(table)
    assert rws[0][:4] == ["B2", "B2", "INCORRECT", "-3"]
    assert rws[1] == ["B3", "B3", "CORRECT", "2", "2"]
    assert blocks(root)[-1] == ("total", "Total: -1 / 2")


# ------------------------------------------------------------------ feedback rows


def test_html_feedback_row_follows_failing_rule(runner, tmp_path):
    extra = 'fail-template: "Expected $expected but got $actual"\n'
    key = make_key(runner, [("Budget", {"B2": 10, "B3": 1},
                             {"B2": ann(2, extra=extra), "B3": ann(1)}, ["B2", "B3"])])
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 7.5, "B3": 1})])
    table = root.find_all("table")[0]
    rs = all_rows(table)
    assert len(rs) == 3
    assert rs[0] == (False, ["B2", "B2", "INCORRECT", "0", "2"])
    assert rs[1][0] is True
    assert "Expected 10 but got 7.5" in " ".join(rs[1][1])
    assert rs[2] == (False, ["B3", "B3", "CORRECT", "1", "1"])


def test_html_no_feedback_row_when_correct(runner, tmp_path):
    extra = 'fail-template: "Expected $expected"\n'
    key = make_key(runner, [("Budget", {"B2": 10, "B3": 1},
                             {"B2": ann(2, extra=extra), "B3": ann(1)}, ["B2", "B3"])])
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 10, "B3": 1})])
    table = root.find_all("table")[0]
    assert table.find_all("tr", "feedback") == []
    assert len(data_rows(table)) == 2


def test_html_feedback_special_characters_escaped(runner, tmp_path):
    extra = "fail-template: 'Use a < b & c > d'\n"
    key = make_key(runner, [("Budget", {"B2": 10}, {"B2": ann(2, extra=extra)}, ["B2"])])
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1})])
    fb = root.find_all("tr", "feedback")
    assert len(fb) == 1
    assert "Use a < b & c > d" in norm(fb[0].text())


# ------------------------------------------------------------------ concealed


def test_html_concealed_hint(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2}, {"B2": ann(1), "B3": ann(2)},
                             ["B2", ("B3", {"flags": "C"})])])
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 0})])
    table = root.find_all("table")[0]
    assert data_rows(table) == [
        ["B2", "B2", "CORRECT", "1", "1"],
        ["B3", "[concealed]", "INCORRECT", "0", "2"],
    ]
    trs = [tr for tr in rows(table) if tds(tr)]
    plain_cell = tds(trs[0])[1]
    assert hint_spans(plain_cell) == []
    cell = tds(trs[1])[1]
    hints = hint_spans(cell)
    assert len(hints) == 1
    assert hidden(hints[0])
    assert norm(hints[0].text()) == "B3"


def test_html_concealed_lowercase_flag_hint(runner, tmp_path):
    key = make_key(runner, [("Budget", {"D7": 4}, {"D7": ann(1)}, [("D7", {"flags": "c"})])])
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"D7": 4})])
    table = root.find_all("table")[0]
    trs = [tr for tr in rows(table) if tds(tr)]
    cell = tds(trs[0])[1]
    assert norm(cell.text(skip_hints=True)) == "[concealed]"
    hints = hint_spans(cell)
    assert len(hints) == 1 and hidden(hints[0]) and norm(hints[0].text()) == "D7"


def test_concealed_hint_absent_from_text_outputs(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": ann(1)}, [("B2", {"flags": "C"})])])
    rep = tmp_path / "report.txt"
    res, _raw, _root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1})],
                                "--report-file", rep, "--detailed")
    text = rep.read_text(encoding="utf-8")
    assert nonblank(text) == [
        "Sheet 'Budget':",
        "  [CORRECT] B2 [concealed]: 1 / 1",
        "Sheet 'Budget': 1 / 1",
        "Total: 1 / 1",
    ]
    assert "  [CORRECT] B2 [concealed]: 1 / 1" in res.stdout.splitlines()
    for out in (text, res.stdout):
        assert "hint" not in out
        assert "display" not in out
        assert "<" not in out


def test_html_cf_fc_hint_and_fatal(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2, "B4": 3},
                             {"B2": ann(1), "B3": ann(2), "B4": ann(3)},
                             [("B2", {"flags": "CF"}), ("B3", {"flags": "fc"}), "B4"])])
    _res, _raw, root = run_html(runner, tmp_path, key,
                                [("Budget", {"B2": 1, "B3": 0, "B4": 3})])
    table = root.find_all("table")[0]
    assert data_rows(table) == [
        ["B2", "[concealed]", "CORRECT", "1", "1"],
        ["B3", "[concealed]", "INCORRECT", "0", "2"],
        ["B4", "B4", "SKIPPED", "0", "3"],
    ]
    trs = [tr for tr in rows(table) if tds(tr)]
    assert [norm(hint_spans(tds(tr)[1])[0].text()) for tr in trs[:2]] == ["B2", "B3"]
    assert hint_spans(tds(trs[2])[1]) == []
    assert blocks(root)[-1] == ("total", "Total: 1 / 6")


# ------------------------------------------------------------------ threshold


def test_html_threshold_replaces_table_with_message(runner, tmp_path):
    key = make_key(runner, [BASIC], thresholds={"Budget": (4, "Please revisit the basics.")})
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 0})])
    assert root.find_all("table") == []
    assert blocks(root) == [
        ("threshold", "Please revisit the basics."),
        ("subtotal", "Sheet 'Budget': 0 / 5"),
        ("total", "Total: 0 / 5"),
    ]


def test_html_threshold_default_message(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": ann(3)}, ["B2"])],
                   thresholds={"Budget": (1, None)})
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 0})])
    assert root.find_all("table") == []
    assert blocks(root) == [
        ("threshold", "Minimum score not met."),
        ("subtotal", "Sheet 'Budget': 0 / 3"),
        ("total", "Total: 0 / 3"),
    ]


def test_html_threshold_only_affects_its_sheet(runner, tmp_path):
    key = make_key(runner, [
        ("First", {"B2": 1}, {"B2": ann(2)}, ["B2"]),
        ("Second", {"B2": 1, "B3": 2}, {"B2": ann(3), "B3": ann(2)}, ["B2", "B3"]),
    ], thresholds={"First": (2, "first msg"), "Second": (5, "second msg")})
    _res, _raw, root = run_html(runner, tmp_path, key,
                                [("First", {"B2": 1}), ("Second", {"B2": 1, "B3": 0})])
    b = blocks(root)
    assert [k for k, _ in b] == ["table", "subtotal", "threshold", "subtotal", "total"]
    assert data_rows(b[0][1]) == [["B2", "B2", "CORRECT", "2", "2"]]
    assert b[1][1] == "First: 2 / 2"
    assert b[2][1] == "second msg"
    assert b[3][1] == "Sheet 'Second': 0 / 5"
    assert b[4][1] == "Total: 2 / 7"


def test_html_threshold_met_keeps_table(runner, tmp_path):
    key = make_key(runner, [BASIC], thresholds={"Budget": (3, "nope")})
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 0})])
    b = blocks(root)
    assert [k for k, _ in b] == ["table", "subtotal", "total"]
    assert root.find_all(cls="threshold") == []
    assert b[1][1] == "Budget: 3 / 5"


# ------------------------------------------------------------------ check mode


def test_html_check_mode_table(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1, "B3": 2}, {"B2": ann(3), "B3": ann(2)},
                             [("B2", {"check-name": "income-total"}),
                              ("B3", {"fail-message": "B3 must equal two"})])])
    res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 9})], "-C")
    assert nonblank(res.stdout) == ["Total: 1 / 2 passed"]
    b = blocks(root)
    assert [k for k, _ in b] == ["table", "subtotal", "total"]
    table = b[0][1]
    assert len(header(table)) == 5
    assert "cell" in header(table)[1].lower()
    assert data_rows(table) == [
        ["B2", "B2", "income-total", "PASS", ""],
        ["B3", "B3", "Budget.B3", "FAIL", "B3 must equal two"],
    ]
    assert b[1][1] == "Budget: 1 / 2 passed"
    assert b[2][1] == "Total: 1 / 2 passed"


def test_html_check_mode_header_columns(runner, tmp_path):
    key = make_key(runner, [BASIC])
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 2})],
                                "--check-mode")
    h = [x.lower() for x in header(root.find_all("table")[0])]
    assert len(h) == 5
    assert "cell" in h[1]
    assert "check" in h[2] or "name" in h[2]
    assert "result" in h[3]
    assert "message" in h[4]


def test_html_check_mode_passing_check_has_no_fail_message(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": ann(3)},
                             [("B2", {"fail-message": "should not show"})])])
    _res, raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1})], "-C")
    assert data_rows(root.find_all("table")[0]) == [["B2", "B2", "Budget.B2", "PASS", ""]]
    assert "should not show" not in raw


def test_html_check_mode_fail_message_placeholders(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 10}, {"B2": ann(3)},
                             [("B2", {"fail-message": "Expected $expected, got $actual"})])])
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 7.5})], "-C")
    assert data_rows(root.find_all("table")[0]) == [
        ["B2", "B2", "Budget.B2", "FAIL", "Expected 10, got 7.5"],
    ]


def test_html_check_mode_multiple_sheets(runner, tmp_path):
    key = make_key(runner, [
        ("Zeta", {"B2": 1, "B3": 2}, {"B2": ann(1), "B3": ann(1)}, ["B3", "B2"]),
        ("Alpha", {"C5": "x"}, {"C5": ann(1)}, ["C5"]),
    ])
    _res, _raw, root = run_html(runner, tmp_path, key,
                                [("Alpha", {"C5": "x"}), ("Zeta", {"B2": 1, "B3": 0})], "-C")
    b = blocks(root)
    assert [k for k, _ in b] == ["table", "subtotal", "table", "subtotal", "total"]
    assert [r[:4] for r in data_rows(b[0][1])] == [
        ["B3", "B3", "Zeta.B3", "FAIL"],
        ["B2", "B2", "Zeta.B2", "PASS"],
    ]
    assert b[1][1] == "Zeta: 1 / 2 passed"
    assert [r[:4] for r in data_rows(b[2][1])] == [["C5", "C5", "Alpha.C5", "PASS"]]
    assert b[3][1] == "Alpha: 1 / 1 passed"
    assert b[4][1] == "Total: 2 / 3 passed"


def scen(points, cases):
    text = ann(points, kind="scenario") + "scenarios:\n"
    for name, body in cases:
        text += "  %s:\n" % name
        for line in body:
            text += "    %s\n" % line
    return text


SCEN_CASES = [
    ("small", ["input: {B2: 2, B3: 2}", "output: 4"]),
    ("big", ["input: {B2: 10, B3: 10}", "output: 100"]),
]


def test_html_check_mode_scenario_rows(runner, tmp_path):
    key = make_key(runner, [("Calc", {"B2": 1, "B3": 1, "B4": Formula("B2*B3", 1), "C2": 5},
                             {"B4": scen(3, SCEN_CASES), "C2": ann(1)},
                             [("B4", {"check-name": "product"}), "C2"])])
    _res, _raw, root = run_html(runner, tmp_path, key,
                                [("Calc", {"B2": 0, "B3": 0, "B4": Formula("B2+B3", 0),
                                           "C2": 5})], "-C")
    b = blocks(root)
    assert [r[:4] for r in data_rows(b[0][1])] == [
        ["B4", "B4", "product.small", "PASS"],
        ["B4", "B4", "product.big", "FAIL"],
        ["C2", "C2", "Calc.C2", "PASS"],
    ]
    assert b[1][1] == "Calc: 2 / 3 passed"
    assert b[2][1] == "Total: 2 / 3 passed"


def test_html_check_mode_scenario_default_name(runner, tmp_path):
    key = make_key(runner, [("Calc", {"B2": 1, "B3": 1, "B4": Formula("B2*B3", 1)},
                             {"B4": scen(3, SCEN_CASES)}, ["B4"])])
    _res, _raw, root = run_html(runner, tmp_path, key,
                                [("Calc", {"B2": 0, "B3": 0, "B4": Formula("B2*B3", 0)})], "-C")
    assert [r[2:4] for r in data_rows(root.find_all("table")[0])] == [
        ["Calc.B4.small", "PASS"],
        ["Calc.B4.big", "PASS"],
    ]


def test_html_check_mode_concealed_hint(runner, tmp_path):
    key = make_key(runner, [("Budget", {"B2": 1}, {"B2": ann(3)}, [("B2", {"flags": "C"})])])
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1})], "-C")
    table = root.find_all("table")[0]
    assert data_rows(table) == [["B2", "[concealed]", "Budget.B2", "PASS", ""]]
    tr = [tr for tr in rows(table) if tds(tr)][0]
    hints = hint_spans(tds(tr)[1])
    assert len(hints) == 1 and hidden(hints[0]) and norm(hints[0].text()) == "B2"


def test_html_check_mode_threshold(runner, tmp_path):
    key = make_key(runner, [BASIC], thresholds={"Budget": (5, "Not enough points.")})
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 9})], "-C")
    assert root.find_all("table") == []
    assert blocks(root) == [
        ("threshold", "Not enough points."),
        ("subtotal", "Budget: 0 / 2 passed"),
        ("total", "Total: 0 / 2 passed"),
    ]


def test_html_check_mode_threshold_default_message(runner, tmp_path):
    key = make_key(runner, [BASIC], thresholds={"Budget": (5, None)})
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 2})], "-C")
    # 5 / 5 earned -> threshold met, table kept
    assert len(root.find_all("table")) == 1
    _res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 0, "B3": 2})], "-C",
                                name="second.html")
    assert root.find_all("table") == []
    assert blocks(root)[0] == ("threshold", "Minimum score not met.")


# ------------------------------------------------------------------ combinations


def test_html_combined_with_report_score_detailed(runner, tmp_path):
    key = make_key(runner, [BASIC])
    rep = tmp_path / "report.txt"
    sc = tmp_path / "score.txt"
    res, _raw, root = run_html(runner, tmp_path, key, [("Budget", {"B2": 1, "B3": 9})],
                               "--report-file", rep, "--score-file", sc, "--detailed")
    assert nonblank(rep.read_text(encoding="utf-8")) == [
        "Sheet 'Budget':",
        "  [CORRECT] B2 B2: 3 / 3",
        "  [INCORRECT] B3 B3: 0 / 2",
        "Sheet 'Budget': 3 / 5",
        "Total: 3 / 5",
    ]
    assert sc.read_text(encoding="utf-8").strip() == "3"
    assert nonblank(res.stdout)[-1] == "Assignment Score: 3 / 5"
    assert blocks(root)[-1] == ("total", "Total: 3 / 5")


def test_html_deterministic_across_runs(runner, tmp_path):
    key = make_key(runner, [BASIC, ("Other", {"A1": 1}, {"A1": ann(1)}, [("A1", {"flags": "C"})])])
    sub = runner.make("sub.xlsx", [("Budget", {"B2": 1, "B3": 0}), ("Other", {"A1": 1})])
    outs = []
    for name in ("a.html", "b.html"):
        res = runner.run(key, sub, "--html-file", tmp_path / name)
        assert res.returncode == 0, res.stderr
        outs.append((tmp_path / name).read_bytes())
    assert outs[0] == outs[1]


# ------------------------------------------------------------------ errors


def test_html_write_failure_missing_dir(runner, tmp_path):
    key = make_key(runner, [BASIC])
    sub = runner.make("sub.xlsx", [("Budget", {"B2": 1, "B3": 2})])
    bad = tmp_path / "no_such_dir" / "deeper" / "r.html"
    res = runner.run(key, sub, "--html-file", bad)
    assert res.returncode == 1
    assert "error" in res.stderr.lower()
    assert not bad.exists()


def test_html_write_failure_path_is_directory(runner, tmp_path):
    key = make_key(runner, [BASIC])
    sub = runner.make("sub.xlsx", [("Budget", {"B2": 1, "B3": 2})])
    d = tmp_path / "adir"
    d.mkdir()
    res = runner.run(key, sub, "--html-file", d)
    assert res.returncode == 1
    assert "error" in res.stderr.lower()


def test_report_failure_prevents_html_write(runner, tmp_path):
    key = make_key(runner, [BASIC])
    sub = runner.make("sub.xlsx", [("Budget", {"B2": 1, "B3": 2})])
    html = tmp_path / "r.html"
    sc = tmp_path / "score.txt"
    res = runner.run(key, sub, "--report-file", tmp_path / "nodir" / "r.txt",
                     "--score-file", sc, "--html-file", html)
    assert res.returncode == 1
    assert "error" in res.stderr.lower()
    assert not sc.exists()
    assert not html.exists()


def test_score_failure_prevents_html_write(runner, tmp_path):
    key = make_key(runner, [BASIC])
    sub = runner.make("sub.xlsx", [("Budget", {"B2": 1, "B3": 2})])
    html = tmp_path / "r.html"
    rep = tmp_path / "r.txt"
    res = runner.run(key, sub, "--report-file", rep,
                     "--score-file", tmp_path / "nodir" / "s.txt", "--html-file", html)
    assert res.returncode == 1
    assert "error" in res.stderr.lower()
    assert rep.exists()
    assert not html.exists()


def test_html_failure_after_report_and_score_written(runner, tmp_path):
    key = make_key(runner, [BASIC])
    sub = runner.make("sub.xlsx", [("Budget", {"B2": 1, "B3": 2})])
    rep = tmp_path / "r.txt"
    sc = tmp_path / "s.txt"
    res = runner.run(key, sub, "--report-file", rep, "--score-file", sc,
                     "--html-file", tmp_path / "nodir" / "r.html")
    assert res.returncode == 1
    assert "error" in res.stderr.lower()
    assert rep.exists()
    assert sc.read_text(encoding="utf-8").strip() == "5"
