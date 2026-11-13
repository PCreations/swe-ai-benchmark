"""Acceptance tests for sheeteval checkpoint 1 (public CLI only)."""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
ROOT = HERE.parent.parent
PROG = ROOT / "sheeteval.py"
TIMEOUT = 50


def run(*args, cwd=None):
    return subprocess.run(
        [sys.executable, str(PROG), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(cwd or ROOT),
        stdin=subprocess.DEVNULL,
    )


def d(name):
    return DATA / name


def score_line(res):
    lines = res.stdout.splitlines()
    assert len(lines) == 1, f"expected exactly one stdout line, got {res.stdout!r}; stderr={res.stderr!r}"
    return lines[0]


def log_lines(res):
    return [l for l in res.stderr.splitlines() if l.startswith("LOG ")]


# ---------------------------------------------------------------- scoring

def test_all_correct():
    res = run(d("basic_key.xlsx"), d("basic_sub_all.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 10.5 / 10.5"


def test_partial_score():
    res = run(d("basic_key.xlsx"), d("basic_sub_partial.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 8 / 10.5"


def test_none_correct_case_sensitive_strings():
    res = run(d("basic_key.xlsx"), d("basic_sub_none.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 0 / 10.5"


def test_type_sensitive_mismatch():
    res = run(d("type_key.xlsx"), d("type_sub_swapped.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 0 / 10"


def test_type_same_matches():
    res = run(d("type_key.xlsx"), d("type_sub_same.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 10 / 10"


def test_manual_rules_excluded_case_insensitive():
    res = run(d("manual_key.xlsx"), d("manual_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 2 / 2"


def test_manual_rules_produce_no_log():
    res = run(d("manual_key.xlsx"), d("manual_sub.xlsx"), "--log")
    assert res.returncode == 0, res.stderr
    assert log_lines(res) == ["LOG Sheet1.A1: literal CORRECT"]


def test_fractional_rendering():
    res = run(d("frac_key.xlsx"), d("frac_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 2.75 / 4.25"


def test_empty_manifest_zero_scores():
    res = run(d("empty_manifest_key.xlsx"), d("empty_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 0 / 0"


# ------------------------------------------------- annotations / unknown kinds

def test_bad_annotations_skipped():
    res = run(d("annot_key.xlsx"), d("annot_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 6 / 6"
    assert res.stderr.strip() != "", "expected warnings on stderr"


def test_bad_annotations_log_only_evaluated():
    res = run(d("annot_key.xlsx"), d("annot_sub.xlsx"), "--log")
    assert res.returncode == 0, res.stderr
    assert log_lines(res) == [
        "LOG Sheet1.A1: literal CORRECT",
        "LOG Sheet1.A8: literal CORRECT",
    ]


def test_unknown_kind_warns_and_skips():
    res = run(d("unknown_key.xlsx"), d("unknown_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 2 / 2"
    assert res.stderr.strip() != ""
    assert "fuzzy" not in res.stdout


def test_quiet_warnings_suppresses_annotation_warnings():
    res = run(d("annot_key.xlsx"), d("annot_sub.xlsx"), "--quiet-warnings")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 6 / 6"
    assert res.stderr.strip() == ""


def test_quiet_warnings_suppresses_unknown_kind_warning():
    res = run(d("unknown_key.xlsx"), d("unknown_sub.xlsx"), "--quiet-warnings")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 2 / 2"
    assert res.stderr.strip() == ""


def test_quiet_warnings_keeps_log_lines():
    res = run(d("unknown_key.xlsx"), d("unknown_sub.xlsx"), "--quiet-warnings", "--log")
    assert res.returncode == 0, res.stderr
    assert res.stderr.splitlines() == ["LOG Sheet1.A1: literal CORRECT"]


# ---------------------------------------- multi-sheet, headers, missing checklist

def test_multi_sheet_score():
    # Beta: 0.25 + 2.5 + 0.25 (duplicate row) = 3/3; Missing skipped;
    # Alpha: 1/3. Zeta is only in the non-leftmost 'sheet' column -> ignored.
    res = run(d("multi_key.xlsx"), d("multi_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 4 / 6"


def test_missing_checklist_warning_names_sheet():
    res = run(d("multi_key.xlsx"), d("multi_sub.xlsx"))
    assert res.returncode == 0, res.stderr
    assert "Missing_Checklist" in res.stderr


def test_missing_checklist_warning_suppressed():
    res = run(d("multi_key.xlsx"), d("multi_sub.xlsx"), "--quiet-warnings")
    assert res.returncode == 0, res.stderr
    assert "Missing_Checklist" not in res.stderr
    assert res.stderr.strip() == ""
    assert score_line(res) == "Assignment Score: 4 / 6"


def test_multi_sheet_log_order():
    res = run(d("multi_key.xlsx"), d("multi_sub.xlsx"), "-l")
    assert res.returncode == 0, res.stderr
    assert log_lines(res) == [
        "LOG Beta.C3: literal CORRECT",
        "LOG Beta.A1: literal CORRECT",
        "LOG Beta.C3: literal CORRECT",
        "LOG Alpha.B2: literal CORRECT",
        "LOG Alpha.A1: literal INCORRECT",
    ]
    assert "LOG" not in res.stdout


def test_log_incorrect_outcomes():
    res = run(d("basic_key.xlsx"), d("basic_sub_partial.xlsx"), "--log")
    assert res.returncode == 0, res.stderr
    assert log_lines(res) == [
        "LOG Sheet1.A1: literal CORRECT",
        "LOG Sheet1.A2: literal CORRECT",
        "LOG Sheet1.A3: literal INCORRECT",
    ]
    assert score_line(res) == "Assignment Score: 8 / 10.5"


def test_no_log_without_flag():
    res = run(d("basic_key.xlsx"), d("basic_sub_partial.xlsx"))
    assert res.returncode == 0, res.stderr
    assert log_lines(res) == []


# ------------------------------------------------------------- score file

def test_score_file_integer(tmp_path):
    out = tmp_path / "score.txt"
    res = run(d("basic_key.xlsx"), d("basic_sub_partial.xlsx"), "--score-file", out)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "8\n"
    assert score_line(res) == "Assignment Score: 8 / 10.5"


def test_score_file_fraction(tmp_path):
    out = tmp_path / "score.txt"
    res = run(d("frac_key.xlsx"), d("frac_sub.xlsx"), "--score-file", out)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "2.75\n"


def test_score_file_half(tmp_path):
    out = tmp_path / "s.txt"
    res = run(d("basic_key.xlsx"), d("basic_sub_all.xlsx"), "--score-file", out)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "10.5\n"


def test_score_file_zero(tmp_path):
    out = tmp_path / "s.txt"
    res = run(d("type_key.xlsx"), d("type_sub_swapped.xlsx"), "--score-file", out)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "0\n"


def test_options_before_positionals(tmp_path):
    out = tmp_path / "s.txt"
    res = run("--score-file", out, "-l", d("basic_key.xlsx"), d("basic_sub_all.xlsx"))
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "10.5\n"
    assert len(log_lines(res)) == 3


# ---------------------------------------------------------------- debug

@pytest.mark.parametrize("flag", ["--debug", "-d"])
def test_debug_no_effect_on_success(flag):
    plain = run(d("basic_key.xlsx"), d("basic_sub_partial.xlsx"))
    dbg = run(d("basic_key.xlsx"), d("basic_sub_partial.xlsx"), flag)
    assert dbg.returncode == 0, dbg.stderr
    assert dbg.stdout == plain.stdout
    assert dbg.stderr == plain.stderr


# ---------------------------------------------------------------- errors

def test_missing_answer_key(tmp_path):
    missing = tmp_path / "nope_key.xlsx"
    res = run(missing, d("basic_sub_all.xlsx"))
    assert res.returncode == 1
    assert "nope_key.xlsx" in res.stderr
    assert res.stdout.strip() == ""


def test_missing_submission(tmp_path):
    missing = tmp_path / "nope_sub.xlsx"
    res = run(d("basic_key.xlsx"), missing)
    assert res.returncode == 1
    assert "nope_sub.xlsx" in res.stderr
    assert res.stdout.strip() == ""


def test_missing_eval_manifest():
    res = run(d("nomanifest_key.xlsx"), d("basic_sub_all.xlsx"))
    assert res.returncode == 1
    assert "EvalManifest" in res.stderr
    assert res.stdout.strip() == ""


def test_invalid_coordinate_friendly_error():
    res = run(d("badcoord_key.xlsx"), d("badcoord_sub.xlsx"))
    assert res.returncode == 1
    assert any(l.startswith("Error:") for l in res.stderr.splitlines()), res.stderr
    assert "Traceback" not in res.stderr
    assert res.stdout.strip() == ""


def test_invalid_coordinate_debug_traceback():
    res = run(d("badcoord_key.xlsx"), d("badcoord_sub.xlsx"), "--debug")
    assert res.returncode == 1
    assert "Traceback" in res.stderr
    assert res.stdout.strip() == ""


# ---------------------------------------------------------------- determinism

def test_repeatable_output():
    a = run(d("multi_key.xlsx"), d("multi_sub.xlsx"), "--log")
    b = run(d("multi_key.xlsx"), d("multi_sub.xlsx"), "--log")
    assert a.returncode == b.returncode == 0
    assert a.stdout == b.stdout
    assert a.stderr == b.stderr
