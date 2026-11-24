"""Checkpoint 4: reusable sub-pipelines (top-level `defs` + `call` step)."""
import pytest

SCHEMA = "SCHEMA_VALIDATION_FAILED"


def req(steps, dataset, defs=None, **extra):
    r = {"pipeline": {"steps": steps}, "dataset": dataset}
    if defs is not None:
        r["defs"] = {name: {"steps": s} for name, s in defs.items()}
    r.update(extra)
    return r


def call(name, params="default"):
    step = {"op": "call", "name": name}
    if params == "default":
        step["params"] = {}
    elif params is not None:
        step["params"] = params
    return step


def assert_data(r, data, rows_in):
    assert r.returncode == 0, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "ok", r.stdout
    assert r.json.get("data") == data, r.stdout
    assert r.json.get("metrics") == {"rows_in": rows_in, "rows_out": len(data)}, r.stdout


def assert_error(r, code, path=None):
    assert r.returncode != 0, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "error", r.stdout
    assert r.json.get("error_code") == code, r.stdout
    assert isinstance(r.json.get("message"), str), r.stdout
    assert r.json["message"].startswith("ETL_ERROR:"), r.stdout
    if path is not None:
        assert r.json.get("path") == path, r.stdout


# ---------- spec examples ----------

EXAMPLE1 = {
    "defs": {
        "Normalize": {"steps": [
            {"op": "map", "as": "z", "expr": "(value - params.mean) / params.std"}
        ]},
        "KeepCols": {"steps": [
            {"op": "select", "columns": ["id", "z"]}
        ]},
    },
    "pipeline": {"steps": [
        {"op": "call", "name": "Normalize", "params": {"mean": 100, "std": 20}},
        {"op": "call", "name": "KeepCols", "params": {}},
    ]},
    "dataset": [{"id": 1, "value": 120}, {"id": 2, "value": 80}],
}


def test_example1_basic_call_with_params(execute):
    r = execute(EXAMPLE1)
    assert_data(r, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], rows_in=2)


def test_example2_missing_definition(execute):
    r = execute({
        "defs": {},
        "pipeline": {"steps": [{"op": "call", "name": "Missing", "params": {}}]},
        "dataset": [{"id": 1}],
    })
    assert_error(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_example3_direct_recursion(execute):
    r = execute({
        "defs": {"Loop": {"steps": [{"op": "call", "name": "Loop", "params": {}}]}},
        "pipeline": {"steps": [{"op": "call", "name": "Loop", "params": {}}]},
        "dataset": [{"id": 1}],
    })
    assert_error(r, "RECURSION_FORBIDDEN", "defs[Loop].steps[0].name")


# ---------- execution semantics ----------

def test_params_in_filter(execute):
    r = execute(req(
        [call("AtLeast", {"min": 10})],
        [{"id": 1, "v": 5}, {"id": 2, "v": 10}, {"id": 3, "v": 15}],
        defs={"AtLeast": [{"op": "filter", "where": "v >= params.min"}]},
    ))
    assert_data(r, [{"id": 2, "v": 10}, {"id": 3, "v": 15}], rows_in=3)


def test_params_string_and_boolean_values(execute):
    r = execute(req(
        [call("Tag", {"label": "x", "flag": True})],
        [{"id": 1}],
        defs={"Tag": [
            {"op": "map", "as": "label", "expr": "params.label"},
            {"op": "map", "as": "flag", "expr": "params.flag"},
        ]},
    ))
    assert_data(r, [{"id": 1, "label": "x", "flag": True}], rows_in=1)


def test_params_null_value(execute):
    r = execute(req(
        [call("Tag", {"v": None})],
        [{"id": 1}],
        defs={"Tag": [{"op": "map", "as": "v", "expr": "params.v"}]},
    ))
    assert_data(r, [{"id": 1, "v": None}], rows_in=1)


def test_params_array_value_allowed(execute):
    r = execute(req(
        [call("Tag", {"tags": ["a", "b"]})],
        [{"id": 1}],
        defs={"Tag": [{"op": "map", "as": "tags", "expr": "params.tags"}]},
    ))
    assert_data(r, [{"id": 1, "tags": ["a", "b"]}], rows_in=1)


def test_missing_params_defaults_to_empty(execute):
    r = execute(req(
        [call("Keep", params=None)],
        [{"id": 1, "x": 2}],
        defs={"Keep": [{"op": "select", "columns": ["id"]}]},
    ))
    assert_data(r, [{"id": 1}], rows_in=1)


def test_same_def_called_twice_with_different_params(execute):
    r = execute(req(
        [call("Add", {"n": 1}), call("Add", {"n": 10})],
        [{"v": 0}, {"v": 5}],
        defs={"Add": [{"op": "map", "as": "v", "expr": "v + params.n"}]},
    ))
    assert_data(r, [{"v": 11}, {"v": 16}], rows_in=2)


def test_nested_call_uses_callee_params(execute):
    r = execute(req(
        [call("Outer", {"x": 1})],
        [{"id": 1}],
        defs={
            "Outer": [
                {"op": "map", "as": "a", "expr": "params.x"},
                call("Inner", {"x": 5}),
                {"op": "map", "as": "c", "expr": "params.x"},
            ],
            "Inner": [{"op": "map", "as": "b", "expr": "params.x"}],
        },
    ))
    assert_data(r, [{"id": 1, "a": 1, "b": 5, "c": 1}], rows_in=1)


def test_call_steps_interleave_with_main_steps(execute):
    r = execute(req(
        [
            {"op": "filter", "where": "id != 2"},
            call("Double", {"k": 2}),
            {"op": "limit", "n": 1},
        ],
        [{"id": 1, "v": 3}, {"id": 2, "v": 4}, {"id": 3, "v": 5}],
        defs={"Double": [{"op": "map", "as": "v", "expr": "v * params.k"}]},
    ))
    assert_data(r, [{"id": 1, "v": 6}], rows_in=3)


def test_call_inside_branch(execute):
    r = execute(req(
        [{"op": "branch", "branches": [
            {"when": "v < 10", "steps": [call("Tag", {"t": "lo"})]},
            {"when": "otherwise", "steps": [call("Tag", {"t": "hi"})]},
        ], "merge": {"strategy": "concat"}}],
        [{"id": 1, "v": 20}, {"id": 2, "v": 3}],
        defs={"Tag": [{"op": "map", "as": "t", "expr": "params.t"}]},
    ))
    assert_data(r, [{"id": 2, "v": 3, "t": "lo"}, {"id": 1, "v": 20, "t": "hi"}], rows_in=2)


def test_branch_inside_def(execute):
    r = execute(req(
        [call("Split", {"cut": 10})],
        [{"id": 1, "v": 20}, {"id": 2, "v": 3}],
        defs={"Split": [{"op": "branch", "branches": [
            {"when": "v < params.cut", "steps": [{"op": "map", "as": "t", "expr": "\"lo\""}]},
            {"when": "otherwise", "steps": [{"op": "map", "as": "t", "expr": "\"hi\""}]},
        ]}]},
    ))
    assert_data(r, [{"id": 2, "v": 3, "t": "lo"}, {"id": 1, "v": 20, "t": "hi"}], rows_in=2)


def test_params_is_reserved_over_row_field(execute):
    r = execute(req(
        [call("Get", {"k": 7})],
        [{"id": 1, "params": 5}],
        defs={"Get": [{"op": "map", "as": "out", "expr": "params.k"}]},
    ))
    assert_data(r, [{"id": 1, "params": 5, "out": 7}], rows_in=1)


def test_unused_defs_allowed(execute):
    r = execute(req(
        [{"op": "select", "columns": ["id"]}],
        [{"id": 1, "x": 2}],
        defs={"Unused": [{"op": "limit", "n": 0}]},
    ))
    assert_data(r, [{"id": 1}], rows_in=1)


def test_unknown_top_level_keys_ignored(execute):
    r = execute(req(
        [call("Keep")],
        [{"id": 1, "x": 2}],
        defs={"Keep": [{"op": "select", "columns": ["id"]}]},
        extra_stuff={"a": 1}, version=3,
    ))
    assert_data(r, [{"id": 1}], rows_in=1)


def test_empty_def_steps_is_identity(execute):
    r = execute(req([call("Nothing")], [{"id": 1}], defs={"Nothing": []}))
    assert_data(r, [{"id": 1}], rows_in=1)


def test_empty_dataset_with_call(execute):
    r = execute(req([call("Keep")], [], defs={"Keep": [{"op": "select", "columns": ["id"]}]}))
    assert_data(r, [], rows_in=0)


# ---------- errors ----------

def test_def_names_are_case_sensitive(execute):
    r = execute(req([call("Normalize")], [{"id": 1}], defs={"normalize": []}))
    assert_error(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_unknown_def_without_defs_key(execute):
    r = execute(req([call("Nope")], [{"id": 1}]))
    assert_error(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_unknown_def_inside_def(execute):
    r = execute(req(
        [call("A")],
        [{"id": 1}],
        defs={"A": [{"op": "limit", "n": 5}, call("Ghost")]},
    ))
    assert_error(r, "UNKNOWN_DEF", "defs[A].steps[1].name")


def test_unknown_def_inside_branch_path(execute):
    r = execute(req(
        [{"op": "limit", "n": 1}, {"op": "branch", "branches": [
            {"when": "otherwise", "steps": [call("Ghost")]},
        ]}],
        [{"id": 1}],
        defs={},
    ))
    assert_error(r, "UNKNOWN_DEF", "pipeline.steps[1].branches[0].steps[0].name")


def test_unknown_def_without_execute(run):
    r = run(req([call("Missing")], [{"id": 1}], defs={}))
    assert_error(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_direct_recursion_without_execute(run):
    r = run({
        "defs": {"Loop": {"steps": [{"op": "call", "name": "Loop", "params": {}}]}},
        "pipeline": {"steps": [{"op": "call", "name": "Loop", "params": {}}]},
        "dataset": [{"id": 1}],
    })
    assert_error(r, "RECURSION_FORBIDDEN", "defs[Loop].steps[0].name")


def test_direct_recursion_with_empty_dataset(execute):
    r = execute(req([call("Loop")], [], defs={"Loop": [call("Loop")]}))
    assert_error(r, "RECURSION_FORBIDDEN", "defs[Loop].steps[0].name")


def test_direct_recursion_after_other_steps(execute):
    r = execute(req(
        [call("Loop")],
        [{"id": 1}],
        defs={"Loop": [{"op": "limit", "n": 3}, call("Loop")]},
    ))
    assert_error(r, "RECURSION_FORBIDDEN", "defs[Loop].steps[1].name")


def test_mutual_recursion_forbidden(execute):
    r = execute(req(
        [call("A")],
        [{"id": 1}],
        defs={"A": [call("B")], "B": [call("A")]},
    ))
    assert_error(r, "RECURSION_FORBIDDEN")
    assert r.json.get("path") in ("defs[A].steps[0].name", "defs[B].steps[0].name"), r.stdout


def test_recursion_via_branch_forbidden(execute):
    r = execute(req(
        [call("R")],
        [{"id": 1}],
        defs={"R": [{"op": "branch", "branches": [
            {"when": "otherwise", "steps": [call("R")]},
        ]}]},
    ))
    assert_error(r, "RECURSION_FORBIDDEN", "defs[R].steps[0].branches[0].steps[0].name")


def test_missing_column_inside_def_path(execute):
    r = execute(req(
        [call("KeepCols")],
        [{"id": 1}],
        defs={"KeepCols": [{"op": "select", "columns": ["id", "z"]}]},
    ))
    assert_error(r, "MISSING_COLUMN", "defs[KeepCols].steps[0].columns[1]")


def test_bad_expr_inside_def_path(execute):
    r = execute(req(
        [call("Bad")],
        [{"id": 1}],
        defs={"Bad": [{"op": "limit", "n": 1}, {"op": "map", "as": "x", "expr": "1 +"}]},
    ))
    assert_error(r, "BAD_EXPR", "defs[Bad].steps[1].expr")


def test_unknown_op_inside_def_path(execute):
    r = execute(req(
        [call("Bad")],
        [{"id": 1}],
        defs={"Bad": [{"op": "explode"}]},
    ))
    assert_error(r, "UNKNOWN_OP", "defs[Bad].steps[0].op")


@pytest.mark.parametrize("name", ["1abc", "has-dash", "has space", ""])
def test_invalid_call_name_is_schema_error(execute, name):
    r = execute(req([call(name)], [{"id": 1}], defs={}))
    assert_error(r, SCHEMA, "pipeline.steps[0].name")


def test_non_string_call_name_is_schema_error(execute):
    r = execute(req([{"op": "call", "name": 5, "params": {}}], [{"id": 1}], defs={}))
    assert_error(r, SCHEMA, "pipeline.steps[0].name")


def test_missing_call_name_is_schema_error(execute):
    r = execute(req([{"op": "call", "params": {}}], [{"id": 1}], defs={}))
    assert_error(r, SCHEMA, "pipeline.steps[0].name")


def test_params_not_object_is_schema_error(execute):
    r = execute(req([call("A", [1, 2])], [{"id": 1}], defs={"A": []}))
    assert_error(r, SCHEMA)
    assert r.json.get("path", "").startswith("pipeline.steps[0].params"), r.stdout


def test_params_nested_object_is_schema_error(execute):
    r = execute(req([call("A", {"x": {"y": 1}})], [{"id": 1}], defs={"A": []}))
    assert_error(r, SCHEMA)
    assert r.json.get("path", "").startswith("pipeline.steps[0].params"), r.stdout


# ---------- normalization (no --execute) ----------

def test_normalized_call_step(run):
    r = run(req(
        [call("Keep", {"mean": 10, "std": 2})],
        [{"id": 1}],
        defs={"Keep": [{"op": "select", "columns": ["id"]}]},
    ))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json.get("status") == "ok", r.stdout
    assert r.json["normalized"]["steps"] == [
        {"op": "call", "name": "Keep", "params": {"mean": 10, "std": 2}}
    ]


def test_normalized_call_step_missing_params_defaults(run):
    r = run(req([{"op": "CALL", "name": "Keep"}], [{"id": 1}],
                defs={"Keep": [{"op": "select", "columns": ["id"]}]}))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json.get("status") == "ok", r.stdout
    assert r.json["normalized"]["steps"] == [{"op": "call", "name": "Keep", "params": {}}]
