"""Checkpoint 4: reusable sub-pipelines (`defs` + `call` step)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


def run(req, execute=True):
    args = ["--execute"] if execute else []
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        input=json.dumps(req),
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        timeout=30,
    )
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        out = None
    assert out is not None, f"stdout not JSON: {proc.stdout!r} stderr={proc.stderr!r}"
    return proc.returncode, out


def req(defs, steps, dataset, **extra):
    r = {"pipeline": {"steps": steps}, "dataset": dataset}
    if defs is not None:
        r["defs"] = defs
    r.update(extra)
    return r


def ok(request):
    code, out = run(request)
    assert out.get("status") == "ok", out
    assert code == 0, out
    assert set(out) == {"status", "data", "metrics"}, out
    n_in = len(request["dataset"])
    assert out["metrics"] == {"rows_in": n_in, "rows_out": len(out["data"])}, out
    return out


def err(request, error_code=None, path=None, execute=True):
    code, out = run(request, execute=execute)
    assert out.get("status") == "error", out
    assert code != 0, out
    assert set(out) == {"status", "error_code", "message", "path"}, out
    assert out["message"].startswith("ETL_ERROR:"), out
    if error_code is not None:
        assert out["error_code"] == error_code, out
    if path is not None:
        assert out["path"] == path, out
    return out


def call(name, params=None, **kw):
    s = {"op": "call", "name": name}
    if params is not None:
        s["params"] = params
    s.update(kw)
    return s


MODES = pytest.mark.parametrize("execute", [True, False], ids=["execute", "parse"])


# ---------------------------------------------------------------- spec examples

def test_example1_basic_call_with_params():
    out = ok(req(
        {
            "Normalize": {"steps": [
                {"op": "map", "as": "z", "expr": "(value - params.mean) / params.std"}
            ]},
            "KeepCols": {"steps": [{"op": "select", "columns": ["id", "z"]}]},
        },
        [call("Normalize", {"mean": 100, "std": 20}), call("KeepCols", {})],
        [{"id": 1, "value": 120}, {"id": 2, "value": 80}],
    ))
    assert out == {
        "status": "ok",
        "data": [{"id": 1, "z": 1}, {"id": 2, "z": -1}],
        "metrics": {"rows_in": 2, "rows_out": 2},
    }


@MODES
def test_example2_missing_definition(execute):
    err(req({}, [call("Missing", {})], [{"id": 1}]),
        "UNKNOWN_DEF", "pipeline.steps[0].name", execute=execute)


@MODES
def test_example3_direct_recursion(execute):
    err(req({"Loop": {"steps": [call("Loop", {})]}},
            [call("Loop", {})], [{"id": 1}]),
        "RECURSION_FORBIDDEN", "defs[Loop].steps[0].name", execute=execute)


# ---------------------------------------------------------------- execution

def test_params_missing_defaults_to_empty():
    out = ok(req({"Keep": {"steps": [{"op": "select", "columns": ["id"]}]}},
                 [call("Keep")], [{"id": 1, "x": 2}, {"id": 2, "x": 3}]))
    assert out["data"] == [{"id": 1}, {"id": 2}]


def test_string_param_in_filter():
    out = ok(req(
        {"ByCat": {"steps": [{"op": "filter", "where": "category == params.cat"}]}},
        [call("ByCat", {"cat": "b"})],
        [{"id": 1, "category": "a"}, {"id": 2, "category": "b"}, {"id": 3, "category": "b"}],
    ))
    assert out["data"] == [{"id": 2, "category": "b"}, {"id": 3, "category": "b"}]


def test_same_def_called_twice_with_different_params():
    out = ok(req(
        {"AddK": {"steps": [{"op": "map", "as": "v", "expr": "v + params.k"}]}},
        [call("AddK", {"k": 1}), call("AddK", {"k": 10})],
        [{"v": 0}, {"v": 5}],
    ))
    assert out["data"] == [{"v": 11}, {"v": 16}]


def test_def_with_multiple_steps_and_limit():
    out = ok(req(
        {"Top": {"steps": [
            {"op": "filter", "where": "v > params.min"},
            {"op": "limit", "n": 2},
            {"op": "rename", "from": "v", "to": "val"},
        ]}},
        [call("Top", {"min": 1})],
        [{"v": 1}, {"v": 2}, {"v": 3}, {"v": 4}],
    ))
    assert out["data"] == [{"val": 2}, {"val": 3}]
    assert out["metrics"] == {"rows_in": 4, "rows_out": 2}


def test_steps_before_and_after_call():
    out = ok(req(
        {"Double": {"steps": [{"op": "map", "as": "d", "expr": "x * params.f"}]}},
        [
            {"op": "filter", "where": "x > 1"},
            call("Double", {"f": 2}),
            {"op": "select", "columns": ["d"]},
        ],
        [{"x": 1}, {"x": 2}, {"x": 3}],
    ))
    assert out["data"] == [{"d": 4}, {"d": 6}]


def test_nested_call_def_calls_another_def():
    out = ok(req(
        {
            "Outer": {"steps": [
                {"op": "map", "as": "a", "expr": "x + params.p"},
                call("Inner", {"q": 100}),
            ]},
            "Inner": {"steps": [{"op": "map", "as": "b", "expr": "a + params.q"}]},
        },
        [call("Outer", {"p": 1})],
        [{"x": 1}],
    ))
    assert out["data"] == [{"x": 1, "a": 2, "b": 102}]


def test_call_inside_branch():
    out = ok(req(
        {"Tag": {"steps": [{"op": "map", "as": "tag", "expr": "params.label"}]}},
        [{"op": "branch", "branches": [
            {"when": "x > 1", "steps": [call("Tag", {"label": "big"})]},
            {"when": "otherwise", "steps": [call("Tag", {"label": "small"})]},
        ]}],
        [{"x": 1}, {"x": 2}],
    ))
    assert out["data"] == [{"x": 2, "tag": "big"}, {"x": 1, "tag": "small"}]


def test_row_field_named_params_not_accessible():
    out = ok(req(
        {"P": {"steps": [{"op": "map", "as": "r", "expr": "params.k"}]}},
        [call("P", {"k": 7})],
        [{"params": {"k": 99}, "id": 1}],
    ))
    assert out["data"][0]["r"] == 7


def test_param_values_bool_and_null():
    out = ok(req(
        {"F": {"steps": [{"op": "filter", "where": "params.flag"}]}},
        [call("F", {"flag": True})],
        [{"id": 1}, {"id": 2}],
    ))
    assert out["data"] == [{"id": 1}, {"id": 2}]
    out = ok(req(
        {"F": {"steps": [{"op": "filter", "where": "params.flag"}]}},
        [call("F", {"flag": False})],
        [{"id": 1}, {"id": 2}],
    ))
    assert out["data"] == []


def test_array_param_accepted():
    out = ok(req(
        {"K": {"steps": [{"op": "map", "as": "n", "expr": "params.n"}]}},
        [call("K", {"n": 3, "tags": ["a", 1, None]})],
        [{"id": 1}],
    ))
    assert out["data"] == [{"id": 1, "n": 3}]


def test_unused_defs_allowed():
    out = ok(req(
        {"Unused": {"steps": [{"op": "limit", "n": 0}]},
         "Used": {"steps": [{"op": "limit", "n": 1}]}},
        [call("Used", {})],
        [{"id": 1}, {"id": 2}],
    ))
    assert out["data"] == [{"id": 1}]


def test_defs_without_any_call():
    out = ok(req({"A": {"steps": [{"op": "limit", "n": 0}]}},
                 [{"op": "limit", "n": 5}], [{"id": 1}]))
    assert out["data"] == [{"id": 1}]


def test_unknown_top_level_keys_ignored_with_defs():
    out = ok(req({"A": {"steps": [{"op": "select", "columns": ["id"]}]}},
                 [call("A", {})], [{"id": 1, "x": 0}],
                 version=3, meta={"anything": [1, 2]}))
    assert out["data"] == [{"id": 1}]


def test_call_op_case_insensitive():
    out = ok(req({"A": {"steps": [{"op": "select", "columns": ["id"]}]}},
                 [{"op": " CALL ", "name": "A", "params": {}}], [{"id": 1, "x": 0}]))
    assert out["data"] == [{"id": 1}]


def test_empty_def_steps_pass_through():
    out = ok(req({"Noop": {"steps": []}}, [call("Noop")], [{"id": 1}, {"id": 2}]))
    assert out["data"] == [{"id": 1}, {"id": 2}]


def test_call_on_empty_dataset():
    out = ok(req({"A": {"steps": [{"op": "map", "as": "y", "expr": "params.k"}]}},
                 [call("A", {"k": 1})], []))
    assert out == {"status": "ok", "data": [], "metrics": {"rows_in": 0, "rows_out": 0}}


# ---------------------------------------------------------------- parse mode

def test_normalized_call_step_shape():
    code, out = run(req({"A": {"steps": []}},
                        [{"op": "Call", "name": "A", "params": {"x": 1}, "junk": 1}], []),
                    execute=False)
    assert code == 0, out
    assert out["status"] == "ok", out
    step = out["normalized"]["steps"][0]
    assert step == {"op": "call", "name": "A", "params": {"x": 1}}
    assert list(step) == ["op", "name", "params"]


def test_normalized_call_params_default_empty():
    code, out = run(req({"A": {"steps": []}}, [call("A")], []), execute=False)
    assert code == 0, out
    assert out["normalized"]["steps"][0] == {"op": "call", "name": "A", "params": {}}


# ---------------------------------------------------------------- errors

@MODES
def test_def_names_case_sensitive(execute):
    err(req({"normalize": {"steps": []}}, [call("Normalize", {})], [{"id": 1}]),
        "UNKNOWN_DEF", "pipeline.steps[0].name", execute=execute)


@MODES
def test_unknown_def_without_defs_key(execute):
    err(req(None, [call("A", {})], [{"id": 1}]),
        "UNKNOWN_DEF", "pipeline.steps[0].name", execute=execute)


@MODES
def test_unknown_def_at_later_index(execute):
    err(req({"A": {"steps": []}}, [call("A", {}), {"op": "limit", "n": 1}, call("B", {})],
            [{"id": 1}]),
        "UNKNOWN_DEF", "pipeline.steps[2].name", execute=execute)


@MODES
def test_unknown_def_inside_def(execute):
    err(req({"A": {"steps": [{"op": "limit", "n": 5}, call("Nope", {})]}},
            [call("A", {})], [{"id": 1}]),
        "UNKNOWN_DEF", "defs[A].steps[1].name", execute=execute)


@MODES
def test_unknown_def_inside_branch(execute):
    err(req({}, [{"op": "branch", "branches": [
        {"when": "otherwise", "steps": [call("Nope", {})]}]}], [{"id": 1}]),
        "UNKNOWN_DEF", "pipeline.steps[0].branches[0].steps[0].name", execute=execute)


@MODES
def test_indirect_recursion(execute):
    err(req({"A": {"steps": [call("B", {})]}, "B": {"steps": [call("A", {})]}},
            [call("A", {})], [{"id": 1}]),
        "RECURSION_FORBIDDEN", execute=execute)


@MODES
def test_recursion_through_branch_in_def(execute):
    err(req({"Loop": {"steps": [{"op": "branch", "branches": [
        {"when": "otherwise", "steps": [call("Loop", {})]}]}]}},
        [call("Loop", {})], [{"id": 1}]),
        "RECURSION_FORBIDDEN", "defs[Loop].steps[0].branches[0].steps[0].name",
        execute=execute)


def test_missing_column_inside_def_path():
    err(req({"KeepCols": {"steps": [{"op": "select", "columns": ["id", "zz"]}]}},
            [call("KeepCols", {})], [{"id": 1}]),
        "MISSING_COLUMN", "defs[KeepCols].steps[0].columns[1]")


def test_execution_error_inside_def_path():
    err(req({"M": {"steps": [
        {"op": "limit", "n": 10},
        {"op": "map", "as": "y", "expr": "x + params.s"},
    ]}}, [call("M", {"s": "a"})], [{"x": 1}]),
        "EXECUTION_FAILED", "defs[M].steps[1].expr")


@MODES
def test_bad_expr_inside_def_path(execute):
    err(req({"M": {"steps": [{"op": "filter", "where": "x >"}]}},
            [call("M", {})], [{"x": 1}]),
        "BAD_EXPR", "defs[M].steps[0].where", execute=execute)


@MODES
def test_unknown_op_inside_def_path(execute):
    err(req({"M": {"steps": [{"op": "transpose"}]}}, [call("M", {})], [{"x": 1}]),
        "UNKNOWN_OP", "defs[M].steps[0].op", execute=execute)


@MODES
@pytest.mark.parametrize("name", ["1abc", "a-b", "", "a b", "é"])
def test_invalid_call_name_is_schema_error(execute, name):
    err(req({}, [call(name, {})], [{"id": 1}]),
        "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].name", execute=execute)


@MODES
def test_call_name_not_string(execute):
    err(req({}, [call(5, {})], [{"id": 1}]),
        "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].name", execute=execute)


@MODES
def test_call_missing_name(execute):
    err(req({}, [{"op": "call", "params": {}}], [{"id": 1}]),
        "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].name", execute=execute)


@MODES
@pytest.mark.parametrize("params", [[1, 2], "x", 3])
def test_params_not_object(execute, params):
    err(req({"A": {"steps": []}}, [call("A", params)], [{"id": 1}]),
        "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].params", execute=execute)


@MODES
def test_params_nested_object_rejected(execute):
    out = err(req({"A": {"steps": []}}, [call("A", {"k": {"x": 1}})], [{"id": 1}]),
              "SCHEMA_VALIDATION_FAILED", execute=execute)
    assert out["path"].startswith("pipeline.steps[0].params"), out


def test_valid_name_with_underscores_and_digits():
    out = ok(req({"_Keep_2": {"steps": [{"op": "limit", "n": 1}]}},
                 [call("_Keep_2", {})], [{"id": 1}, {"id": 2}]))
    assert out["data"] == [{"id": 1}]
