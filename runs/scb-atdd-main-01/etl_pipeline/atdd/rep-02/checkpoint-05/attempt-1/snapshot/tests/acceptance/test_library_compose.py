"""Acceptance tests for checkpoint 5: composable pipeline library."""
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


def req(library, compose, dataset, **extra):
    r = {"compose": compose, "dataset": dataset}
    if library is not None:
        r["library"] = library
    r.update(extra)
    return r


def execute(library, compose, dataset, **extra):
    code, out = run(req(library, compose, dataset, **extra), ("--execute=true",))
    assert code == 0, out
    assert out["status"] == "ok", out
    assert set(out.keys()) == {"status", "data", "metrics"}, out
    assert out["metrics"] == {"rows_in": len(dataset),
                              "rows_out": len(out["data"])}, out
    return out["data"]


def normalize(library, compose, dataset=(), **extra):
    code, out = run(req(library, compose, list(dataset), **extra),
                    ("--execute=false",))
    assert code == 0, out
    assert out["status"] == "ok", out
    assert set(out.keys()) == {"status", "normalized"}, out
    return out["normalized"]["steps"]


def error(library, compose, dataset=(), execute_mode=True, **extra):
    args = ("--execute=true",) if execute_mode else ("--execute=false",)
    code, out = run(req(library, compose, list(dataset), **extra), args)
    assert code == 1, out
    assert out["status"] == "error", out
    assert out["message"].startswith("ETL_ERROR:"), out
    return out


def lib(**namespaces):
    return {ns: {"defs": defs} for ns, defs in namespaces.items()}


def d(*steps):
    return {"steps": list(steps)}


def ref(r, params=None):
    item = {"ref": r}
    if params is not None:
        item["params"] = params
    return item


def inline(*steps):
    return {"steps": list(steps)}


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

def test_example1_basic_composition_with_params():
    library = lib(stats={
        "Normalize": d({"op": "map", "as": "z",
                        "expr": "(x - params.mu) / params.s"}),
        "KeepZ": d({"op": "select", "columns": ["id", "z"]}),
    })
    compose = [ref("stats:Normalize", {"mu": 10, "s": 5}), ref("stats:KeepZ")]
    data = execute(library, compose, [{"id": 1, "x": 15}, {"id": 2, "x": 5}])
    assert data == [{"id": 1, "z": 1}, {"id": 2, "z": -1}]


def test_example2_inline_and_library_ref():
    library = lib(tags={"Label": d({"op": "map", "as": "tag",
                                    "expr": "params.label"})})
    compose = [inline({"op": "map", "as": "y", "expr": "x * 2"}),
               ref("tags:Label", {"label": "A"})]
    data = execute(library, compose, [{"id": 1, "x": 3}])
    assert data == [{"id": 1, "x": 3, "y": 6, "tag": "A"}]


def test_example3_unknown_namespace():
    out = error(lib(stats={}), [ref("metrics:Normalize")], [{"id": 1, "x": 0}])
    assert out["error_code"] == "UNKNOWN_NAMESPACE"
    assert out["path"] == "compose[0].ref"


def test_example4_normalize_mode():
    library = lib(ops={"AddX": d({"op": "map", "as": "x", "expr": "1"})})
    compose = [ref("ops:AddX"),
               inline({"op": "Select", "columns": ["x"]})]
    steps = normalize(library, compose)
    assert steps == [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ]


# ---------------------------------------------------------------------------
# Execution behaviour
# ---------------------------------------------------------------------------

def test_missing_params_defaults_to_empty_and_params_are_null():
    library = lib(ns={"M": d({"op": "map", "as": "p", "expr": "params.v"})})
    data = execute(library, [ref("ns:M")], [{"id": 1}])
    assert data == [{"id": 1, "p": None}]


def test_unbound_param_is_null():
    library = lib(ns={"M": d({"op": "map", "as": "p", "expr": "params.missing"})})
    data = execute(library, [ref("ns:M", {"other": 1})], [{"id": 1}])
    assert data == [{"id": 1, "p": None}]


def test_same_ref_twice_with_different_params():
    library = lib(ns={"Add": d({"op": "map", "as": "v", "expr": "v + params.n"})})
    compose = [ref("ns:Add", {"n": 1}), ref("ns:Add", {"n": 10})]
    data = execute(library, compose, [{"v": 0}, {"v": 5}])
    assert data == [{"v": 11}, {"v": 16}]


def test_params_scoped_to_each_ref():
    library = lib(ns={
        "SetA": d({"op": "map", "as": "a", "expr": "params.k"}),
        "SetB": d({"op": "map", "as": "b", "expr": "params.k"}),
    })
    compose = [ref("ns:SetA", {"k": 5}), ref("ns:SetB")]
    data = execute(library, compose, [{"id": 1}])
    assert data == [{"id": 1, "a": 5, "b": None}]


def test_params_not_visible_in_inline_steps():
    library = lib(ns={"SetA": d({"op": "map", "as": "a", "expr": "params.k"})})
    compose = [ref("ns:SetA", {"k": 5}),
               inline({"op": "map", "as": "b", "expr": "params.k"})]
    data = execute(library, compose, [{"id": 1}])
    assert data == [{"id": 1, "a": 5, "b": None}]


def test_multi_step_definition_and_filter_param():
    library = lib(ns={"Pick": d(
        {"op": "filter", "where": "cat == params.c"},
        {"op": "select", "columns": ["id"]},
    )})
    data = execute(library, [ref("ns:Pick", {"c": "a"})],
                   [{"id": 1, "cat": "a"}, {"id": 2, "cat": "b"},
                    {"id": 3, "cat": "a"}])
    assert data == [{"id": 1}, {"id": 3}]


def test_multiple_namespaces():
    library = lib(
        one={"Double": d({"op": "map", "as": "y", "expr": "x * 2"})},
        two={"Double": d({"op": "map", "as": "y", "expr": "y + 100"})},
    )
    compose = [ref("one:Double"), ref("two:Double")]
    data = execute(library, compose, [{"x": 1}])
    assert data == [{"x": 1, "y": 102}]


def test_compose_with_limit_changes_row_count():
    library = lib(ns={"Top": d({"op": "limit", "n": 1})})
    data = execute(library, [ref("ns:Top")], [{"id": 1}, {"id": 2}])
    assert data == [{"id": 1}]


def test_multiple_inline_fragments_in_order():
    compose = [inline({"op": "map", "as": "a", "expr": "1"}),
               inline({"op": "map", "as": "b", "expr": "a + 1"},
                      {"op": "rename", "mapping": {"a": "c"}})]
    data = execute(lib(), compose, [{"id": 1}])
    assert data == [{"id": 1, "c": 1, "b": 2}]


def test_inline_only_without_library():
    compose = [inline({"op": "filter", "where": "x > 1"})]
    data = execute(None, compose, [{"x": 1}, {"x": 2}])
    assert data == [{"x": 2}]


def test_empty_compose_passes_rows_through():
    data = execute(lib(), [], [{"id": 1}, {"id": 2}])
    assert data == [{"id": 1}, {"id": 2}]


def test_empty_definition_steps_passes_rows_through():
    library = lib(ns={"Nop": d()})
    data = execute(library, [ref("ns:Nop")], [{"id": 1}])
    assert data == [{"id": 1}]


def test_empty_dataset_with_compose():
    library = lib(ns={"M": d({"op": "map", "as": "y", "expr": "x"})})
    data = execute(library, [ref("ns:M")], [])
    assert data == []


def test_unused_library_definitions_allowed():
    library = lib(ns={
        "Used": d({"op": "map", "as": "y", "expr": "1"}),
        "Unused": d({"op": "select", "columns": ["nope"]}),
    })
    data = execute(library, [ref("ns:Used")], [{"id": 1}])
    assert data == [{"id": 1, "y": 1}]


def test_branch_in_library_definition():
    library = lib(ns={"Split": d({"op": "branch", "branches": [
        {"when": "x > params.t", "steps": [
            {"op": "map", "as": "big", "expr": "true"}]},
        {"when": "otherwise", "steps": [
            {"op": "map", "as": "big", "expr": "false"}]},
    ]})})
    data = execute(library, [ref("ns:Split", {"t": 5})],
                   [{"x": 10}, {"x": 1}])
    assert data == [{"x": 10, "big": True}, {"x": 1, "big": False}]


# ---------------------------------------------------------------------------
# Normalize mode
# ---------------------------------------------------------------------------

def test_normalize_keeps_params_expression_unresolved():
    library = lib(tags={"Label": d({"op": "map", "as": "tag",
                                    "expr": "params.label"})})
    steps = normalize(library, [ref("tags:Label", {"label": "A"})])
    assert steps == [{"op": "map", "as": "tag", "expr": "params.label"}]


def test_normalize_flattens_in_compose_order():
    library = lib(ns={
        "A": d({"op": "limit", "n": 2}),
        "B": d({"op": " FILTER ", "where": "x > 0"},
               {"op": "select", "columns": ["x"]}),
    })
    compose = [ref("ns:B"), inline({"op": "map", "as": "y", "expr": "x"}),
               ref("ns:A")]
    steps = normalize(library, compose)
    assert steps == [
        {"op": "filter", "where": "x > 0"},
        {"op": "select", "columns": ["x"]},
        {"op": "map", "as": "y", "expr": "x"},
        {"op": "limit", "n": 2},
    ]


def test_normalize_ref_used_twice_appears_twice():
    library = lib(ns={"L": d({"op": "limit", "n": 3})})
    steps = normalize(library, [ref("ns:L"), ref("ns:L", {"a": 1})])
    assert steps == [{"op": "limit", "n": 3}, {"op": "limit", "n": 3}]


def test_default_mode_is_normalize():
    library = lib(ops={"AddX": d({"op": "map", "as": "x", "expr": "1"})})
    code, out = run(req(library, [ref("ops:AddX")], [{"id": 1}]))
    assert code == 0, out
    assert out == {"status": "ok",
                   "normalized": {"steps": [{"op": "map", "as": "x",
                                             "expr": "1"}]}}


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

def test_unknown_lib_ref():
    library = lib(stats={"Normalize": d({"op": "limit", "n": 1})})
    out = error(library, [ref("stats:Missing")], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_LIB_REF"
    assert out["path"] == "compose[0].ref"


def test_namespace_is_case_sensitive():
    library = lib(stats={"Normalize": d({"op": "limit", "n": 1})})
    out = error(library, [ref("Stats:Normalize")], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_NAMESPACE"
    assert out["path"] == "compose[0].ref"


def test_definition_name_is_case_sensitive():
    library = lib(stats={"Normalize": d({"op": "limit", "n": 1})})
    out = error(library, [ref("stats:normalize")], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_LIB_REF"
    assert out["path"] == "compose[0].ref"


def test_unknown_ref_at_later_index():
    library = lib(ns={"A": d({"op": "limit", "n": 1})})
    compose = [ref("ns:A"), inline({"op": "limit", "n": 1}), ref("ns:B")]
    out = error(library, compose, [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_LIB_REF"
    assert out["path"] == "compose[2].ref"


def test_unknown_namespace_when_library_missing():
    out = error(None, [ref("ns:A")], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_NAMESPACE"
    assert out["path"] == "compose[0].ref"


def test_unknown_namespace_in_normalize_mode():
    out = error(lib(stats={}), [ref("metrics:Normalize")], [],
                execute_mode=False)
    assert out["error_code"] == "UNKNOWN_NAMESPACE"
    assert out["path"] == "compose[0].ref"


def test_unknown_lib_ref_in_normalize_mode():
    out = error(lib(stats={}), [ref("stats:Normalize")], [],
                execute_mode=False)
    assert out["error_code"] == "UNKNOWN_LIB_REF"
    assert out["path"] == "compose[0].ref"


@pytest.mark.parametrize("params", [[1, 2], "x", 3, True])
def test_params_must_be_object(params):
    library = lib(ns={"A": d({"op": "limit", "n": 1})})
    out = error(library, [{"ref": "ns:A", "params": params}], [{"id": 1}])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"


def test_compose_and_pipeline_steps_mutually_exclusive():
    library = lib(ns={"A": d({"op": "limit", "n": 1})})
    out = error(library, [ref("ns:A")], [{"id": 1}],
                pipeline={"steps": [{"op": "limit", "n": 1}]})
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"


@pytest.mark.parametrize("bad", ["nocolon", "a:b:c", "ns::A"])
def test_malformed_ref_is_error(bad):
    library = lib(ns={"A": d({"op": "limit", "n": 1})})
    error(library, [ref(bad)], [{"id": 1}])


def test_unknown_op_in_library_definition():
    library = lib(ns={"A": d({"op": "explode"})})
    out = error(library, [ref("ns:A")], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_OP"


def test_unknown_op_in_inline_fragment():
    out = error(lib(), [inline({"op": "explode"})], [{"id": 1}])
    assert out["error_code"] == "UNKNOWN_OP"


def test_missing_column_in_library_step():
    library = lib(ns={"A": d({"op": "select", "columns": ["nope"]})})
    out = error(library, [ref("ns:A")], [{"id": 1}])
    assert out["error_code"] == "MISSING_COLUMN"


def test_bad_expr_in_library_step():
    library = lib(ns={"A": d({"op": "map", "as": "y", "expr": "x +"})})
    out = error(library, [ref("ns:A")], [{"id": 1, "x": 1}])
    assert out["error_code"] == "BAD_EXPR"


# ---------------------------------------------------------------------------
# Backwards compatibility
# ---------------------------------------------------------------------------

def test_pipeline_steps_still_work_without_compose():
    code, out = run({"pipeline": {"steps": [{"op": "map", "as": "y",
                                             "expr": "x + 1"}]},
                     "dataset": [{"x": 1}]}, ("--execute=true",))
    assert code == 0, out
    assert out == {"status": "ok", "data": [{"x": 1, "y": 2}],
                   "metrics": {"rows_in": 1, "rows_out": 1}}
