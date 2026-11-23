"""Checkpoint 4: reusable sub-pipelines (`defs` + `call` step)."""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCRIPT = os.path.join(ROOT, "etl_pipeline.py")


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.json = json.loads(proc.stdout)
        except ValueError:
            self.json = None


def run(payload, args=("--execute",)):
    proc = subprocess.run(
        [sys.executable, SCRIPT, *args],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=30,
    )
    return Result(proc)


def execute(defs, steps, dataset, **extra):
    payload = {"defs": defs, "pipeline": {"steps": steps}, "dataset": dataset}
    payload.update(extra)
    return run(payload)


def normalize(defs, steps, dataset=()):
    return run({"defs": defs, "pipeline": {"steps": steps}, "dataset": list(dataset)},
               args=())


def assert_ok(r, data, rows_in):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "ok", r.json
    assert r.json["data"] == data
    assert r.json["metrics"] == {"rows_in": rows_in, "rows_out": len(data)}


def assert_error(r, code=None, path=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "error", r.json
    assert r.json["message"].startswith("ETL_ERROR:")
    if code is not None:
        assert r.json["error_code"] == code, r.json
    if path is not None:
        assert r.json["path"] == path, r.json


def call(name, params=None):
    step = {"op": "call", "name": name}
    if params is not None:
        step["params"] = params
    return step


# ---------------------------------------------------------------- spec examples

def test_example1_basic_call_with_params():
    defs = {
        "Normalize": {"steps": [
            {"op": "map", "as": "z", "expr": "(value - params.mean) / params.std"}]},
        "KeepCols": {"steps": [{"op": "select", "columns": ["id", "z"]}]},
    }
    r = execute(defs,
                [call("Normalize", {"mean": 100, "std": 20}), call("KeepCols", {})],
                [{"id": 1, "value": 120}, {"id": 2, "value": 80}])
    assert_ok(r, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], rows_in=2)


def test_example2_missing_definition():
    r = execute({}, [call("Missing", {})], [{"id": 1}])
    assert_error(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_example3_direct_recursion():
    defs = {"Loop": {"steps": [call("Loop", {})]}}
    r = execute(defs, [call("Loop", {})], [{"id": 1}])
    assert_error(r, "RECURSION_FORBIDDEN", "defs[Loop].steps[0].name")


# ---------------------------------------------------------------- call semantics

def test_params_missing_defaults_to_empty():
    defs = {"Tag": {"steps": [{"op": "map", "as": "t", "expr": "\"x\""}]}}
    r = execute(defs, [call("Tag")], [{"id": 1}, {"id": 2}])
    assert_ok(r, [{"id": 1, "t": "x"}, {"id": 2, "t": "x"}], rows_in=2)


def test_unused_definitions_allowed():
    defs = {
        "Used": {"steps": [{"op": "limit", "n": 1}]},
        "Unused": {"steps": [{"op": "select", "columns": ["id"]}]},
    }
    r = execute(defs, [call("Used", {})], [{"id": 1}, {"id": 2}])
    assert_ok(r, [{"id": 1}], rows_in=2)


def test_unknown_top_level_keys_ignored():
    defs = {"Lim": {"steps": [{"op": "limit", "n": 1}]}}
    r = execute(defs, [call("Lim")], [{"id": 1}, {"id": 2}],
                extra_key={"anything": [1, 2]}, version=3)
    assert_ok(r, [{"id": 1}], rows_in=2)


def test_def_names_case_sensitive():
    defs = {"Normalize": {"steps": []}}
    r = execute(defs, [call("normalize", {})], [{"id": 1}])
    assert_error(r, "UNKNOWN_DEF", "pipeline.steps[0].name")


def test_unknown_def_inside_def_reports_def_path():
    defs = {"Outer": {"steps": [{"op": "limit", "n": 5}, call("Nope", {})]}}
    r = execute(defs, [call("Outer", {})], [{"id": 1}])
    assert_error(r, "UNKNOWN_DEF", "defs[Outer].steps[1].name")


def test_filter_with_param_in_def():
    defs = {"MinVal": {"steps": [{"op": "filter", "where": "v >= params.min"}]}}
    r = execute(defs, [call("MinVal", {"min": 3})],
                [{"v": 1}, {"v": 5}, {"v": 3}, {"v": 2}])
    assert_ok(r, [{"v": 5}, {"v": 3}], rows_in=4)


def test_same_def_called_twice_with_different_params():
    defs = {"Add": {"steps": [{"op": "map", "as": "v", "expr": "v + params.k"}]}}
    r = execute(defs, [call("Add", {"k": 1}), call("Add", {"k": 10})],
                [{"v": 0}, {"v": 5}])
    assert_ok(r, [{"v": 11}, {"v": 16}], rows_in=2)


def test_string_param_value():
    defs = {"Label": {"steps": [{"op": "map", "as": "label", "expr": "params.name"}]}}
    r = execute(defs, [call("Label", {"name": "hello"})], [{"id": 1}])
    assert_ok(r, [{"id": 1, "label": "hello"}], rows_in=1)


def test_nested_call_uses_own_params():
    defs = {
        "Inner": {"steps": [{"op": "map", "as": "inner", "expr": "params.x"}]},
        "Outer": {"steps": [
            {"op": "map", "as": "outer", "expr": "params.x"},
            call("Inner", {"x": 2}),
        ]},
    }
    r = execute(defs, [call("Outer", {"x": 1})], [{"id": 1}])
    assert_ok(r, [{"id": 1, "outer": 1, "inner": 2}], rows_in=1)


def test_chain_of_defs_not_recursion():
    defs = {
        "A": {"steps": [call("B", {}), {"op": "map", "as": "a", "expr": "1"}]},
        "B": {"steps": [call("C", {}), {"op": "map", "as": "b", "expr": "2"}]},
        "C": {"steps": [{"op": "map", "as": "c", "expr": "3"}]},
    }
    r = execute(defs, [call("A", {}), call("C", {})], [{"id": 1}])
    assert_ok(r, [{"id": 1, "c": 3, "b": 2, "a": 1}], rows_in=1)


def test_indirect_recursion_forbidden():
    defs = {
        "A": {"steps": [call("B", {})]},
        "B": {"steps": [call("A", {})]},
    }
    r = execute(defs, [call("A", {})], [{"id": 1}])
    assert_error(r, "RECURSION_FORBIDDEN", "defs[B].steps[0].name")


def test_call_inside_branch():
    defs = {"Tag": {"steps": [{"op": "map", "as": "tag", "expr": "params.t"}]}}
    step = {"op": "branch", "branches": [
        {"when": "v > 1", "steps": [call("Tag", {"t": "big"})]},
        {"when": "otherwise", "steps": [call("Tag", {"t": "small"})]},
    ]}
    r = execute(defs, [step], [{"v": 2}, {"v": 0}])
    assert_ok(r, [{"v": 2, "tag": "big"}, {"v": 0, "tag": "small"}], rows_in=2)


def test_branch_inside_def():
    defs = {"Route": {"steps": [{"op": "branch", "branches": [
        {"when": "v > params.cut", "steps": [{"op": "map", "as": "hi", "expr": "true"}]},
        {"when": "otherwise", "steps": []},
    ]}]}}
    r = execute(defs, [call("Route", {"cut": 1})], [{"v": 0}, {"v": 5}])
    assert_ok(r, [{"v": 5, "hi": True}, {"v": 0}], rows_in=2)


def test_row_field_named_params_not_accessible():
    defs = {"P": {"steps": [{"op": "map", "as": "out", "expr": "params.x"}]}}
    r = execute(defs, [call("P", {"x": 7})], [{"params": 99, "x": 1}])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    assert r.json["data"][0]["out"] == 7


def test_rows_out_metrics_after_calls():
    defs = {"Drop": {"steps": [{"op": "filter", "where": "keep"}]}}
    r = execute(defs, [call("Drop")], [{"keep": True}, {"keep": False}, {"keep": True}])
    assert_ok(r, [{"keep": True}, {"keep": True}], rows_in=3)


# ---------------------------------------------------------------- error paths inside defs

def test_execution_error_inside_def_uses_def_path():
    defs = {"KeepCols": {"steps": [{"op": "select", "columns": ["id", "missing"]}]}}
    r = execute(defs, [call("KeepCols", {})], [{"id": 1}])
    assert_error(r, "MISSING_COLUMN", "defs[KeepCols].steps[0].columns[1]")


def test_bad_expr_inside_def_uses_def_path():
    defs = {"Bad": {"steps": [{"op": "map", "as": "z", "expr": "(a + "}]}}
    r = execute(defs, [call("Bad", {})], [{"a": 1}])
    assert_error(r, "BAD_EXPR", "defs[Bad].steps[0].expr")


def test_unknown_op_inside_def_uses_def_path():
    defs = {"Bad": {"steps": [{"op": "limit", "n": 1}, {"op": "explode"}]}}
    r = execute(defs, [call("Bad", {})], [{"a": 1}])
    assert_error(r, "UNKNOWN_OP", "defs[Bad].steps[1].op")


def test_nested_object_param_rejected():
    defs = {"D": {"steps": []}}
    r = execute(defs, [call("D", {"x": {"y": 1}})], [{"id": 1}])
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None and r.json["status"] == "error", r.stdout


# ---------------------------------------------------------------- normalization

def test_normalize_call_step():
    defs = {"N": {"steps": [{"op": "map", "as": "z", "expr": "v * params.k"}]}}
    r = normalize(defs, [call("N", {"k": 2, "tags": ["a", "b"]})], [{"v": 1}])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    assert r.json["normalized"]["steps"] == [
        {"op": "call", "name": "N", "params": {"k": 2, "tags": ["a", "b"]}}]


def test_normalize_call_step_default_params():
    defs = {"N": {"steps": []}}
    r = normalize(defs, [{"op": "CALL", "name": "N"}])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["normalized"]["steps"] == [{"op": "call", "name": "N", "params": {}}]


def test_existing_pipeline_without_defs_still_works():
    r = run({"pipeline": {"steps": [{"op": "limit", "n": 1}]},
             "dataset": [{"id": 1}, {"id": 2}]})
    assert_ok(r, [{"id": 1}], rows_in=2)
