import re

from conftest import lit
from xlsx_builder import Formula


def score_line(res):
    lines = res.stdout.splitlines()
    assert len(lines) == 1, res.stdout + res.stderr
    return lines[0]


def basic_key(runner, key_cells, comments, checklist_rows, flags=None, sheet="Budget"):
    checklist = {"A1": "number"}
    if flags is not None:
        checklist["B1"] = "flags"
    for i, coord in enumerate(checklist_rows, start=2):
        checklist["A%d" % i] = coord
        if flags is not None and flags[i - 2] is not None:
            checklist["B%d" % i] = flags[i - 2]
    return runner.make(
        "key.xlsx",
        [
            ("EvalManifest", {"A1": "name", "A2": sheet}),
            (sheet + "_Checklist", checklist),
            (sheet, key_cells, comments),
        ],
    )


def sub(runner, cells, sheet="Budget", name="sub.xlsx"):
    return runner.make(name, [(sheet, cells)])


# ---------------------------------------------------------------- scoring


def test_all_correct(runner):
    key = basic_key(runner, {"B2": 10, "B3": "total"}, {"B2": lit(5), "B3": lit(3)}, ["B2", "B3"])
    s = sub(runner, {"B2": 10, "B3": "total"})
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 8 / 8"


def test_partial_credit(runner):
    key = basic_key(runner, {"B2": 10, "B3": "total"}, {"B2": lit(5), "B3": lit(3)}, ["B2", "B3"])
    s = sub(runner, {"B2": 11, "B3": "total"})
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 3 / 8"


def test_missing_submission_value_incorrect(runner):
    key = basic_key(runner, {"B2": 10}, {"B2": lit(4)}, ["B2"])
    s = sub(runner, {"A1": "x"})
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 0 / 4"


def test_type_sensitive_number_vs_string(runner):
    key = basic_key(runner, {"B2": 1, "B3": "1"}, {"B2": lit(2), "B3": lit(3)}, ["B2", "B3"])
    s = sub(runner, {"B2": "1", "B3": 1})
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 0 / 5"


def test_string_comparison_exact_case(runner):
    key = basic_key(runner, {"B2": "Total"}, {"B2": lit(2)}, ["B2"])
    s = sub(runner, {"B2": "total"})
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 0 / 2"


def test_computed_values_used_not_formulas(runner):
    key = basic_key(
        runner,
        {"B2": Formula("2+3", 5), "B3": Formula("1+1", 2)},
        {"B2": lit(4), "B3": lit(1)},
        ["B2", "B3"],
    )
    # B2: submission has the literal computed value; B3: different formula same value
    s = sub(runner, {"B2": 5, "B3": Formula("4-2", 2)})
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"


def test_computed_value_mismatch(runner):
    key = basic_key(runner, {"B2": Formula("2+3", 5)}, {"B2": lit(4)}, ["B2"])
    s = sub(runner, {"B2": Formula("2+3", 6)})
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 0 / 4"


def test_boolean_values(runner):
    key = basic_key(runner, {"B2": True, "B3": False}, {"B2": lit(1), "B3": lit(1)}, ["B2", "B3"])
    s = sub(runner, {"B2": True, "B3": True})
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 1 / 2"


def test_multiple_sheets_sum(runner):
    key = runner.make(
        "key.xlsx",
        [
            ("EvalManifest", {"A1": "name", "A2": "One", "A3": "Two"}),
            ("One_Checklist", {"A1": "number", "A2": "A1"}),
            ("Two_Checklist", {"A1": "number", "A2": "C3"}),
            ("One", {"A1": 1}, {"A1": lit(2)}),
            ("Two", {"C3": "z"}, {"C3": lit(7)}),
        ],
    )
    s = runner.make("sub.xlsx", [("One", {"A1": 1}), ("Two", {"C3": "y"})])
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 2 / 9"


def test_duplicate_coordinates_each_counted(runner):
    key = basic_key(runner, {"B2": 3}, {"B2": lit(2)}, ["B2", "B2", "B2"])
    s = sub(runner, {"B2": 3})
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 6 / 6"


def test_only_checklisted_cells_graded(runner):
    key = basic_key(runner, {"B2": 3, "B3": 4}, {"B2": lit(2), "B3": lit(5)}, ["B2"])
    s = sub(runner, {"B2": 3, "B3": 99})
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 2 / 2"


# ---------------------------------------------------------------- numeric rendering


def test_fractional_points_rendering(runner):
    key = basic_key(
        runner,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": lit(2.5), "B3": lit(0.25), "B4": lit(1.5)},
        ["B2", "B3", "B4"],
    )
    s = sub(runner, {"B2": 1, "B3": 2, "B4": 0})
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 2.75 / 4.25"


def test_fractional_points_sum_to_whole(runner):
    key = basic_key(runner, {"B2": 1, "B3": 2}, {"B2": lit(1.5), "B3": lit(1.5)}, ["B2", "B3"])
    s = sub(runner, {"B2": 1, "B3": 2})
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 3 / 3"


def test_half_point_no_trailing_zero(runner):
    key = basic_key(runner, {"B2": 1, "B3": 2}, {"B2": lit(3.5), "B3": lit(1)}, ["B2", "B3"])
    s = sub(runner, {"B2": 1, "B3": 0})
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 3.5 / 4.5"


def test_float_whole_points_render_as_integer(runner):
    key = basic_key(runner, {"B2": 1}, {"B2": lit("5.0")}, ["B2"])
    s = sub(runner, {"B2": 1})
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 5 / 5"


# ---------------------------------------------------------------- score file


def test_score_file(runner, tmp_path):
    key = basic_key(runner, {"B2": 1, "B3": 2}, {"B2": lit(2.75), "B3": lit(4)}, ["B2", "B3"])
    s = sub(runner, {"B2": 1, "B3": 0})
    out = tmp_path / "score.txt"
    res = runner.run(key, s, "--score-file", out)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 2.75 / 6.75"
    assert out.read_text() == "2.75\n"


def test_score_file_integer_and_zero(runner, tmp_path):
    key = basic_key(runner, {"B2": 1}, {"B2": lit(5)}, ["B2"])
    s = sub(runner, {"B2": 2})
    out = tmp_path / "score.txt"
    res = runner.run(key, s, "--score-file", out)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "0\n"
    assert score_line(res) == "Assignment Score: 0 / 5"


def test_score_file_option_before_positionals(runner, tmp_path):
    key = basic_key(runner, {"B2": 1}, {"B2": lit(5)}, ["B2"])
    s = sub(runner, {"B2": 1})
    out = tmp_path / "s.txt"
    res = runner.run("--score-file", out, key, s)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "5\n"


# ---------------------------------------------------------------- manual rules


def test_manual_rules_excluded(runner):
    key = basic_key(
        runner,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": lit(5), "B3": lit(10), "B4": lit(20)},
        ["B2", "B3", "B4"],
        flags=[None, "manual", "MANUAL"],
    )
    s = sub(runner, {"B2": 1, "B3": 2, "B4": 3})
    res = runner.run(key, s, "--log")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert logs == ["LOG Budget.B2: literal CORRECT"]


def test_manual_rule_mixed_case(runner):
    key = basic_key(runner, {"B2": 1, "B3": 2}, {"B2": lit(5), "B3": lit(1)}, ["B2", "B3"], flags=["Manual", None])
    s = sub(runner, {"B2": 9, "B3": 2})
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 1 / 1"


# ---------------------------------------------------------------- skipped rules / warnings


def test_missing_annotation_skipped_with_warning(runner):
    key = basic_key(runner, {"B2": 1, "B3": 2}, {"B2": lit(5)}, ["B2", "B3"])
    s = sub(runner, {"B2": 1, "B3": 2})
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"
    assert res.stderr.strip() != ""


def test_invalid_yaml_skipped(runner):
    key = basic_key(
        runner,
        {"B2": 1, "B3": 2},
        {"B2": lit(5), "B3": "rule: [kind: literal\n  points: : 3"},
        ["B2", "B3"],
    )
    s = sub(runner, {"B2": 1, "B3": 2})
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"
    assert res.stderr.strip() != ""


def test_incomplete_rule_skipped(runner):
    key = basic_key(
        runner,
        {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
        {
            "B2": lit(5),
            "B3": "rule:\n  kind: literal\n",
            "B4": "rule:\n  points: 4\n",
            "B5": "just some text",
        },
        ["B2", "B3", "B4", "B5"],
    )
    s = sub(runner, {"B2": 1, "B3": 2, "B4": 3, "B5": 4})
    res = runner.run(key, s, "--log")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert logs == ["LOG Budget.B2: literal CORRECT"]


def test_extra_fields_ignored(runner):
    ann = "title: something\nrule:\n  kind: literal\n  points: 6\n  hint: whatever\n"
    key = basic_key(runner, {"B2": "a"}, {"B2": ann}, ["B2"])
    s = sub(runner, {"B2": "a"})
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 6 / 6"


def test_unknown_kind_skipped_with_warning(runner):
    key = basic_key(
        runner, {"B2": 1, "B3": 2}, {"B2": lit(5), "B3": lit(7, kind="regex")}, ["B2", "B3"]
    )
    s = sub(runner, {"B2": 1, "B3": 2})
    res = runner.run(key, s, "--log")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"
    non_log = [l for l in res.stderr.splitlines() if l.strip() and not l.startswith("LOG ")]
    assert non_log, res.stderr
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert logs == ["LOG Budget.B2: literal CORRECT"]


def test_quiet_warnings_suppresses_all(runner):
    key = runner.make(
        "key.xlsx",
        [
            ("EvalManifest", {"A1": "name", "A2": "Budget", "A3": "Ghost"}),
            ("Budget_Checklist", {"A1": "number", "A2": "B2", "A3": "B3", "A4": "B4", "A5": "B5"}),
            (
                "Budget",
                {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
                {"B2": lit(5), "B3": lit(1, kind="fuzzy"), "B4": "rule: [unclosed"},
            ),
        ],
    )
    s = runner.make("sub.xlsx", [("Budget", {"B2": 1, "B3": 2, "B4": 3, "B5": 4}), ("Ghost", {})])
    res = runner.run(key, s, "--quiet-warnings")
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"
    assert res.stderr.strip() == ""


def test_quiet_warnings_keeps_log_lines(runner):
    key = basic_key(runner, {"B2": 1, "B3": 2}, {"B2": lit(5)}, ["B2", "B3"])
    s = sub(runner, {"B2": 1, "B3": 2})
    res = runner.run(key, s, "--quiet-warnings", "--log")
    assert res.returncode == 0, res.stderr
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert lines == ["LOG Budget.B2: literal CORRECT"]


def test_missing_checklist_warns_and_skips_sheet(runner):
    key = runner.make(
        "key.xlsx",
        [
            ("EvalManifest", {"A1": "name", "A2": "Ghost", "A3": "Budget"}),
            ("Budget_Checklist", {"A1": "number", "A2": "B2"}),
            ("Ghost", {"A1": 1}, {"A1": lit(50)}),
            ("Budget", {"B2": 1}, {"B2": lit(5)}),
        ],
    )
    s = runner.make("sub.xlsx", [("Ghost", {"A1": 1}), ("Budget", {"B2": 1})])
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 5 / 5"
    assert "Ghost_Checklist" in res.stderr


# ---------------------------------------------------------------- headers


def test_manifest_alternate_headers_and_leftmost(runner):
    # 'tab' is leftmost of the matching headers; 'sheet' column must be ignored
    key = runner.make(
        "key.xlsx",
        [
            (
                "EvalManifest",
                {"A1": "notes", "B1": "tab", "C1": "sheet", "A2": "ignore", "B2": "Real", "C2": "Decoy"},
            ),
            ("Real_Checklist", {"A1": "number", "A2": "A1"}),
            ("Decoy_Checklist", {"A1": "number", "A2": "A1"}),
            ("Real", {"A1": 1}, {"A1": lit(3)}),
            ("Decoy", {"A1": 1}, {"A1": lit(100)}),
        ],
    )
    s = runner.make("sub.xlsx", [("Real", {"A1": 1}), ("Decoy", {"A1": 1})])
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 3 / 3"


def test_manifest_header_sheet(runner):
    key = runner.make(
        "key.xlsx",
        [
            ("EvalManifest", {"A1": "weight", "B1": "sheet", "A2": 10, "B2": "S"}),
            ("S_Checklist", {"A1": "number", "A2": "A1"}),
            ("S", {"A1": "v"}, {"A1": lit(2)}),
        ],
    )
    s = runner.make("sub.xlsx", [("S", {"A1": "v"})])
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 2 / 2"


def test_checklist_alternate_headers_leftmost(runner):
    key = runner.make(
        "key.xlsx",
        [
            ("EvalManifest", {"A1": "name", "A2": "S"}),
            (
                "S_Checklist",
                {
                    "A1": "comment",
                    "B1": "cell-id",
                    "C1": "id",
                    "D1": "flags",
                    "A2": "whatever",
                    "B2": "A1",
                    "C2": "B1",
                    "B3": "A2",
                    "C3": "B2",
                    "D3": "manual",
                },
            ),
            ("S", {"A1": 1, "A2": 2, "B1": 3, "B2": 4}, {"A1": lit(1), "A2": lit(2), "B1": lit(30), "B2": lit(40)}),
        ],
    )
    s = runner.make("sub.xlsx", [("S", {"A1": 1, "A2": 2, "B1": 3, "B2": 4})])
    res = runner.run(key, s)
    assert res.returncode == 0, res.stderr
    assert score_line(res) == "Assignment Score: 1 / 1"


def test_checklist_header_id(runner):
    key = runner.make(
        "key.xlsx",
        [
            ("EvalManifest", {"A1": "name", "A2": "S"}),
            ("S_Checklist", {"A1": "flags", "B1": "id", "B2": "C5", "B3": "C6", "A3": "manual"}),
            ("S", {"C5": 1, "C6": 2}, {"C5": lit(4), "C6": lit(8)}),
        ],
    )
    s = runner.make("sub.xlsx", [("S", {"C5": 1, "C6": 2})])
    res = runner.run(key, s)
    assert score_line(res) == "Assignment Score: 4 / 4"


# ---------------------------------------------------------------- logging


def test_log_lines_in_order(runner):
    key = runner.make(
        "key.xlsx",
        [
            ("EvalManifest", {"A1": "name", "A2": "Second", "A3": "First"}),
            ("First_Checklist", {"A1": "number", "A2": "A1"}),
            ("Second_Checklist", {"A1": "number", "A2": "C3", "A3": "B2", "A4": "C3"}),
            ("First", {"A1": 1}, {"A1": lit(1)}),
            ("Second", {"B2": 2, "C3": 3}, {"B2": lit(1), "C3": lit(1)}),
        ],
    )
    s = runner.make("sub.xlsx", [("First", {"A1": 0}), ("Second", {"B2": 2, "C3": 3})])
    res = runner.run(key, s, "-l")
    assert res.returncode == 0, res.stderr
    logs = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert logs == [
        "LOG Second.C3: literal CORRECT",
        "LOG Second.B2: literal CORRECT",
        "LOG Second.C3: literal CORRECT",
        "LOG First.A1: literal INCORRECT",
    ]
    assert "LOG" not in res.stdout
    assert score_line(res) == "Assignment Score: 3 / 4"


def test_no_log_without_flag(runner):
    key = basic_key(runner, {"B2": 1}, {"B2": lit(5)}, ["B2"])
    s = sub(runner, {"B2": 1})
    res = runner.run(key, s)
    assert "LOG" not in res.stderr
    assert res.stderr.strip() == ""


# ---------------------------------------------------------------- errors


def test_missing_answer_key(runner, tmp_path):
    s = sub(runner, {"B2": 1})
    missing = tmp_path / "nope_key.xlsx"
    res = runner.run(missing, s)
    assert res.returncode == 1
    assert res.stdout == ""
    assert "nope_key.xlsx" in res.stderr


def test_missing_submission(runner, tmp_path):
    key = basic_key(runner, {"B2": 1}, {"B2": lit(5)}, ["B2"])
    missing = tmp_path / "nope_sub.xlsx"
    res = runner.run(key, missing)
    assert res.returncode == 1
    assert res.stdout == ""
    assert "nope_sub.xlsx" in res.stderr


def test_missing_manifest(runner):
    key = runner.make(
        "key.xlsx",
        [("Budget_Checklist", {"A1": "number", "A2": "B2"}), ("Budget", {"B2": 1}, {"B2": lit(5)})],
    )
    s = sub(runner, {"B2": 1})
    res = runner.run(key, s)
    assert res.returncode == 1
    assert res.stdout == ""
    assert "EvalManifest" in res.stderr


def test_invalid_coordinate_error(runner):
    key = basic_key(runner, {"B2": 1}, {"B2": lit(5)}, ["B2", "NOT_A_CELL"])
    s = sub(runner, {"B2": 1})
    res = runner.run(key, s)
    assert res.returncode == 1
    assert res.stdout == ""
    assert re.search(r"^Error:", res.stderr, re.M), res.stderr
    assert "Traceback" not in res.stderr


def test_invalid_coordinate_debug_traceback(runner):
    key = basic_key(runner, {"B2": 1}, {"B2": lit(5)}, ["B2", "NOT_A_CELL"])
    s = sub(runner, {"B2": 1})
    for flag in ("--debug", "-d"):
        res = runner.run(key, s, flag)
        assert res.returncode == 1
        assert res.stdout == ""
        assert "Traceback" in res.stderr


def test_debug_no_effect_on_success(runner):
    key = basic_key(runner, {"B2": 1}, {"B2": lit(5)}, ["B2"])
    s = sub(runner, {"B2": 1})
    res = runner.run(key, s, "--debug")
    assert res.returncode == 0
    assert res.stdout == "Assignment Score: 5 / 5\n"
    assert res.stderr.strip() == ""
