"""Acceptance tests for checkpoint 3: the `branch` step."""
import pytest

EXEC = ("--execute",)


def req(steps, dataset=None):
    return {"pipeline": {"steps": steps}, "dataset": [] if dataset is None else dataset}


def execute(run, steps, dataset):
    return run(req(steps, dataset), args=EXEC)


def assert_data(r, data, rows_in=None):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "data", "metrics"}, r.json
    assert r.json["status"] == "ok"
    assert r.json["data"] == data
    assert r.json["metrics"]["rows_out"] == len(data)
    if rows_in is not None:
        assert r.json["metrics"]["rows_in"] == rows_in
    return r.json


def assert_error(r, code=None, path=None, codes=None, path_prefix=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "error_code", "message", "path"}, r.json
    assert r.json["status"] == "error"
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:")
    if code is not None:
        assert r.json["error_code"] == code, r.json
    if codes is not None:
        assert r.json["error_code"] in codes, r.json
    if path is not None:
        assert r.json["path"] == path, r.json
    if path_prefix is not None:
        assert r.json["path"].startswith(path_prefix), r.json
    return r.json


def br(branches, merge=None):
    step = {"op": "branch", "branches": branches}
    if merge is not None:
        step["merge"] = merge
    return step


def tag(value):
    return {"op": "map", "as": "tag", "expr": f'"{value}"'}


# ---------- spec examples ----------

def test_example1_basic_routing_with_otherwise(run):
    r = execute(run, [br([
        {"id": "cheap", "when": "price < 20", "steps": [tag("cheap")]},
        {"id": "otherwise", "when": "otherwise", "steps": [tag("premium")]},
    ], {"strategy": "concat"})], [
        {"id": 1, "price": 10},
        {"id": 2, "price": 25},
        {"id": 3, "price": 5},
    ])
    j = assert_data(r, [
        {"id": 1, "price": 10, "tag": "cheap"},
        {"id": 3, "price": 5, "tag": "cheap"},
        {"id": 2, "price": 25, "tag": "premium"},
    ])
    assert j["metrics"] == {"rows_in": 3, "rows_out": 3}


def test_example2_error_path_inside_branch(run):
    r = execute(run, [br([
        {"id": "s1", "when": "qty >= 1",
         "steps": [{"op": "select", "columns": ["id", "missing"]}]},
        {"id": "otherwise", "when": "otherwise", "steps": []},
    ], {"strategy": "concat"})], [{"id": 1, "qty": 2}])
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].branches[0].steps[0].columns[1]")


# ---------- execution semantics ----------

def test_first_match_wins(run):
    r = execute(run, [br([
        {"id": "a", "when": "x > 5", "steps": [tag("a")]},
        {"id": "b", "when": "x > 1", "steps": [tag("b")]},
    ])], [{"x": 10}, {"x": 3}, {"x": 7}])
    assert_data(r, [
        {"x": 10, "tag": "a"},
        {"x": 7, "tag": "a"},
        {"x": 3, "tag": "b"},
    ], rows_in=3)


def test_unmatched_rows_dropped_without_otherwise(run):
    r = execute(run, [br([
        {"id": "a", "when": "x == 1", "steps": []},
        {"id": "b", "when": "x == 2", "steps": []},
    ])], [{"x": 1}, {"x": 3}, {"x": 2}, {"x": 4}, {"x": 1}])
    j = assert_data(r, [{"x": 1}, {"x": 1}, {"x": 2}])
    assert j["metrics"] == {"rows_in": 5, "rows_out": 3}


def test_concat_in_declaration_order_preserves_encounter_order(run):
    rows = [{"i": i, "g": g} for i, g in enumerate(["b", "a", "c", "a", "b", "c", "a"])]
    r = execute(run, [br([
        {"id": "C", "when": 'g == "c"', "steps": []},
        {"id": "A", "when": 'g == "a"', "steps": []},
        {"id": "B", "when": "otherwise", "steps": []},
    ])], rows)
    assert_data(r, [
        {"i": 2, "g": "c"}, {"i": 5, "g": "c"},
        {"i": 1, "g": "a"}, {"i": 3, "g": "a"}, {"i": 6, "g": "a"},
        {"i": 0, "g": "b"}, {"i": 4, "g": "b"},
    ], rows_in=7)


def test_merge_defaults_to_concat_when_missing(run):
    r = execute(run, [br([
        {"id": "a", "when": "x < 2", "steps": [tag("lo")]},
        {"when": "otherwise", "steps": [tag("hi")]},
    ])], [{"x": 3}, {"x": 1}])
    assert_data(r, [{"x": 1, "tag": "lo"}, {"x": 3, "tag": "hi"}], rows_in=2)


def test_branch_id_is_optional(run):
    r = execute(run, [br([
        {"when": "x == 1", "steps": [tag("one")]},
        {"when": "otherwise", "steps": []},
    ])], [{"x": 2}, {"x": 1}])
    assert_data(r, [{"x": 1, "tag": "one"}, {"x": 2}])


def test_only_otherwise_branch_routes_all(run):
    r = execute(run, [br([
        {"id": "all", "when": "otherwise", "steps": [tag("t")]},
    ])], [{"x": 1}, {"x": 2}])
    assert_data(r, [{"x": 1, "tag": "t"}, {"x": 2, "tag": "t"}], rows_in=2)


def test_null_and_missing_condition_is_falsy(run):
    r = execute(run, [br([
        {"id": "a", "when": "flag", "steps": [tag("a")]},
        {"id": "z", "when": "otherwise", "steps": [tag("z")]},
    ])], [{"flag": None}, {"flag": True}, {}, {"flag": False}])
    assert_data(r, [
        {"flag": True, "tag": "a"},
        {"flag": None, "tag": "z"},
        {"tag": "z"},
        {"flag": False, "tag": "z"},
    ])


def test_branch_steps_run_per_branch_limit(run):
    rows = [{"i": i, "even": i % 2 == 0} for i in range(6)]
    r = execute(run, [br([
        {"id": "e", "when": "even", "steps": [{"op": "limit", "n": 1}]},
        {"id": "o", "when": "otherwise", "steps": [{"op": "limit", "n": 2}]},
    ])], rows)
    assert_data(r, [
        {"i": 0, "even": True},
        {"i": 1, "even": False},
        {"i": 3, "even": False},
    ], rows_in=6)


def test_branch_with_multiple_step_types(run):
    rows = [{"id": 1, "price": 10, "qty": 3}, {"id": 2, "price": 50, "qty": 1},
            {"id": 3, "price": 5, "qty": 1}]
    r = execute(run, [br([
        {"id": "cheap", "when": "price < 20", "steps": [
            {"op": "map", "as": "total", "expr": "price * qty"},
            {"op": "filter", "where": "total > 10"},
            {"op": "select", "columns": ["id", "total"]},
        ]},
        {"id": "rest", "when": "otherwise", "steps": [
            {"op": "rename", "from": "price", "to": "usd"},
        ]},
    ])], rows)
    assert_data(r, [
        {"id": 1, "total": 30},
        {"id": 2, "usd": 50, "qty": 1},
    ], rows_in=3)


def test_steps_before_and_after_branch(run):
    rows = [{"x": i} for i in range(1, 7)]
    r = execute(run, [
        {"op": "filter", "where": "x > 1"},
        br([
            {"id": "big", "when": "x >= 5", "steps": [tag("big")]},
            {"id": "small", "when": "otherwise", "steps": [tag("small")]},
        ]),
        {"op": "limit", "n": 3},
        {"op": "map", "as": "y", "expr": "x * 10"},
    ], rows)
    j = assert_data(r, [
        {"x": 5, "tag": "big", "y": 50},
        {"x": 6, "tag": "big", "y": 60},
        {"x": 2, "tag": "small", "y": 20},
    ])
    assert j["metrics"] == {"rows_in": 6, "rows_out": 3}


def test_when_uses_values_from_previous_step(run):
    r = execute(run, [
        {"op": "map", "as": "total", "expr": "a + b"},
        br([{"id": "t", "when": "total > 5", "steps": []}]),
    ], [{"a": 1, "b": 2}, {"a": 4, "b": 4}])
    assert_data(r, [{"a": 4, "b": 4, "total": 8}], rows_in=2)


def test_nested_branch(run):
    rows = [{"x": 1}, {"x": 15}, {"x": 7}, {"x": 30}, {"x": 3}]
    r = execute(run, [br([
        {"id": "big", "when": "x >= 10", "steps": [
            br([
                {"id": "huge", "when": "x >= 20", "steps": [tag("huge")]},
                {"id": "mid", "when": "otherwise", "steps": [tag("mid")]},
            ]),
        ]},
        {"id": "small", "when": "otherwise", "steps": [
            br([{"id": "odd_hi", "when": "x > 2", "steps": [tag("small")]}]),
        ]},
    ])], rows)
    assert_data(r, [
        {"x": 30, "tag": "huge"},
        {"x": 15, "tag": "mid"},
        {"x": 7, "tag": "small"},
        {"x": 3, "tag": "small"},
    ], rows_in=5)


def test_branch_empty_dataset(run):
    r = execute(run, [br([
        {"id": "a", "when": "x > 1", "steps": [tag("a")]},
        {"id": "o", "when": "otherwise", "steps": []},
    ])], [])
    j = assert_data(r, [])
    assert j["metrics"] == {"rows_in": 0, "rows_out": 0}


def test_branch_can_drop_all_rows(run):
    r = execute(run, [br([
        {"id": "a", "when": "x > 100", "steps": []},
    ])], [{"x": 1}, {"x": 2}])
    j = assert_data(r, [])
    assert j["metrics"] == {"rows_in": 2, "rows_out": 0}


def test_op_branch_case_insensitive(run):
    r = execute(run, [{"op": "  BRANCH ", "branches": [
        {"id": "a", "when": "x == 1", "steps": [tag("a")]},
    ]}], [{"x": 1}, {"x": 2}])
    assert_data(r, [{"x": 1, "tag": "a"}])


# ---------- execution error paths ----------

def test_missing_column_in_second_branch_path(run):
    r = execute(run, [
        {"op": "limit", "n": 10},
        br([
            {"id": "a", "when": "x == 1", "steps": []},
            {"id": "b", "when": "otherwise", "steps": [
                tag("b"),
                {"op": "rename", "mapping": {"nope": "y"}},
            ]},
        ]),
    ], [{"x": 1}, {"x": 2}])
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[1].branches[1].steps[1].mapping.nope")


def test_missing_column_in_nested_branch_path(run):
    r = execute(run, [br([
        {"id": "o", "when": "otherwise", "steps": [
            tag("t"),
            br([
                {"id": "n0", "when": "x > 100", "steps": []},
                {"id": "n1", "when": "x > 0", "steps": [
                    {"op": "select", "columns": ["zzz"]},
                ]},
            ]),
        ]},
    ])], [{"x": 1}])
    assert_error(r, "MISSING_COLUMN",
                 "pipeline.steps[0].branches[0].steps[1].branches[1].steps[0].columns[0]")


def test_bad_expr_in_branch_when(run):
    r = execute(run, [br([
        {"id": "a", "when": "x ** 2", "steps": []},
    ])], [{"x": 1}])
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].branches[0].when")


def test_bad_expr_in_branch_step(run):
    r = execute(run, [br([
        {"id": "a", "when": "x > 0", "steps": []},
        {"id": "b", "when": "otherwise", "steps": [
            {"op": "filter", "where": "(x > 1"},
        ]},
    ])], [{"x": 1}])
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].branches[1].steps[0].where")


# ---------- validation (parse mode, no --execute) ----------

def test_otherwise_not_last_is_malformed(run):
    r = run(req([br([
        {"id": "o", "when": "otherwise", "steps": []},
        {"id": "a", "when": "x > 1", "steps": []},
    ])]))
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_multiple_otherwise_is_malformed(run):
    r = run(req([br([
        {"id": "a", "when": "x > 1", "steps": []},
        {"id": "o1", "when": "otherwise", "steps": []},
        {"id": "o2", "when": "otherwise", "steps": []},
    ])]))
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_otherwise_not_last_in_nested_branch(run):
    r = run(req([
        {"op": "limit", "n": 1},
        br([{"id": "a", "when": "x > 1", "steps": [
            {"op": "limit", "n": 2},
            br([
                {"when": "otherwise", "steps": []},
                {"when": "x > 2", "steps": []},
            ]),
        ]}]),
    ]))
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[1].branches[0].steps[1].branches")


def test_otherwise_not_last_is_malformed_in_execute_mode(run):
    r = execute(run, [br([
        {"id": "o", "when": "otherwise", "steps": []},
        {"id": "a", "when": "x > 1", "steps": []},
    ])], [{"x": 1}])
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_missing_branches_is_schema_error(run):
    r = run(req([{"op": "branch"}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0]")


def test_branches_not_array_is_schema_error(run):
    r = run(req([{"op": "branch", "branches": {"when": "otherwise", "steps": []}}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches")


def test_empty_branches_rejected(run):
    r = run(req([{"op": "branch", "branches": []}]))
    assert_error(r, codes={"SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"},
                 path_prefix="pipeline.steps[0].branches")


def test_branch_missing_when_is_schema_error(run):
    r = run(req([br([{"id": "a", "steps": []}])]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_branch_when_not_string_is_schema_error(run):
    r = run(req([br([{"id": "a", "when": 5, "steps": []}])]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_branch_missing_steps_is_schema_error(run):
    r = run(req([br([{"id": "a", "when": "x > 1"}])]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_branch_steps_not_array_is_schema_error(run):
    r = run(req([br([{"id": "a", "when": "x > 1", "steps": {"op": "limit", "n": 1}}])]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_branch_id_not_string_is_schema_error(run):
    r = run(req([br([{"id": 7, "when": "x > 1", "steps": []}])]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_branch_element_not_object_is_schema_error(run):
    r = run(req([br(["nope"])]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].branches[0]")


def test_merge_strategy_not_concat_rejected(run):
    r = run(req([br([{"id": "a", "when": "otherwise", "steps": []}],
                    {"strategy": "zip"})]))
    assert_error(r, codes={"SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"},
                 path_prefix="pipeline.steps[0].merge")


def test_merge_not_object_rejected(run):
    r = run(req([br([{"id": "a", "when": "otherwise", "steps": []}], "concat")]))
    assert_error(r, codes={"SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"},
                 path_prefix="pipeline.steps[0].merge")


def test_unknown_op_inside_branch_path(run):
    r = run(req([br([
        {"id": "a", "when": "x > 1", "steps": [{"op": "limit", "n": 1}, {"op": "TRANSPOSE"}]},
    ])]))
    assert_error(r, "UNKNOWN_OP", "pipeline.steps[0].branches[0].steps[1].op")


def test_schema_error_inside_branch_path(run):
    r = run(req([br([
        {"id": "a", "when": "x > 1", "steps": []},
        {"id": "b", "when": "otherwise", "steps": [{"op": "limit", "n": -1}]},
    ])]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[1].steps[0].n")


def test_bad_expr_in_when_parse_mode(run):
    r = run(req([br([{"id": "a", "when": "a ^^ b", "steps": []}])]))
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].branches[0].when")


# ---------- normalization (parse mode) ----------

def test_normalized_branch_output(run):
    r = run(req([br([
        {"id": "cheap", "when": "  price < 20 ", "steps": [
            {"op": "Select", "columns": ["id", "price"]},
            {"op": "rename", "from": " price ", "to": "usd"},
        ]},
        {"id": "otherwise", "when": "otherwise", "steps": []},
    ], {"strategy": "concat"})]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok"
    steps = r.json["normalized"]["steps"]
    assert len(steps) == 1
    s = steps[0]
    assert s["op"] == "branch"
    assert s["merge"] == {"strategy": "concat"}
    assert len(s["branches"]) == 2
    b0, b1 = s["branches"]
    assert b0["id"] == "cheap"
    assert b0["when"] == "price < 20"
    assert b0["steps"] == [
        {"op": "select", "columns": ["id", "price"]},
        {"op": "rename", "mapping": {"price": "usd"}},
    ]
    assert b1["id"] == "otherwise"
    assert b1["when"] == "otherwise"
    assert b1["steps"] == []


def test_normalized_merge_default_added(run):
    r = run(req([br([{"id": "a", "when": "x > 1", "steps": []}])]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    s = r.json["normalized"]["steps"][0]
    assert s["op"] == "branch"
    assert s["merge"] == {"strategy": "concat"}


def test_normalized_nested_branch(run):
    r = run(req([br([
        {"id": "outer", "when": "x > 1", "steps": [
            br([{"id": "inner", "when": "otherwise", "steps": [{"op": "LIMIT", "n": 2}]}]),
        ]},
    ])]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    outer = r.json["normalized"]["steps"][0]
    inner = outer["branches"][0]["steps"][0]
    assert inner["op"] == "branch"
    assert inner["merge"] == {"strategy": "concat"}
    assert inner["branches"][0]["id"] == "inner"
    assert inner["branches"][0]["when"] == "otherwise"
    assert inner["branches"][0]["steps"] == [{"op": "limit", "n": 2}]
