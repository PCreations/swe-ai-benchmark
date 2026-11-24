"""Checkpoint 4: reusable sub-pipelines (top-level defs + call step)."""
import pytest


def req(steps, dataset, defs=None):
    r = {"pipeline": {"steps": steps}, "dataset": dataset}
    if defs is not None:
        r["defs"] = defs
    return r


def d(*steps):
    return {"steps": list(steps)}


def call(name, params=None, op="call"):
    s = {"op": op, "name": name}
    if params is not None:
        s["params"] = params
    return s


def assert_ok(r, data=None, rows_in=None):
    assert r.returncode == 0, r.stdout + r.stderr
    j = r.json
    assert isinstance(j, dict), r.stdout
    assert j.get("status") == "ok", j
    if "data" in j:
        assert j["metrics"]["rows_out"] == len(j["data"])
        if rows_in is not None:
            assert j["metrics"]["rows_in"] == rows_in
        if data is not None:
            assert j["data"] == data
    return j


def assert_err(r, code, path=None):
    assert r.returncode != 0, r.stdout + r.stderr
    j = r.json
    assert isinstance(j, dict), r.stdout
    assert j.get("status") == "error", j
    assert j.get("error_code") == code, j
    assert isinstance(j.get("message"), str) and j["message"].startswith("ETL_ERROR:")
    if path is not None:
        if isinstance(path, (set, tuple)):
            assert j.get("path") in path, j
        else:
            assert j.get("path") == path, j
    assert "data" not in j
    return j


BOTH_MODES = pytest.mark.parametrize("mode", ["parse", "execute"])


def runner(run, run_exec, mode):
    return run_exec if mode == "execute" else run


NORMALIZE = d({"op": "map", "as": "z", "expr": "(value - params.mean) / params.std"})
KEEP = d({"op": "select", "columns": ["id", "z"]})


# ---------- spec examples ----------

def test_example_basic_call_with_params(run_exec):
    r = run_exec(req(
        [call("Normalize", {"mean": 100, "std": 20}), call("KeepCols", {})],
        [{"id": 1, "value": 120}, {"id": 2, "value": 80}],
        {"Normalize": NORMALIZE, "KeepCols": KEEP},
    ))
    j = assert_ok(r)
    assert j["status"] == "ok"
    assert j["data"] == [{"id": 1, "z": 1}, {"id": 2, "z": -1}]
    assert j["metrics"] == {"rows_in": 2, "rows_out": 2}


@BOTH_MODES
def test_example_missing_definition(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req([call("Missing", {})], [{"id": 1}], {}))
    assert_err(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


@BOTH_MODES
def test_example_direct_recursion(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req(
        [call("Loop", {})], [{"id": 1}],
        {"Loop": d(call("Loop", {}))},
    ))
    assert_err(r, "RECURSION_FORBIDDEN", "defs[Loop].steps[0].name")


# ---------- execution semantics ----------

def test_params_missing_defaults_to_empty(run_exec):
    r = run_exec(req(
        [call("Tag")], [{"id": 1}, {"id": 2}],
        {"Tag": d({"op": "map", "as": "t", "expr": '"x"'})},
    ))
    assert_ok(r, [{"id": 1, "t": "x"}, {"id": 2, "t": "x"}], rows_in=2)


def test_param_used_in_filter(run_exec):
    r = run_exec(req(
        [call("AtLeast", {"min": 10})],
        [{"id": 1, "v": 5}, {"id": 2, "v": 10}, {"id": 3, "v": 15}],
        {"AtLeast": d({"op": "filter", "where": "v >= params.min"})},
    ))
    assert_ok(r, [{"id": 2, "v": 10}, {"id": 3, "v": 15}], rows_in=3)


def test_string_and_bool_params(run_exec):
    r = run_exec(req(
        [call("Label", {"label": "hi", "flag": True})],
        [{"id": 1}],
        {"Label": d(
            {"op": "map", "as": "l", "expr": "params.label"},
            {"op": "map", "as": "f", "expr": "params.flag"},
        )},
    ))
    assert_ok(r, [{"id": 1, "l": "hi", "f": True}])


def test_same_def_called_twice_with_different_params(run_exec):
    defs = {"Add": d({"op": "map", "as": "v", "expr": "v + params.n"})}
    r = run_exec(req(
        [call("Add", {"n": 1}), call("Add", {"n": 10})],
        [{"id": 1, "v": 0}, {"id": 2, "v": 5}],
        defs,
    ))
    assert_ok(r, [{"id": 1, "v": 11}, {"id": 2, "v": 16}])


def test_params_reserved_row_field_not_accessible(run_exec):
    r = run_exec(req(
        [call("P", {"k": 7})],
        [{"id": 1, "params": 99}],
        {"P": d({"op": "map", "as": "out", "expr": "params.k"})},
    ))
    j = assert_ok(r)
    assert j["data"][0]["out"] == 7


def test_steps_before_and_after_call(run_exec):
    r = run_exec(req(
        [
            {"op": "map", "as": "w", "expr": "v * 2"},
            call("Big", {"t": 5}),
            {"op": "select", "columns": ["id", "w"]},
        ],
        [{"id": 1, "v": 1}, {"id": 2, "v": 3}, {"id": 3, "v": 4}],
        {"Big": d({"op": "filter", "where": "w > params.t"})},
    ))
    assert_ok(r, [{"id": 2, "w": 6}, {"id": 3, "w": 8}], rows_in=3)


def test_nested_non_recursive_calls(run_exec):
    defs = {
        "Outer": d(call("Inner", {"n": 3}), {"op": "map", "as": "b", "expr": "a + 1"}),
        "Inner": d({"op": "map", "as": "a", "expr": "params.n * 2"}),
    }
    r = run_exec(req([call("Outer", {})], [{"id": 1}], defs))
    assert_ok(r, [{"id": 1, "a": 6, "b": 7}])


def test_inner_call_params_are_its_own(run_exec):
    defs = {
        "Outer": d(
            {"op": "map", "as": "o", "expr": "params.x"},
            call("Inner", {"x": 2}),
            {"op": "map", "as": "o2", "expr": "params.x"},
        ),
        "Inner": d({"op": "map", "as": "i", "expr": "params.x"}),
    }
    r = run_exec(req([call("Outer", {"x": 1})], [{"id": 1}], defs))
    assert_ok(r, [{"id": 1, "o": 1, "i": 2, "o2": 1}])


def test_call_inside_branch(run_exec):
    defs = {"Tag": d({"op": "map", "as": "tag", "expr": "params.t"})}
    r = run_exec(req(
        [{"op": "branch", "branches": [
            {"when": "price < 20", "steps": [call("Tag", {"t": "cheap"})]},
            {"when": "otherwise", "steps": [call("Tag", {"t": "premium"})]},
        ]}],
        [{"id": 1, "price": 10}, {"id": 2, "price": 25}],
        defs,
    ))
    assert_ok(r, [{"id": 1, "price": 10, "tag": "cheap"},
                  {"id": 2, "price": 25, "tag": "premium"}])


def test_def_with_empty_steps_passes_rows(run_exec):
    r = run_exec(req([call("Noop", {})], [{"id": 1}, {"id": 2}], {"Noop": d()}))
    assert_ok(r, [{"id": 1}, {"id": 2}])


def test_unused_defs_allowed(run_exec):
    defs = {"Normalize": NORMALIZE, "Unused": KEEP}
    r = run_exec(req([call("Normalize", {"mean": 0, "std": 1})],
                     [{"id": 1, "value": 3}], defs))
    assert_ok(r, [{"id": 1, "value": 3, "z": 3}])


def test_defs_without_calls_ok(run_exec):
    r = run_exec(req([{"op": "limit", "n": 1}], [{"id": 1}, {"id": 2}], {"X": KEEP}))
    assert_ok(r, [{"id": 1}])


def test_call_on_empty_dataset(run_exec):
    r = run_exec(req([call("Normalize", {"mean": 0, "std": 1})], [],
                     {"Normalize": NORMALIZE}))
    assert_ok(r, [], rows_in=0)


def test_call_op_case_insensitive(run_exec):
    r = run_exec(req([call("Noop", {}, op=" CALL ")], [{"id": 1}], {"Noop": d()}))
    assert_ok(r, [{"id": 1}])


def test_unknown_top_level_keys_ignored_with_defs(run_exec):
    body = req([call("Noop", {})], [{"id": 1}], {"Noop": d()})
    body["extra"] = {"whatever": 1}
    assert_ok(run_exec(body), [{"id": 1}])


def test_parse_mode_ok_with_call(run):
    r = run(req([call("Normalize", {"mean": 1, "std": 2})], [{"id": 1, "value": 1}],
                {"Normalize": NORMALIZE}))
    j = assert_ok(r)
    assert "normalized" in j


# ---------- errors ----------

@BOTH_MODES
def test_def_names_case_sensitive(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req([call("normalize", {})], [{"id": 1}],
                                        {"Normalize": NORMALIZE}))
    assert_err(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


@BOTH_MODES
def test_unknown_def_without_defs_key(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req([call("X", {})], [{"id": 1}]))
    assert_err(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


@BOTH_MODES
def test_unknown_def_inside_def(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req(
        [call("A", {})], [{"id": 1}],
        {"A": d({"op": "limit", "n": 5}, call("Nope", {}))},
    ))
    assert_err(r, "UNKNOWN_DEF", "defs[A].steps[1].name")


@BOTH_MODES
def test_unknown_def_inside_branch(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req(
        [{"op": "branch", "branches": [{"when": "otherwise", "steps": [call("Nope")]}]}],
        [{"id": 1}], {},
    ))
    assert_err(r, "UNKNOWN_DEF", "pipeline.steps[0].branches[0].steps[0].name")


@BOTH_MODES
def test_indirect_recursion(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req(
        [call("A", {})], [{"id": 1}],
        {"A": d(call("B", {})), "B": d(call("A", {}))},
    ))
    assert_err(r, "RECURSION_FORBIDDEN",
               {"defs[A].steps[0].name", "defs[B].steps[0].name"})


@BOTH_MODES
def test_recursion_inside_branch_in_def(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req(
        [call("R", {})], [{"id": 1}],
        {"R": d({"op": "branch", "branches": [
            {"when": "id > 100", "steps": [call("R", {})]},
        ]})},
    ))
    assert_err(r, "RECURSION_FORBIDDEN", "defs[R].steps[0].branches[0].steps[0].name")


@BOTH_MODES
def test_invalid_name_pattern(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req([call("1bad", {})], [{"id": 1}],
                                        {"1bad": d()}))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].name")


@BOTH_MODES
def test_name_not_string(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req([call(5, {})], [{"id": 1}], {}))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].name")


@BOTH_MODES
def test_missing_name(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req([{"op": "call", "params": {}}], [{"id": 1}], {}))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].name")


@BOTH_MODES
def test_params_not_object(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req([call("Noop", [1, 2])], [{"id": 1}],
                                        {"Noop": d()}))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


@BOTH_MODES
def test_params_nested_object_rejected(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req([call("Noop", {"a": {"b": 1}})], [{"id": 1}],
                                        {"Noop": d()}))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


@BOTH_MODES
def test_unknown_op_inside_def_path(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req(
        [call("A", {})], [{"id": 1}],
        {"A": d({"op": "limit", "n": 1}, {"op": "explode"})},
    ))
    assert_err(r, "UNKNOWN_OP", "defs[A].steps[1].op")


@BOTH_MODES
def test_bad_expr_inside_def_path(run, run_exec, mode):
    r = runner(run, run_exec, mode)(req(
        [call("A", {})], [{"id": 1}],
        {"A": d({"op": "map", "as": "x", "expr": "(1 +"})},
    ))
    assert_err(r, "BAD_EXPR", "defs[A].steps[0].expr")


def test_execution_failure_inside_def_path(run_exec):
    r = run_exec(req(
        [call("A", {"s": "text"})], [{"id": 1, "v": 2}],
        {"A": d({"op": "map", "as": "x", "expr": "v * params.s"})},
    ))
    assert_err(r, "EXECUTION_FAILED", "defs[A].steps[0].expr")


def test_missing_column_inside_def_path(run_exec):
    r = run_exec(req(
        [call("KeepCols", {})], [{"id": 1}],
        {"KeepCols": KEEP},
    ))
    assert_err(r, "MISSING_COLUMN", "defs[KeepCols].steps[0].columns[1]")
