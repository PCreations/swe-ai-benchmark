"""Checkpoint 5: composable pipeline library (`library` + `compose`)."""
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


def run(payload, args=("--execute=true",)):
    proc = subprocess.run(
        [sys.executable, SCRIPT, *args],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=30,
    )
    return Result(proc)


def execute(library, compose, dataset, **extra):
    payload = {"library": library, "compose": compose, "dataset": dataset}
    payload.update(extra)
    return run(payload)


def normalize(library, compose, dataset=()):
    return run({"library": library, "compose": compose, "dataset": list(dataset)},
               args=("--execute=false",))


def assert_ok(r, data, rows_in):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "ok", r.json
    assert r.json["data"] == data
    assert r.json["metrics"] == {"rows_in": rows_in, "rows_out": len(data)}


def assert_normalized(r, steps):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json == {"status": "ok", "normalized": {"steps": steps}}


def assert_error(r, code=None, path=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "error", r.json
    if code is not None:
        assert r.json["error_code"] == code, r.json
    if path is not None:
        assert r.json["path"] == path, r.json


def lib(ns_defs):
    return {ns: {"defs": defs} for ns, defs in ns_defs.items()}


# ---------------------------------------------------------------- spec examples

def test_example1_library_composition_with_params():
    library = lib({"stats": {
        "Normalize": {"steps": [
            {"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}]},
        "KeepZ": {"steps": [{"op": "select", "columns": ["id", "z"]}]},
    }})
    r = execute(library,
                [{"ref": "stats:Normalize", "params": {"mu": 10, "s": 5}},
                 {"ref": "stats:KeepZ"}],
                [{"id": 1, "x": 15}, {"id": 2, "x": 5}])
    assert_ok(r, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], rows_in=2)


def test_example2_mix_inline_and_ref():
    library = lib({"tags": {
        "Label": {"steps": [{"op": "map", "as": "tag", "expr": "params.label"}]}}})
    r = execute(library,
                [{"steps": [{"op": "map", "as": "y", "expr": "x * 2"}]},
                 {"ref": "tags:Label", "params": {"label": "A"}}],
                [{"id": 1, "x": 3}])
    assert_ok(r, [{"id": 1, "x": 3, "y": 6, "tag": "A"}], rows_in=1)


def test_example3_unknown_namespace():
    r = execute({"stats": {"defs": {}}}, [{"ref": "metrics:Normalize"}],
                [{"id": 1, "x": 0}])
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_example4_normalize_mode():
    library = lib({"ops": {"AddX": {"steps": [{"op": "map", "as": "x", "expr": "1"}]}}})
    r = normalize(library,
                  [{"ref": "ops:AddX"},
                   {"steps": [{"op": "Select", "columns": ["x"]}]}])
    assert_normalized(r, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ])


# ---------------------------------------------------------------- reference errors

def test_unknown_lib_ref():
    library = lib({"stats": {"Normalize": {"steps": []}}})
    r = execute(library, [{"ref": "stats:Missing"}], [{"id": 1}])
    assert_error(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_unknown_lib_ref_path_index():
    library = lib({"stats": {"A": {"steps": [{"op": "limit", "n": 5}]}}})
    r = execute(library,
                [{"ref": "stats:A"}, {"steps": []}, {"ref": "stats:B"}],
                [{"id": 1}])
    assert_error(r, "UNKNOWN_LIB_REF", "compose[2].ref")


def test_unknown_namespace_path_index():
    library = lib({"stats": {"A": {"steps": []}}})
    r = execute(library, [{"ref": "stats:A"}, {"ref": "other:A"}], [{"id": 1}])
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[1].ref")


def test_namespace_case_sensitive():
    library = lib({"stats": {"A": {"steps": []}}})
    r = execute(library, [{"ref": "Stats:A"}], [{"id": 1}])
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_definition_name_case_sensitive():
    library = lib({"stats": {"Normalize": {"steps": []}}})
    r = execute(library, [{"ref": "stats:normalize"}], [{"id": 1}])
    assert_error(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_unknown_namespace_in_normalize_mode():
    r = normalize(lib({"a": {}}), [{"ref": "b:X"}])
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_unknown_lib_ref_in_normalize_mode():
    r = normalize(lib({"a": {"Y": {"steps": []}}}), [{"ref": "a:X"}])
    assert_error(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_ref_without_colon_rejected():
    library = lib({"stats": {"A": {"steps": []}}})
    r = execute(library, [{"ref": "statsA"}], [{"id": 1}])
    assert_error(r)


def test_ref_with_two_colons_rejected():
    library = lib({"stats": {"A": {"steps": []}}})
    r = execute(library, [{"ref": "stats::A"}], [{"id": 1}])
    assert_error(r)


def test_params_not_object_rejected():
    library = lib({"stats": {"A": {"steps": []}}})
    r = execute(library, [{"ref": "stats:A", "params": [1, 2]}], [{"id": 1}])
    assert_error(r)


def test_compose_and_pipeline_steps_mutually_exclusive():
    library = lib({"stats": {"A": {"steps": []}}})
    r = execute(library, [{"ref": "stats:A"}], [{"id": 1}],
                pipeline={"steps": [{"op": "limit", "n": 1}]})
    assert_error(r)


# ---------------------------------------------------------------- semantics

def test_missing_params_defaults_to_empty_and_yields_null():
    library = lib({"ns": {"P": {"steps": [
        {"op": "map", "as": "v", "expr": "params.missing"}]}}})
    r = execute(library, [{"ref": "ns:P"}], [{"id": 1}])
    assert_ok(r, [{"id": 1, "v": None}], rows_in=1)


def test_missing_param_key_yields_null():
    library = lib({"ns": {"P": {"steps": [
        {"op": "map", "as": "v", "expr": "params.b"}]}}})
    r = execute(library, [{"ref": "ns:P", "params": {"a": 1}}], [{"id": 1}])
    assert_ok(r, [{"id": 1, "v": None}], rows_in=1)


def test_same_ref_twice_with_different_params():
    library = lib({"m": {"Add": {"steps": [
        {"op": "map", "as": "v", "expr": "v + params.k"}]}}})
    r = execute(library,
                [{"ref": "m:Add", "params": {"k": 1}},
                 {"ref": "m:Add", "params": {"k": 10}}],
                [{"v": 0}, {"v": 5}])
    assert_ok(r, [{"v": 11}, {"v": 16}], rows_in=2)


def test_multiple_namespaces():
    library = lib({
        "a": {"Tag": {"steps": [{"op": "map", "as": "a", "expr": "1"}]}},
        "b": {"Tag": {"steps": [{"op": "map", "as": "b", "expr": "2"}]}},
    })
    r = execute(library, [{"ref": "b:Tag"}, {"ref": "a:Tag"}], [{"id": 1}])
    assert_ok(r, [{"id": 1, "b": 2, "a": 1}], rows_in=1)


def test_filter_with_params_from_library():
    library = lib({"f": {"Min": {"steps": [
        {"op": "filter", "where": "v >= params.min"}]}}})
    r = execute(library, [{"ref": "f:Min", "params": {"min": 3}}],
                [{"v": 1}, {"v": 5}, {"v": 3}, {"v": 2}])
    assert_ok(r, [{"v": 5}, {"v": 3}], rows_in=4)


def test_multi_step_definition_order_preserved():
    library = lib({"ns": {"Two": {"steps": [
        {"op": "map", "as": "y", "expr": "x + 1"},
        {"op": "map", "as": "z", "expr": "y * 10"},
        {"op": "select", "columns": ["z"]},
    ]}}})
    r = execute(library, [{"ref": "ns:Two"}], [{"x": 1}, {"x": 2}])
    assert_ok(r, [{"z": 20}, {"z": 30}], rows_in=2)


def test_inline_only_compose():
    r = execute({}, [{"steps": [{"op": "limit", "n": 1}]},
                     {"steps": [{"op": "map", "as": "k", "expr": "id * 3"}]}],
                [{"id": 2}, {"id": 4}])
    assert_ok(r, [{"id": 2, "k": 6}], rows_in=2)


def test_inline_steps_after_ref_see_ref_output():
    library = lib({"ns": {"Lim": {"steps": [{"op": "limit", "n": 2}]}}})
    r = execute(library,
                [{"ref": "ns:Lim"},
                 {"steps": [{"op": "filter", "where": "id > 1"}]}],
                [{"id": 1}, {"id": 2}, {"id": 3}])
    assert_ok(r, [{"id": 2}], rows_in=3)


def test_empty_compose_passes_rows_through():
    r = execute({}, [], [{"id": 1}, {"id": 2}])
    assert_ok(r, [{"id": 1}, {"id": 2}], rows_in=2)


def test_unused_library_definitions_allowed():
    library = lib({"ns": {
        "Used": {"steps": [{"op": "limit", "n": 1}]},
        "Unused": {"steps": [{"op": "select", "columns": ["nope"]}]},
    }})
    r = execute(library, [{"ref": "ns:Used"}], [{"id": 1}, {"id": 2}])
    assert_ok(r, [{"id": 1}], rows_in=2)


def test_param_overrides_row_field_named_params():
    library = lib({"ns": {"P": {"steps": [
        {"op": "map", "as": "out", "expr": "params.x"}]}}})
    r = execute(library, [{"ref": "ns:P", "params": {"x": 7}}],
                [{"params": 99, "x": 1}])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["data"][0]["out"] == 7


def test_branch_inside_library_definition_with_params():
    library = lib({"ns": {"Route": {"steps": [{"op": "branch", "branches": [
        {"when": "v > params.cut", "steps": [{"op": "map", "as": "hi", "expr": "true"}]},
        {"when": "otherwise", "steps": []},
    ]}]}}})
    r = execute(library, [{"ref": "ns:Route", "params": {"cut": 1}}],
                [{"v": 0}, {"v": 5}])
    assert_ok(r, [{"v": 5, "hi": True}, {"v": 0}], rows_in=2)


def test_execution_error_in_library_step_reported():
    library = lib({"ns": {"Keep": {"steps": [
        {"op": "select", "columns": ["id", "missing"]}]}}})
    r = execute(library, [{"ref": "ns:Keep"}], [{"id": 1}])
    assert_error(r, "MISSING_COLUMN")


def test_unknown_op_in_library_step_reported():
    library = lib({"ns": {"Bad": {"steps": [{"op": "explode"}]}}})
    r = execute(library, [{"ref": "ns:Bad"}], [{"id": 1}])
    assert_error(r, "UNKNOWN_OP")


def test_execute_flag_without_value():
    library = lib({"ns": {"Lim": {"steps": [{"op": "limit", "n": 1}]}}})
    r = run({"library": library, "compose": [{"ref": "ns:Lim"}],
             "dataset": [{"id": 1}, {"id": 2}]}, args=("--execute",))
    assert_ok(r, [{"id": 1}], rows_in=2)


# ---------------------------------------------------------------- normalization

def test_normalize_keeps_params_expressions():
    library = lib({"stats": {"Normalize": {"steps": [
        {"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}]}}})
    r = normalize(library, [{"ref": "stats:Normalize", "params": {"mu": 10, "s": 5}}],
                  [{"x": 1}])
    assert_normalized(r, [
        {"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}])


def test_normalize_flattens_in_compose_order():
    library = lib({"ns": {
        "A": {"steps": [{"op": "LIMIT", "n": 3}, {"op": "Filter", "where": "x > 0"}]},
        "B": {"steps": [{"op": "map", "as": "t", "expr": "params.t"}]},
    }})
    r = normalize(library, [
        {"steps": [{"op": "map", "as": "x", "expr": "1"}]},
        {"ref": "ns:A"},
        {"ref": "ns:B", "params": {"t": "q"}},
        {"steps": [{"op": "select", "columns": ["t"]}]},
    ])
    assert_normalized(r, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "limit", "n": 3},
        {"op": "filter", "where": "x > 0"},
        {"op": "map", "as": "t", "expr": "params.t"},
        {"op": "select", "columns": ["t"]},
    ])


def test_normalize_empty_compose():
    r = normalize({}, [])
    assert_normalized(r, [])


def test_pipeline_steps_without_library_still_works():
    r = run({"pipeline": {"steps": [{"op": "limit", "n": 1}]},
             "dataset": [{"id": 1}, {"id": 2}]})
    assert_ok(r, [{"id": 1}], rows_in=2)
