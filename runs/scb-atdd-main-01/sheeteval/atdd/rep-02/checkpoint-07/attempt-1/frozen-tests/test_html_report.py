"""Acceptance tests for sheeteval checkpoint 7: standalone HTML report output
(--html-file).

Reuses fixtures from earlier checkpoints (committed in ./data)."""
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
ROOT = HERE.parent.parent
PROG = ROOT / "sheeteval.py"
TIMEOUT = 50


def run(*args):
    return subprocess.run(
        [sys.executable, str(PROG), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def d(name):
    return DATA / name


def norm(s):
    return re.sub(r"\s+", " ", s).strip()


_SEP = re.compile(r"^[\s\-=*_#~]*$")


def content_lines(text):
    return [l for l in text.splitlines() if not _SEP.match(l)]


# ----------------------------------------------------------------- HTML model

VOID = {"br", "hr", "img", "meta", "link", "input", "col", "area", "base", "wbr",
        "source", "track", "embed", "param"}


class Cell:
    def __init__(self, tag):
        self.tag = tag
        self.visible = ""
        self.hints = []  # text of span.hint elements (hidden)
        self.hint_styles = []


class Row:
    def __init__(self, classes):
        self.classes = classes
        self.cells = []

    @property
    def is_header(self):
        return bool(self.cells) and all(c.tag == "th" for c in self.cells)

    def texts(self):
        return [norm(c.visible) for c in self.cells]

    def full_text(self):
        return norm(" ".join(c.visible for c in self.cells))


class Doc(HTMLParser):
    """Flattens the document into an ordered list of items:
    ("table", [Row...]), ("subtotal", text), ("total", text), ("threshold", text)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []
        self.stack = []  # (tag, classes, style)
        self.table = None
        self.row = None
        self.cell = None
        self.capture = None  # [kind, text, depth]
        self.hint = None  # [text, depth]
        self.hidden_depth = None
        self.meta_charset = []

    def handle_decl(self, decl):
        self.items.append(("doctype", decl))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        style = (a.get("style") or "").replace(" ", "").lower()
        if tag == "meta":
            if a.get("charset"):
                self.meta_charset.append(a["charset"].lower())
            if "charset=" in (a.get("content") or "").lower():
                self.meta_charset.append(a["content"].lower().split("charset=")[-1].strip())
        if tag in VOID:
            return
        self.stack.append(tag)
        depth = len(self.stack)
        if tag == "table":
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = Row(classes)
            self.table.append(self.row)
        elif tag in ("td", "th") and self.row is not None:
            self.cell = Cell(tag)
            self.row.cells.append(self.cell)
        if self.cell is not None and "hint" in classes and self.hint is None:
            self.hint = [tag, "", depth]
            self.cell.hint_styles.append(style)
        if self.hidden_depth is None and "display:none" in style:
            self.hidden_depth = depth
        if self.capture is None:
            for kind in ("subtotal", "total", "threshold"):
                if kind in classes:
                    self.capture = [kind, "", depth]
                    break

    def handle_endtag(self, tag):
        if tag in VOID or tag not in self.stack:
            return
        while self.stack:
            depth = len(self.stack)
            t = self.stack.pop()
            if self.hint is not None and depth == self.hint[2]:
                self.cell.hints.append(norm(self.hint[1]))
                self.hint = None
            if self.hidden_depth is not None and depth == self.hidden_depth:
                self.hidden_depth = None
            if self.capture is not None and depth == self.capture[2]:
                self.items.append((self.capture[0], norm(self.capture[1])))
                self.capture = None
            if t in ("td", "th"):
                self.cell = None
            elif t == "tr":
                self.row = None
            elif t == "table":
                self.items.append(("table", self.table))
                self.table = None
            if t == tag:
                break

    def handle_data(self, data):
        if self.hint is not None:
            self.hint[1] += data
        if self.cell is not None and self.hidden_depth is None:
            self.cell.visible += data
        if self.capture is not None and self.hidden_depth is None:
            self.capture[1] += data


def parse(text):
    p = Doc()
    p.feed(text)
    p.close()
    return p


def html_run(tmp_path, key, sub, *extra):
    out = tmp_path / "report.html"
    res = run(d(key), d(sub), "--html-file", out, *extra)
    assert res.returncode == 0, res.stderr
    assert out.exists()
    text = out.read_bytes().decode("utf-8")
    return res, text, parse(text)


def structure(doc):
    """Simplified sequence: tables become lists of data rows (header rows
    validated and dropped); feedback rows become ("feedback", text)."""
    seq = []
    for kind, val in doc.items:
        if kind == "doctype":
            continue
        if kind != "table":
            seq.append((kind, val))
            continue
        rows = [r for r in val if r.cells]
        assert rows and rows[0].is_header, "table must start with a <th> header row"
        assert len(rows[0].cells) == 5, rows[0].texts()
        body = []
        for r in rows[1:]:
            assert not r.is_header
            if "feedback" in r.classes:
                body.append(("feedback", r.full_text()))
            else:
                assert len(r.cells) == 5, r.texts()
                assert all(c.tag == "td" for c in r.cells)
                body.append(tuple(r.texts()))
        seq.append(("table", body))
    return seq


def tables(doc):
    return [v for k, v in doc.items if k == "table"]


def data_rows(table):
    rows = [r for r in table if r.cells]
    return [r for r in rows[1:] if "feedback" not in r.classes]


# ======================================================== document basics

def test_html_document_is_html5_utf8(tmp_path):
    _, text, doc = html_run(tmp_path, "conceal_key.xlsx", "conceal_sub.xlsx")
    assert text.lstrip("﻿").lstrip().lower().startswith("<!doctype html>")
    assert "utf-8" in doc.meta_charset


def test_html_flag_keeps_stdout_and_stderr(tmp_path):
    res, _, _ = html_run(tmp_path, "conceal_key.xlsx", "conceal_sub.xlsx")
    assert res.stdout == "Assignment Score: 3 / 11\n"
    assert res.stderr.strip() == ""


def test_html_header_row_has_five_th(tmp_path):
    _, _, doc = html_run(tmp_path, "fatal_key.xlsx", "fatal_sub.xlsx")
    for t in tables(doc):
        rows = [r for r in t if r.cells]
        assert rows[0].is_header
        assert len(rows[0].cells) == 5


# ======================================================== normal mode tables

def test_html_fatal_multi_sheet_structure(tmp_path):
    _, _, doc = html_run(tmp_path, "fatal_key.xlsx", "fatal_sub.xlsx")
    assert structure(doc) == [
        ("table", [
            ("A1", "A1", "CORRECT", "2", "2"),
            ("A2", "A2", "INCORRECT", "0", "3"),
            ("A3", "A3", "SKIPPED", "0", "4"),
            ("A4", "[concealed]", "SKIPPED", "0", "1"),
        ]),
        ("subtotal", "Sheet1: 2 / 10"),
        ("table", [("B1", "B1", "CORRECT", "2", "2")]),
        ("subtotal", "Sheet2: 2 / 2"),
        ("total", "Total: 4 / 12"),
    ]


def test_html_prereq_outcome(tmp_path):
    _, _, doc = html_run(tmp_path, "prereq_key.xlsx", "prereq_sub.xlsx")
    seq = structure(doc)
    assert [k for k, _ in seq] == ["table", "subtotal", "total"]
    rows = seq[0][1]
    assert [r[0] for r in rows] == ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8",
                                    "A9", "A10", "A11", "A12", "A14"]
    assert [r[2] for r in rows] == ["CORRECT", "INCORRECT", "CORRECT", "PREREQ",
                                    "PREREQ", "PREREQ", "CORRECT", "PREREQ",
                                    "CORRECT", "CORRECT", "INCORRECT", "PREREQ",
                                    "PREREQ"]
    assert rows[10][3:] == ("-2", "2")
    assert seq[1] == ("subtotal", "Sheet1: 6 / 22")
    assert seq[2] == ("total", "Total: 6 / 22")


def test_html_fractional_numbers(tmp_path):
    _, _, doc = html_run(tmp_path, "frac_key.xlsx", "frac_sub.xlsx")
    assert structure(doc) == [
        ("table", [
            ("A1", "A1", "CORRECT", "2.75", "2.75"),
            ("A2", "A2", "INCORRECT", "0", "1.5"),
        ]),
        ("subtotal", "Sheet1: 2.75 / 4.25"),
        ("total", "Total: 2.75 / 4.25"),
    ]


def test_html_manual_rules_have_no_rows(tmp_path):
    _, _, doc = html_run(tmp_path, "manual_key.xlsx", "manual_sub.xlsx")
    seq = structure(doc)
    assert seq[0] == ("table", [("A1", "A1", "CORRECT", "2", "2")])
    assert seq[-1] == ("total", "Total: 2 / 2")


def test_html_follows_manifest_order(tmp_path):
    _, _, doc = html_run(tmp_path, "chk_key.xlsx", "chk_sub.xlsx")
    seq = structure(doc)
    subs = [v for k, v in seq if k == "subtotal"]
    assert subs == ["Sheet2: 1 / 2", "Sheet1: 8 / 13"]
    assert seq[0][1][0][0] == "B1"
    assert seq[-1] == ("total", "Total: 9 / 15")


# ======================================================== concealed hints

def test_html_concealed_hints(tmp_path):
    _, _, doc = html_run(tmp_path, "conceal_key.xlsx", "conceal_sub.xlsx")
    assert structure(doc) == [
        ("table", [
            ("A1", "[concealed]", "CORRECT", "2", "2"),
            ("A2", "[concealed]", "INCORRECT", "0", "3"),
            ("A3", "[concealed]", "PREREQ", "0", "1"),
            ("A4", "A4", "CORRECT", "1", "1"),
            ("A5", "[concealed]", "INCORRECT", "0", "1"),
            ("A6", "A6", "SKIPPED", "0", "2"),
            ("A7", "[concealed]", "SKIPPED", "0", "1"),
        ]),
        ("subtotal", "Sheet1: 3 / 11"),
        ("total", "Total: 3 / 11"),
    ]
    rows = data_rows(tables(doc)[0])
    for r in rows:
        cell = r.cells[1]
        rid = norm(r.cells[0].visible)
        if rid in ("A4", "A6"):
            assert cell.hints == []
        else:
            assert cell.hints == [rid], (rid, cell.hints)
            assert all("display:none" in s for s in cell.hint_styles)


def test_html_concealed_hint_is_span(tmp_path):
    _, text, _ = html_run(tmp_path, "conceal_key.xlsx", "conceal_sub.xlsx")
    spans = re.findall(r"<span\b([^>]*)>\s*([^<]*?)\s*</span>", text, re.I)
    hint_spans = [(attrs, body) for attrs, body in spans if re.search(r'class\s*=\s*"[^"]*\bhint\b', attrs)]
    assert sorted(b for _, b in hint_spans) == ["A1", "A2", "A3", "A5", "A7"]
    for attrs, _ in hint_spans:
        assert re.search(r'style\s*=\s*"\s*display\s*:\s*none\s*;?\s*"', attrs), attrs


def test_html_fc_flag_hint_and_fatal(tmp_path):
    _, _, doc = html_run(tmp_path, "flagx_key.xlsx", "flagx_sub.xlsx", "--quiet-warnings")
    assert structure(doc) == [
        ("table", [
            ("A1", "[concealed]", "CORRECT", "1", "1"),
            ("A2", "A2", "INCORRECT", "0", "2"),
            ("A3", "A3", "SKIPPED", "0", "4"),
        ]),
        ("subtotal", "Sheet1: 1 / 7"),
        ("total", "Total: 1 / 7"),
    ]
    assert data_rows(tables(doc)[0])[0].cells[1].hints == ["A1"]


def test_text_report_and_stdout_have_no_hints(tmp_path):
    rpt = tmp_path / "r.txt"
    out = tmp_path / "r.html"
    res = run(d("conceal_key.xlsx"), d("conceal_sub.xlsx"), "--detailed",
              "--report-file", rpt, "--html-file", out)
    assert res.returncode == 0, res.stderr
    expected = [
        "Sheet 'Sheet1':",
        "  [CORRECT] A1 [concealed]: 2 / 2",
        "  [INCORRECT] A2 [concealed]: 0 / 3",
        "  [PREREQ] A3 [concealed]: 0 / 1 (requires A2)",
        "  [CORRECT] A4 A4: 1 / 1",
        "  [INCORRECT] A5 [concealed]: 0 / 1",
        "  [SKIPPED] A6 A6: 0 / 2",
        "  [SKIPPED] A7 [concealed]: 0 / 1",
        "Sheet 'Sheet1': 3 / 11",
        "Total: 3 / 11",
    ]
    assert content_lines(rpt.read_text(encoding="utf-8")) == expected
    assert content_lines(res.stdout) == expected + ["Assignment Score: 3 / 11"]
    assert "hint" not in res.stdout and "hint" not in rpt.read_text(encoding="utf-8")
    assert "<" not in res.stdout


# ======================================================== feedback rows

def test_html_feedback_rows(tmp_path):
    _, _, doc = html_run(tmp_path, "ftpl_key.xlsx", "ftpl_sub.xlsx")
    assert structure(doc) == [
        ("table", [
            ("A1", "A1", "INCORRECT", "0", "1"),
            ("feedback", "Expected 6 but got 7.46; B1 is 3"),
            ("A2", "A2", "CORRECT", "1", "1"),
            ("A3", "A3", "INCORRECT", "0", "1"),
            ("feedback", "B2 holds $B3"),
            ("A4", "A4", "INCORRECT", "0", "1"),
            ("A5", "A5", "INCORRECT", "0", "1"),
            ("feedback", "[]"),
        ]),
        ("subtotal", "Sheet1: 1 / 5"),
        ("total", "Total: 1 / 5"),
    ]


def test_html_feedback_row_is_tr_with_class(tmp_path):
    _, text, _ = html_run(tmp_path, "ftpl_key.xlsx", "ftpl_sub.xlsx")
    assert len(re.findall(r'<tr\b[^>]*class\s*=\s*"[^"]*\bfeedback\b', text, re.I)) == 3
    assert "never shown" not in text


# ======================================================== thresholds

def test_html_threshold_sheets(tmp_path):
    _, _, doc = html_run(tmp_path, "thresh_key.xlsx", "thresh_sub.xlsx", "--quiet-warnings")
    assert structure(doc) == [
        ("threshold", "Need at least 5 points."),
        ("subtotal", "S1: 0 / 5"),
        ("table", [("A1", "A1", "CORRECT", "3", "3")]),
        ("subtotal", "S2: 3 / 3"),
        ("threshold", "Minimum score not met."),
        ("subtotal", "S3: 0 / 4"),
        ("table", [("A1", "A1", "INCORRECT", "0", "1")]),
        ("subtotal", "S4: 0 / 1"),
        ("table", [("A1", "A1", "CORRECT", "1", "1")]),
        ("subtotal", "S5: 1 / 1"),
        ("threshold", "Penalties too high."),
        ("subtotal", "S6: 0 / 1"),
        ("total", "Total: 4 / 15"),
    ]


def test_html_threshold_with_fatal_and_manual(tmp_path):
    _, _, doc = html_run(tmp_path, "thrfatal_key.xlsx", "thrfatal_sub.xlsx")
    assert structure(doc) == [
        ("threshold", "T1 below minimum."),
        ("subtotal", "T1: 0 / 8"),
        ("table", [
            ("A1", "A1", "CORRECT", "3", "3"),
            ("A2", "A2", "INCORRECT", "0", "1"),
            ("A3", "A3", "SKIPPED", "0", "5"),
        ]),
        ("subtotal", "T2: 3 / 9"),
        ("table", [("A1", "A1", "CORRECT", "2", "2")]),
        ("subtotal", "T3: 2 / 2"),
        ("total", "Total: 5 / 19"),
    ]


# ======================================================== check mode

def test_html_check_mode_tables(tmp_path):
    _, _, doc = html_run(tmp_path, "chk_key.xlsx", "chk_sub.xlsx", "-C", "--quiet-warnings")
    seq = structure(doc)
    assert seq[0] == ("table", [
        ("B1", "B1", "Sheet2.B1", "PASS", ""),
        ("B2", "B2", "Sheet2.B2", "FAIL", "B2 is wrong"),
    ])
    assert seq[1] == ("subtotal", "Sheet2: 1 / 2 passed")
    kind, rows = seq[2]
    assert kind == "table"
    assert [r[:4] for r in rows] == [
        ("A1", "A1", "Sheet1.A1", "PASS"),
        ("A2", "A2", "wrong_one", "FAIL"),
        ("A3", "A3", "expect_fail", "PASS"),
        ("A4", "A4", "unexpected_pass", "FAIL"),
        ("A5", "A5", "pts_ok", "PASS"),
        ("A6", "A6", "pts_bad", "FAIL"),
        ("A7", "A7", "pen_ok", "PASS"),
        ("A8", "A8", "bad_outcome", "PASS"),
        ("A9", "A9", "bad_pts", "PASS"),
        ("A10", "[concealed]", "Sheet1.A10", "PASS"),
        ("A11", "A11", "pts_zero_fail", "FAIL"),
    ]
    for r in rows:
        if r[3] == "PASS":
            assert r[4] == "", r
    assert seq[3] == ("subtotal", "Sheet1: 7 / 11 passed")
    assert seq[4] == ("total", "Total: 8 / 13 passed")
    assert len(seq) == 5


def test_html_check_mode_concealed_hint(tmp_path):
    _, _, doc = html_run(tmp_path, "chk_key.xlsx", "chk_sub.xlsx", "-C", "--quiet-warnings")
    rows = data_rows(tables(doc)[1])
    a10 = [r for r in rows if norm(r.cells[0].visible) == "A10"][0]
    assert a10.cells[1].hints == ["A10"]
    others = [r for r in rows if norm(r.cells[0].visible) != "A10"]
    assert all(r.cells[1].hints == [] for r in others)


def test_html_check_mode_fatal_prereq(tmp_path):
    _, _, doc = html_run(tmp_path, "chkfatal_key.xlsx", "chkfatal_sub.xlsx", "--check-mode")
    seq = structure(doc)
    assert [(k, [r[:4] for r in v] if k == "table" else v) for k, v in seq] == [
        ("table", [("A1", "A1", "Sheet1.A1", "PASS"),
                   ("A2", "A2", "Sheet1.A2", "FAIL"),
                   ("A3", "A3", "Sheet1.A3", "FAIL")]),
        ("subtotal", "Sheet1: 1 / 3 passed"),
        ("table", [("B1", "B1", "Sheet2.B1", "FAIL"),
                   ("B2", "B2", "Sheet2.B2", "FAIL"),
                   ("B3", "B3", "Sheet2.B3", "PASS")]),
        ("subtotal", "Sheet2: 1 / 3 passed"),
        ("total", "Total: 2 / 6 passed"),
    ]


def test_html_check_mode_threshold(tmp_path):
    _, _, doc = html_run(tmp_path, "chkthr_key.xlsx", "chkthr_sub.xlsx", "-C")
    seq = structure(doc)
    assert seq == [
        ("table", [("A1", "A1", "Sheet1.A1", "PASS", "")]),
        ("subtotal", "Sheet1: 1 / 1 passed"),
        ("threshold", "Too low."),
        ("subtotal", "Sheet2: 0 / 2 passed"),
        ("total", "Total: 1 / 3 passed"),
    ]


def test_html_check_mode_scenarios(tmp_path):
    _, _, doc = html_run(tmp_path, "scen_key.xlsx", "scen_sub.xlsx", "-C", "--quiet-warnings")
    seq = structure(doc)
    assert [k for k, _ in seq] == ["table", "subtotal", "total"]
    rows = seq[0][1]
    assert [(r[0], r[1], r[2], r[3]) for r in rows] == [
        ("A1", "A1", "calc.zeta", "PASS"),
        ("A1", "A1", "calc.alpha", "FAIL"),
        ("A1", "A1", "calc.mid", "PASS"),
        ("A1", "A1", "calc.iso", "PASS"),
        ("A3", "A3", "Sheet1.A3.one", "FAIL"),
        ("A4", "A4", "Sheet1.A4", "PASS"),
        ("A5", "A5", "Sheet1.A5.both", "PASS"),
    ]
    assert seq[1] == ("subtotal", "Sheet1: 5 / 7 passed")
    assert seq[2] == ("total", "Total: 5 / 7 passed")


def test_html_check_mode_stdout_unchanged(tmp_path):
    res, _, _ = html_run(tmp_path, "chk_key.xlsx", "chk_sub.xlsx", "-C", "--quiet-warnings")
    assert res.stdout == "Total: 8 / 13 passed\n"


# ======================================================== combining outputs

def test_html_combined_with_all_outputs(tmp_path):
    rpt = tmp_path / "r.txt"
    sf = tmp_path / "s.txt"
    out = tmp_path / "r.html"
    res = run(d("fatal_key.xlsx"), d("fatal_sub.xlsx"), "--detailed", "--report-file", rpt,
              "--score-file", sf, "--html-file", out)
    assert res.returncode == 0, res.stderr
    assert sf.read_text(encoding="utf-8").strip() == "4"
    assert content_lines(rpt.read_text(encoding="utf-8"))[-1] == "Total: 4 / 12"
    assert content_lines(res.stdout)[-1] == "Assignment Score: 4 / 12"
    doc = parse(out.read_text(encoding="utf-8"))
    assert structure(doc)[-1] == ("total", "Total: 4 / 12")


def test_html_deterministic(tmp_path):
    a = tmp_path / "a.html"
    b = tmp_path / "b.html"
    for p in (a, b):
        res = run(d("conceal_key.xlsx"), d("conceal_sub.xlsx"), "--html-file", p)
        assert res.returncode == 0, res.stderr
    assert a.read_bytes() == b.read_bytes()


# ======================================================== write errors

def _err(res):
    assert res.returncode == 1
    assert "error" in res.stderr.lower(), res.stderr
    assert "Traceback" not in res.stderr


def test_html_write_failure_bad_path(tmp_path):
    res = run(d("conceal_key.xlsx"), d("conceal_sub.xlsx"),
              "--html-file", tmp_path / "missing_dir" / "r.html")
    _err(res)


def test_html_write_failure_is_directory(tmp_path):
    res = run(d("conceal_key.xlsx"), d("conceal_sub.xlsx"), "--html-file", tmp_path)
    _err(res)


def test_html_write_failure_after_report_and_score(tmp_path):
    rpt = tmp_path / "r.txt"
    sf = tmp_path / "s.txt"
    res = run(d("conceal_key.xlsx"), d("conceal_sub.xlsx"), "--report-file", rpt,
              "--score-file", sf, "--html-file", tmp_path / "missing_dir" / "r.html")
    _err(res)
    assert rpt.exists()
    assert sf.read_text(encoding="utf-8").strip() == "3"


def test_report_failure_prevents_html(tmp_path):
    out = tmp_path / "r.html"
    sf = tmp_path / "s.txt"
    res = run(d("conceal_key.xlsx"), d("conceal_sub.xlsx"),
              "--report-file", tmp_path / "missing_dir" / "r.txt",
              "--score-file", sf, "--html-file", out)
    _err(res)
    assert not out.exists()
    assert not sf.exists()


def test_score_failure_prevents_html(tmp_path):
    out = tmp_path / "r.html"
    rpt = tmp_path / "r.txt"
    res = run(d("conceal_key.xlsx"), d("conceal_sub.xlsx"), "--report-file", rpt,
              "--score-file", tmp_path / "missing_dir" / "s.txt", "--html-file", out)
    _err(res)
    assert rpt.exists()
    assert not out.exists()
