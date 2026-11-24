"""Checkpoint 4: reusable sub-pipelines (top-level `defs` + `call` step)."""
import pytest

from test_execute import run_exec, assert_data

MODES = [("--execute",), ()]


def req(steps, dataset, defs=None, **extra):
    b = {"pipeline": {"steps": steps}, "dataset": dataset}
    if defs is not None:
        b["defs"] = defs
    b.update(extra)
    return b


def d(*steps):
    return {"steps": list(steps)}


def call(name, params=None, omit_params=False):
    step = {"op": "call", "name": name}
    if not omit_params:
        step["params"] = {} if params is None else params
    return step


def assert_err(r, code, path=None, paths=None, path_prefix=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert isinstance(r.json, dict), r.stdout
    assert r.json["status"] == "error", r.json
    assert r.json["error_code"] == code, r.json
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:"), r.json
    assert "data" not in r.json
    if path is not None:
        assert r.json["path"] == path, r.json
    if paths is not None:
        assert r.json["path"] in paths, r.json
    if path_prefix is not None:
        assert r.json["path"].startswith(path_prefix), r.json


def assert_ok_validate(r):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert isinstance(r.json, dict), r.stdout
    assert r.json["status"] == "ok", r.json
    return r.json["normalized"]["steps"]


# ---------------------------------------------------------------- spec examples

def test_example_basic_call_with_params():
    defs = {
        "Normalize": d({"op": "map", "as": "z",
                        "expr": "(value - params.mean) / params.std"}),
        "KeepCols": d({"op": "select", "columns": ["id", "z"]}),
    }
    r = run_exec(req(
        [call("Normalize", {"mean": 100, "std": 20}), call("KeepCols", {})],
        [{"id": 1, "value": 120}, {"id": 2, "value": 80}],
        defs=defs,
    ))
    assert_data(r, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], rows_in=2)


@pytest.mark.parametrize("args", MODES)
def test_example_missing_definition(args):
    r = run_exec(req([call("Missing")], [{"id": 1}], defs={}), args=args)
    assert_err(r, "UNKNOWN_DEF", path="pipeline.steps[0].name")


@pytest.mark.parametrize("args", MODES)
def test_example_direct_recursion(args):
    r = run_exec(req([call("Loop")], [{"id": 1}],
                     defs={"Loop": d(call("Loop"))}), args=args)
    assert_err(r, "RECURSION_FORBIDDEN", path="defs[Loop].steps[0].name")


# ---------------------------------------------------------------- calls

def test_params_default_to_empty_when_missing():
    defs = {"Tag": d({"op": "map", "as": "tag", "expr": '"x"'})}
    r = run_exec(req([call("Tag", omit_params=True)], [{"id": 1}], defs=defs))
    assert_data(r, [{"id": 1, "tag": "x"}], rows_in=1)


def test_string_param_value():
    defs = {"Tag": d({"op": "map", "as": "tag", "expr": "params.label"})}
    r = run_exec(req([call("Tag", {"label": "hot"})], [{"id": 1}, {"id": 2}],
                     defs=defs))
    assert_data(r, [{"id": 1, "tag": "hot"}, {"id": 2, "tag": "hot"}], rows_in=2)


def test_params_in_filter_and_rows_metrics():
    defs = {"AtLeast": d({"op": "filter", "where": "value >= params.min"})}
    data = [{"id": 1, "value": 5}, {"id": 2, "value": 10}, {"id": 3, "value": 15}]
    r = run_exec(req([call("AtLeast", {"min": 10})], data, defs=defs))
    assert_data(r, [{"id": 2, "value": 10}, {"id": 3, "value": 15}], rows_in=3)


def test_same_def_called_twice_with_different_params():
    defs = {"Add": d({"op": "map", "as": "v", "expr": "v + params.n"})}
    r = run_exec(req([call("Add", {"n": 1}), call("Add", {"n": 10})],
                     [{"v": 0}], defs=defs))
    assert_data(r, [{"v": 11}], rows_in=1)


def test_nested_call_uses_own_params():
    defs = {
        "Outer": d({"op": "map", "as": "a", "expr": "params.k"},
                   call("Inner", {"k": 7})),
        "Inner": d({"op": "map", "as": "b", "expr": "params.k"}),
    }
    r = run_exec(req([call("Outer", {"k": 1})], [{"id": 1}], defs=defs))
    assert_data(r, [{"id": 1, "a": 1, "b": 7}], rows_in=1)


def test_params_restored_after_nested_call():
    defs = {
        "Outer": d(call("Inner", {"k": 7}),
                   {"op": "map", "as": "a", "expr": "params.k"}),
        "Inner": d({"op": "map", "as": "b", "expr": "params.k"}),
    }
    r = run_exec(req([call("Outer", {"k": 1})], [{"id": 1}], defs=defs))
    assert_data(r, [{"id": 1, "b": 7, "a": 1}], rows_in=1)


def test_diamond_calls_are_not_recursion():
    defs = {
        "Top": d(call("Leaf", {"n": 1}), call("Leaf", {"n": 2})),
        "Leaf": d({"op": "map", "as": "v", "expr": "v + params.n"}),
    }
    for args in MODES:
        r = run_exec(req([call("Top")], [{"v": 0}], defs=defs), args=args)
        assert r.returncode == 0, (args, r.stdout, r.stderr)
        assert r.json["status"] == "ok", r.json
    r = run_exec(req([call("Top")], [{"v": 0}], defs=defs))
    assert_data(r, [{"v": 3}], rows_in=1)


def test_call_inside_branch():
    defs = {"Tag": d({"op": "map", "as": "tag", "expr": "params.t"})}
    step = {"op": "branch", "branches": [
        {"id": "lo", "when": "x < 10", "steps": [call("Tag", {"t": "lo"})]},
        {"id": "otherwise", "when": "otherwise",
         "steps": [call("Tag", {"t": "hi"})]},
    ]}
    r = run_exec(req([step], [{"x": 1}, {"x": 20}], defs=defs))
    assert_data(r, [{"x": 1, "tag": "lo"}, {"x": 20, "tag": "hi"}], rows_in=2)


def test_params_reserved_over_row_field():
    defs = {"P": d({"op": "map", "as": "out", "expr": "params.x"})}
    r = run_exec(req([call("P", {"x": 42})],
                     [{"id": 1, "params": 5, "x": 9}], defs=defs))
    assert_data(r, [{"id": 1, "params": 5, "x": 9, "out": 42}], rows_in=1)


def test_array_param_value_accepted():
    defs = {"Tag": d({"op": "map", "as": "tag", "expr": "params.label"})}
    r = run_exec(req([call("Tag", {"label": "a", "list": [1, 2, "x"],
                                   "flag": True, "none": None})],
                     [{"id": 1}], defs=defs))
    assert_data(r, [{"id": 1, "tag": "a"}], rows_in=1)


@pytest.mark.parametrize("args", MODES)
def test_unused_defs_allowed(args):
    defs = {"Unused": d({"op": "map", "as": "q", "expr": "1"})}
    r = run_exec(req([{"op": "limit", "n": 5}], [{"id": 1}], defs=defs), args=args)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    if args:
        assert r.json["data"] == [{"id": 1}]


def test_unknown_top_level_keys_ignored():
    defs = {"Tag": d({"op": "map", "as": "tag", "expr": '"y"'})}
    r = run_exec(req([call("Tag")], [{"id": 1}], defs=defs,
                     extra_key={"anything": [1, 2]}, version=3))
    assert_data(r, [{"id": 1, "tag": "y"}], rows_in=1)


def test_no_defs_key_plain_pipeline_still_works():
    r = run_exec(req([{"op": "limit", "n": 1}], [{"id": 1}, {"id": 2}]))
    assert_data(r, [{"id": 1}], rows_in=2)


def test_normalized_call_step_shape():
    defs = {"Tag": d({"op": "map", "as": "tag", "expr": '"y"'})}
    r = run_exec(req([call("Tag", {"a": 1, "b": [1, 2]}),
                      call("Tag", omit_params=True)],
                     [{"id": 1}], defs=defs), args=())
    steps = assert_ok_validate(r)
    assert steps == [
        {"op": "call", "name": "Tag", "params": {"a": 1, "b": [1, 2]}},
        {"op": "call", "name": "Tag", "params": {}},
    ]


# ---------------------------------------------------------------- errors

@pytest.mark.parametrize("args", MODES)
def test_def_names_are_case_sensitive(args):
    defs = {"Normalize": d({"op": "limit", "n": 1})}
    r = run_exec(req([call("normalize")], [{"id": 1}], defs=defs), args=args)
    assert_err(r, "UNKNOWN_DEF", path="pipeline.steps[0].name")


@pytest.mark.parametrize("args", MODES)
def test_unknown_def_inside_def(args):
    defs = {"A": d({"op": "limit", "n": 5}, call("Nope"))}
    r = run_exec(req([call("A")], [{"id": 1}], defs=defs), args=args)
    assert_err(r, "UNKNOWN_DEF", path="defs[A].steps[1].name")


@pytest.mark.parametrize("args", MODES)
def test_unknown_def_inside_branch(args):
    step = {"op": "branch", "branches": [
        {"when": "otherwise", "steps": [call("Ghost")]}]}
    r = run_exec(req([step], [{"id": 1}], defs={}), args=args)
    assert_err(r, "UNKNOWN_DEF",
               path="pipeline.steps[0].branches[0].steps[0].name")


@pytest.mark.parametrize("args", MODES)
def test_indirect_recursion(args):
    defs = {"A": d(call("B")), "B": d(call("A"))}
    r = run_exec(req([call("A")], [{"id": 1}], defs=defs), args=args)
    assert_err(r, "RECURSION_FORBIDDEN",
               paths={"defs[A].steps[0].name", "defs[B].steps[0].name"})


@pytest.mark.parametrize("args", MODES)
def test_recursion_through_branch(args):
    inner = {"op": "branch", "branches": [
        {"when": "otherwise", "steps": [call("Loop")]}]}
    defs = {"Loop": d(inner)}
    r = run_exec(req([call("Loop")], [{"id": 1}], defs=defs), args=args)
    assert_err(r, "RECURSION_FORBIDDEN",
               path="defs[Loop].steps[0].branches[0].steps[0].name")


def test_missing_column_inside_def_uses_def_path():
    defs = {"KeepCols": d({"op": "select", "columns": ["id", "missing"]})}
    r = run_exec(req([call("KeepCols")], [{"id": 1}], defs=defs))
    assert_err(r, "MISSING_COLUMN", path="defs[KeepCols].steps[0].columns[1]")


def test_execution_error_inside_def_uses_def_path():
    defs = {"Bad": d({"op": "limit", "n": 1},
                     {"op": "map", "as": "z", "expr": "name * params.k"})}
    r = run_exec(req([call("Bad", {"k": 2})], [{"name": "abc"}], defs=defs))
    assert_err(r, "EXECUTION_FAILED", path="defs[Bad].steps[1].expr")


@pytest.mark.parametrize("args", MODES)
def test_bad_expr_inside_def_uses_def_path(args):
    defs = {"Bad": d({"op": "map", "as": "z", "expr": "(1 +"})}
    r = run_exec(req([call("Bad")], [{"id": 1}], defs=defs), args=args)
    assert_err(r, "BAD_EXPR", path="defs[Bad].steps[0].expr")


@pytest.mark.parametrize("args", MODES)
def test_unknown_op_inside_def_uses_def_path(args):
    defs = {"Bad": d({"op": "explode"})}
    r = run_exec(req([call("Bad")], [{"id": 1}], defs=defs), args=args)
    assert_err(r, "UNKNOWN_OP", path="defs[Bad].steps[0].op")


@pytest.mark.parametrize("args", MODES)
@pytest.mark.parametrize("name", ["1abc", "has-dash", "", "with space", 5, None])
def test_invalid_call_name_rejected(args, name):
    r = run_exec(req([{"op": "call", "name": name, "params": {}}], [{"id": 1}],
                     defs={}), args=args)
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0]")


@pytest.mark.parametrize("args", MODES)
def test_missing_call_name_rejected(args):
    r = run_exec(req([{"op": "call", "params": {}}], [{"id": 1}], defs={}),
                 args=args)
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0]")


@pytest.mark.parametrize("args", MODES)
@pytest.mark.parametrize("params", [{"x": {"nested": 1}}, [1, 2], "str", 3])
def test_invalid_params_rejected(args, params):
    defs = {"T": d({"op": "limit", "n": 1})}
    r = run_exec(req([{"op": "call", "name": "T", "params": params}],
                     [{"id": 1}], defs=defs), args=args)
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0]")
