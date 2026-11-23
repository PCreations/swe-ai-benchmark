"""Acceptance tests for checkpoint 4: reusable sub-pipelines (`defs` + `call`)."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


class Res:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.data = None
        try:
            self.data = json.loads(proc.stdout)
        except Exception:
            pass


def run(defs, steps, dataset, execute=True, extra=None):
    body = {"pipeline": {"steps": steps}, "dataset": dataset}
    if defs is not None:
        body["defs"] = defs
    if extra:
        body.update(extra)
    args = ["--execute"] if execute else []
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        input=json.dumps(body),
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    return Res(proc)


def assert_ok(res, data, rows_in):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "ok", res.data
    assert res.data["data"] == data
    assert res.data["metrics"] == {"rows_in": rows_in, "rows_out": len(data)}


def assert_error(res, code, path=None):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "error", res.data
    assert res.data["error_code"] == code, res.data
    assert isinstance(res.data.get("message"), str)
    assert res.data["message"].startswith("ETL_ERROR:"), res.data
    if path is not None:
        assert res.data["path"] == path, res.data


def call(name, params=None):
    step = {"op": "call", "name": name}
    if params is not None:
        step["params"] = params
    return step


EX1_DEFS = {
    "Normalize": {"steps": [
        {"op": "map", "as": "z", "expr": "(value - params.mean) / params.std"}
    ]},
    "KeepCols": {"steps": [{"op": "select", "columns": ["id", "z"]}]},
}


# ---------------------------------------------------------------- examples


def test_example_1_basic_call_with_params():
    res = run(
        EX1_DEFS,
        [call("Normalize", {"mean": 100, "std": 20}), call("KeepCols", {})],
        [{"id": 1, "value": 120}, {"id": 2, "value": 80}],
    )
    assert_ok(res, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], 2)


def test_example_2_missing_definition():
    res = run({}, [call("Missing", {})], [{"id": 1}])
    assert_error(res, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_example_3_direct_recursion():
    defs = {"Loop": {"steps": [call("Loop", {})]}}
    res = run(defs, [call("Loop", {})], [{"id": 1}])
    assert_error(res, "RECURSION_FORBIDDEN", "defs[Loop].steps[0].name")


# ---------------------------------------------------------------- success


def test_params_default_to_empty_object():
    defs = {"KeepId": {"steps": [{"op": "select", "columns": ["id"]}]}}
    res = run(defs, [call("KeepId")], [{"id": 1, "x": 2}, {"id": 2, "x": 3}])
    assert_ok(res, [{"id": 1}, {"id": 2}], 2)


def test_same_def_called_with_different_params():
    defs = {"Scale": {"steps": [
        {"op": "map", "as": "v", "expr": "v * params.k"}
    ]}}
    res = run(
        defs,
        [call("Scale", {"k": 2}), call("Scale", {"k": 5})],
        [{"id": 1, "v": 1}, {"id": 2, "v": 3}],
    )
    assert_ok(res, [{"id": 1, "v": 10}, {"id": 2, "v": 30}], 2)


def test_params_used_in_filter_and_metrics():
    defs = {"AtLeast": {"steps": [{"op": "filter", "where": "qty >= params.min"}]}}
    res = run(
        defs,
        [call("AtLeast", {"min": 3})],
        [{"id": 1, "qty": 1}, {"id": 2, "qty": 3}, {"id": 3, "qty": 7}],
    )
    assert_ok(res, [{"id": 2, "qty": 3}, {"id": 3, "qty": 7}], 3)


def test_string_and_boolean_params():
    defs = {"Pick": {"steps": [
        {"op": "filter", "where": "cat == params.cat && params.on"}
    ]}}
    dataset = [{"id": 1, "cat": "a"}, {"id": 2, "cat": "b"}]
    res = run(defs, [call("Pick", {"cat": "b", "on": True})], dataset)
    assert_ok(res, [{"id": 2, "cat": "b"}], 2)
    res = run(defs, [call("Pick", {"cat": "b", "on": False})], dataset)
    assert_ok(res, [], 2)


def test_nested_non_recursive_calls():
    defs = {
        "Outer": {"steps": [
            call("Inner", {"k": 10}),
            {"op": "select", "columns": ["id", "w"]},
        ]},
        "Inner": {"steps": [{"op": "map", "as": "w", "expr": "v + params.k"}]},
    }
    res = run(defs, [call("Outer", {})], [{"id": 1, "v": 1, "x": 0}])
    assert_ok(res, [{"id": 1, "w": 11}], 1)


def test_inner_call_params_are_scoped_to_callee():
    defs = {
        "Outer": {"steps": [
            {"op": "map", "as": "a", "expr": "params.k"},
            call("Inner", {"k": 2}),
            {"op": "map", "as": "c", "expr": "params.k"},
        ]},
        "Inner": {"steps": [{"op": "map", "as": "b", "expr": "params.k"}]},
    }
    res = run(defs, [call("Outer", {"k": 1})], [{"id": 1}])
    assert_ok(res, [{"id": 1, "a": 1, "b": 2, "c": 1}], 1)


def test_call_inside_branch():
    defs = {"Tag": {"steps": [{"op": "map", "as": "tag", "expr": "params.t"}]}}
    steps = [{
        "op": "branch",
        "branches": [
            {"when": "v > 5", "steps": [call("Tag", {"t": "big"})]},
            {"when": "otherwise", "steps": [call("Tag", {"t": "small"})]},
        ],
    }]
    res = run(defs, steps, [{"id": 1, "v": 10}, {"id": 2, "v": 1}])
    assert_ok(
        res,
        [{"id": 1, "v": 10, "tag": "big"}, {"id": 2, "v": 1, "tag": "small"}],
        2,
    )


def test_unused_definitions_allowed():
    defs = dict(EX1_DEFS)
    defs["Unused"] = {"steps": [{"op": "limit", "n": 1}]}
    res = run(defs, [{"op": "limit", "n": 5}], [{"id": 1}, {"id": 2}])
    assert_ok(res, [{"id": 1}, {"id": 2}], 2)


def test_unknown_top_level_keys_ignored():
    res = run(
        EX1_DEFS,
        [call("Normalize", {"mean": 100, "std": 20}), call("KeepCols", {})],
        [{"id": 1, "value": 120}],
        extra={"comment": "hello", "extra": {"a": [1, 2]}},
    )
    assert_ok(res, [{"id": 1, "z": 1}], 1)


def test_no_defs_key_still_works():
    res = run(None, [{"op": "limit", "n": 1}], [{"id": 1}, {"id": 2}])
    assert_ok(res, [{"id": 1}], 2)


def test_normalized_call_step_in_parse_mode():
    defs = {"KeepId": {"steps": [{"op": "select", "columns": ["id"]}]}}
    res = run(
        defs,
        [{"op": " Call ", "name": "KeepId"}, call("KeepId", {"a": 1, "b": [1, 2]})],
        [],
        execute=False,
    )
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.data["status"] == "ok", res.data
    assert res.data["normalized"]["steps"] == [
        {"op": "call", "name": "KeepId", "params": {}},
        {"op": "call", "name": "KeepId", "params": {"a": 1, "b": [1, 2]}},
    ]


# ---------------------------------------------------------------- errors


def test_def_names_are_case_sensitive():
    res = run(EX1_DEFS, [call("normalize", {"mean": 1, "std": 1})], [{"id": 1, "value": 1}])
    assert_error(res, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_unknown_def_reported_in_parse_mode():
    res = run({}, [call("Missing", {})], [{"id": 1}], execute=False)
    assert_error(res, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_unknown_def_inside_def():
    defs = {"A": {"steps": [{"op": "limit", "n": 1}, call("Nope")]}}
    res = run(defs, [call("A")], [{"id": 1}])
    assert_error(res, "UNKNOWN_DEF", "defs[A].steps[1].name")


def test_unknown_def_at_later_pipeline_step():
    res = run(EX1_DEFS, [call("KeepCols"), call("Ghost")], [{"id": 1, "z": 1}])
    assert_error(res, "UNKNOWN_DEF", "pipeline.steps[1].name")


def test_direct_recursion_reported_in_parse_mode():
    defs = {"Loop": {"steps": [call("Loop", {})]}}
    res = run(defs, [call("Loop", {})], [{"id": 1}], execute=False)
    assert_error(res, "RECURSION_FORBIDDEN", "defs[Loop].steps[0].name")


def test_indirect_recursion():
    defs = {
        "A": {"steps": [call("B")]},
        "B": {"steps": [call("A")]},
    }
    res = run(defs, [call("A")], [{"id": 1}])
    assert_error(res, "RECURSION_FORBIDDEN", "defs[B].steps[0].name")


def test_recursion_on_empty_dataset_still_detected():
    defs = {"Loop": {"steps": [{"op": "limit", "n": 1}, call("Loop")]}}
    res = run(defs, [call("Loop")], [])
    assert_error(res, "RECURSION_FORBIDDEN", "defs[Loop].steps[1].name")


def test_execution_error_inside_def_uses_def_path():
    defs = {"Calc": {"steps": [{"op": "map", "as": "y", "expr": "v * params.k"}]}}
    res = run(defs, [call("Calc", {"k": 2})], [{"id": 1, "v": "text"}])
    assert_error(res, "EXECUTION_FAILED", "defs[Calc].steps[0].expr")


def test_missing_column_inside_def_uses_def_path():
    res = run(EX1_DEFS, [call("KeepCols")], [{"id": 1, "value": 3}])
    assert_error(res, "MISSING_COLUMN", "defs[KeepCols].steps[0].columns[1]")


def test_unknown_op_inside_called_def_uses_def_path():
    defs = {"Bad": {"steps": [{"op": "transpose"}]}}
    res = run(defs, [call("Bad")], [{"id": 1}])
    assert_error(res, "UNKNOWN_OP", "defs[Bad].steps[0].op")


def test_invalid_call_name_rejected():
    res = run({"1bad": {"steps": []}}, [call("1bad")], [{"id": 1}])
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].name")


def test_missing_call_name_rejected():
    res = run(EX1_DEFS, [{"op": "call", "params": {}}], [{"id": 1}])
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].name")


def test_nested_object_param_rejected():
    defs = {"KeepId": {"steps": [{"op": "select", "columns": ["id"]}]}}
    res = run(defs, [call("KeepId", {"x": {"y": 1}})], [{"id": 1}])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_params_must_be_object():
    defs = {"KeepId": {"steps": [{"op": "select", "columns": ["id"]}]}}
    res = run(defs, [call("KeepId", [1, 2])], [{"id": 1}])
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].params")


def test_params_is_reserved_and_ignores_row_field_named_params():
    defs = {"D": {"steps": [{"op": "map", "as": "y", "expr": "params.k + 1"}]}}
    res = run(defs, [call("D", {"k": 2})], [{"id": 1, "params": {"k": 99}}])
    assert_ok(res, [{"id": 1, "params": {"k": 99}, "y": 3}], 1)
