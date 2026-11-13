"""Acceptance tests for sheeteval checkpoint 2: tolerance, alternates,
penalty scoring, text report (--report-file) and --detailed output."""
import re
import subprocess
import sys
from pathlib import Path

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


def score_line(res):
    lines = res.stdout.splitlines()
    assert len(lines) == 1, f"expected one stdout line, got {res.stdout!r}; stderr={res.stderr!r}"
    return lines[0]


_SEP = re.compile(r"^[\s\-=*_#~]*$")


def content_lines(text):
    """Report lines with pure separator / blank lines removed."""
    return [l for l in text.splitlines() if not _SEP.match(l)]


REPORT_EXPECTED = [
    "Sheet 'Two':",
    "  [INCORRECT] B1 B1: 0 / 2.75",
    "  [CORRECT] B2 B2: 1.5 / 1.5",
    "Sheet 'Two': 1.5 / 4.25",
    "Sheet 'One':",
    "  [CORRECT] A1 A1: 5 / 5",
    "  [INCORRECT] A2 A2: -2 / 2",
    "  [CORRECT] A6 A6: 0 / 1",
    "Sheet 'One': 3 / 5",
    "Total: 4.5 / 9.25",
]


# ---------------------------------------------------------------- tolerance

def test_tolerance_scoring():
    # A1 boundary (|10-10.5| == 0.5) ok, A2 out of window, A3 exact w/o tolerance,
    # A4 string ignores tolerance, A5 tolerance 0, A6 int within 2.5
    res = run(d("tol_key.xlsx"), d("tol_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 17 / 21"


def test_tolerance_log_outcomes():
    res = run(d("tol_key.xlsx"), d("tol_sub.xlsx"), "--log")
    assert res.returncode == 0, res.stderr
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert logs == [
        "LOG Sheet1.A1: literal CORRECT",
        "LOG Sheet1.A2: literal INCORRECT",
        "LOG Sheet1.A3: literal INCORRECT",
        "LOG Sheet1.A4: literal CORRECT",
        "LOG Sheet1.A5: literal CORRECT",
        "LOG Sheet1.A6: literal CORRECT",
    ]


def test_negative_tolerance_warns_and_is_ignored():
    res = run(d("negtol_key.xlsx"), d("negtol_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 2 / 6"
    assert res.stderr.strip() != ""


def test_negative_tolerance_warning_quiet():
    res = run(d("negtol_key.xlsx"), d("negtol_sub.xlsx"), "--quiet-warnings")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 2 / 6"
    assert res.stderr.strip() == ""


# ---------------------------------------------------------------- alternates

def test_alternates_scoring():
    # A1 matches 2nd alternate, A2 alternate with tolerance, A3 no match,
    # A4 malformed alternate skipped then E4 matches, A5 primary match
    res = run(d("alt_key.xlsx"), d("alt_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    assert lines == ["Assignment Score: 11 / 15"], res.stdout


def test_alternates_log_outcomes():
    res = run(d("alt_key.xlsx"), d("alt_sub.xlsx"), "--log")
    assert res.returncode == 0, res.stderr
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert logs == [
        "LOG Sheet1.A1: literal CORRECT",
        "LOG Sheet1.A2: literal CORRECT",
        "LOG Sheet1.A3: literal INCORRECT",
        "LOG Sheet1.A4: literal CORRECT",
        "LOG Sheet1.A5: literal CORRECT",
    ]


def test_malformed_alternate_warning_names_reference():
    res = run(d("alt_key.xlsx"), d("alt_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    warn = [l for l in res.stderr.splitlines() if "NOT!!" in l]
    assert warn, res.stderr


def test_malformed_alternate_warning_quiet():
    res = run(d("alt_key.xlsx"), d("alt_sub.xlsx"), "--quiet-warnings")
    assert res.returncode == 0, res.stderr
    assert res.stderr.strip() == ""
    assert score_line(res) == "Assignment Score: 11 / 15"


# ---------------------------------------------------------------- penalty

def test_penalty_all_correct():
    res = run(d("penalty_key.xlsx"), d("penalty_sub_right.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 6 / 6"


def test_penalty_all_wrong_negative_total(tmp_path):
    out = tmp_path / "score.txt"
    res = run(d("penalty_key.xlsx"), d("penalty_sub_wrong.xlsx"), "--score-file", out)
    assert res.returncode == 0, res.stderr
    # -2 + -abs(-3) + -4 ; award rules earn 0; max only counts award rules
    assert score_line(res) == "Assignment Score: -9 / 6"
    assert out.read_text(encoding="utf-8") == "-9\n"


def test_penalty_mixed():
    res = run(d("penalty_key.xlsx"), d("penalty_sub_mixed.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 3 / 6"


def test_unknown_mode_warns_defaults_to_award():
    res = run(d("badmode_key.xlsx"), d("badmode_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 2 / 5"
    assert res.stderr.strip() != ""


def test_unknown_mode_warning_quiet():
    res = run(d("badmode_key.xlsx"), d("badmode_sub.xlsx"), "--quiet-warnings")
    assert res.returncode == 0, res.stderr
    assert res.stderr.strip() == ""


# ---------------------------------------------------------------- report file

def test_report_file_content(tmp_path):
    rpt = tmp_path / "report.txt"
    res = run(d("report_key.xlsx"), d("report_sub.xlsx"), "--report-file", rpt)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 4.5 / 9.25"
    raw = rpt.read_bytes()
    text = raw.decode("utf-8")
    assert text.endswith("\n")
    assert "\r" not in text
    assert content_lines(text) == REPORT_EXPECTED


def test_report_sections_separated(tmp_path):
    rpt = tmp_path / "report.txt"
    res = run(d("report_key.xlsx"), d("report_sub.xlsx"), "--report-file", rpt)
    assert res.returncode == 0, res.stderr
    lines = rpt.read_text(encoding="utf-8").splitlines()
    sub_two = lines.index("Sheet 'Two': 1.5 / 4.25")
    head_one = lines.index("Sheet 'One':")
    assert head_one > sub_two + 1, lines


def test_report_single_sheet(tmp_path):
    rpt = tmp_path / "r.txt"
    res = run(d("basic_key.xlsx"), d("basic_sub_partial.xlsx"), "--report-file", rpt)
    assert res.returncode == 0, res.stderr
    assert content_lines(rpt.read_text(encoding="utf-8")) == [
        "Sheet 'Sheet1':",
        "  [CORRECT] A1 A1: 5 / 5",
        "  [CORRECT] A2 A2: 3 / 3",
        "  [INCORRECT] A3 A3: 0 / 2.5",
        "Sheet 'Sheet1': 8 / 10.5",
        "Total: 8 / 10.5",
    ]


def test_report_penalty_negative(tmp_path):
    rpt = tmp_path / "r.txt"
    res = run(d("penalty_key.xlsx"), d("penalty_sub_wrong.xlsx"), "--report-file", rpt)
    assert res.returncode == 0, res.stderr
    lines = content_lines(rpt.read_text(encoding="utf-8"))
    assert lines[0] == "Sheet 'Sheet1':"
    assert lines[1] == "  [INCORRECT] A1 A1: -2 / 2"
    assert lines[3] == "  [INCORRECT] A3 A3: -4 / 4"
    assert lines[4] == "  [INCORRECT] A4 A4: 0 / 5"
    assert lines[5] == "  [INCORRECT] A5 A5: 0 / 1"
    assert lines[6] == "Sheet 'Sheet1': -9 / 6"
    assert lines[7] == "Total: -9 / 6"
    assert len(lines) == 8


def test_report_does_not_change_stdout(tmp_path):
    rpt = tmp_path / "r.txt"
    res = run(d("report_key.xlsx"), d("report_sub.xlsx"), "--report-file", rpt)
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Assignment Score: 4.5 / 9.25\n"


def test_report_file_bad_directory(tmp_path):
    rpt = tmp_path / "no_such_dir" / "r.txt"
    res = run(d("report_key.xlsx"), d("report_sub.xlsx"), "--report-file", rpt)
    assert res.returncode == 1
    assert res.stderr.strip() != ""
    assert "Traceback" not in res.stderr


def test_report_file_is_directory(tmp_path):
    res = run(d("report_key.xlsx"), d("report_sub.xlsx"), "--report-file", tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip() != ""
    assert "Traceback" not in res.stderr


# ---------------------------------------------------------------- detailed

def test_detailed_stdout():
    res = run(d("report_key.xlsx"), d("report_sub.xlsx"), "--detailed")
    assert res.returncode == 0, res.stderr
    lines = content_lines(res.stdout)
    assert lines == REPORT_EXPECTED + ["Assignment Score: 4.5 / 9.25"]
    assert res.stdout.splitlines()[-1] == "Assignment Score: 4.5 / 9.25"


def test_detailed_matches_report_file(tmp_path):
    rpt = tmp_path / "r.txt"
    res = run(d("report_key.xlsx"), d("report_sub.xlsx"), "--detailed", "--report-file", rpt)
    assert res.returncode == 0, res.stderr
    report = rpt.read_text(encoding="utf-8")
    assert res.stdout == report + "Assignment Score: 4.5 / 9.25\n"


def test_all_output_flags_together(tmp_path):
    rpt = tmp_path / "r.txt"
    sc = tmp_path / "s.txt"
    res = run("--score-file", sc, "--detailed", "--report-file", rpt,
              d("report_key.xlsx"), d("report_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    assert sc.read_text(encoding="utf-8") == "4.5\n"
    assert content_lines(rpt.read_text(encoding="utf-8")) == REPORT_EXPECTED
    assert content_lines(res.stdout) == REPORT_EXPECTED + ["Assignment Score: 4.5 / 9.25"]


def test_detailed_repeatable():
    a = run(d("report_key.xlsx"), d("report_sub.xlsx"), "--detailed")
    b = run(d("report_key.xlsx"), d("report_sub.xlsx"), "--detailed")
    assert a.returncode == b.returncode == 0
    assert a.stdout == b.stdout
    assert a.stderr == b.stderr
