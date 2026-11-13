import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from xlsxbuild import Formula, write_xlsx  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PROG = Path(os.environ.get("SHEETEVAL_PROG", str(ROOT / "sheeteval.py")))
TIMEOUT = 50


def rule(kind="literal", points=5):
    return "rule:\n  kind: %s\n  points: %s\n" % (kind, points)


def run(*args, cwd=None):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(PROG)] + [str(a) for a in args],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(cwd or ROOT),
        stdin=subprocess.DEVNULL,
        env=env,
    )


def checklist_cells(coords, header="number", flags=None):
    cells = {"A1": header}
    if flags is not None:
        cells["B1"] = "flags"
    for i, c in enumerate(coords, start=2):
        cells["A%d" % i] = c
        if flags is not None and flags[i - 2] is not None:
            cells["B%d" % i] = flags[i - 2]
    return cells


def manifest_cells(names, header="name"):
    cells = {"A1": header}
    for i, n in enumerate(names, start=2):
        cells["A%d" % i] = n
    return cells


def make(tmp_path, key_sheets, sub_sheets, key_name="key.xlsx", sub_name="sub.xlsx"):
    key = tmp_path / key_name
    sub = tmp_path / sub_name
    write_xlsx(key, key_sheets)
    write_xlsx(sub, sub_sheets)
    return key, sub


def simple(tmp_path, key_cells, sub_cells, comments, coords=None, flags=None, sheet="Budget"):
    if coords is None:
        coords = list(comments.keys())
    key_sheets = [
        ("EvalManifest", manifest_cells([sheet]), None),
        (sheet + "_Checklist", checklist_cells(coords, flags=flags), None),
        (sheet, key_cells, comments),
    ]
    sub_sheets = [(sheet, sub_cells, None)]
    return make(tmp_path, key_sheets, sub_sheets)


def score_line(res):
    lines = res.stdout.splitlines()
    assert len(lines) == 1, res.stdout + res.stderr
    return lines[0]


# ---------------------------------------------------------------- basic


def test_all_correct(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 10, "B2": "hello"},
        {"A1": 10, "B2": "hello"},
        {"A1": rule(points=5), "B2": rule(points=3)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Assignment Score: 8 / 8\n"


def test_partial_correct(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 10, "B2": "hello"},
        {"A1": 11, "B2": "hello"},
        {"A1": rule(points=5), "B2": rule(points=3)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 3 / 8"


def test_type_sensitive_number_vs_string(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1}, {"A1": "1"}, {"A1": rule(points=4)}
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 0 / 4"


def test_type_sensitive_string_vs_number(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": "1"}, {"A1": 1}, {"A1": rule(points=4)}
    )
    res = run(key, sub)
    assert score_line(res) == "Assignment Score: 0 / 4"


def test_string_case_sensitive(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": "Total"}, {"A1": "total"}, {"A1": rule(points=2)}
    )
    res = run(key, sub)
    assert score_line(res) == "Assignment Score: 0 / 2"


def test_empty_submission_cell_incorrect(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 7, "B1": 8}, {"B1": 8}, {"A1": rule(points=2), "B1": rule(points=1)}
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 1 / 3"


def test_boolean_values(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": True, "A2": False},
        {"A1": True, "A2": True},
        {"A1": rule(points=1), "A2": rule(points=1)},
    )
    res = run(key, sub)
    assert score_line(res) == "Assignment Score: 1 / 2"


def test_computed_values_used_not_formulas(tmp_path):
    # Key holds a formula whose cached value is 42; submission holds 42 literally.
    # Submission B1 holds a different formula with the same cached value.
    key, sub = simple(
        tmp_path,
        {"A1": Formula("40+2", 42), "B1": Formula("SUM(C1:C2)", 9)},
        {"A1": 42, "B1": Formula("4+5", 9)},
        {"A1": rule(points=3), "B1": rule(points=2)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"


def test_zero_rules_score(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1}, {"A1": 1}, {}, coords=[])
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 0 / 0"


def test_stdout_exactly_one_line_and_nothing_else(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1}, {"A1": 1}, {"A1": rule(points=1)})
    res = run(key, sub, "--log")
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Assignment Score: 1 / 1\n"


# ---------------------------------------------------------------- numeric rendering


def test_decimal_points_rendering(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2, "A3": 3},
        {"A1": 1, "A2": 0, "A3": 3},
        {"A1": rule(points=2.75), "A2": rule(points=0.5), "A3": rule(points=0.75)},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 3.5 / 4"


def test_whole_float_points_render_as_integer(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1}, {"A1": 1}, {"A1": rule(points="2.0")}
    )
    res = run(key, sub)
    assert score_line(res) == "Assignment Score: 2 / 2"


def test_two_decimal_rendering(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 1, "A2": 0},
        {"A1": rule(points=2.25), "A2": rule(points=1.5)},
    )
    res = run(key, sub)
    assert score_line(res) == "Assignment Score: 2.25 / 3.75"


# ---------------------------------------------------------------- score file


def test_score_file_written(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2},
        {"A1": 1, "A2": 0},
        {"A1": rule(points=7.5), "A2": rule(points=2)},
    )
    out = tmp_path / "score.txt"
    res = run(key, sub, "--score-file", out)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 7.5 / 9.5"
    assert out.read_text() == "7.5\n"


def test_score_file_integer(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1, "A2": 2}, {"A1": 1, "A2": 2},
        {"A1": rule(points=4), "A2": rule(points=6)},
    )
    out = tmp_path / "score.txt"
    res = run(key, sub, "--score-file", out)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "10\n"


def test_score_file_zero(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1}, {"A1": 2}, {"A1": rule(points=4)})
    out = tmp_path / "score.txt"
    res = run(key, sub, "--score-file", out)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "0\n"


def test_options_before_positionals(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1}, {"A1": 1}, {"A1": rule(points=4)})
    out = tmp_path / "score.txt"
    res = run("--score-file", out, "--quiet-warnings", key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 4 / 4"
    assert out.read_text() == "4\n"


# ---------------------------------------------------------------- manual


@pytest.mark.parametrize("flag", ["manual", "MANUAL", "Manual"])
def test_manual_rules_excluded(tmp_path, flag):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2},
        {"A1": 1, "A2": 2},
        {"A1": rule(points=3), "A2": rule(points=10)},
        flags=[None, flag],
    )
    res = run(key, sub, "--log")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 3 / 3"
    log = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert log == ["LOG Budget.A1: literal CORRECT"]


def test_manual_rule_with_empty_flag_on_other_row(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2},
        {"A1": 1, "A2": 0},
        {"A1": rule(points=3), "A2": rule(points=10)},
        flags=["", "manual"],
    )
    res = run(key, sub)
    assert score_line(res) == "Assignment Score: 3 / 3"


# ---------------------------------------------------------------- annotations


def test_missing_annotation_skipped_with_warning(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2},
        {"A1": 1, "A2": 2},
        {"A1": rule(points=3)},
        coords=["A1", "A2"],
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 3 / 3"
    assert res.stderr.strip() != ""


def test_invalid_yaml_skipped_with_warning(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2},
        {"A1": 1, "A2": 2},
        {"A1": rule(points=3), "A2": "rule: [kind: literal\n  points: : 5\n  - {"},
    )
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 3 / 3"
    assert res.stderr.strip() != ""


@pytest.mark.parametrize(
    "text",
    [
        "rule:\n  kind: literal\n",
        "rule:\n  points: 5\n",
        "kind: literal\npoints: 5\n",
        "just some text",
        " ",
    ],
)
def test_incomplete_annotation_skipped(tmp_path, text):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2},
        {"A1": 1, "A2": 2},
        {"A1": rule(points=3), "A2": text},
    )
    res = run(key, sub, "--log")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 3 / 3"
    log = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert log == ["LOG Budget.A1: literal CORRECT"]
    assert any(not l.startswith("LOG ") and l.strip() for l in res.stderr.splitlines())


def test_extra_annotation_fields_ignored(tmp_path):
    text = "title: something\nrule:\n  kind: literal\n  points: 6\n  note: extra\n  tolerance: 3\n"
    key, sub = simple(tmp_path, {"A1": 5}, {"A1": 5}, {"A1": text})
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 6 / 6"


def test_unknown_kind_skipped_with_warning(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2},
        {"A1": 1, "A2": 2},
        {"A1": rule(points=3), "A2": rule(kind="fuzzy", points=10)},
    )
    res = run(key, sub, "--log")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 3 / 3"
    lines = res.stderr.splitlines()
    assert [l for l in lines if l.startswith("LOG ")] == ["LOG Budget.A1: literal CORRECT"]
    assert any(not l.startswith("LOG ") and l.strip() for l in lines)


def test_quiet_warnings_suppresses_all(tmp_path):
    key_sheets = [
        ("EvalManifest", manifest_cells(["Budget", "Ghost"]), None),
        ("Budget_Checklist", checklist_cells(["A1", "A2", "A3", "A4"]), None),
        (
            "Budget",
            {"A1": 1, "A2": 2, "A3": 3, "A4": 4},
            {"A1": rule(points=3), "A2": "rule: [bad", "A3": rule(kind="regex", points=2)},
        ),
        ("Ghost", {"A1": 1}, {"A1": rule(points=9)}),
    ]
    sub_sheets = [("Budget", {"A1": 1, "A2": 2, "A3": 3, "A4": 4}, None), ("Ghost", {"A1": 1}, None)]
    key, sub = make(tmp_path, key_sheets, sub_sheets)

    loud = run(key, sub)
    assert loud.returncode == 0, loud.stderr
    assert score_line(loud) == "Assignment Score: 3 / 3"
    assert "Ghost_Checklist" in loud.stderr

    quiet = run(key, sub, "--quiet-warnings")
    assert quiet.returncode == 0, quiet.stderr
    assert score_line(quiet) == "Assignment Score: 3 / 3"
    assert quiet.stderr.strip() == ""


def test_quiet_warnings_keeps_log_lines(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "A2": 2},
        {"A1": 1, "A2": 2},
        {"A1": rule(points=3), "A2": rule(kind="nope", points=1)},
    )
    res = run(key, sub, "--quiet-warnings", "--log")
    assert res.returncode == 0, res.stderr
    assert res.stderr.splitlines() == ["LOG Budget.A1: literal CORRECT"]


# ---------------------------------------------------------------- checklist / manifest


def test_missing_checklist_skips_sheet_with_warning(tmp_path):
    key_sheets = [
        ("EvalManifest", manifest_cells(["Income", "Budget"]), None),
        ("Budget_Checklist", checklist_cells(["A1"]), None),
        ("Income", {"A1": 1}, {"A1": rule(points=50)}),
        ("Budget", {"A1": 2}, {"A1": rule(points=5)}),
    ]
    sub_sheets = [("Income", {"A1": 1}, None), ("Budget", {"A1": 2}, None)]
    key, sub = make(tmp_path, key_sheets, sub_sheets)
    res = run(key, sub, "--log")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"
    assert "Income_Checklist" in res.stderr
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Budget.A1: literal CORRECT"
    ]


def test_multiple_sheets_order_and_totals(tmp_path):
    key_sheets = [
        ("Zeta_Checklist", checklist_cells(["B2", "A1"]), None),
        ("Alpha", {"C3": "x"}, {"C3": rule(points=2)}),
        ("EvalManifest", manifest_cells(["Zeta", "Alpha"]), None),
        ("Alpha_Checklist", checklist_cells(["C3"]), None),
        ("Zeta", {"A1": 1, "B2": 2}, {"A1": rule(points=1), "B2": rule(points=4)}),
    ]
    sub_sheets = [("Alpha", {"C3": "y"}, None), ("Zeta", {"A1": 1, "B2": 2}, None)]
    key, sub = make(tmp_path, key_sheets, sub_sheets)
    res = run(key, sub, "--log")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 7"
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Zeta.B2: literal CORRECT",
        "LOG Zeta.A1: literal CORRECT",
        "LOG Alpha.C3: literal INCORRECT",
    ]


@pytest.mark.parametrize("header", ["name", "sheet", "tab"])
def test_manifest_header_aliases(tmp_path, header):
    key_sheets = [
        ("EvalManifest", manifest_cells(["Budget"], header=header), None),
        ("Budget_Checklist", checklist_cells(["A1"]), None),
        ("Budget", {"A1": 1}, {"A1": rule(points=5)}),
    ]
    key, sub = make(tmp_path, key_sheets, [("Budget", {"A1": 1}, None)])
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"


def test_manifest_leftmost_header_and_extra_columns(tmp_path):
    manifest = {
        "A1": "notes", "B1": "tab", "C1": "name", "D1": "weight",
        "A2": "ignore me", "B2": "Budget", "C2": "Other", "D2": 100,
    }
    key_sheets = [
        ("EvalManifest", manifest, None),
        ("Budget_Checklist", checklist_cells(["A1"]), None),
        ("Other_Checklist", checklist_cells(["A1"]), None),
        ("Budget", {"A1": 1}, {"A1": rule(points=5)}),
        ("Other", {"A1": 1}, {"A1": rule(points=100)}),
    ]
    key, sub = make(tmp_path, key_sheets, [("Budget", {"A1": 1}, None), ("Other", {"A1": 1}, None)])
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"


def test_manifest_header_case_sensitive(tmp_path):
    manifest = {"A1": "Name", "B1": "sheet", "A2": "Other", "B2": "Budget"}
    key_sheets = [
        ("EvalManifest", manifest, None),
        ("Budget_Checklist", checklist_cells(["A1"]), None),
        ("Other_Checklist", checklist_cells(["A1"]), None),
        ("Budget", {"A1": 1}, {"A1": rule(points=5)}),
        ("Other", {"A1": 1}, {"A1": rule(points=100)}),
    ]
    key, sub = make(tmp_path, key_sheets, [("Budget", {"A1": 1}, None), ("Other", {"A1": 1}, None)])
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"


@pytest.mark.parametrize("header", ["number", "cell-id", "id"])
def test_checklist_header_aliases(tmp_path, header):
    key_sheets = [
        ("EvalManifest", manifest_cells(["Budget"]), None),
        ("Budget_Checklist", checklist_cells(["A1", "B1"], header=header), None),
        ("Budget", {"A1": 1, "B1": 2}, {"A1": rule(points=5), "B1": rule(points=1)}),
    ]
    key, sub = make(tmp_path, key_sheets, [("Budget", {"A1": 1, "B1": 3}, None)])
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 6"


def test_checklist_leftmost_header_flags_and_extra_columns(tmp_path):
    checklist = {
        "A1": "description", "B1": "id", "C1": "flags", "D1": "number",
        "A2": "first", "B2": "A1", "C2": None, "D2": "B1",
        "A3": "second", "B3": "A2", "C3": "manual", "D3": "B1",
    }
    key_sheets = [
        ("EvalManifest", manifest_cells(["Budget"]), None),
        ("Budget_Checklist", checklist, None),
        (
            "Budget",
            {"A1": 1, "A2": 2, "B1": 3},
            {"A1": rule(points=2), "A2": rule(points=8), "B1": rule(points=50)},
        ),
    ]
    key, sub = make(tmp_path, key_sheets, [("Budget", {"A1": 1, "A2": 2, "B1": 3}, None)])
    res = run(key, sub, "--log")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 2 / 2"
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Budget.A1: literal CORRECT"
    ]


def test_duplicate_coordinates_evaluated_independently(tmp_path):
    key, sub = simple(
        tmp_path,
        {"A1": 1, "B1": 2},
        {"A1": 1, "B1": 0},
        {"A1": rule(points=2), "B1": rule(points=1)},
        coords=["A1", "B1", "A1"],
    )
    res = run(key, sub, "--log")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 4 / 5"
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Budget.A1: literal CORRECT",
        "LOG Budget.B1: literal INCORRECT",
        "LOG Budget.A1: literal CORRECT",
    ]


# ---------------------------------------------------------------- log


def test_log_lines(tmp_path):
    key, sub = simple(
        tmp_path,
        {"C10": "x", "B2": 5},
        {"C10": "x", "B2": 6},
        {"C10": rule(points=1), "B2": rule(points=1)},
        coords=["C10", "B2"],
    )
    res = run(key, sub, "-l")
    assert res.returncode == 0, res.stderr
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Budget.C10: literal CORRECT",
        "LOG Budget.B2: literal INCORRECT",
    ]


def test_no_log_without_flag(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1}, {"A1": 1}, {"A1": rule(points=1)})
    res = run(key, sub)
    assert res.returncode == 0, res.stderr
    assert "LOG " not in res.stderr
    assert res.stderr.strip() == ""


def test_debug_no_effect_on_success(tmp_path):
    key, sub = simple(tmp_path, {"A1": 1}, {"A1": 1}, {"A1": rule(points=1)})
    res = run(key, sub, "-d")
    assert res.returncode == 0, res.stderr
    assert res.stdout == "Assignment Score: 1 / 1\n"
    assert res.stderr.strip() == ""


# ---------------------------------------------------------------- errors


def test_missing_answer_key(tmp_path):
    _, sub = simple(tmp_path, {"A1": 1}, {"A1": 1}, {"A1": rule()})
    missing = tmp_path / "nope_key.xlsx"
    res = run(missing, sub)
    assert res.returncode == 1
    assert res.stdout == ""
    assert str(missing) in res.stderr


def test_missing_submission(tmp_path):
    key, _ = simple(tmp_path, {"A1": 1}, {"A1": 1}, {"A1": rule()})
    missing = tmp_path / "nope_sub.xlsx"
    res = run(key, missing)
    assert res.returncode == 1
    assert res.stdout == ""
    assert str(missing) in res.stderr


def test_missing_eval_manifest(tmp_path):
    key_sheets = [
        ("Budget_Checklist", checklist_cells(["A1"]), None),
        ("Budget", {"A1": 1}, {"A1": rule()}),
    ]
    key, sub = make(tmp_path, key_sheets, [("Budget", {"A1": 1}, None)])
    res = run(key, sub)
    assert res.returncode == 1
    assert res.stdout == ""
    assert "EvalManifest" in res.stderr


def test_missing_eval_manifest_not_suppressed_by_quiet(tmp_path):
    key_sheets = [("Budget", {"A1": 1}, {"A1": rule()})]
    key, sub = make(tmp_path, key_sheets, [("Budget", {"A1": 1}, None)])
    res = run(key, sub, "--quiet-warnings")
    assert res.returncode == 1
    assert "EvalManifest" in res.stderr


@pytest.mark.parametrize("coord", ["NOTACELL", "1A", "B0"])
def test_invalid_coordinate_error(tmp_path, coord):
    key, sub = simple(
        tmp_path, {"A1": 1}, {"A1": 1}, {"A1": rule()}, coords=["A1", coord]
    )
    res = run(key, sub)
    assert res.returncode == 1
    assert res.stdout == ""
    assert any(l.startswith("Error:") for l in res.stderr.splitlines()), res.stderr
    assert "Traceback" not in res.stderr


def test_invalid_coordinate_debug_traceback(tmp_path):
    key, sub = simple(
        tmp_path, {"A1": 1}, {"A1": 1}, {"A1": rule()}, coords=["A1", "NOTACELL"]
    )
    res = run(key, sub, "--debug")
    assert res.returncode == 1
    assert res.stdout == ""
    assert "Traceback" in res.stderr
