"""Checkpoint 3: `branch` step (conditional routing to sub-pipelines)."""
import pytest

from test_execute import run_exec, body, assert_data
from conftest import _run


def assert_err(r, code, path=None, path_prefix=None, codes=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert isinstance(r.json, dict), r.stdout
    assert r.json["status"] == "error", r.json
    if codes is not None:
        assert r.json["error_code"] in codes, r.json
    else:
        assert r.json["error_code"] == code, r.json
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:"), r.json
    assert "data" not in r.json
    if path is not None:
        assert r.json["path"] == path, r.json
    if path_prefix is not None:
        assert r.json["path"].startswith(path_prefix), r.json


def tag(value):
    return {"op": "map", "as": "tag", "expr": f'"{value}"'}


def branch(*branches, merge=None):
    step = {"op": "branch", "branches": list(branches)}
    if merge is not None:
        step["merge"] = merge
    return step


def br(when, steps, id_=None):
    b = {"when": when, "steps": steps}
    if id_ is not None:
        b["id"] = id_
    return b


# ---------------------------------------------------------------- spec examples

def test_example_basic_routing_with_otherwise():
    r = run_exec(body(
        [branch(
            br("price < 20", [tag("cheap")], "cheap"),
            br("otherwise", [tag("premium")], "otherwise"),
            merge={"strategy": "concat"},
        )],
        [{"id": 1, "price": 10}, {"id": 2, "price": 25}, {"id": 3, "price": 5}],
    ))
    assert_data(r, [
        {"id": 1, "price": 10, "tag": "cheap"},
        {"id": 3, "price": 5, "tag": "cheap"},
        {"id": 2, "price": 25, "tag": "premium"},
    ], rows_in=3)


def test_example_error_path_inside_branch():
    r = run_exec(body(
        [branch(
            br("qty >= 1", [{"op": "select", "columns": ["id", "missing"]}], "s1"),
            br("otherwise", [], "otherwise"),
            merge={"strategy": "concat"},
        )],
        [{"id": 1, "qty": 2}],
    ))
    assert_err(r, "MISSING_COLUMN",
               path="pipeline.steps[0].branches[0].steps[0].columns[1]")


def test_example_error_path_inside_branch_without_execute():
    r = _run(body(
        [branch(
            br("qty >= 1", [{"op": "select", "columns": ["id", "missing"]}], "s1"),
            br("otherwise", [], "otherwise"),
            merge={"strategy": "concat"},
        )],
        [{"id": 1, "qty": 2}],
    ))
    assert_err(r, "MISSING_COLUMN",
               path="pipeline.steps[0].branches[0].steps[0].columns[1]")


# ---------------------------------------------------------------- semantics

DATA = [
    {"id": 1, "x": 5},
    {"id": 2, "x": 15},
    {"id": 3, "x": 25},
    {"id": 4, "x": 8},
    {"id": 5, "x": 30},
]


def ids(r):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    assert r.json["metrics"]["rows_out"] == len(r.json["data"])
    return [row["id"] for row in r.json["data"]]


def test_concat_in_branch_declaration_order():
    r = run_exec(body(
        [branch(
            br("x >= 20", [tag("high")], "high"),
            br("x >= 10", [tag("mid")], "mid"),
            br("otherwise", [tag("low")]),
        )],
        DATA,
    ))
    assert_data(r, [
        {"id": 3, "x": 25, "tag": "high"},
        {"id": 5, "x": 30, "tag": "high"},
        {"id": 2, "x": 15, "tag": "mid"},
        {"id": 1, "x": 5, "tag": "low"},
        {"id": 4, "x": 8, "tag": "low"},
    ], rows_in=5)


def test_first_match_wins_row_appears_once():
    r = run_exec(body(
        [branch(
            br("x > 10", [tag("a")], "A"),
            br("x > 0", [tag("b")], "B"),
        )],
        DATA,
    ))
    assert_data(r, [
        {"id": 2, "x": 15, "tag": "a"},
        {"id": 3, "x": 25, "tag": "a"},
        {"id": 5, "x": 30, "tag": "a"},
        {"id": 1, "x": 5, "tag": "b"},
        {"id": 4, "x": 8, "tag": "b"},
    ], rows_in=5)


def test_unmatched_rows_dropped_without_otherwise():
    r = run_exec(body([branch(br("x > 20", []))], DATA))
    assert_data(r, [{"id": 3, "x": 25}, {"id": 5, "x": 30}], rows_in=5)


def test_no_row_matches_gives_empty_output():
    r = run_exec(body([branch(br("x > 1000", [tag("big")]))], DATA))
    assert_data(r, [], rows_in=5)


def test_merge_defaults_to_concat_when_missing():
    r = run_exec(body(
        [branch(br("x < 10", [tag("s")]), br("otherwise", [tag("l")]))],
        [{"id": 1, "x": 50}, {"id": 2, "x": 1}],
    ))
    assert_data(r, [
        {"id": 2, "x": 1, "tag": "s"},
        {"id": 1, "x": 50, "tag": "l"},
    ], rows_in=2)


def test_branch_ids_are_optional():
    r = run_exec(body(
        [branch({"when": "x < 10", "steps": [tag("s")]},
                {"when": "otherwise", "steps": []})],
        [{"id": 1, "x": 50}, {"id": 2, "x": 1}],
    ))
    assert_data(r, [{"id": 2, "x": 1, "tag": "s"}, {"id": 1, "x": 50}], rows_in=2)


def test_only_otherwise_branch_passes_everything():
    r = run_exec(body([branch(br("otherwise", [tag("all")]))], DATA[:2]))
    assert_data(r, [
        {"id": 1, "x": 5, "tag": "all"},
        {"id": 2, "x": 15, "tag": "all"},
    ], rows_in=2)


def test_null_or_missing_field_condition_falls_through():
    r = run_exec(body(
        [branch(br("x > 10", [tag("big")]), br("otherwise", [tag("other")]))],
        [{"id": 1, "x": None}, {"id": 2}, {"id": 3, "x": 11}],
    ))
    assert ids(r) == [3, 1, 2]
    assert [row["tag"] for row in r.json["data"]] == ["big", "other", "other"]


def test_branch_steps_filter_and_limit_apply_per_branch():
    r = run_exec(body(
        [branch(
            br("x >= 10", [{"op": "limit", "n": 1}]),
            br("otherwise", [{"op": "filter", "where": "x > 6"}]),
        )],
        DATA,
    ))
    assert_data(r, [{"id": 2, "x": 15}, {"id": 4, "x": 8}], rows_in=5)


def test_branch_with_select_and_rename_inside():
    r = run_exec(body(
        [branch(
            br("x >= 20", [{"op": "select", "columns": ["id"]}]),
            br("otherwise", [{"op": "rename", "from": "x", "to": "y"}]),
        )],
        DATA[:3],
    ))
    assert_data(r, [{"id": 3}, {"id": 1, "y": 5}, {"id": 2, "y": 15}], rows_in=3)


def test_steps_before_and_after_branch():
    r = run_exec(body(
        [
            {"op": "map", "as": "d", "expr": "x * 2"},
            branch(br("d > 20", [tag("hi")]), br("otherwise", [tag("lo")])),
            {"op": "filter", "where": "id != 1"},
            {"op": "map", "as": "e", "expr": "d + 1"},
        ],
        DATA[:3],
    ))
    assert_data(r, [
        {"id": 2, "x": 15, "d": 30, "tag": "hi", "e": 31},
        {"id": 3, "x": 25, "d": 50, "tag": "hi", "e": 51},
    ], rows_in=3)


def test_limit_after_branch_applies_to_merged_rows():
    r = run_exec(body(
        [branch(br("x > 20", []), br("otherwise", [])), {"op": "limit", "n": 3}],
        DATA,
    ))
    assert ids(r) == [3, 5, 1]


def test_nested_branch():
    r = run_exec(body(
        [branch(
            br("x >= 10", [branch(
                br("x >= 25", [tag("top")]),
                br("otherwise", [tag("mid")]),
            )]),
            br("otherwise", [tag("low")]),
        )],
        DATA,
    ))
    assert_data(r, [
        {"id": 3, "x": 25, "tag": "top"},
        {"id": 5, "x": 30, "tag": "top"},
        {"id": 2, "x": 15, "tag": "mid"},
        {"id": 1, "x": 5, "tag": "low"},
        {"id": 4, "x": 8, "tag": "low"},
    ], rows_in=5)


def test_nested_branch_drops_unmatched_inner_rows():
    r = run_exec(body(
        [branch(br("x >= 10", [branch(br("x > 20", []))]))],
        DATA,
    ))
    assert ids(r) == [3, 5]


def test_when_uses_boolean_logic():
    r = run_exec(body(
        [branch(br("x > 6 && x < 20", []), br("otherwise", [tag("o")]))],
        DATA,
    ))
    assert ids(r) == [2, 4, 1, 3, 5]


def test_branch_op_case_insensitive():
    r = run_exec(body(
        [{"op": " Branch ", "branches": [br("x > 20", []), br("otherwise", [])]}],
        DATA[:3],
    ))
    assert ids(r) == [3, 1, 2]


def test_empty_dataset_branch():
    r = run_exec(body([branch(br("x > 1", [tag("a")]), br("otherwise", []))], []))
    assert_data(r, [], rows_in=0)


# ---------------------------------------------------------------- validation

def test_otherwise_not_last_is_malformed():
    r = run_exec(body(
        [branch(br("otherwise", []), br("x > 1", []))], DATA))
    assert_err(r, "MALFORMED_STEP", path="pipeline.steps[0].branches")


def test_two_otherwise_branches_is_malformed():
    r = run_exec(body(
        [branch(br("x > 1", []), br("otherwise", []), br("otherwise", []))], DATA))
    assert_err(r, "MALFORMED_STEP", path="pipeline.steps[0].branches")


def test_otherwise_not_last_is_malformed_without_execute():
    r = _run(body([branch(br("otherwise", []), br("x > 1", []))], DATA))
    assert_err(r, "MALFORMED_STEP", path="pipeline.steps[0].branches")


def test_malformed_in_later_step_path():
    r = run_exec(body(
        [{"op": "limit", "n": 5},
         branch(br("otherwise", []), br("otherwise", []))], DATA))
    assert_err(r, "MALFORMED_STEP", path="pipeline.steps[1].branches")


def test_nested_branch_malformed_path():
    r = run_exec(body(
        [branch(br("x > 1", [branch(br("otherwise", []), br("x > 2", []))]))],
        DATA,
    ))
    assert_err(r, "MALFORMED_STEP",
               path="pipeline.steps[0].branches[0].steps[0].branches")


def test_missing_branches_field():
    r = run_exec(body([{"op": "branch"}], DATA))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0]")


def test_branches_not_array():
    r = run_exec(body([{"op": "branch", "branches": {"when": "otherwise"}}], DATA))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches")


def test_empty_branches_rejected():
    r = run_exec(body([{"op": "branch", "branches": []}], DATA))
    assert_err(r, None, codes={"SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"},
               path_prefix="pipeline.steps[0].branches")


def test_branch_element_not_object():
    r = run_exec(body([{"op": "branch", "branches": ["otherwise"]}], DATA))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_branch_missing_when():
    r = run_exec(body([{"op": "branch", "branches": [{"steps": []}]}], DATA))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_branch_when_not_string():
    r = run_exec(body([{"op": "branch", "branches": [{"when": 5, "steps": []}]}], DATA))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_branch_missing_steps():
    r = run_exec(body([{"op": "branch", "branches": [{"when": "x > 1"}]}], DATA))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_branch_steps_not_array():
    r = run_exec(body(
        [{"op": "branch", "branches": [{"when": "x > 1", "steps": "map"}]}], DATA))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_branch_id_not_string():
    r = run_exec(body(
        [{"op": "branch", "branches": [{"id": 7, "when": "x > 1", "steps": []}]}], DATA))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_bad_when_expression():
    r = run_exec(body([branch(br("x > > 1", []), br("otherwise", []))], DATA))
    assert_err(r, "BAD_EXPR", path="pipeline.steps[0].branches[0].when")


def test_bad_when_expression_second_branch():
    r = run_exec(body([branch(br("x > 1", []), br("(x", []))], DATA))
    assert_err(r, "BAD_EXPR", path="pipeline.steps[0].branches[1].when")


def test_unknown_op_inside_branch():
    r = run_exec(body([branch(br("x > 1", []), br("otherwise", [{"op": "pivot"}]))], DATA))
    assert_err(r, "UNKNOWN_OP", path="pipeline.steps[0].branches[1].steps[0].op")


def test_schema_error_inside_branch_step():
    r = run_exec(body(
        [branch(br("x > 1", [{"op": "limit", "n": 1}, {"op": "limit", "n": "two"}]))],
        DATA,
    ))
    assert_err(r, "SCHEMA_VALIDATION_FAILED",
               path="pipeline.steps[0].branches[0].steps[1].n")


def test_bad_expr_in_nested_step():
    r = run_exec(body(
        [branch(br("x > 1", [{"op": "map", "as": "y", "expr": "x +"}]))], DATA))
    assert_err(r, "BAD_EXPR", path="pipeline.steps[0].branches[0].steps[0].expr")


def test_execution_error_inside_branch_path():
    r = run_exec(body(
        [branch(
            br("x > 100", []),
            br("otherwise", [{"op": "map", "as": "y", "expr": "name * 2"}]),
        )],
        [{"id": 1, "x": 1, "name": "abc"}],
    ))
    assert_err(r, "EXECUTION_FAILED",
               path="pipeline.steps[0].branches[1].steps[0].expr")


def test_missing_column_in_nested_branch_path():
    r = run_exec(body(
        [{"op": "limit", "n": 10},
         branch(br("otherwise", [branch(
             br("x > 1", [{"op": "rename", "from": "nope", "to": "z"}]))]))],
        DATA,
    ))
    assert_err(r, "MISSING_COLUMN",
               path="pipeline.steps[1].branches[0].steps[0].branches[0].steps[0].from")


# ---------------------------------------------------------------- normalize mode

def test_normalize_mode_branch_output():
    r = _run(body(
        [branch(
            br("price < 20", [{"op": "MAP", "as": "tag", "expr": '"cheap"'}], "cheap"),
            br("otherwise", [{"op": "rename", "from": "price", "to": "p"}], "rest"),
            merge={"strategy": "concat"},
        )],
        [],
    ))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    steps = r.json["normalized"]["steps"]
    assert len(steps) == 1
    step = steps[0]
    assert step["op"] == "branch"
    assert step["merge"] == {"strategy": "concat"}
    b0, b1 = step["branches"]
    assert b0["id"] == "cheap"
    assert b0["when"] == "price < 20"
    assert b0["steps"] == [{"op": "map", "as": "tag", "expr": '"cheap"'}]
    assert b1["id"] == "rest"
    assert b1["when"] == "otherwise"
    assert b1["steps"] == [{"op": "rename", "mapping": {"price": "p"}}]


def test_normalize_mode_fills_default_merge():
    r = _run(body([branch(br("otherwise", []))], []))
    assert r.returncode == 0, (r.stdout, r.stderr)
    step = r.json["normalized"]["steps"][0]
    assert step["op"] == "branch"
    assert step["merge"] == {"strategy": "concat"}
    assert step["branches"][0]["when"] == "otherwise"
    assert step["branches"][0]["steps"] == []


def test_normalize_mode_nested_branch():
    r = _run(body(
        [branch(br("a > 1", [branch(br("b > 2", [{"op": "Limit", "n": 1}]))]))], []))
    assert r.returncode == 0, (r.stdout, r.stderr)
    inner = r.json["normalized"]["steps"][0]["branches"][0]["steps"][0]
    assert inner["op"] == "branch"
    assert inner["branches"][0]["when"] == "b > 2"
    assert inner["branches"][0]["steps"] == [{"op": "limit", "n": 1}]
