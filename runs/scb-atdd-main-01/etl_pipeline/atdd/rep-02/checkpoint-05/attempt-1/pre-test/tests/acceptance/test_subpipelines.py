"""Acceptance tests for checkpoint 4: reusable sub-pipelines (defs + call)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


def run(request, args=()):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        pytest.fail(f"stdout is not JSON: {proc.stdout!r} stderr={proc.stderr!r}")
    return proc.returncode, out


def req(defs, steps, dataset, **extra):
    r = {"pipeline": {"steps": steps}, "dataset": dataset}
    if defs is not None:
        r["defs"] = defs
    r.update(extra)
    return r


def execute(defs, steps, dataset, **extra):
    code, out = run(req(defs, steps, dataset, **extra), ("--execute",))
    assert code == 0, out
    assert out["status"] == "ok", out
    assert set(out.keys()) == {"status", "data", "metrics"}, out
    assert out["metrics"] == {"rows_in": len(dataset),
                              "rows_out": len(out["data"])}, out
    return out["data"]


def error(defs, steps, dataset=(), execute_mode=True):
    args = ("--execute",) if execute_mode else ()
    code, out = run(req(defs, steps, list(dataset)), args)
    assert code == 1, out
    assert out["status"] == "error", out
    assert out["message"].startswith("ETL_ERROR:"), out
    return out


def call(name, params=None):
    step = {"op": "call", "name": name}
    if params is not None:
        step["params"] = params
    return step


def d(*steps):
    return {"steps": list(steps)}


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

def test_example1_basic_call_with_params():
    defs = {
        "Normalize": d({"op": "map", "as": "z",
                        "expr": "(value - params.mean) / params.std"}),
        "KeepCols": d({"op": "select", "columns": ["id", "z"]}),
    }
    steps = [call("Normalize", {"mean": 100, "std": 20}),
             call("KeepCols", {})]
    data = execute(defs, steps, [{"id": 1, "value": 120},
                                 {"id": 2, "value": 80}])
    assert data == [{"id": 1, "z": 1}, {"id": 2, "z": -1}]


def test_example2_missing_definition():
    out = error({}, [call("Missing", {})], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_DEF"
    assert out["path"] == "pipeline.steps[0].name"


def test_example3_direct_recursion():
    defs = {"Loop": d(call("Loop", {}))}
    out = error(defs, [call("Loop", {})], [{"id": 1}])
    assert out["error_code"] == "RECURSION_FORBIDDEN"
    assert out["path"] == "defs[Loop].steps[0].name"


# ---------------------------------------------------------------------------
# Execution behaviour
# ---------------------------------------------------------------------------

def test_params_missing_defaults_to_empty():
    defs = {"Keep": d({"op": "select", "columns": ["id"]})}
    data = execute(defs, [call("Keep")], [{"id": 1, "x": 2}])
    assert data == [{"id": 1}]


def test_same_def_called_twice_with_different_params():
    defs = {"Add": d({"op": "map", "as": "v", "expr": "v + params.n"})}
    steps = [call("Add", {"n": 1}), call("Add", {"n": 10})]
    data = execute(defs, steps, [{"v": 0}, {"v": 5}])
    assert data == [{"v": 11}, {"v": 16}]


def test_filter_with_string_param():
    defs = {"ByCat": d({"op": "filter", "where": "cat == params.c"})}
    data = execute(defs, [call("ByCat", {"c": "a"})],
                   [{"cat": "a", "id": 1}, {"cat": "b", "id": 2},
                    {"cat": "a", "id": 3}])
    assert data == [{"cat": "a", "id": 1}, {"cat": "a", "id": 3}]


def test_boolean_and_null_params():
    defs = {"M": d({"op": "map", "as": "f", "expr": "params.flag"},
                   {"op": "map", "as": "n", "expr": "params.nothing"})}
    data = execute(defs, [call("M", {"flag": True, "nothing": None})],
                   [{"id": 1}])
    assert data == [{"id": 1, "f": True, "n": None}]


def test_array_param_is_accepted():
    defs = {"M": d({"op": "map", "as": "k", "expr": "params.k"})}
    data = execute(defs, [call("M", {"k": 3, "tags": ["a", "b"]})], [{"id": 1}])
    assert data == [{"id": 1, "k": 3}]


def test_row_field_named_params_not_accessible():
    defs = {"M": d({"op": "map", "as": "out", "expr": "params.x"})}
    data = execute(defs, [call("M", {"x": 7})], [{"params": 99, "id": 1}])
    assert data == [{"params": 99, "id": 1, "out": 7}]


def test_multi_step_def_and_steps_around_call():
    defs = {"Proc": d(
        {"op": "filter", "where": "v > params.min"},
        {"op": "map", "as": "w", "expr": "v * 2"},
        {"op": "limit", "n": 2},
    )}
    steps = [
        {"op": "map", "as": "v", "expr": "id + 0"},
        call("Proc", {"min": 1}),
        {"op": "select", "columns": ["id", "w"]},
    ]
    data = execute(defs, steps, [{"id": i} for i in range(1, 6)])
    assert data == [{"id": 2, "w": 4}, {"id": 3, "w": 6}]


def test_nested_call_non_recursive():
    defs = {
        "Outer": d(call("Inner", {"n": 5}),
                   {"op": "map", "as": "b", "expr": "a + 1"}),
        "Inner": d({"op": "map", "as": "a", "expr": "params.n"}),
    }
    data = execute(defs, [call("Outer", {})], [{"id": 1}])
    assert data == [{"id": 1, "a": 5, "b": 6}]


def test_same_def_called_from_two_defs_is_not_recursion():
    defs = {
        "A": d(call("C", {})),
        "B": d(call("C", {})),
        "C": d({"op": "map", "as": "c", "expr": "c + 1"}),
    }
    data = execute(defs, [call("A", {}), call("B", {})], [{"c": 0}])
    assert data == [{"c": 2}]


def test_call_inside_branch():
    defs = {"Tag": d({"op": "map", "as": "t", "expr": "params.label"})}
    steps = [{"op": "branch", "branches": [
        {"when": "x > 0", "steps": [call("Tag", {"label": "pos"})]},
        {"when": "otherwise", "steps": [call("Tag", {"label": "neg"})]},
    ]}]
    data = execute(defs, steps, [{"x": 1}, {"x": -1}, {"x": 2}])
    assert data == [{"x": 1, "t": "pos"}, {"x": 2, "t": "pos"},
                    {"x": -1, "t": "neg"}]


def test_branch_inside_def():
    defs = {"Split": d({"op": "branch", "branches": [
        {"when": "x >= params.cut", "steps": [
            {"op": "map", "as": "hi", "expr": "true"}]},
    ]})}
    data = execute(defs, [call("Split", {"cut": 2})],
                   [{"x": 1}, {"x": 2}, {"x": 3}])
    assert data == [{"x": 2, "hi": True}, {"x": 3, "hi": True}]


def test_unused_defs_allowed():
    defs = {"Unused": d({"op": "limit", "n": 0}),
            "Keep": d({"op": "select", "columns": ["id"]})}
    data = execute(defs, [call("Keep", {})], [{"id": 1, "x": 1}])
    assert data == [{"id": 1}]


def test_unknown_top_level_keys_ignored():
    defs = {"Keep": d({"op": "select", "columns": ["id"]})}
    data = execute(defs, [call("Keep", {})], [{"id": 1, "x": 1}],
                   extra_stuff={"a": 1}, version=3)
    assert data == [{"id": 1}]


def test_empty_def_steps_passes_rows_through():
    data = execute({"Noop": d()}, [call("Noop", {})], [{"id": 1}, {"id": 2}])
    assert data == [{"id": 1}, {"id": 2}]


def test_op_call_case_insensitive_like_other_ops():
    defs = {"Keep": d({"op": "select", "columns": ["id"]})}
    data = execute(defs, [{"op": "CALL", "name": "Keep", "params": {}}],
                   [{"id": 1, "x": 1}])
    assert data == [{"id": 1}]


def test_empty_dataset_with_call():
    defs = {"Keep": d({"op": "select", "columns": ["id"]})}
    assert execute(defs, [call("Keep", {})], []) == []


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

def test_def_names_case_sensitive():
    defs = {"Normalize": d()}
    out = error(defs, [call("normalize", {})], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_DEF"
    assert out["path"] == "pipeline.steps[0].name"


def test_unknown_def_when_defs_missing():
    out = error(None, [call("X", {})], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_DEF"
    assert out["path"] == "pipeline.steps[0].name"


def test_unknown_def_at_later_step_index():
    defs = {"A": d()}
    out = error(defs, [call("A", {}), call("B", {})], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_DEF"
    assert out["path"] == "pipeline.steps[1].name"


def test_unknown_def_inside_def():
    defs = {"A": d({"op": "limit", "n": 5}, call("Nope", {}))}
    out = error(defs, [call("A", {})], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_DEF"
    assert out["path"] == "defs[A].steps[1].name"


def test_unknown_def_inside_branch():
    steps = [{"op": "branch", "branches": [
        {"when": "otherwise", "steps": [call("Nope", {})]}]}]
    out = error({}, steps, [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_DEF"
    assert out["path"] == "pipeline.steps[0].branches[0].steps[0].name"


def test_unknown_def_reported_in_parse_mode():
    out = error({}, [call("Missing", {})], [], execute_mode=False)
    assert out["error_code"] == "UNKNOWN_DEF"
    assert out["path"] == "pipeline.steps[0].name"


def test_mutual_recursion():
    defs = {"A": d(call("B", {})), "B": d(call("A", {}))}
    out = error(defs, [call("A", {})], [{"id": 1}])
    assert out["error_code"] == "RECURSION_FORBIDDEN"
    assert out["path"] == "defs[B].steps[0].name"


def test_recursion_detected_even_with_empty_dataset():
    defs = {"Loop": d(call("Loop", {}))}
    out = error(defs, [call("Loop", {})], [])
    assert out["error_code"] == "RECURSION_FORBIDDEN"
    assert out["path"] == "defs[Loop].steps[0].name"


def test_recursion_detected_in_parse_mode():
    defs = {"Loop": d(call("Loop", {}))}
    out = error(defs, [call("Loop", {})], [], execute_mode=False)
    assert out["error_code"] == "RECURSION_FORBIDDEN"
    assert out["path"] == "defs[Loop].steps[0].name"


def test_recursion_through_branch_in_def():
    defs = {"Loop": d({"op": "branch", "branches": [
        {"when": "otherwise", "steps": [call("Loop", {})]}]})}
    out = error(defs, [call("Loop", {})], [{"id": 1}])
    assert out["error_code"] == "RECURSION_FORBIDDEN"
    assert out["path"] == "defs[Loop].steps[0].branches[0].steps[0].name"


def test_missing_column_inside_def_path():
    defs = {"KeepCols": d({"op": "select", "columns": ["id", "nope"]})}
    out = error(defs, [call("KeepCols", {})], [{"id": 1}])
    assert out["error_code"] == "MISSING_COLUMN"
    assert out["path"] == "defs[KeepCols].steps[0].columns[1]"


def test_bad_expr_inside_def_path():
    defs = {"Bad": d({"op": "map", "as": "x", "expr": "1 +"})}
    out = error(defs, [call("Bad", {})], [{"id": 1}])
    assert out["error_code"] == "BAD_EXPR"
    assert out["path"] == "defs[Bad].steps[0].expr"


def test_unknown_op_inside_def_path():
    defs = {"Bad": d({"op": "limit", "n": 1}, {"op": "explode"})}
    out = error(defs, [call("Bad", {})], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_OP"
    assert out["path"] == "defs[Bad].steps[1].op"


def test_division_by_zero_param_is_null_inside_def():
    defs = {"Div": d({"op": "map", "as": "q", "expr": "a / params.d"})}
    data = execute(defs, [call("Div", {"d": 0})], [{"a": 1}])
    assert data == [{"a": 1, "q": None}]


def test_call_missing_name():
    out = error({}, [{"op": "call", "params": {}}], [{"id": 1}])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].name"


@pytest.mark.parametrize("name", ["1abc", "has-dash", "a b", "", 5, None])
def test_call_invalid_name(name):
    defs = {"ok": d()}
    out = error(defs, [{"op": "call", "name": name, "params": {}}], [{"id": 1}])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].name"


@pytest.mark.parametrize("params", [[1, 2], "x", 3])
def test_call_params_not_object(params):
    defs = {"A": d()}
    out = error(defs, [{"op": "call", "name": "A", "params": params}],
                [{"id": 1}])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].params"


def test_call_params_nested_object_rejected():
    defs = {"A": d()}
    out = error(defs, [call("A", {"x": {"y": 1}})], [{"id": 1}])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0].params")


# ---------------------------------------------------------------------------
# Normalization (parse mode)
# ---------------------------------------------------------------------------

def test_normalized_call_step_shape():
    defs = {"Norm": d({"op": "map", "as": "z", "expr": "params.a"})}
    code, out = run(req(defs, [{"op": " Call ", "name": "Norm",
                                "params": {"a": 1, "b": [1, 2]}},
                               {"op": "call", "name": "Norm"}], []))
    assert code == 0, out
    assert out["status"] == "ok", out
    assert out["normalized"]["steps"] == [
        {"op": "call", "name": "Norm", "params": {"a": 1, "b": [1, 2]}},
        {"op": "call", "name": "Norm", "params": {}},
    ]


def test_existing_behaviour_without_defs_unchanged():
    code, out = run(req(None, [{"op": "limit", "n": 1}], [{"a": 1}, {"a": 2}]),
                    ("--execute",))
    assert code == 0, out
    assert out == {"status": "ok", "data": [{"a": 1}],
                   "metrics": {"rows_in": 2, "rows_out": 1}}
