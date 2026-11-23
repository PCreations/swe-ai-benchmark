"""Acceptance tests for sheeteval checkpoint 1 (literal rules, manifest, checklist)."""
import re

from conftest import build_key, build_submission, run_cli
from xlsx_builder import Formula, rule

SCORE_RE = re.compile(r"^Assignment Score: (\S+) / (\S+)$")


def score_line(res):
    lines = res.stdout.splitlines()
    assert len(lines) == 1, res
    m = SCORE_RE.match(lines[0])
    assert m, res
    return m.group(1), m.group(2)


def make_case(tmp_path, key_cells, sub_cells, comments, checklist, sheet="Sheet1"):
    """Single graded sheet. checklist: list of rows (no header) for 'number'(,flags)."""
    has_flags = any(len(r) > 1 for r in checklist)
    header = ["number", "flags"] if has_flags else ["number"]
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[(sheet, key_cells, comments)],
        checklists={sheet: [header] + [list(r) for r in checklist]},
    )
    sub = build_submission(tmp_path / "sub.xlsx", [(sheet, sub_cells)])
    return key, sub


# ---------------------------------------------------------------- basics


def test_literal_number_match_earns_points(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 42}, {"B2": 42}, {"B2": rule(points=5)}, [["B2"]])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"


def test_literal_number_mismatch_earns_zero(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 42}, {"B2": 41}, {"B2": rule(points=5)}, [["B2"]])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"


def test_literal_string_match_and_case_sensitive_mismatch(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"A1": "Total", "A2": "Revenue"},
        {"A1": "Total", "A2": "revenue"},
        {"A1": rule(points=3), "A2": rule(points=4)},
        [["A1"], ["A2"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("3", "7")


def test_type_sensitive_number_vs_string(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": "1"}, {"B2": rule(points=5)}, [["B2"]])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("0", "5")


def test_type_sensitive_string_vs_number(tmp_path):
    key, sub = make_case(tmp_path, {"B2": "1"}, {"B2": 1}, {"B2": rule(points=5)}, [["B2"]])
    res = run_cli(key, sub)
    assert score_line(res) == ("0", "5")


def test_type_sensitive_boolean_vs_number(tmp_path):
    key, sub = make_case(tmp_path, {"B2": True}, {"B2": 1}, {"B2": rule(points=5)}, [["B2"]])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("0", "5")


def test_boolean_match(tmp_path):
    key, sub = make_case(tmp_path, {"B2": False}, {"B2": False}, {"B2": rule(points=2)}, [["B2"]])
    res = run_cli(key, sub)
    assert score_line(res) == ("2", "2")


def test_missing_submission_cell_is_incorrect(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 10}, {"C3": 10}, {"B2": rule(points=5)}, [["B2"]])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("0", "5")


def test_computed_values_used_not_formulas(tmp_path):
    # Key holds a formula whose cached value is 30; the submission typed 30.
    # Also the submission holds a formula (different text) evaluating to the key value.
    key, sub = make_case(
        tmp_path,
        {"A1": 10, "A2": 20, "A3": Formula("SUM(A1:A2)", 30), "B1": 7},
        {"A1": 10, "A2": 20, "A3": 30, "B1": Formula("3+4", 7)},
        {"A3": rule(points=5), "B1": rule(points=2)},
        [["A3"], ["B1"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("7", "7")


def test_stdout_is_exactly_one_line(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 3},
        {"B2": rule(points=1), "B3": rule(points=1)}, [["B2"], ["B3"]],
    )
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 1 / 2\n"


# ---------------------------------------------------------------- multi-sheet / headers


def test_multiple_sheets_sum_up(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[
            ("Budget", {"B2": 100, "B3": 200}, {"B2": rule(points=5), "B3": rule(points=5)}),
            ("Report", {"C1": "ok"}, {"C1": rule(points=10)}),
        ],
        checklists={"Budget": [["number"], ["B2"], ["B3"]], "Report": [["number"], ["C1"]]},
    )
    sub = build_submission(
        tmp_path / "sub.xlsx",
        [("Budget", {"B2": 100, "B3": 999}), ("Report", {"C1": "ok"})],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 15 / 20\n"


def test_sheets_not_in_manifest_are_not_graded(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[
            ("Budget", {"B2": 1}, {"B2": rule(points=5)}),
            ("Extra", {"B2": 1}, {"B2": rule(points=50)}),
        ],
        checklists={"Budget": [["number"], ["B2"]], "Extra": [["number"], ["B2"]]},
        manifest=[["name"], ["Budget"]],
    )
    sub = build_submission(tmp_path / "sub.xlsx", [("Budget", {"B2": 1}), ("Extra", {"B2": 1})])
    res = run_cli(key, sub)
    assert score_line(res) == ("5", "5")


def test_manifest_alternative_header_and_extra_columns(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[("Data", {"A1": 3}, {"A1": rule(points=4)})],
        checklists={"Data": [["notes", "cell-id", "weight"], ["x", "A1", "zz"]]},
        manifest=[["comment", "tab", "other"], ["ignored", "Data", "foo"]],
    )
    sub = build_submission(tmp_path / "sub.xlsx", [("Data", {"A1": 3})])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("4", "4")


def test_manifest_sheet_header(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[("Data", {"A1": 3}, {"A1": rule(points=4)})],
        checklists={"Data": [["id"], ["A1"]]},
        manifest=[["sheet"], ["Data"]],
    )
    sub = build_submission(tmp_path / "sub.xlsx", [("Data", {"A1": 3})])
    res = run_cli(key, sub)
    assert score_line(res) == ("4", "4")


def test_manifest_leftmost_matching_header_wins(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[
            ("Alpha", {"A1": 1}, {"A1": rule(points=2)}),
            ("Beta", {"A1": 1}, {"A1": rule(points=7)}),
        ],
        checklists={"Alpha": [["number"], ["A1"]], "Beta": [["number"], ["A1"]]},
        manifest=[["tab", "name"], ["Alpha", "Beta"]],
    )
    sub = build_submission(tmp_path / "sub.xlsx", [("Alpha", {"A1": 1}), ("Beta", {"A1": 1})])
    res = run_cli(key, sub)
    assert score_line(res) == ("2", "2")


def test_checklist_leftmost_matching_header_wins(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[("S", {"A1": 1, "B1": 1}, {"A1": rule(points=2), "B1": rule(points=9)})],
        checklists={"S": [["id", "number"], ["A1", "B1"]]},
    )
    sub = build_submission(tmp_path / "sub.xlsx", [("S", {"A1": 1, "B1": 1})])
    res = run_cli(key, sub)
    assert score_line(res) == ("2", "2")


def test_duplicate_coordinates_evaluated_independently(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 5}, {"B2": 5}, {"B2": rule(points=3)}, [["B2"], ["B2"]])
    res = run_cli(key, sub, "--log")
    assert score_line(res) == ("6", "6")
    log_lines = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert log_lines == ["LOG Sheet1.B2: literal CORRECT", "LOG Sheet1.B2: literal CORRECT"]


# ---------------------------------------------------------------- manual rules


def test_manual_rule_excluded(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2},
        {"B2": 1, "B3": 2},
        {"B2": rule(points=5), "B3": rule(points=10)},
        [["B2", ""], ["B3", "manual"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("5", "5")


def test_manual_flag_case_insensitive_and_not_logged(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2},
        {"B2": 1, "B3": 999},
        {"B2": rule(points=5), "B3": rule(points=10)},
        [["B2", None], ["B3", "MaNuAl"]],
    )
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    assert score_line(res) == ("5", "5")
    log_lines = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert log_lines == ["LOG Sheet1.B2: literal CORRECT"]


def test_all_manual_gives_zero_over_zero(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1}, {"B2": 1}, {"B2": rule(points=5)}, [["B2", "manual"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 0\n"


# ---------------------------------------------------------------- skipped rules / warnings


def test_missing_annotation_skipped_with_warning(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 2}, {"B2": rule(points=5)}, [["B2"], ["B3"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("5", "5")
    assert res.stderr.strip() != ""


def test_invalid_yaml_annotation_skipped_with_warning(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2},
        {"B2": 1, "B3": 2},
        {"B2": rule(points=5), "B3": "rule: [unclosed\n  kind: : literal"},
        [["B2"], ["B3"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("5", "5")
    assert res.stderr.strip() != ""


def test_incomplete_rule_annotations_skipped(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
        {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
        {
            "B2": rule(points=5),
            "B3": "rule:\n  kind: literal\n",  # missing points
            "B4": "rule:\n  points: 3\n",  # missing kind
            "B5": "kind: literal\npoints: 4\n",  # no rule block
        },
        [["B2"], ["B3"], ["B4"], ["B5"]],
    )
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    assert score_line(res) == ("5", "5")
    log_lines = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert log_lines == ["LOG Sheet1.B2: literal CORRECT"]


def test_unknown_kind_skipped_with_warning(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2},
        {"B2": 1, "B3": 2},
        {"B2": rule(points=5), "B3": rule(kind="fuzzy", points=10)},
        [["B2"], ["B3"]],
    )
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    assert score_line(res) == ("5", "5")
    non_log = [l for l in res.stderr.splitlines() if l.strip() and not l.startswith("LOG ")]
    assert non_log, res
    log_lines = [l for l in res.stderr.splitlines() if l.startswith("LOG ")]
    assert log_lines == ["LOG Sheet1.B2: literal CORRECT"]


def test_annotation_extra_fields_ignored(tmp_path):
    ann = "title: something\nrule:\n  kind: literal\n  points: 6\n  tolerance: 3\n  note: hi\n"
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": 1}, {"B2": ann}, [["B2"]])
    res = run_cli(key, sub, "--quiet-warnings")
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 6 / 6\n"


def test_missing_checklist_warns_and_skips_sheet(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[
            ("Budget", {"B2": 1}, {"B2": rule(points=5)}),
            ("Summary", {"B2": 1}, {"B2": rule(points=8)}),
        ],
        checklists={"Summary": [["number"], ["B2"]]},
    )
    sub = build_submission(tmp_path / "sub.xlsx", [("Budget", {"B2": 1}), ("Summary", {"B2": 1})])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert score_line(res) == ("8", "8")
    assert "Budget_Checklist" in res.stderr


def test_quiet_warnings_suppresses_all_warnings(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[
            ("Budget", {"B2": 1}, {"B2": rule(points=5)}),
            ("Summary", {"B2": 1, "B3": 2, "B4": 3, "B5": 4},
             {"B2": rule(points=8), "B4": "rule: [bad", "B5": rule(kind="nope", points=2)}),
        ],
        checklists={"Summary": [["number"], ["B2"], ["B3"], ["B4"], ["B5"]]},
    )
    sub = build_submission(
        tmp_path / "sub.xlsx",
        [("Budget", {"B2": 1}), ("Summary", {"B2": 1, "B3": 2, "B4": 3, "B5": 4})],
    )
    loud = run_cli(key, sub)
    assert loud.returncode == 0, loud
    assert loud.stderr.strip() != ""
    quiet = run_cli(key, sub, "--quiet-warnings")
    assert quiet.returncode == 0, quiet
    assert quiet.stderr == ""
    assert quiet.stdout == "Assignment Score: 8 / 8\n"


def test_quiet_warnings_keeps_log_lines(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 2}, {"B2": 1, "B3": 2}, {"B2": rule(points=5)}, [["B2"], ["B3"]],
    )
    res = run_cli(key, sub, "--quiet-warnings", "--log")
    assert res.returncode == 0, res
    assert res.stderr.splitlines() == ["LOG Sheet1.B2: literal CORRECT"]


def test_no_warnings_on_clean_run(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": 1}, {"B2": rule(points=5)}, [["B2"]])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stderr == ""


# ---------------------------------------------------------------- logging


def test_log_lines_in_evaluation_order_across_sheets(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[
            ("First", {"C3": 1, "A1": "x"}, {"C3": rule(points=1), "A1": rule(points=1)}),
            ("Second", {"B2": 2.5}, {"B2": rule(points=1)}),
        ],
        checklists={"Second": [["number"], ["B2"]], "First": [["number"], ["C3"], ["A1"]]},
        manifest=[["name"], ["Second"], ["First"]],
    )
    sub = build_submission(
        tmp_path / "sub.xlsx",
        [("First", {"C3": 1, "A1": "y"}), ("Second", {"B2": 2.5})],
    )
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    assert res.stderr.splitlines() == [
        "LOG Second.B2: literal CORRECT",
        "LOG First.C3: literal CORRECT",
        "LOG First.A1: literal INCORRECT",
    ]
    assert score_line(res) == ("2", "3")


def test_short_log_flag(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": 2}, {"B2": rule(points=5)}, [["B2"]])
    res = run_cli(key, sub, "-l")
    assert res.returncode == 0, res
    assert res.stderr.splitlines() == ["LOG Sheet1.B2: literal INCORRECT"]


def test_no_log_without_flag(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": 2}, {"B2": rule(points=5)}, [["B2"]])
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 0 / 5\n"
    assert "LOG " not in res.stderr


def test_options_before_positionals(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": 1}, {"B2": rule(points=5)}, [["B2"]])
    res = run_cli("--log", key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 5 / 5\n"
    assert res.stderr.splitlines() == ["LOG Sheet1.B2: literal CORRECT"]


# ---------------------------------------------------------------- numeric rendering / score file


def test_fractional_points_rendering(tmp_path):
    key, sub = make_case(
        tmp_path,
        {"B2": 1, "B3": 2, "B4": 3},
        {"B2": 1, "B3": 0, "B4": 3},
        {"B2": rule(points=1.5), "B3": rule(points=1.25), "B4": rule(points=2)},
        [["B2"], ["B3"], ["B4"]],
    )
    res = run_cli(key, sub)
    assert res.stdout == "Assignment Score: 3.5 / 4.75\n"


def test_whole_float_points_render_as_integer(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 1}, {"B2": 1, "B3": 1},
        {"B2": rule(points=2.5), "B3": rule(points=2.5)}, [["B2"], ["B3"]],
    )
    score_file = tmp_path / "score.txt"
    res = run_cli(key, sub, "--score-file", score_file)
    assert res.stdout == "Assignment Score: 5 / 5\n"
    assert score_file.read_text() == "5\n"


def test_score_file_contains_earned_score(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1, "B3": 1}, {"B2": 1, "B3": 0},
        {"B2": rule(points=7), "B3": rule(points=3)}, [["B2"], ["B3"]],
    )
    score_file = tmp_path / "out" / "score.txt"
    score_file.parent.mkdir()
    res = run_cli(key, sub, "--score-file", score_file)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 7 / 10\n"
    assert score_file.read_text() == "7\n"


def test_score_file_fractional(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1}, {"B2": 1}, {"B2": rule(points=2.75)}, [["B2"]],
    )
    score_file = tmp_path / "score.txt"
    res = run_cli(key, sub, "--score-file", score_file)
    assert res.returncode == 0, res
    assert score_file.read_text() == "2.75\n"
    assert res.stdout == "Assignment Score: 2.75 / 2.75\n"


def test_score_file_zero(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": 2}, {"B2": rule(points=4)}, [["B2"]])
    score_file = tmp_path / "score.txt"
    res = run_cli(key, sub, "--score-file", score_file)
    assert res.returncode == 0, res
    assert score_file.read_text() == "0\n"


def test_no_score_file_without_flag(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": 1}, {"B2": rule(points=4)}, [["B2"]])
    before = sorted(p.name for p in tmp_path.iterdir())
    res = run_cli(key, sub, cwd=tmp_path)
    assert res.returncode == 0, res
    assert sorted(p.name for p in tmp_path.iterdir()) == before


# ---------------------------------------------------------------- fatal errors


def test_missing_answer_key_file(tmp_path):
    sub = build_submission(tmp_path / "sub.xlsx", [("Sheet1", {"B2": 1})])
    missing = tmp_path / "no_such_key.xlsx"
    res = run_cli(missing, sub)
    assert res.returncode == 1, res
    assert res.stdout == ""
    assert "no_such_key.xlsx" in res.stderr


def test_missing_submission_file(tmp_path):
    key, _ = make_case(tmp_path, {"B2": 1}, {"B2": 1}, {"B2": rule(points=4)}, [["B2"]])
    missing = tmp_path / "ghost_submission.xlsx"
    res = run_cli(key, missing)
    assert res.returncode == 1, res
    assert res.stdout == ""
    assert "ghost_submission.xlsx" in res.stderr


def test_missing_eval_manifest(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[("Sheet1", {"B2": 1}, {"B2": rule(points=5)})],
        checklists={"Sheet1": [["number"], ["B2"]]},
        include_manifest=False,
    )
    sub = build_submission(tmp_path / "sub.xlsx", [("Sheet1", {"B2": 1})])
    res = run_cli(key, sub)
    assert res.returncode == 1, res
    assert res.stdout == ""
    assert "EvalManifest" in res.stderr


def test_missing_eval_manifest_not_suppressed_by_quiet(tmp_path):
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[("Sheet1", {"B2": 1}, {"B2": rule(points=5)})],
        checklists={"Sheet1": [["number"], ["B2"]]},
        include_manifest=False,
    )
    sub = build_submission(tmp_path / "sub.xlsx", [("Sheet1", {"B2": 1})])
    res = run_cli(key, sub, "--quiet-warnings")
    assert res.returncode == 1, res
    assert "EvalManifest" in res.stderr


def test_invalid_coordinate_without_debug(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1}, {"B2": 1}, {"B2": rule(points=4)}, [["B2"], ["not a cell!"]],
    )
    res = run_cli(key, sub)
    assert res.returncode == 1, res
    assert any(l.startswith("Error:") for l in res.stderr.splitlines()), res
    assert "Traceback" not in res.stderr
    assert "Assignment Score" not in res.stdout


def test_invalid_coordinate_with_debug(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1}, {"B2": 1}, {"B2": rule(points=4)}, [["B2"], ["1A"]],
    )
    res = run_cli(key, sub, "--debug")
    assert res.returncode == 1, res
    assert "Traceback (most recent call last)" in res.stderr
    assert "Assignment Score" not in res.stdout


def test_invalid_coordinate_with_short_debug(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": 1}, {"B2": 1}, {"B2": rule(points=4)}, [["ZZ"]],
    )
    res = run_cli(key, sub, "-d")
    assert res.returncode == 1, res
    assert "Traceback (most recent call last)" in res.stderr


def test_debug_has_no_effect_on_success(tmp_path):
    key, sub = make_case(tmp_path, {"B2": 1}, {"B2": 1}, {"B2": rule(points=4)}, [["B2"]])
    plain = run_cli(key, sub)
    dbg = run_cli(key, sub, "--debug")
    assert dbg.returncode == plain.returncode == 0
    assert dbg.stdout == plain.stdout == "Assignment Score: 4 / 4\n"
    assert dbg.stderr == plain.stderr == ""
