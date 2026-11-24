"""Checkpoint 4: reusable sub-pipelines (top-level ``defs`` + ``call`` step)."""

import pytest

BOTH_MODES = pytest.mark.parametrize("args", [[], ["--execute"]])


def req(defs, steps, dataset, **extra):
    body = {"pipeline": {"steps": steps}, "dataset": dataset}
    if defs is not None:
        body["defs"] = defs
    body.update(extra)
    return body


def call(name, params=None):
    step = {"op": "call", "name": name}
    if params is not None:
        step["params"] = params
    return step


def assert_ok_data(res, rows_in=None):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    out = res.json
    assert out["status"] == "ok", out
    assert out["metrics"]["rows_out"] == len(out["data"])
    if rows_in is not None:
        assert out["metrics"]["rows_in"] == rows_in
    return out["data"]


def assert_error(res, code=None, path=None, codes=None, paths=None):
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
    if paths is not None:
        assert out["path"] in paths, out
    return out


# ---------- spec examples ----------

def test_example_basic_call_with_params(run):
    res = run(req(
        {
            "Normalize": {"steps": [
                {"op": "map", "as": "z", "expr": "(value - params.mean) / params.std"},
            ]},
            "KeepCols": {"steps": [{"op": "select", "columns": ["id", "z"]}]},
        },
        [
            call("Normalize", {"mean": 100, "std": 20}),
            call("KeepCols", {}),
        ],
        [{"id": 1, "value": 120}, {"id": 2, "value": 80}],
    ), args=["--execute"])
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {
        "status": "ok",
        "data": [{"id": 1, "z": 1}, {"id": 2, "z": -1}],
        "metrics": {"rows_in": 2, "rows_out": 2},
    }


@BOTH_MODES
def test_example_missing_definition(run, args):
    res = run(req({}, [call("Missing", {})], [{"id": 1}]), args=args)
    assert_error(res, code="UNKNOWN_DEF", path="pipeline.steps[0].name")


@BOTH_MODES
def test_example_direct_recursion(run, args):
    res = run(req(
        {"Loop": {"steps": [call("Loop", {})]}},
        [call("Loop", {})],
        [{"id": 1}],
    ), args=args)
    assert_error(res, code="RECURSION_FORBIDDEN", path="defs[Loop].steps[0].name")


# ---------- call semantics ----------

def test_params_missing_defaults_to_empty(run):
    res = run(req(
        {"Tag": {"steps": [{"op": "map", "as": "t", "expr": "\"x\""}]}},
        [call("Tag")],
        [{"id": 1}],
    ), args=["--execute"])
    assert assert_ok_data(res, rows_in=1) == [{"id": 1, "t": "x"}]


def test_normalized_call_step_defaults_params(run):
    res = run(req(
        {"Tag": {"steps": [{"op": "map", "as": "t", "expr": "\"x\""}]}},
        [call("Tag")],
        [{"id": 1}],
    ))
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json["status"] == "ok", res.json
    steps = res.json["normalized"]["steps"]
    assert steps == [{"op": "call", "name": "Tag", "params": {}}]


def test_normalized_call_step_keeps_params(run):
    res = run(req(
        {"N": {"steps": [{"op": "map", "as": "z", "expr": "value - params.mean"}]}},
        [call("N", {"mean": 3, "tags": ["a", "b"], "flag": True, "s": "q", "nothing": None})],
        [{"value": 1}],
    ))
    assert res.returncode == 0, (res.stdout, res.stderr)
    steps = res.json["normalized"]["steps"]
    assert steps == [{"op": "call", "name": "N",
                      "params": {"mean": 3, "tags": ["a", "b"], "flag": True, "s": "q", "nothing": None}}]


def test_same_def_called_twice_with_different_params(run):
    res = run(req(
        {"Add": {"steps": [{"op": "map", "as": "v", "expr": "v + params.n"}]}},
        [call("Add", {"n": 1}), call("Add", {"n": 10})],
        [{"v": 0}, {"v": 5}],
    ), args=["--execute"])
    assert assert_ok_data(res, rows_in=2) == [{"v": 11}, {"v": 16}]


def test_string_param(run):
    res = run(req(
        {"Suffix": {"steps": [{"op": "map", "as": "name", "expr": "name + params.suffix"}]}},
        [call("Suffix", {"suffix": "_x"})],
        [{"name": "a"}],
    ), args=["--execute"])
    assert assert_ok_data(res) == [{"name": "a_x"}]


def test_params_in_filter(run):
    res = run(req(
        {"AtLeast": {"steps": [{"op": "filter", "where": "price >= params.min"}]}},
        [call("AtLeast", {"min": 10})],
        [{"price": 5}, {"price": 10}, {"price": 20}],
    ), args=["--execute"])
    assert assert_ok_data(res, rows_in=3) == [{"price": 10}, {"price": 20}]


def test_def_with_multiple_steps(run):
    res = run(req(
        {"P": {"steps": [
            {"op": "filter", "where": "x > params.t"},
            {"op": "map", "as": "y", "expr": "x * 2"},
            {"op": "select", "columns": ["y"]},
        ]}},
        [call("P", {"t": 1}), {"op": "limit", "n": 5}],
        [{"x": 1}, {"x": 2}, {"x": 3}],
    ), args=["--execute"])
    assert assert_ok_data(res, rows_in=3) == [{"y": 4}, {"y": 6}]


def test_nested_call_binds_inner_params(run):
    res = run(req(
        {
            "Outer": {"steps": [
                {"op": "map", "as": "a", "expr": "params.k"},
                call("Inner", {"k": 2}),
            ]},
            "Inner": {"steps": [{"op": "map", "as": "b", "expr": "params.k"}]},
        },
        [call("Outer", {"k": 1})],
        [{"id": 1}],
    ), args=["--execute"])
    assert assert_ok_data(res) == [{"id": 1, "a": 1, "b": 2}]


def test_call_inside_branch(run):
    res = run(req(
        {"Tag": {"steps": [{"op": "map", "as": "tag", "expr": "params.label"}]}},
        [{"op": "branch", "branches": [
            {"when": "price < 20", "steps": [call("Tag", {"label": "cheap"})]},
            {"when": "otherwise", "steps": [call("Tag", {"label": "premium"})]},
        ], "merge": {"strategy": "concat"}}],
        [{"price": 10}, {"price": 25}],
    ), args=["--execute"])
    assert assert_ok_data(res, rows_in=2) == [
        {"price": 10, "tag": "cheap"},
        {"price": 25, "tag": "premium"},
    ]


def test_params_is_reserved_over_row_field(run):
    res = run(req(
        {"P": {"steps": [{"op": "map", "as": "out", "expr": "params.x"}]}},
        [call("P", {"x": 5})],
        [{"params": 99, "x": 1}],
    ), args=["--execute"])
    data = assert_ok_data(res)
    assert len(data) == 1
    assert data[0]["out"] == 5


def test_unused_defs_allowed(run):
    res = run(req(
        {"Unused": {"steps": [{"op": "limit", "n": 0}]}},
        [{"op": "limit", "n": 1}],
        [{"id": 1}, {"id": 2}],
    ), args=["--execute"])
    assert assert_ok_data(res, rows_in=2) == [{"id": 1}]


def test_unknown_top_level_keys_ignored(run):
    res = run(req(
        {"T": {"steps": [{"op": "limit", "n": 1}]}},
        [call("T", {})],
        [{"id": 1}, {"id": 2}],
        extra_stuff={"anything": [1, 2]},
        version=3,
    ), args=["--execute"])
    assert assert_ok_data(res, rows_in=2) == [{"id": 1}]


def test_pipeline_without_defs_still_works(run):
    res = run(req(None, [{"op": "limit", "n": 1}], [{"id": 1}, {"id": 2}]), args=["--execute"])
    assert assert_ok_data(res) == [{"id": 1}]


def test_call_op_case_insensitive_like_other_ops(run):
    res = run(req(
        {"T": {"steps": [{"op": "limit", "n": 1}]}},
        [{"op": " CALL ", "name": "T", "params": {}}],
        [{"id": 1}, {"id": 2}],
    ), args=["--execute"])
    assert assert_ok_data(res) == [{"id": 1}]


# ---------- errors ----------

@BOTH_MODES
def test_def_names_are_case_sensitive(run, args):
    res = run(req(
        {"Normalize": {"steps": []}},
        [call("normalize", {})],
        [{"id": 1}],
    ), args=args)
    assert_error(res, code="UNKNOWN_DEF", path="pipeline.steps[0].name")


@BOTH_MODES
def test_unknown_def_without_defs_key(run, args):
    res = run(req(None, [call("X", {})], [{"id": 1}]), args=args)
    assert_error(res, code="UNKNOWN_DEF", path="pipeline.steps[0].name")


@BOTH_MODES
def test_unknown_def_inside_def(run, args):
    res = run(req(
        {"A": {"steps": [call("Nope", {})]}},
        [call("A", {})],
        [{"id": 1}],
    ), args=args)
    assert_error(res, code="UNKNOWN_DEF", path="defs[A].steps[0].name")


@BOTH_MODES
def test_unknown_def_later_step_index(run, args):
    res = run(req(
        {"A": {"steps": []}},
        [call("A", {}), {"op": "limit", "n": 1}, call("B", {})],
        [{"id": 1}],
    ), args=args)
    assert_error(res, code="UNKNOWN_DEF", path="pipeline.steps[2].name")


@BOTH_MODES
def test_unknown_def_inside_branch(run, args):
    res = run(req(
        {},
        [{"op": "branch", "branches": [
            {"when": "otherwise", "steps": [call("Ghost", {})]},
        ]}],
        [{"id": 1}],
    ), args=args)
    assert_error(res, code="UNKNOWN_DEF", path="pipeline.steps[0].branches[0].steps[0].name")


@BOTH_MODES
def test_indirect_recursion(run, args):
    res = run(req(
        {
            "A": {"steps": [call("B", {})]},
            "B": {"steps": [call("A", {})]},
        },
        [call("A", {})],
        [{"id": 1}],
    ), args=args)
    assert_error(res, code="RECURSION_FORBIDDEN",
                 paths={"defs[A].steps[0].name", "defs[B].steps[0].name"})


@BOTH_MODES
def test_recursion_after_other_steps_in_def(run, args):
    res = run(req(
        {"Loop": {"steps": [{"op": "limit", "n": 1}, call("Loop", {"k": 1})]}},
        [call("Loop", {})],
        [{"id": 1}],
    ), args=args)
    assert_error(res, code="RECURSION_FORBIDDEN", path="defs[Loop].steps[1].name")


@BOTH_MODES
def test_recursion_detected_on_empty_dataset(run, args):
    res = run(req(
        {"Loop": {"steps": [call("Loop", {})]}},
        [call("Loop", {})],
        [],
    ), args=args)
    assert_error(res, code="RECURSION_FORBIDDEN", path="defs[Loop].steps[0].name")


def test_same_def_called_twice_is_not_recursion(run):
    res = run(req(
        {
            "Leaf": {"steps": [{"op": "map", "as": "n", "expr": "n + 1"}]},
            "Twice": {"steps": [call("Leaf", {}), call("Leaf", {})]},
        },
        [call("Twice", {}), call("Leaf", {})],
        [{"n": 0}],
    ), args=["--execute"])
    assert assert_ok_data(res) == [{"n": 3}]


def test_bad_expr_in_def_uses_defs_path(run):
    res = run(req(
        {"N": {"steps": [{"op": "map", "as": "z", "expr": "value +"}]}},
        [call("N", {})],
        [{"value": 1}],
    ), args=["--execute"])
    assert_error(res, code="BAD_EXPR", path="defs[N].steps[0].expr")


def test_unknown_op_in_def_uses_defs_path(run):
    res = run(req(
        {"N": {"steps": [{"op": "limit", "n": 1}, {"op": "explode"}]}},
        [call("N", {})],
        [{"value": 1}],
    ), args=["--execute"])
    assert_error(res, code="UNKNOWN_OP", path="defs[N].steps[1].op")


def test_missing_column_in_def_uses_defs_path(run):
    res = run(req(
        {"KeepCols": {"steps": [{"op": "select", "columns": ["id", "nope"]}]}},
        [call("KeepCols", {})],
        [{"id": 1}],
    ), args=["--execute"])
    assert_error(res, code="MISSING_COLUMN", path="defs[KeepCols].steps[0].columns[1]")


def test_execution_failure_in_def_uses_defs_path(run):
    res = run(req(
        {"N": {"steps": [{"op": "map", "as": "z", "expr": "value * params.factor"}]}},
        [call("N", {"factor": "abc"})],
        [{"value": 2}],
    ), args=["--execute"])
    assert_error(res, code="EXECUTION_FAILED", path="defs[N].steps[0].expr")


@BOTH_MODES
@pytest.mark.parametrize("name", ["1bad", "has-dash", "", "a b", 5, None])
def test_invalid_call_name_rejected(run, args, name):
    res = run(req(
        {"ok": {"steps": []}},
        [{"op": "call", "name": name, "params": {}}],
        [{"id": 1}],
    ), args=args)
    assert_error(res, path="pipeline.steps[0].name")


@BOTH_MODES
def test_missing_call_name_rejected(run, args):
    res = run(req({"ok": {"steps": []}}, [{"op": "call", "params": {}}], [{"id": 1}]), args=args)
    assert_error(res, path="pipeline.steps[0].name")


@BOTH_MODES
@pytest.mark.parametrize("params", [{"a": {"b": 1}}, [1, 2], "x", 3])
def test_invalid_params_rejected(run, args, params):
    res = run(req(
        {"ok": {"steps": []}},
        [{"op": "call", "name": "ok", "params": params}],
        [{"id": 1}],
    ), args=args)
    out = assert_error(res)
    assert out["path"].startswith("pipeline.steps[0].params"), out
