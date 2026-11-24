"""Checkpoint 4: reusable sub-pipelines (top-level defs + call step)."""
import pytest


def req(steps, dataset, defs=None, **extra):
    body = {"pipeline": {"steps": steps}, "dataset": dataset}
    if defs is not None:
        body["defs"] = {name: {"steps": s} for name, s in defs.items()}
    body.update(extra)
    return body


def call(name, params=None):
    step = {"op": "call", "name": name}
    if params is not None:
        step["params"] = params
    return step


def assert_data(r, data, rows_in=None):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "data", "metrics"}, r.json
    assert r.json["status"] == "ok"
    assert r.json["data"] == data
    if rows_in is not None:
        assert r.json["metrics"] == {"rows_in": rows_in, "rows_out": len(data)}


def assert_err(r, code, path=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "error"
    assert r.json["error_code"] == code, r.json
    assert isinstance(r.json.get("message"), str)
    assert r.json["message"].startswith("ETL_ERROR:")
    assert isinstance(r.json["path"], str)
    if path is not None:
        assert r.json["path"] == path, r.json


# ---------- spec examples ----------

def test_example1_basic_call_with_params(run_exec):
    r = run_exec(req(
        [call("Normalize", {"mean": 100, "std": 20}), call("KeepCols", {})],
        [{"id": 1, "value": 120}, {"id": 2, "value": 80}],
        defs={
            "Normalize": [{"op": "map", "as": "z", "expr": "(value - params.mean) / params.std"}],
            "KeepCols": [{"op": "select", "columns": ["id", "z"]}],
        },
    ))
    assert_data(r, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], rows_in=2)


def test_example2_missing_definition(run_exec):
    r = run_exec(req([call("Missing", {})], [{"id": 1}], defs={}))
    assert_err(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_example2_missing_definition_parse_mode(run):
    r = run(req([call("Missing", {})], [{"id": 1}], defs={}))
    assert_err(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_example3_direct_recursion(run_exec):
    r = run_exec(req(
        [call("Loop", {})], [{"id": 1}],
        defs={"Loop": [call("Loop", {})]},
    ))
    assert_err(r, "RECURSION_FORBIDDEN", "defs[Loop].steps[0].name")


def test_example3_direct_recursion_parse_mode(run):
    r = run(req(
        [call("Loop", {})], [{"id": 1}],
        defs={"Loop": [call("Loop", {})]},
    ))
    assert_err(r, "RECURSION_FORBIDDEN", "defs[Loop].steps[0].name")


# ---------- call semantics ----------

def test_missing_defs_key_unknown_def(run_exec):
    r = run_exec(req([call("X", {})], [{"id": 1}]))
    assert_err(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_unknown_def_at_later_step(run_exec):
    r = run_exec(req(
        [{"op": "limit", "n": 5}, call("Nope")], [{"id": 1}],
        defs={"Other": []},
    ))
    assert_err(r, "UNKNOWN_DEF", "pipeline.steps[1].name")


def test_def_names_case_sensitive(run_exec):
    r = run_exec(req(
        [call("norm", {})], [{"id": 1}],
        defs={"Norm": [{"op": "limit", "n": 0}]},
    ))
    assert_err(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_case_sensitive_distinct_defs(run_exec):
    r = run_exec(req(
        [call("tag"), call("Tag")], [{"id": 1}],
        defs={
            "tag": [{"op": "map", "as": "lower", "expr": "1"}],
            "Tag": [{"op": "map", "as": "upper", "expr": "2"}],
        },
    ))
    assert_data(r, [{"id": 1, "lower": 1, "upper": 2}], rows_in=1)


def test_params_missing_defaults_to_empty(run_exec):
    r = run_exec(req(
        [call("Keep")], [{"id": 1, "x": 2}],
        defs={"Keep": [{"op": "select", "columns": ["id"]}]},
    ))
    assert_data(r, [{"id": 1}], rows_in=1)


def test_unused_defs_allowed(run_exec):
    r = run_exec(req(
        [{"op": "limit", "n": 1}], [{"id": 1}, {"id": 2}],
        defs={"Unused": [{"op": "select", "columns": ["id"]}]},
    ))
    assert_data(r, [{"id": 1}], rows_in=2)


def test_unknown_top_level_keys_ignored(run_exec):
    r = run_exec(req(
        [call("Lim", {"n": 1})], [{"id": 1}, {"id": 2}],
        defs={"Lim": [{"op": "filter", "where": "id <= params.n"}]},
        extra_stuff={"anything": [1, 2]}, version=3,
    ))
    assert_data(r, [{"id": 1}], rows_in=2)


def test_same_def_called_twice_with_different_params(run_exec):
    r = run_exec(req(
        [call("Add", {"k": 10}), call("Add", {"k": 5})],
        [{"v": 1}],
        defs={"Add": [{"op": "map", "as": "v", "expr": "v + params.k"}]},
    ))
    assert_data(r, [{"v": 16}], rows_in=1)


def test_def_with_multiple_steps(run_exec):
    r = run_exec(req(
        [call("Pipe", {"min": 2, "factor": 3})],
        [{"id": 1, "x": 1}, {"id": 2, "x": 2}, {"id": 3, "x": 3}],
        defs={"Pipe": [
            {"op": "filter", "where": "x >= params.min"},
            {"op": "map", "as": "y", "expr": "x * params.factor"},
            {"op": "select", "columns": ["id", "y"]},
        ]},
    ))
    assert_data(r, [{"id": 2, "y": 6}, {"id": 3, "y": 9}], rows_in=3)


def test_string_and_bool_params(run_exec):
    r = run_exec(req(
        [call("Pick", {"cat": "a", "flag": True})],
        [{"c": "a", "f": True}, {"c": "b", "f": True}, {"c": "a", "f": False}],
        defs={"Pick": [{"op": "filter", "where": "c == params.cat and f == params.flag"}]},
    ))
    assert_data(r, [{"c": "a", "f": True}], rows_in=3)


def test_null_param(run_exec):
    r = run_exec(req(
        [call("M", {"v": None})], [{"id": 1}],
        defs={"M": [{"op": "map", "as": "out", "expr": "params.v"}]},
    ))
    assert_data(r, [{"id": 1, "out": None}], rows_in=1)


def test_array_param_value(run_exec):
    r = run_exec(req(
        [call("M", {"tags": [1, "two", None]})], [{"id": 1}],
        defs={"M": [{"op": "map", "as": "t", "expr": "params.tags"}]},
    ))
    assert_data(r, [{"id": 1, "t": [1, "two", None]}], rows_in=1)


def test_params_reserved_over_row_field(run_exec):
    r = run_exec(req(
        [call("M", {"x": 1})], [{"id": 1, "params": 99, "x": 7}],
        defs={"M": [{"op": "map", "as": "out", "expr": "params.x"}]},
    ))
    assert_data(r, [{"id": 1, "params": 99, "x": 7, "out": 1}], rows_in=1)


def test_nested_call_uses_own_params(run_exec):
    r = run_exec(req(
        [call("Outer", {"k": 100})], [{"v": 1}],
        defs={
            "Outer": [
                {"op": "map", "as": "a", "expr": "v + params.k"},
                call("Inner", {"k": 5}),
                {"op": "map", "as": "c", "expr": "v + params.k"},
            ],
            "Inner": [{"op": "map", "as": "b", "expr": "v + params.k"}],
        },
    ))
    assert_data(r, [{"v": 1, "a": 101, "b": 6, "c": 101}], rows_in=1)


def test_call_inside_branch(run_exec):
    r = run_exec(req(
        [{"op": "branch", "branches": [
            {"when": "x > 0", "steps": [call("Tag", {"t": "pos"})]},
            {"when": "otherwise", "steps": [call("Tag", {"t": "neg"})]},
        ]}],
        [{"x": 1}, {"x": -1}, {"x": 2}],
        defs={"Tag": [{"op": "map", "as": "tag", "expr": "params.t"}]},
    ))
    assert_data(r, [
        {"x": 1, "tag": "pos"}, {"x": 2, "tag": "pos"}, {"x": -1, "tag": "neg"},
    ], rows_in=3)


def test_branch_inside_def(run_exec):
    r = run_exec(req(
        [call("Route", {"limit": 10})],
        [{"x": 5}, {"x": 15}],
        defs={"Route": [{"op": "branch", "branches": [
            {"when": "x < params.limit", "steps": [{"op": "map", "as": "s", "expr": "\"lo\""}]},
            {"when": "otherwise", "steps": [{"op": "map", "as": "s", "expr": "\"hi\""}]},
        ]}]},
    ))
    assert_data(r, [{"x": 5, "s": "lo"}, {"x": 15, "s": "hi"}], rows_in=2)


def test_call_op_case_insensitive(run_exec):
    r = run_exec(req(
        [{"op": "  CALL ", "name": "Keep", "params": {}}], [{"id": 1, "x": 2}],
        defs={"Keep": [{"op": "select", "columns": ["id"]}]},
    ))
    assert_data(r, [{"id": 1}], rows_in=1)


def test_empty_def_passthrough(run_exec):
    r = run_exec(req([call("Noop")], [{"id": 1}], defs={"Noop": []}))
    assert_data(r, [{"id": 1}], rows_in=1)


# ---------- recursion ----------

def test_indirect_recursion(run_exec):
    r = run_exec(req(
        [call("A")], [{"id": 1}],
        defs={"A": [call("B")], "B": [call("A")]},
    ))
    assert_err(r, "RECURSION_FORBIDDEN")
    assert r.json["path"] in ("defs[A].steps[0].name", "defs[B].steps[0].name")


def test_recursion_later_step_in_def(run_exec):
    r = run_exec(req(
        [call("Loop")], [{"id": 1}],
        defs={"Loop": [{"op": "limit", "n": 5}, call("Loop")]},
    ))
    assert_err(r, "RECURSION_FORBIDDEN", "defs[Loop].steps[1].name")


def test_recursion_inside_branch_of_def(run_exec):
    r = run_exec(req(
        [call("R")], [{"x": 1}],
        defs={"R": [{"op": "branch", "branches": [
            {"when": "otherwise", "steps": [call("R")]},
        ]}]},
    ))
    assert_err(r, "RECURSION_FORBIDDEN", "defs[R].steps[0].branches[0].steps[0].name")


def test_non_recursive_repeated_call_allowed(run_exec):
    # Calling the same def twice in sequence (diamond) is not recursion.
    r = run_exec(req(
        [call("Top")], [{"v": 0}],
        defs={
            "Top": [call("Inc"), call("Inc")],
            "Inc": [{"op": "map", "as": "v", "expr": "v + 1"}],
        },
    ))
    assert_data(r, [{"v": 2}], rows_in=1)


# ---------- error paths inside defs ----------

def test_unknown_def_inside_def(run_exec):
    r = run_exec(req(
        [call("Outer")], [{"id": 1}],
        defs={"Outer": [{"op": "limit", "n": 1}, call("Ghost")]},
    ))
    assert_err(r, "UNKNOWN_DEF", "defs[Outer].steps[1].name")


def test_missing_column_in_def_path(run_exec):
    r = run_exec(req(
        [call("KeepCols")], [{"id": 1}],
        defs={"KeepCols": [{"op": "select", "columns": ["id", "nope"]}]},
    ))
    assert_err(r, "MISSING_COLUMN", "defs[KeepCols].steps[0].columns[1]")


def test_bad_expr_in_def_path(run_exec):
    r = run_exec(req(
        [call("M")], [{"id": 1}],
        defs={"M": [{"op": "map", "as": "y", "expr": "id +* "}]},
    ))
    assert_err(r, "BAD_EXPR", "defs[M].steps[0].expr")


def test_unknown_op_in_def_path(run_exec):
    r = run_exec(req(
        [call("M")], [{"id": 1}],
        defs={"M": [{"op": "limit", "n": 1}, {"op": "transpose"}]},
    ))
    assert_err(r, "UNKNOWN_OP", "defs[M].steps[1].op")


# ---------- call step validation ----------

def test_call_missing_name(run_exec):
    r = run_exec(req([{"op": "call", "params": {}}], [{"id": 1}], defs={}))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].name")


@pytest.mark.parametrize("name", ["1abc", "a-b", "has space", ""])
def test_call_invalid_name_pattern(run_exec, name):
    r = run_exec(req([call(name, {})], [{"id": 1}], defs={name: []}))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].name")


def test_call_name_not_string(run_exec):
    r = run_exec(req([{"op": "call", "name": 5}], [{"id": 1}], defs={}))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].name")


@pytest.mark.parametrize("params", [[1, 2], "x", 3])
def test_call_params_not_object(run_exec, params):
    r = run_exec(req(
        [{"op": "call", "name": "D", "params": params}], [{"id": 1}],
        defs={"D": []},
    ))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].params")


def test_call_params_nested_object_rejected(run_exec):
    r = run_exec(req(
        [call("D", {"a": 1, "b": {"c": 2}})], [{"id": 1}],
        defs={"D": []},
    ))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].params")


# ---------- parse (non-execute) mode ----------

def test_parse_mode_call_normalized(run):
    r = run(req(
        [{"op": "Call", "name": "Normalize", "params": {"mean": 10, "std": 2}},
         {"op": "call", "name": "Keep"}],
        [],
        defs={
            "Normalize": [{"op": "map", "as": "z", "expr": "(value - params.mean) / params.std"}],
            "Keep": [{"op": "select", "columns": ["z"]}],
        },
    ))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok", "normalized": {"steps": [
        {"op": "call", "name": "Normalize", "params": {"mean": 10, "std": 2}},
        {"op": "call", "name": "Keep", "params": {}},
    ]}}


def test_parse_mode_indirect_recursion(run):
    r = run(req(
        [call("A")], [],
        defs={"A": [call("B")], "B": [call("A")]},
    ))
    assert_err(r, "RECURSION_FORBIDDEN")
    assert r.json["path"] in ("defs[A].steps[0].name", "defs[B].steps[0].name")
