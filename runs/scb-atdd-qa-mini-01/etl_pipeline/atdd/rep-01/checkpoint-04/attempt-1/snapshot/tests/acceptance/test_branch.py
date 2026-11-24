"""Checkpoint 3: branching transformations (``branch`` step)."""

import pytest


def execute(run, steps, dataset):
    return run({"pipeline": {"steps": steps}, "dataset": dataset}, args=["--execute"])


def normalize(run, steps, dataset=None):
    return run({"pipeline": {"steps": steps}, "dataset": dataset if dataset is not None else []})


def assert_ok_data(res, rows_in=None):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    out = res.json
    assert out["status"] == "ok", out
    assert out["metrics"]["rows_out"] == len(out["data"])
    if rows_in is not None:
        assert out["metrics"]["rows_in"] == rows_in
    return out["data"]


def assert_ok_norm(res):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    assert res.json["status"] == "ok", res.json
    return res.json["normalized"]["steps"]


def assert_error(res, code=None, path=None, codes=None):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    out = res.json
    assert out["status"] == "error", out
    assert isinstance(out["message"], str)
    assert out["message"].startswith("ETL_ERROR:"), out
    assert isinstance(out["path"], str)
    if code is not None:
        assert out["error_code"] == code, out
    if codes is not None:
        assert out["error_code"] in codes, out
    if path is not None:
        assert out["path"] == path, out
    return out


def branch(branches, merge=True):
    step = {"op": "branch", "branches": branches}
    if merge:
        step["merge"] = {"strategy": "concat"}
    return step


# ---------- spec examples ----------

def test_example_basic_routing_with_otherwise(run):
    res = execute(run, [branch([
        {"id": "cheap", "when": "price < 20", "steps": [{"op": "map", "as": "tag", "expr": "\"cheap\""}]},
        {"id": "otherwise", "when": "otherwise", "steps": [{"op": "map", "as": "tag", "expr": "\"premium\""}]},
    ])], [
        {"id": 1, "price": 10},
        {"id": 2, "price": 25},
        {"id": 3, "price": 5},
    ])
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {
        "status": "ok",
        "data": [
            {"id": 1, "price": 10, "tag": "cheap"},
            {"id": 3, "price": 5, "tag": "cheap"},
            {"id": 2, "price": 25, "tag": "premium"},
        ],
        "metrics": {"rows_in": 3, "rows_out": 3},
    }


def test_example_error_path_inside_branch(run):
    res = execute(run, [branch([
        {"id": "s1", "when": "qty >= 1", "steps": [{"op": "select", "columns": ["id", "missing"]}]},
        {"id": "otherwise", "when": "otherwise", "steps": []},
    ])], [{"id": 1, "qty": 2}])
    out = assert_error(res, "MISSING_COLUMN", "pipeline.steps[0].branches[0].steps[0].columns[1]")
    assert set(out.keys()) == {"status", "error_code", "message", "path"}


# ---------- execution semantics ----------

def test_first_match_wins(run):
    res = execute(run, [branch([
        {"id": "big", "when": "x > 10", "steps": [{"op": "map", "as": "b", "expr": "\"big\""}]},
        {"id": "pos", "when": "x > 0", "steps": [{"op": "map", "as": "b", "expr": "\"pos\""}]},
        {"when": "otherwise", "steps": [{"op": "map", "as": "b", "expr": "\"other\""}]},
    ])], [{"x": 5}, {"x": 50}, {"x": -1}, {"x": 20}, {"x": 1}])
    data = assert_ok_data(res, rows_in=5)
    assert data == [
        {"x": 50, "b": "big"},
        {"x": 20, "b": "big"},
        {"x": 5, "b": "pos"},
        {"x": 1, "b": "pos"},
        {"x": -1, "b": "other"},
    ]


def test_unmatched_rows_dropped_without_otherwise(run):
    res = execute(run, [branch([
        {"id": "a", "when": "k == \"a\"", "steps": []},
        {"id": "b", "when": "k == \"b\"", "steps": []},
    ])], [{"k": "c", "i": 1}, {"k": "b", "i": 2}, {"k": "a", "i": 3}, {"k": "z", "i": 4}, {"k": "a", "i": 5}])
    data = assert_ok_data(res, rows_in=5)
    assert data == [{"k": "a", "i": 3}, {"k": "a", "i": 5}, {"k": "b", "i": 2}]


def test_no_rows_match_gives_empty_output(run):
    res = execute(run, [branch([
        {"when": "x > 100", "steps": []},
    ])], [{"x": 1}, {"x": 2}])
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {"status": "ok", "data": [], "metrics": {"rows_in": 2, "rows_out": 0}}


def test_only_otherwise_branch_passes_all_rows(run):
    res = execute(run, [branch([
        {"id": "all", "when": "otherwise", "steps": [{"op": "map", "as": "y", "expr": "x * 2"}]},
    ])], [{"x": 1}, {"x": 2}, {"x": 3}])
    data = assert_ok_data(res, rows_in=3)
    assert data == [{"x": 1, "y": 2}, {"x": 2, "y": 4}, {"x": 3, "y": 6}]


def test_merge_missing_defaults_to_concat(run):
    res = execute(run, [branch([
        {"when": "x < 2", "steps": []},
        {"when": "otherwise", "steps": []},
    ], merge=False)], [{"x": 3}, {"x": 1}, {"x": 2}, {"x": 0}])
    data = assert_ok_data(res, rows_in=4)
    assert data == [{"x": 1}, {"x": 0}, {"x": 3}, {"x": 2}]


def test_branch_sub_steps_filter_and_limit_apply_per_branch(run):
    res = execute(run, [branch([
        {"id": "even", "when": "g == \"e\"", "steps": [{"op": "limit", "n": 1}]},
        {"id": "rest", "when": "otherwise", "steps": [
            {"op": "filter", "where": "v > 1"},
            {"op": "select", "columns": ["v"]},
        ]},
    ])], [
        {"g": "e", "v": 1}, {"g": "o", "v": 1}, {"g": "e", "v": 2},
        {"g": "o", "v": 3}, {"g": "o", "v": 5},
    ])
    data = assert_ok_data(res, rows_in=5)
    assert data == [{"g": "e", "v": 1}, {"v": 3}, {"v": 5}]


def test_steps_after_branch_apply_to_merged_rows(run):
    res = execute(run, [
        {"op": "map", "as": "t", "expr": "p * 2"},
        branch([
            {"when": "t >= 10", "steps": [{"op": "map", "as": "c", "expr": "\"hi\""}]},
            {"when": "otherwise", "steps": [{"op": "map", "as": "c", "expr": "\"lo\""}]},
        ]),
        {"op": "select", "columns": ["p", "c"]},
        {"op": "limit", "n": 3},
    ], [{"p": 1}, {"p": 7}, {"p": 3}, {"p": 9}])
    data = assert_ok_data(res, rows_in=4)
    assert data == [{"p": 7, "c": "hi"}, {"p": 9, "c": "hi"}, {"p": 1, "c": "lo"}]


def test_nested_branch(run):
    inner = branch([
        {"id": "small", "when": "n < 5", "steps": [{"op": "map", "as": "tag", "expr": "\"pos-small\""}]},
        {"id": "o", "when": "otherwise", "steps": [{"op": "map", "as": "tag", "expr": "\"pos-big\""}]},
    ])
    res = execute(run, [branch([
        {"id": "pos", "when": "n > 0", "steps": [inner]},
        {"id": "neg", "when": "otherwise", "steps": [{"op": "map", "as": "tag", "expr": "\"neg\""}]},
    ])], [{"n": 7}, {"n": -2}, {"n": 3}, {"n": 10}, {"n": 1}])
    data = assert_ok_data(res, rows_in=5)
    assert data == [
        {"n": 3, "tag": "pos-small"},
        {"n": 1, "tag": "pos-small"},
        {"n": 7, "tag": "pos-big"},
        {"n": 10, "tag": "pos-big"},
        {"n": -2, "tag": "neg"},
    ]


def test_branch_on_empty_dataset(run):
    res = execute(run, [branch([
        {"when": "x > 1", "steps": [{"op": "map", "as": "y", "expr": "1"}]},
        {"when": "otherwise", "steps": []},
    ])], [])
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {"status": "ok", "data": [], "metrics": {"rows_in": 0, "rows_out": 0}}


def test_when_with_missing_column_is_falsy(run):
    res = execute(run, [branch([
        {"when": "flag == true", "steps": [{"op": "map", "as": "r", "expr": "\"yes\""}]},
        {"when": "otherwise", "steps": [{"op": "map", "as": "r", "expr": "\"no\""}]},
    ])], [{"id": 1}, {"id": 2, "flag": True}])
    data = assert_ok_data(res, rows_in=2)
    assert data == [{"id": 2, "flag": True, "r": "yes"}, {"id": 1, "r": "no"}]


def test_op_name_case_insensitive(run):
    res = execute(run, [{"op": "BRANCH", "branches": [
        {"when": "x > 1", "steps": []},
    ]}], [{"x": 1}, {"x": 2}])
    data = assert_ok_data(res, rows_in=2)
    assert data == [{"x": 2}]


# ---------- execution error paths ----------

def test_missing_column_in_second_branch_path(run):
    res = execute(run, [
        {"op": "limit", "n": 10},
        branch([
            {"when": "x > 5", "steps": []},
            {"when": "otherwise", "steps": [
                {"op": "map", "as": "y", "expr": "x"},
                {"op": "select", "columns": ["nope"]},
            ]},
        ]),
    ], [{"x": 1}])
    assert_error(res, "MISSING_COLUMN", "pipeline.steps[1].branches[1].steps[1].columns[0]")


def test_nested_branch_error_path(run):
    inner = branch([
        {"when": "otherwise", "steps": [{"op": "rename", "mapping": {"ghost": "g"}}]},
    ])
    res = execute(run, [branch([
        {"when": "x > 100", "steps": []},
        {"when": "otherwise", "steps": [{"op": "limit", "n": 5}, inner]},
    ])], [{"x": 1}])
    assert_error(res, "MISSING_COLUMN", "pipeline.steps[0].branches[1].steps[1].branches[0].steps[0].mapping.ghost")


def test_runtime_error_in_branch_map_expr_path(run):
    res = execute(run, [branch([
        {"when": "otherwise", "steps": [{"op": "map", "as": "y", "expr": "name - 1"}]},
    ])], [{"name": "abc"}])
    assert_error(res, "EXECUTION_FAILED", "pipeline.steps[0].branches[0].steps[0].expr")


# ---------- validation ----------

def test_otherwise_not_last_is_malformed(run):
    res = execute(run, [branch([
        {"when": "otherwise", "steps": []},
        {"when": "x > 1", "steps": []},
    ])], [{"x": 1}])
    assert_error(res, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_two_otherwise_is_malformed(run):
    res = execute(run, [branch([
        {"when": "x > 1", "steps": []},
        {"when": "otherwise", "steps": []},
        {"when": "otherwise", "steps": []},
    ])], [{"x": 1}])
    assert_error(res, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_otherwise_not_last_is_malformed_in_normalize_mode(run):
    res = normalize(run, [branch([
        {"when": "otherwise", "steps": []},
        {"when": "x > 1", "steps": []},
    ])])
    assert_error(res, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_nested_otherwise_not_last_path(run):
    inner = branch([
        {"when": "otherwise", "steps": []},
        {"when": "otherwise", "steps": []},
    ])
    res = normalize(run, [
        {"op": "limit", "n": 1},
        branch([{"when": "otherwise", "steps": [inner]}]),
    ])
    assert_error(res, "MALFORMED_STEP", "pipeline.steps[1].branches[0].steps[0].branches")


def test_malformed_branch_error_raised_even_with_no_rows(run):
    res = execute(run, [branch([
        {"when": "otherwise", "steps": []},
        {"when": "x > 1", "steps": []},
    ])], [])
    assert_error(res, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_branches_missing_is_schema_error(run):
    res = normalize(run, [{"op": "branch"}])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_branches_not_array_is_schema_error(run):
    res = normalize(run, [{"op": "branch", "branches": {"when": "otherwise", "steps": []}}])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_branches_empty_is_rejected(run):
    res = normalize(run, [{"op": "branch", "branches": []}])
    # QA round 3: an empty branches array is a branch-structure violation.
    assert_error(res, "MALFORMED_STEP", path="pipeline.steps[0].branches")


def test_branch_missing_when_is_schema_error(run):
    res = normalize(run, [branch([{"id": "a", "steps": []}])])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_branch_when_wrong_type_is_schema_error(run):
    res = normalize(run, [branch([{"id": "a", "when": 5, "steps": []}])])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_branch_steps_wrong_type_is_schema_error(run):
    res = normalize(run, [branch([{"id": "a", "when": "otherwise", "steps": "none"}])])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_branch_missing_steps_is_schema_error(run):
    res = normalize(run, [branch([{"id": "a", "when": "otherwise"}])])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_branch_id_wrong_type_is_schema_error(run):
    res = normalize(run, [branch([{"id": 7, "when": "otherwise", "steps": []}])])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_branch_element_not_object_is_schema_error(run):
    res = normalize(run, [branch(["otherwise"])])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_merge_unknown_strategy_rejected(run):
    res = normalize(run, [{"op": "branch", "branches": [{"when": "otherwise", "steps": []}],
                           "merge": {"strategy": "union"}}])
    assert_error(res, codes={"SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"})


def test_bad_when_expression_path(run):
    res = normalize(run, [branch([
        {"when": "x > 1", "steps": []},
        {"when": "x >", "steps": []},
    ])])
    assert_error(res, "BAD_EXPR", "pipeline.steps[0].branches[1].when")


def test_unknown_op_inside_branch_path(run):
    res = normalize(run, [
        {"op": "limit", "n": 1},
        branch([{"when": "x > 1", "steps": [{"op": "limit", "n": 2}, {"op": "explode"}]}]),
    ])
    assert_error(res, "UNKNOWN_OP", "pipeline.steps[1].branches[0].steps[1].op")


def test_schema_error_inside_branch_path(run):
    res = normalize(run, [branch([
        {"when": "otherwise", "steps": [{"op": "limit", "n": "three"}]},
    ])])
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0].steps[0].n")


def test_bad_expr_inside_branch_step_in_execute_mode(run):
    res = execute(run, [branch([
        {"when": "otherwise", "steps": [{"op": "filter", "where": "a ** 2"}]},
    ])], [{"a": 1}])
    assert_error(res, "BAD_EXPR", "pipeline.steps[0].branches[0].steps[0].where")


# ---------- normalization output ----------

def test_normalized_branch_structure(run):
    res = normalize(run, [{"op": "Branch", "branches": [
        {"id": "cheap", "when": "price < 20", "steps": [{"op": "MAP", "as": "tag", "expr": "\"cheap\""}]},
        {"id": "rest", "when": "otherwise", "steps": [{"op": "rename", "from": "a", "to": "b"}]},
    ], "merge": {"strategy": "concat"}}])
    steps = assert_ok_norm(res)
    assert steps == [{
        "op": "branch",
        "branches": [
            {"id": "cheap", "when": "price < 20", "steps": [{"op": "map", "as": "tag", "expr": "\"cheap\""}]},
            {"id": "rest", "when": "otherwise", "steps": [{"op": "rename", "mapping": {"a": "b"}}]},
        ],
        "merge": {"strategy": "concat"},
    }]


def test_normalized_merge_defaults_to_concat(run):
    res = normalize(run, [{"op": "branch", "branches": [
        {"id": "x", "when": "otherwise", "steps": []},
    ]}])
    steps = assert_ok_norm(res)
    assert len(steps) == 1
    assert steps[0]["op"] == "branch"
    assert steps[0]["merge"] == {"strategy": "concat"}
    assert steps[0]["branches"] == [{"id": "x", "when": "otherwise", "steps": []}]


def test_normalized_nested_branch(run):
    res = normalize(run, [{"op": "branch", "branches": [
        {"id": "outer", "when": "a > 1", "steps": [
            {"op": "branch", "branches": [{"id": "inner", "when": "otherwise", "steps": [{"op": "limit", "n": 1}]}]},
        ]},
    ], "merge": {"strategy": "concat"}}])
    steps = assert_ok_norm(res)
    outer = steps[0]
    assert outer["op"] == "branch"
    inner = outer["branches"][0]["steps"][0]
    assert inner["op"] == "branch"
    assert inner["merge"] == {"strategy": "concat"}
    assert inner["branches"] == [{"id": "inner", "when": "otherwise", "steps": [{"op": "limit", "n": 1}]}]
