"""Acceptance tests for sheeteval checkpoint 5: cross-reference and boolean
rule kinds (`reference`, `reference_expr`, `result`, `boolean`)."""
import pytest

from conftest import build_key, build_submission, run_cli
from xlsx_builder import Formula


def ann(kind, points=5, tolerance=None, mode=None, alternates=None, target=None, depends=None):
    text = ""
    if alternates is not None:
        text += "alternates: [" + ", ".join(f'"{a}"' for a in alternates) + "]\n"
    text += f"rule:\n  kind: {kind}\n  points: {points}\n"
    if tolerance is not None:
        text += f"  tolerance: {tolerance}\n"
    if mode is not None:
        text += f"  mode: {mode}\n"
    if target is not None:
        text += f'  target: "{target}"\n'
    if depends is not None:
        text += "  depends: [" + ", ".join(f'"{d}"' for d in depends) + "]\n"
    return text


def make_case(tmp_path, key_cells, sub_cells, comments, checklist, sheet="Sheet1", manifest=None):
    """checklist: list of coords or (coord, flags) tuples."""
    rows = [["number", "flags"]]
    for entry in checklist:
        if isinstance(entry, tuple):
            rows.append([entry[0], entry[1]])
        else:
            rows.append([entry, None])
    key = build_key(
        tmp_path / "key.xlsx",
        graded=[(sheet, key_cells, comments)],
        checklists={sheet: rows},
        manifest=manifest,
    )
    sub = build_submission(tmp_path / "sub.xlsx", [(sheet, sub_cells)])
    return key, sub


def nonblank(text):
    return [l for l in text.splitlines() if l.strip()]


def run_report(tmp_path, key, sub, *extra):
    report = tmp_path / "report.txt"
    res = run_cli(key, sub, "--report-file", report, *extra)
    assert res.returncode == 0, res
    return res, nonblank(report.read_text(encoding="utf-8"))


def score(res):
    assert res.returncode == 0, res
    return res.stdout


# ================================================================ reference


def ref_case(tmp_path, sub_b2, key_b2=Formula("A1+A2", 3), kind="reference", **kw):
    key_cells = {"A1": 1, "A2": 2, "B2": key_b2}
    sub_cells = {"A1": 10, "A2": 20, "B2": sub_b2}
    for coord, val in kw.pop("key_extra", {}).items():
        key_cells[coord] = val
    return make_case(tmp_path, key_cells, sub_cells, {"B2": ann(kind, **kw)}, ["B2"])


def test_reference_plain_value_consistent_with_key_formula_passes(tmp_path):
    # Key formula A1+A2 evaluated with submission values = 30.
    key, sub = ref_case(tmp_path, 30)
    res = run_cli(key, sub)
    assert score(res) == "Assignment Score: 5 / 5\n"
    assert res.stderr == ""


def test_reference_key_value_itself_is_not_the_expected(tmp_path):
    # Submission matches the key's own value (3), not the formula over submission values.
    key, sub = ref_case(tmp_path, 3)
    res = run_cli(key, sub)
    assert score(res) == "Assignment Score: 0 / 5\n"


def test_reference_inconsistent_value_fails(tmp_path):
    key, sub = ref_case(tmp_path, 31)
    res = run_cli(key, sub)
    assert score(res) == "Assignment Score: 0 / 5\n"
    assert res.stderr == ""


def test_reference_submission_formula_is_evaluated(tmp_path):
    # Cached value is wrong, but the submission formula evaluates to 30.
    key, sub = ref_case(tmp_path, Formula("A1*3", 999))
    res = run_cli(key, sub)
    assert score(res) == "Assignment Score: 5 / 5\n"


def test_reference_submission_formula_cached_value_alone_not_enough(tmp_path):
    # Cached value is 30, but the formula evaluates to 200.
    key, sub = ref_case(tmp_path, Formula("A1*A2", 30))
    res = run_cli(key, sub)
    assert score(res) == "Assignment Score: 0 / 5\n"


def test_reference_with_function_formula(tmp_path):
    key_cells = {"A1": 1, "A2": 2, "A3": 3, "B2": Formula("SUM(A1:A3)*2", 12)}
    sub_cells = {"A1": 5, "A2": 6, "A3": 7, "B2": 36}
    key, sub = make_case(tmp_path, key_cells, sub_cells, {"B2": ann("reference")}, ["B2"])
    assert score(run_cli(key, sub)) == "Assignment Score: 5 / 5\n"


@pytest.mark.parametrize("value,expected", [(30.4, "5 / 5"), (29.5, "5 / 5"), (30.6, "0 / 5")])
def test_reference_tolerance(tmp_path, value, expected):
    key, sub = ref_case(tmp_path, value, tolerance=0.5)
    assert score(run_cli(key, sub)) == f"Assignment Score: {expected}\n"


def test_reference_no_tolerance_exact(tmp_path):
    key, sub = ref_case(tmp_path, 30.01)
    assert score(run_cli(key, sub)) == "Assignment Score: 0 / 5\n"


@pytest.mark.parametrize(
    "value,expected",
    [(30, "4 / 4"), (200, "4 / 4"), (-10, "4 / 4"), (99, "0 / 4")],
)
def test_reference_alternates(tmp_path, value, expected):
    key, sub = ref_case(
        tmp_path, value, points=4, alternates=["D5", "E5"],
        key_extra={"D5": Formula("A1*A2", 2), "E5": Formula("A1-A2", -1)},
    )
    assert score(run_cli(key, sub)) == f"Assignment Score: {expected}\n"


def test_reference_alternate_uses_submission_values_not_key_values(tmp_path):
    # Alternate D5 has key value 2 (=1*2); submitting 2 must not match.
    key, sub = ref_case(
        tmp_path, 2, points=4, alternates=["D5"],
        key_extra={"D5": Formula("A1*A2", 2)},
    )
    assert score(run_cli(key, sub)) == "Assignment Score: 0 / 4\n"


def test_reference_key_without_formula_warns_and_scores_zero(tmp_path):
    key_cells = {"A1": 1, "A2": 2, "B2": 3, "B3": 7}
    sub_cells = {"A1": 1, "A2": 2, "B2": 3, "B3": 7}
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("reference", points=5), "B3": ann("literal", points=2)}, ["B2", "B3"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 2 / 7\n"
    assert res.stderr.strip() != ""


def test_reference_unsupported_function_warns_and_scores_zero(tmp_path):
    key_cells = {"A1": 1, "A2": 2, "B2": Formula("MEDIAN(A1:A2)", 1.5), "B3": 7}
    sub_cells = {"A1": 1, "A2": 2, "B2": 1.5, "B3": 7}
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("reference", points=5), "B3": ann("literal", points=2)}, ["B2", "B3"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 2 / 7\n"
    assert "MEDIAN" in res.stderr


def test_reference_parse_error_warns_and_scores_zero(tmp_path):
    key_cells = {"A1": 1, "A2": 2, "B2": Formula("A1+*A2", 3), "B3": 7}
    sub_cells = {"A1": 1, "A2": 2, "B2": 3, "B3": 7}
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("reference", points=5), "B3": ann("literal", points=2)}, ["B2", "B3"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 2 / 7\n"
    assert res.stderr.strip() != ""


def test_reference_report_and_log(tmp_path):
    key, sub = ref_case(tmp_path, 30)
    res, lines = run_report(tmp_path, key, sub, "--log")
    assert res.stdout.splitlines()[-1] == "Assignment Score: 5 / 5"
    assert lines == [
        "Sheet 'Sheet1':",
        "  [CORRECT] B2 B2: 5 / 5",
        "Sheet 'Sheet1': 5 / 5",
        "Total: 5 / 5",
    ]
    assert "LOG Sheet1.B2: reference CORRECT" in res.stderr.splitlines()


# ================================================================ reference_expr


def test_reference_expr_formula_consistent_passes(tmp_path):
    key, sub = ref_case(tmp_path, Formula("A1+A2", 30), kind="reference_expr")
    res = run_cli(key, sub)
    assert score(res) == "Assignment Score: 5 / 5\n"
    assert res.stderr == ""


def test_reference_expr_different_formula_same_result_passes(tmp_path):
    key, sub = ref_case(tmp_path, Formula("A2+A1*1", 0), kind="reference_expr")
    assert score(run_cli(key, sub)) == "Assignment Score: 5 / 5\n"


def test_reference_expr_plain_value_fails_without_warning(tmp_path):
    key, sub = ref_case(tmp_path, 30, kind="reference_expr")
    res = run_cli(key, sub)
    assert score(res) == "Assignment Score: 0 / 5\n"
    assert res.stderr == ""


def test_reference_expr_wrong_formula_fails(tmp_path):
    key, sub = ref_case(tmp_path, Formula("A1*A2", 30), kind="reference_expr")
    assert score(run_cli(key, sub)) == "Assignment Score: 0 / 5\n"


def test_reference_expr_uses_evaluated_not_cached(tmp_path):
    key, sub = ref_case(tmp_path, Formula("A1*3", -1), kind="reference_expr")
    assert score(run_cli(key, sub)) == "Assignment Score: 5 / 5\n"


def test_reference_expr_tolerance(tmp_path):
    key, sub = ref_case(tmp_path, Formula("A1+A2+0.25", 0), kind="reference_expr", tolerance=0.5)
    assert score(run_cli(key, sub)) == "Assignment Score: 5 / 5\n"


@pytest.mark.parametrize(
    "formula,expected",
    [("A1+A2", "4 / 4"), ("A2*A1", "4 / 4"), ("A1-A2+0", "4 / 4"), ("A1/A2", "0 / 4")],
)
def test_reference_expr_alternates(tmp_path, formula, expected):
    key, sub = ref_case(
        tmp_path, Formula(formula, 0), kind="reference_expr", points=4,
        alternates=["D5", "E5"],
        key_extra={"D5": Formula("A1*A2", 2), "E5": Formula("A1-A2", -1)},
    )
    assert score(run_cli(key, sub)) == f"Assignment Score: {expected}\n"


def test_reference_expr_key_without_formula_warns_and_scores_zero(tmp_path):
    key_cells = {"A1": 1, "A2": 2, "B2": 3, "B3": 7}
    sub_cells = {"A1": 1, "A2": 2, "B2": Formula("A1+A2", 3), "B3": 7}
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("reference_expr", points=5), "B3": ann("literal", points=2)}, ["B2", "B3"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 2 / 7\n"
    assert res.stderr.strip() != ""


def test_reference_expr_penalty_plain_value_fails(tmp_path):
    key_cells = {"A1": 1, "A2": 2, "B2": Formula("A1+A2", 3), "B3": 7}
    sub_cells = {"A1": 1, "A2": 2, "B2": 3, "B3": 7}
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("reference_expr", points=3, mode="penalty"), "B3": ann("literal", points=2)},
        ["B2", "B3"],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: -1 / 2\n"
    assert lines[1] == "  [INCORRECT] B2 B2: -3 / 3"


# ================================================================ boolean


def bool_case(tmp_path, value, points=5, mode=None):
    sub_cells = {} if value is None else {"B2": value}
    return make_case(
        tmp_path, {"B2": True}, sub_cells, {"B2": ann("boolean", points=points, mode=mode)}, ["B2"],
    )


@pytest.mark.parametrize(
    "value",
    [True, 1, 2, -1, 0.5, -3.75, "true", "TRUE", "True", "yes", "YES", "Yes"],
)
def test_boolean_truthy_values_pass(tmp_path, value):
    key, sub = bool_case(tmp_path, value)
    res = run_cli(key, sub)
    assert score(res) == "Assignment Score: 5 / 5\n", (value, res)
    assert res.stderr == ""


@pytest.mark.parametrize(
    "value",
    [False, 0, 0.0, "false", "no", "NO", "y", "t", "1", "on", "ok", "truthy", "", None],
)
def test_boolean_falsy_values_fail_without_warning(tmp_path, value):
    key, sub = bool_case(tmp_path, value)
    res = run_cli(key, sub)
    assert score(res) == "Assignment Score: 0 / 5\n", (value, res)
    assert res.stderr == ""


def test_boolean_ignores_key_value(tmp_path):
    # Key holds FALSE, but a truthy submission still passes.
    key, sub = make_case(
        tmp_path, {"B2": False}, {"B2": "yes"}, {"B2": ann("boolean")}, ["B2"],
    )
    assert score(run_cli(key, sub)) == "Assignment Score: 5 / 5\n"


def test_boolean_penalty(tmp_path):
    key, sub = make_case(
        tmp_path, {"B2": True, "B3": True, "B4": 1},
        {"B2": True, "B3": "no", "B4": 1},
        {"B2": ann("boolean", points=2, mode="penalty"),
         "B3": ann("boolean", points=3, mode="penalty"),
         "B4": ann("literal", points=4)},
        ["B2", "B3", "B4"],
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 1 / 4\n"
    assert lines[1] == "  [CORRECT] B2 B2: 0 / 2"
    assert lines[2] == "  [INCORRECT] B3 B3: -3 / 3"


def test_boolean_log_line(tmp_path):
    key, sub = bool_case(tmp_path, 0)
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Sheet1.B2: boolean INCORRECT"
    ]


# ================================================================ result


def result_case(tmp_path, sub_value, target="D10", key_target=42, **kw):
    key_cells = {"B2": 0}
    if key_target is not None:
        key_cells["D10"] = key_target
    for coord, val in kw.pop("key_extra", {}).items():
        key_cells[coord] = val
    sub_cells = {"B2": sub_value, "D10": 0}
    return make_case(
        tmp_path, key_cells, sub_cells, {"B2": ann("result", target=target, **kw)}, ["B2"],
    )


def test_result_matches_target_passes(tmp_path):
    key, sub = result_case(tmp_path, 42)
    res = run_cli(key, sub)
    assert score(res) == "Assignment Score: 5 / 5\n"
    assert res.stderr == ""


def test_result_mismatch_fails(tmp_path):
    key, sub = result_case(tmp_path, 41)
    res = run_cli(key, sub)
    assert score(res) == "Assignment Score: 0 / 5\n"
    assert res.stderr == ""


def test_result_graded_key_value_is_not_expected(tmp_path):
    # Key B2 holds 0; submitting 0 must not pass because the target D10 holds 42.
    key, sub = result_case(tmp_path, 0)
    assert score(run_cli(key, sub)) == "Assignment Score: 0 / 5\n"


def test_result_target_formula_uses_key_value(tmp_path):
    key, sub = result_case(tmp_path, 42, key_target=Formula("6*7", 42))
    assert score(run_cli(key, sub)) == "Assignment Score: 5 / 5\n"


def test_result_submission_formula_cached_value(tmp_path):
    key, sub = result_case(tmp_path, Formula("40+2", 42))
    assert score(run_cli(key, sub)) == "Assignment Score: 5 / 5\n"


@pytest.mark.parametrize(
    "value,expected", [(42.5, "5 / 5"), (41.5, "5 / 5"), (42.75, "0 / 5")],
)
def test_result_tolerance(tmp_path, value, expected):
    key, sub = result_case(tmp_path, value, tolerance=0.5)
    assert score(run_cli(key, sub)) == f"Assignment Score: {expected}\n"


def test_result_no_tolerance_exact(tmp_path):
    key, sub = result_case(tmp_path, 42.001)
    assert score(run_cli(key, sub)) == "Assignment Score: 0 / 5\n"


def test_result_text_exact_equality(tmp_path):
    key, sub = result_case(tmp_path, "Paris", key_target="Paris")
    assert score(run_cli(key, sub)) == "Assignment Score: 5 / 5\n"


def test_result_text_mismatch(tmp_path):
    key, sub = result_case(tmp_path, "London", key_target="Paris")
    assert score(run_cli(key, sub)) == "Assignment Score: 0 / 5\n"


def test_result_tolerance_not_applied_to_text(tmp_path):
    key, sub = result_case(tmp_path, "42", tolerance=5)
    assert score(run_cli(key, sub)) == "Assignment Score: 0 / 5\n"


@pytest.mark.parametrize(
    "value,expected", [(42, "4 / 4"), (7, "4 / 4"), (8, "4 / 4"), (9, "0 / 4")],
)
def test_result_alternates(tmp_path, value, expected):
    key, sub = result_case(
        tmp_path, value, points=4, alternates=["E1", "E2"],
        key_extra={"E1": 7, "E2": 8},
    )
    assert score(run_cli(key, sub)) == f"Assignment Score: {expected}\n"


def test_result_alternates_with_tolerance(tmp_path):
    key, sub = result_case(
        tmp_path, 7.4, points=4, tolerance=0.5, alternates=["E1"], key_extra={"E1": 7},
    )
    assert score(run_cli(key, sub)) == "Assignment Score: 4 / 4\n"


def test_result_missing_target_warns_and_is_skipped(tmp_path):
    key_cells = {"B2": 42, "B3": 1, "D10": 42}
    sub_cells = {"B2": 42, "B3": 1}
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("result", points=5), "B3": ann("literal", points=2)}, ["B2", "B3"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 2 / 2\n"
    assert res.stderr.strip() != ""


def test_result_missing_target_quiet_warnings(tmp_path):
    key_cells = {"B2": 42, "B3": 1}
    sub_cells = {"B2": 42, "B3": 1}
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("result", points=5), "B3": ann("literal", points=2)}, ["B2", "B3"],
    )
    res = run_cli(key, sub, "--quiet-warnings")
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 2 / 2\n"
    assert res.stderr == ""


def test_result_target_cell_absent_in_key_warns_and_scores_zero(tmp_path):
    key_cells = {"B2": 42, "B3": 1}
    sub_cells = {"B2": 42, "B3": 1, "Z99": 42}
    key, sub = make_case(
        tmp_path, key_cells, sub_cells,
        {"B2": ann("result", points=5, target="Z99"), "B3": ann("literal", points=2)},
        ["B2", "B3"],
    )
    res = run_cli(key, sub)
    assert res.returncode == 0, res
    assert res.stdout == "Assignment Score: 2 / 7\n"
    assert res.stderr.strip() != ""


def test_result_report_line(tmp_path):
    key, sub = result_case(tmp_path, 41)
    res, lines = run_report(tmp_path, key, sub)
    assert lines == [
        "Sheet 'Sheet1':",
        "  [INCORRECT] B2 B2: 0 / 5",
        "Sheet 'Sheet1': 0 / 5",
        "Total: 0 / 5",
    ]


# ================================================================ interactions


def mixed_case(tmp_path, checklist, comments=None, sub_override=None, manifest=None):
    """B2: reference (A1+A2), B3: result (target D10=42), B4: boolean, B5: reference_expr."""
    key_cells = {
        "A1": 1, "A2": 2,
        "B2": Formula("A1+A2", 3),
        "B3": 0,
        "B4": True,
        "B5": Formula("A1*A2", 2),
        "D10": 42,
    }
    sub_cells = {"A1": 10, "A2": 20, "B2": 30, "B3": 42, "B4": "yes", "B5": Formula("A2*A1", 200)}
    sub_cells.update(sub_override or {})
    if comments is None:
        comments = {
            "B2": ann("reference", points=1),
            "B3": ann("result", points=2, target="D10"),
            "B4": ann("boolean", points=4),
            "B5": ann("reference_expr", points=8),
        }
    return make_case(tmp_path, key_cells, sub_cells, comments, checklist, manifest=manifest)


def test_all_new_kinds_together(tmp_path):
    key, sub = mixed_case(tmp_path, ["B2", "B3", "B4", "B5"])
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 15 / 15\n"
    assert res.stderr == ""
    assert lines == [
        "Sheet 'Sheet1':",
        "  [CORRECT] B2 B2: 1 / 1",
        "  [CORRECT] B3 B3: 2 / 2",
        "  [CORRECT] B4 B4: 4 / 4",
        "  [CORRECT] B5 B5: 8 / 8",
        "Sheet 'Sheet1': 15 / 15",
        "Total: 15 / 15",
    ]


def test_new_kinds_log_lines(tmp_path):
    key, sub = mixed_case(tmp_path, ["B2", "B3", "B4", "B5"], sub_override={"B4": "no"})
    res = run_cli(key, sub, "--log")
    assert res.returncode == 0, res
    assert [l for l in res.stderr.splitlines() if l.startswith("LOG ")] == [
        "LOG Sheet1.B2: reference CORRECT",
        "LOG Sheet1.B3: result CORRECT",
        "LOG Sheet1.B4: boolean INCORRECT",
        "LOG Sheet1.B5: reference_expr CORRECT",
    ]


@pytest.mark.parametrize("failing", ["B2", "B3", "B4", "B5"])
def test_fatal_new_kind_failure_halts(tmp_path, failing):
    bad = {"B2": 31, "B3": 41, "B4": "no", "B5": 200}[failing]
    order = ["B2", "B3", "B4", "B5"]
    checklist = [(c, "F" if c == failing else None) for c in order]
    key, sub = mixed_case(tmp_path, checklist, sub_override={failing: bad})
    res, lines = run_report(tmp_path, key, sub)
    idx = order.index(failing)
    points = {"B2": 1, "B3": 2, "B4": 4, "B5": 8}
    earned = sum(points[c] for c in order[:idx])
    assert res.stdout == f"Assignment Score: {earned} / 15\n"
    assert lines[1 + idx] == f"  [INCORRECT] {failing} {failing}: 0 / {points[failing]}"
    for j, c in enumerate(order[idx + 1:], start=idx + 2):
        assert lines[j] == f"  [SKIPPED] {c} {c}: 0 / {points[c]}"


def test_fatal_new_kind_pass_does_not_halt(tmp_path):
    key, sub = mixed_case(tmp_path, [("B2", "F"), ("B3", "F"), ("B4", "F"), ("B5", None)])
    assert score(run_cli(key, sub)) == "Assignment Score: 15 / 15\n"


def test_concealed_new_kinds(tmp_path):
    key, sub = mixed_case(
        tmp_path, [("B2", "C"), ("B3", "C"), ("B4", "c"), ("B5", "C")],
        sub_override={"B4": 0},
    )
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 11 / 15\n"
    assert lines == [
        "Sheet 'Sheet1':",
        "  [CORRECT] B2 [concealed]: 1 / 1",
        "  [CORRECT] B3 [concealed]: 2 / 2",
        "  [INCORRECT] B4 [concealed]: 0 / 4",
        "  [CORRECT] B5 [concealed]: 8 / 8",
        "Sheet 'Sheet1': 11 / 15",
        "Total: 11 / 15",
    ]


def test_prereq_gates_new_kinds(tmp_path):
    comments = {
        "B2": ann("reference", points=1),
        "B3": ann("result", points=2, target="D10", depends=["B2"]),
        "B4": ann("boolean", points=4, depends=["B2"]),
        "B5": ann("reference_expr", points=8, depends=["B2"]),
    }
    key, sub = mixed_case(tmp_path, ["B2", "B3", "B4", "B5"], comments=comments,
                          sub_override={"B2": 31})
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 0 / 15\n"
    assert lines[1:5] == [
        "  [INCORRECT] B2 B2: 0 / 1",
        "  [PREREQ] B3 B3: 0 / 2 (requires B2)",
        "  [PREREQ] B4 B4: 0 / 4 (requires B2)",
        "  [PREREQ] B5 B5: 0 / 8 (requires B2)",
    ]


def test_prereq_on_new_kind_met(tmp_path):
    comments = {
        "B2": ann("reference", points=1),
        "B3": ann("result", points=2, target="D10", depends=["B2"]),
        "B4": ann("boolean", points=4, depends=["B3"]),
        "B5": ann("reference_expr", points=8, depends=["B4"]),
    }
    key, sub = mixed_case(tmp_path, ["B2", "B3", "B4", "B5"], comments=comments)
    assert score(run_cli(key, sub)) == "Assignment Score: 15 / 15\n"


def test_prereq_on_failed_boolean_gates(tmp_path):
    comments = {
        "B2": ann("reference", points=1),
        "B3": ann("result", points=2, target="D10"),
        "B4": ann("boolean", points=4),
        "B5": ann("reference_expr", points=8, depends=["B4"]),
    }
    key, sub = mixed_case(tmp_path, ["B2", "B3", "B4", "B5"], comments=comments,
                          sub_override={"B4": "nope"})
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 3 / 15\n"
    assert lines[4] == "  [PREREQ] B5 B5: 0 / 8 (requires B4)"


@pytest.mark.parametrize("min_score,expected", [(7, "7 / 15"), (8, "0 / 15")])
def test_threshold_includes_new_kinds(tmp_path, min_score, expected):
    # B5 (reference_expr, 8 pts) fails because a plain value is submitted: 7 earned.
    key, sub = mixed_case(
        tmp_path, ["B2", "B3", "B4", "B5"], sub_override={"B5": 200},
        manifest=[["name", "min-score"], ["Sheet1", min_score]],
    )
    assert score(run_cli(key, sub)) == f"Assignment Score: {expected}\n"


def test_penalty_new_kinds(tmp_path):
    comments = {
        "B2": ann("reference", points=1, mode="penalty"),
        "B3": ann("result", points=2, target="D10", mode="penalty"),
        "B4": ann("boolean", points=4),
        "B5": ann("reference_expr", points=8),
    }
    key, sub = mixed_case(tmp_path, ["B2", "B3", "B4", "B5"], comments=comments,
                          sub_override={"B3": 0})
    res, lines = run_report(tmp_path, key, sub)
    assert res.stdout == "Assignment Score: 10 / 12\n"
    assert lines[1] == "  [CORRECT] B2 B2: 0 / 1"
    assert lines[2] == "  [INCORRECT] B3 B3: -2 / 2"


def test_detailed_output_new_kinds(tmp_path):
    key, sub = mixed_case(tmp_path, ["B2", "B3", "B4", "B5"], sub_override={"B2": 3})
    res = run_cli(key, sub, "--detailed")
    assert res.returncode == 0, res
    assert nonblank(res.stdout) == [
        "Sheet 'Sheet1':",
        "  [INCORRECT] B2 B2: 0 / 1",
        "  [CORRECT] B3 B3: 2 / 2",
        "  [CORRECT] B4 B4: 4 / 4",
        "  [CORRECT] B5 B5: 8 / 8",
        "Sheet 'Sheet1': 14 / 15",
        "Total: 14 / 15",
        "Assignment Score: 14 / 15",
    ]
