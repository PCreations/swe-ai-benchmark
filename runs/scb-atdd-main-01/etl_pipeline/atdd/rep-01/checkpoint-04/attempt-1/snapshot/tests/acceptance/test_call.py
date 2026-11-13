"""Acceptance tests for checkpoint 4: reusable sub-pipelines (`defs` + `call`)."""

EXEC = ("--execute",)


def req(steps, dataset=None, defs=None, **extra):
    r = {"pipeline": {"steps": steps}, "dataset": [] if dataset is None else dataset}
    if defs is not None:
        r["defs"] = defs
    r.update(extra)
    return r


def execute(run, steps, dataset, defs=None, **extra):
    return run(req(steps, dataset, defs, **extra), args=EXEC)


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


def assert_error(r, code=None, path=None, path_prefix=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "error_code", "message", "path"}, r.json
    assert r.json["status"] == "error"
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:")
    if code is not None:
        assert r.json["error_code"] == code, r.json
    if path is not None:
        assert r.json["path"] == path, r.json
    if path_prefix is not None:
        assert r.json["path"].startswith(path_prefix), r.json
    return r.json


def call(name, params=None):
    step = {"op": "call", "name": name}
    if params is not None:
        step["params"] = params
    return step


def d(*steps):
    return {"steps": list(steps)}


# ---------- spec examples ----------

def test_example1_basic_call_with_params(run):
    defs = {
        "Normalize": d({"op": "map", "as": "z", "expr": "(value - params.mean) / params.std"}),
        "KeepCols": d({"op": "select", "columns": ["id", "z"]}),
    }
    r = execute(run, [
        call("Normalize", {"mean": 100, "std": 20}),
        call("KeepCols", {}),
    ], [{"id": 1, "value": 120}, {"id": 2, "value": 80}], defs)
    j = assert_data(r, [{"id": 1, "z": 1}, {"id": 2, "z": -1}])
    assert j["metrics"] == {"rows_in": 2, "rows_out": 2}


def test_example2_missing_definition(run):
    r = execute(run, [call("Missing", {})], [{"id": 1}], {})
    assert_error(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_example3_direct_recursion(run):
    defs = {"Loop": d(call("Loop", {}))}
    r = execute(run, [call("Loop", {})], [{"id": 1}], defs)
    assert_error(r, "RECURSION_FORBIDDEN", "defs[Loop].steps[0].name")


# ---------- call semantics ----------

def test_params_missing_defaults_to_empty(run):
    defs = {"Tag": d({"op": "map", "as": "t", "expr": '"x"'})}
    r = execute(run, [call("Tag")], [{"id": 1}], defs)
    assert_data(r, [{"id": 1, "t": "x"}])


def test_normalized_call_step_parse_mode(run):
    defs = {"Tag": d({"op": "map", "as": "t", "expr": '"x"'})}
    r = run(req([{"op": "call", "name": "Tag", "params": {"a": 1}}, call("Tag")], [], defs))
    assert r.returncode == 0, (r.stdout, r.stderr)
    steps = r.json["normalized"]["steps"]
    assert steps[0] == {"op": "call", "name": "Tag", "params": {"a": 1}}
    assert steps[1] == {"op": "call", "name": "Tag", "params": {}}


def test_op_call_case_insensitive(run):
    defs = {"Tag": d({"op": "map", "as": "t", "expr": "params.v"})}
    r = execute(run, [{"op": " CALL ", "name": "Tag", "params": {"v": 7}}], [{"id": 1}], defs)
    assert_data(r, [{"id": 1, "t": 7}])


def test_def_names_case_sensitive(run):
    defs = {"Normalize": d({"op": "limit", "n": 1})}
    r = execute(run, [call("normalize", {})], [{"id": 1}], defs)
    assert_error(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_call_without_defs_key_is_unknown_def(run):
    r = execute(run, [{"op": "filter", "where": "true"}, call("X", {})], [{"id": 1}])
    assert_error(r, "UNKNOWN_DEF", "pipeline.steps[1].name")


def test_unused_defs_allowed(run):
    defs = {
        "Unused": d({"op": "limit", "n": 0}),
        "Used": d({"op": "map", "as": "k", "expr": "id * 2"}),
    }
    r = execute(run, [call("Used", {})], [{"id": 1}, {"id": 2}], defs)
    assert_data(r, [{"id": 1, "k": 2}, {"id": 2, "k": 4}])


def test_defs_without_any_call(run):
    defs = {"A": d({"op": "limit", "n": 0})}
    r = execute(run, [{"op": "map", "as": "y", "expr": "x + 1"}], [{"x": 1}], defs)
    assert_data(r, [{"x": 1, "y": 2}])


def test_unknown_top_level_keys_ignored(run):
    defs = {"A": d({"op": "limit", "n": 1})}
    r = execute(run, [call("A", {})], [{"id": 1}, {"id": 2}], defs,
                extra_key={"foo": 1}, version=3)
    assert_data(r, [{"id": 1}], rows_in=2)


def test_same_def_called_multiple_times(run):
    defs = {"Add": d({"op": "map", "as": "x", "expr": "x + params.n"})}
    r = execute(run, [call("Add", {"n": 1}), call("Add", {"n": 10})], [{"x": 0}], defs)
    assert_data(r, [{"x": 11}])


def test_params_in_filter(run):
    defs = {"MinPrice": d({"op": "filter", "where": "price >= params.min"})}
    r = execute(run, [call("MinPrice", {"min": 20})],
                [{"price": 10}, {"price": 20}, {"price": 30}], defs)
    assert_data(r, [{"price": 20}, {"price": 30}], rows_in=3)


def test_params_string_bool_null_values(run):
    defs = {"P": d(
        {"op": "map", "as": "s", "expr": "params.s + \"!\""},
        {"op": "map", "as": "b", "expr": "!params.b"},
        {"op": "map", "as": "n", "expr": "params.n"},
    )}
    r = execute(run, [call("P", {"s": "hi", "b": True, "n": None})], [{"id": 1}], defs)
    assert_data(r, [{"id": 1, "s": "hi!", "b": False, "n": None}])


def test_params_array_value(run):
    defs = {"P": d({"op": "map", "as": "a", "expr": "params.arr"})}
    r = execute(run, [call("P", {"arr": [1, "x", None]})], [{"id": 1}], defs)
    assert_data(r, [{"id": 1, "a": [1, "x", None]}])


def test_row_field_named_params_not_accessible(run):
    defs = {"P": d({"op": "map", "as": "out", "expr": "params.x"})}
    r = execute(run, [call("P", {"x": 1})], [{"params": 99, "x": 5}], defs)
    assert_data(r, [{"params": 99, "x": 5, "out": 1}])


def test_nested_call_has_own_params(run):
    defs = {
        "Outer": d(
            {"op": "map", "as": "o", "expr": "params.v"},
            call("Inner", {"v": 2}),
            {"op": "map", "as": "o2", "expr": "params.v"},
        ),
        "Inner": d({"op": "map", "as": "i", "expr": "params.v"}),
    }
    r = execute(run, [call("Outer", {"v": 1})], [{"id": 1}], defs)
    assert_data(r, [{"id": 1, "o": 1, "i": 2, "o2": 1}])


def test_diamond_calls_not_recursion(run):
    defs = {
        "A": d(call("B", {}), call("C", {})),
        "B": d(call("D", {"n": 1})),
        "C": d(call("D", {"n": 2})),
        "D": d({"op": "map", "as": "x", "expr": "x + params.n"}),
    }
    r = execute(run, [call("A", {})], [{"x": 0}], defs)
    assert_data(r, [{"x": 3}])


def test_call_inside_branch(run):
    defs = {"Tag": d({"op": "map", "as": "tag", "expr": "params.t"})}
    r = execute(run, [{"op": "branch", "branches": [
        {"id": "a", "when": "v < 5", "steps": [call("Tag", {"t": "low"})]},
        {"id": "otherwise", "when": "otherwise", "steps": [call("Tag", {"t": "high"})]},
    ]}], [{"v": 1}, {"v": 9}], defs)
    assert_data(r, [{"v": 1, "tag": "low"}, {"v": 9, "tag": "high"}])


def test_branch_inside_def(run):
    defs = {"Route": d({"op": "branch", "branches": [
        {"id": "a", "when": "v < params.cut", "steps": [{"op": "map", "as": "k", "expr": '"lo"'}]},
        {"id": "otherwise", "when": "otherwise", "steps": [{"op": "map", "as": "k", "expr": '"hi"'}]},
    ]})}
    r = execute(run, [call("Route", {"cut": 5})], [{"v": 7}, {"v": 2}], defs)
    assert_data(r, [{"v": 2, "k": "lo"}, {"v": 7, "k": "hi"}])


def test_empty_def_steps_is_identity(run):
    defs = {"Nop": d()}
    r = execute(run, [call("Nop", {})], [{"id": 1}, {"id": 2}], defs)
    assert_data(r, [{"id": 1}, {"id": 2}])


# ---------- errors ----------

def test_indirect_recursion(run):
    defs = {"A": d(call("B", {})), "B": d(call("A", {}))}
    r = execute(run, [call("A", {})], [{"id": 1}], defs)
    assert_error(r, "RECURSION_FORBIDDEN", path_prefix="defs[")


def test_unknown_def_inside_def(run):
    defs = {"A": d({"op": "limit", "n": 5}, call("Nope", {}))}
    r = execute(run, [call("A", {})], [{"id": 1}], defs)
    assert_error(r, "UNKNOWN_DEF", "defs[A].steps[1].name")


def test_missing_column_inside_def_path(run):
    defs = {"KeepCols": d({"op": "select", "columns": ["id", "nope"]})}
    r = execute(run, [call("KeepCols", {})], [{"id": 1}], defs)
    assert_error(r, "MISSING_COLUMN", "defs[KeepCols].steps[0].columns[1]")


def test_bad_expr_inside_def_path(run):
    defs = {"M": d({"op": "filter", "where": "true"}, {"op": "map", "as": "z", "expr": "a + * b"})}
    r = execute(run, [call("M", {})], [{"a": 1}], defs)
    assert_error(r, "BAD_EXPR", "defs[M].steps[1].expr")


def test_unknown_op_inside_def_path(run):
    defs = {"M": d({"op": "explode"})}
    r = execute(run, [call("M", {})], [{"a": 1}], defs)
    assert_error(r, "UNKNOWN_OP", "defs[M].steps[0].op")


def test_invalid_call_name_pattern(run):
    defs = {"A": d()}
    r = execute(run, [call("1bad", {})], [{"id": 1}], defs)
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].name")


def test_call_name_not_string(run):
    r = execute(run, [{"op": "call", "name": 5, "params": {}}], [{"id": 1}], {})
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].name")


def test_call_missing_name(run):
    r = execute(run, [{"op": "call", "params": {}}], [{"id": 1}], {})
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].name")


def test_params_nested_object_rejected(run):
    defs = {"A": d()}
    r = execute(run, [call("A", {"x": {"y": 1}})], [{"id": 1}], defs)
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].params")


def test_params_not_object_rejected(run):
    defs = {"A": d()}
    r = execute(run, [call("A", [1, 2])], [{"id": 1}], defs)
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].params")
