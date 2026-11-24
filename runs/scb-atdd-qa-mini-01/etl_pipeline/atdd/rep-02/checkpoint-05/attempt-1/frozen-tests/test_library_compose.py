"""Checkpoint 5: composable pipeline library (`library` + `compose`)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


def run(request, execute=True, flag=None):
    if flag is None:
        flag = "--execute=true" if execute else "--execute=false"
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), flag],
        input=json.dumps(request),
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


def lib(**namespaces):
    return {ns: {"defs": defs} for ns, defs in namespaces.items()}


def req(library, compose, dataset, **extra):
    r = {"compose": compose, "dataset": dataset}
    if library is not None:
        r["library"] = library
    r.update(extra)
    return r


def ref(name, params=None):
    d = {"ref": name}
    if params is not None:
        d["params"] = params
    return d


def inline(*steps):
    return {"steps": list(steps)}


def ok(request):
    code, out = run(request)
    assert out.get("status") == "ok", out
    assert code == 0, out
    assert set(out) == {"status", "data", "metrics"}, out
    n_in = len(request["dataset"])
    assert out["metrics"] == {"rows_in": n_in, "rows_out": len(out["data"])}, out
    return out


def normalized(request):
    code, out = run(request, execute=False)
    assert out.get("status") == "ok", out
    assert code == 0, out
    assert set(out) == {"status", "normalized"}, out
    return out["normalized"]["steps"]


def err(request, error_code=None, path=None, execute=True):
    code, out = run(request, execute=execute)
    assert out.get("status") == "error", out
    assert code != 0, out
    assert {"status", "error_code", "path"} <= set(out), out
    if error_code is not None:
        assert out["error_code"] == error_code, out
    if path is not None:
        assert out["path"] == path, out
    return out


MODES = pytest.mark.parametrize("execute", [True, False], ids=["execute", "parse"])


# ---------------------------------------------------------------- spec examples

def test_example1_library_composition_with_params():
    out = ok(req(
        lib(stats={
            "Normalize": {"steps": [
                {"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}]},
            "KeepZ": {"steps": [{"op": "select", "columns": ["id", "z"]}]},
        }),
        [ref("stats:Normalize", {"mu": 10, "s": 5}), ref("stats:KeepZ")],
        [{"id": 1, "x": 15}, {"id": 2, "x": 5}],
    ))
    assert out == {
        "status": "ok",
        "data": [{"id": 1, "z": 1}, {"id": 2, "z": -1}],
        "metrics": {"rows_in": 2, "rows_out": 2},
    }


def test_example2_inline_then_library_ref():
    out = ok(req(
        lib(tags={"Label": {"steps": [{"op": "map", "as": "tag", "expr": "params.label"}]}}),
        [inline({"op": "map", "as": "y", "expr": "x * 2"}),
         ref("tags:Label", {"label": "A"})],
        [{"id": 1, "x": 3}],
    ))
    assert out == {
        "status": "ok",
        "data": [{"id": 1, "x": 3, "y": 6, "tag": "A"}],
        "metrics": {"rows_in": 1, "rows_out": 1},
    }


@MODES
def test_example3_unknown_namespace(execute):
    err(req(lib(stats={}), [ref("metrics:Normalize")], [{"id": 1, "x": 0}]),
        "UNKNOWN_NAMESPACE", "compose[0].ref", execute=execute)


def test_example4_normalize_mode():
    steps = normalized(req(
        lib(ops={"AddX": {"steps": [{"op": "map", "as": "x", "expr": "1"}]}}),
        [ref("ops:AddX"), inline({"op": "Select", "columns": ["x"]})],
        [],
    ))
    assert steps == [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ]


# ---------------------------------------------------------------- execution

def test_same_ref_twice_with_different_params():
    out = ok(req(
        lib(m={"AddK": {"steps": [{"op": "map", "as": "v", "expr": "v + params.k"}]}}),
        [ref("m:AddK", {"k": 1}), ref("m:AddK", {"k": 10})],
        [{"v": 0}, {"v": 5}],
    ))
    assert out["data"] == [{"v": 11}, {"v": 16}]


def test_params_do_not_leak_between_refs():
    out = ok(req(
        lib(m={
            "SetA": {"steps": [{"op": "map", "as": "a", "expr": "params.k"}]},
            "SetB": {"steps": [{"op": "map", "as": "b", "expr": "params.k"}]},
        }),
        [ref("m:SetA", {"k": 5}), ref("m:SetB")],
        [{"id": 1}],
    ))
    assert out["data"] == [{"id": 1, "a": 5, "b": None}]


def test_missing_param_yields_null():
    out = ok(req(
        lib(m={"T": {"steps": [{"op": "map", "as": "t", "expr": "params.nope"}]}}),
        [ref("m:T", {"other": 1})],
        [{"id": 1}],
    ))
    assert out["data"] == [{"id": 1, "t": None}]


def test_params_in_inline_steps_are_null():
    out = ok(req(
        lib(m={"T": {"steps": []}}),
        [ref("m:T", {"k": 3}), inline({"op": "map", "as": "t", "expr": "params.k"})],
        [{"id": 1}],
    ))
    assert out["data"] == [{"id": 1, "t": None}]


def test_multiple_namespaces():
    out = ok(req(
        lib(
            a={"Step": {"steps": [{"op": "map", "as": "from_a", "expr": "1"}]}},
            b={"Step": {"steps": [{"op": "map", "as": "from_b", "expr": "2"}]}},
        ),
        [ref("b:Step"), ref("a:Step")],
        [{"id": 1}],
    ))
    assert out["data"] == [{"id": 1, "from_b": 2, "from_a": 1}]


def test_library_def_with_multiple_steps_filter_limit_rename():
    out = ok(req(
        lib(q={"Top": {"steps": [
            {"op": "filter", "where": "v > params.min"},
            {"op": "limit", "n": 2},
            {"op": "rename", "from": "v", "to": "val"},
        ]}}),
        [ref("q:Top", {"min": 1})],
        [{"v": 1}, {"v": 2}, {"v": 3}, {"v": 4}],
    ))
    assert out["data"] == [{"val": 2}, {"val": 3}]
    assert out["metrics"] == {"rows_in": 4, "rows_out": 2}


def test_string_param_in_filter():
    out = ok(req(
        lib(f={"ByCat": {"steps": [{"op": "filter", "where": "category == params.cat"}]}}),
        [ref("f:ByCat", {"cat": "b"})],
        [{"id": 1, "category": "a"}, {"id": 2, "category": "b"}],
    ))
    assert out["data"] == [{"id": 2, "category": "b"}]


def test_branch_inside_library_def():
    out = ok(req(
        lib(r={"Route": {"steps": [{"op": "branch", "branches": [
            {"when": "x > params.t", "steps": [{"op": "map", "as": "tag", "expr": "\"big\""}]},
            {"when": "otherwise", "steps": [{"op": "map", "as": "tag", "expr": "\"small\""}]},
        ]}]}}),
        [ref("r:Route", {"t": 1})],
        [{"x": 1}, {"x": 2}],
    ))
    assert out["data"] == [{"x": 2, "tag": "big"}, {"x": 1, "tag": "small"}]


def test_multiple_inline_fragments_and_refs_interleaved():
    out = ok(req(
        lib(m={"Dbl": {"steps": [{"op": "map", "as": "d", "expr": "x * params.f"}]}}),
        [
            inline({"op": "filter", "where": "x > 1"}),
            ref("m:Dbl", {"f": 2}),
            inline({"op": "select", "columns": ["d"]}, {"op": "limit", "n": 1}),
        ],
        [{"x": 1}, {"x": 2}, {"x": 3}],
    ))
    assert out["data"] == [{"d": 4}]
    assert out["metrics"] == {"rows_in": 3, "rows_out": 1}


def test_only_inline_steps_no_library():
    out = ok(req(None, [inline({"op": "map", "as": "y", "expr": "x + 1"})], [{"x": 1}]))
    assert out["data"] == [{"x": 1, "y": 2}]


def test_empty_compose_passes_rows_through():
    out = ok(req(lib(m={}), [], [{"id": 1}, {"id": 2}]))
    assert out["data"] == [{"id": 1}, {"id": 2}]


def test_empty_library_def_and_empty_inline():
    out = ok(req(lib(m={"Noop": {"steps": []}}), [ref("m:Noop"), inline()], [{"id": 1}]))
    assert out["data"] == [{"id": 1}]


def test_unused_library_defs_allowed():
    out = ok(req(
        lib(m={"Unused": {"steps": [{"op": "limit", "n": 0}]},
               "Used": {"steps": [{"op": "limit", "n": 1}]}},
            other={"X": {"steps": []}}),
        [ref("m:Used")],
        [{"id": 1}, {"id": 2}],
    ))
    assert out["data"] == [{"id": 1}]


def test_empty_dataset():
    out = ok(req(lib(m={"A": {"steps": [{"op": "map", "as": "y", "expr": "params.k"}]}}),
                 [ref("m:A", {"k": 1})], []))
    assert out == {"status": "ok", "data": [], "metrics": {"rows_in": 0, "rows_out": 0}}


def test_bool_param_in_filter():
    library = lib(m={"F": {"steps": [{"op": "filter", "where": "params.flag"}]}})
    out = ok(req(library, [ref("m:F", {"flag": True})], [{"id": 1}, {"id": 2}]))
    assert out["data"] == [{"id": 1}, {"id": 2}]
    out = ok(req(library, [ref("m:F", {"flag": False})], [{"id": 1}, {"id": 2}]))
    assert out["data"] == []


def test_execute_flag_without_value():
    code, out = run(req(lib(m={"A": {"steps": [{"op": "map", "as": "y", "expr": "1"}]}}),
                        [ref("m:A")], [{"id": 1}]), flag="--execute")
    assert code == 0, out
    assert out["data"] == [{"id": 1, "y": 1}]


# ---------------------------------------------------------------- normalize mode

def test_normalize_keeps_params_references_as_expressions():
    steps = normalized(req(
        lib(stats={
            "Normalize": {"steps": [{"op": "map", "as": "z", "expr": "params.mu"}]},
            "F": {"steps": [{"op": "filter", "where": "x > params.t"}]},
        }),
        [ref("stats:Normalize", {"mu": 10}), ref("stats:F", {"t": 3})],
        [{"x": 1}],
    ))
    assert steps == [
        {"op": "map", "as": "z", "expr": "params.mu"},
        {"op": "filter", "where": "x > params.t"},
    ]


def test_normalize_canonicalizes_library_steps():
    steps = normalized(req(
        lib(ops={"A": {"steps": [
            {"op": " MAP ", "expr": " x + 1 ", "as": " y ", "junk": True},
            {"op": "Limit", "n": 1},
        ]}}),
        [ref("ops:A"), inline({"op": "FILTER", "where": " y > 0 "})],
        [],
    ))
    assert steps == [
        {"op": "map", "as": "y", "expr": "x + 1"},
        {"op": "limit", "n": 1},
        {"op": "filter", "where": "y > 0"},
    ]
    assert list(steps[0]) == ["op", "as", "expr"]


def test_normalize_flattens_in_compose_order():
    steps = normalized(req(
        lib(a={"One": {"steps": [{"op": "limit", "n": 1}, {"op": "limit", "n": 2}]}},
            b={"Two": {"steps": [{"op": "limit", "n": 3}]}}),
        [ref("b:Two"), inline({"op": "limit", "n": 4}), ref("a:One"), ref("b:Two")],
        [],
    ))
    assert steps == [
        {"op": "limit", "n": 3},
        {"op": "limit", "n": 4},
        {"op": "limit", "n": 1},
        {"op": "limit", "n": 2},
        {"op": "limit", "n": 3},
    ]


def test_normalize_empty_compose():
    assert normalized(req(lib(m={}), [], [])) == []


# ---------------------------------------------------------------- errors

@MODES
def test_unknown_lib_ref(execute):
    err(req(lib(stats={"Normalize": {"steps": []}}), [ref("stats:Missing")], [{"id": 1}]),
        "UNKNOWN_LIB_REF", "compose[0].ref", execute=execute)


@MODES
def test_unknown_namespace_at_later_index(execute):
    err(req(lib(stats={"A": {"steps": []}}),
            [ref("stats:A"), inline({"op": "limit", "n": 1}), ref("nope:A")],
            [{"id": 1}]),
        "UNKNOWN_NAMESPACE", "compose[2].ref", execute=execute)


@MODES
def test_unknown_lib_ref_at_later_index(execute):
    err(req(lib(stats={"A": {"steps": []}}),
            [ref("stats:A"), ref("stats:B")], [{"id": 1}]),
        "UNKNOWN_LIB_REF", "compose[1].ref", execute=execute)


@MODES
def test_namespace_case_sensitive(execute):
    err(req(lib(Stats={"A": {"steps": []}}), [ref("stats:A")], [{"id": 1}]),
        "UNKNOWN_NAMESPACE", "compose[0].ref", execute=execute)


@MODES
def test_definition_name_case_sensitive(execute):
    err(req(lib(stats={"normalize": {"steps": []}}), [ref("stats:Normalize")], [{"id": 1}]),
        "UNKNOWN_LIB_REF", "compose[0].ref", execute=execute)


@MODES
def test_unknown_namespace_without_library_key(execute):
    err(req(None, [ref("stats:A")], [{"id": 1}]),
        "UNKNOWN_NAMESPACE", "compose[0].ref", execute=execute)


@MODES
@pytest.mark.parametrize("params", [[1, 2], "x", 3, True])
def test_params_not_object(execute, params):
    err(req(lib(m={"A": {"steps": []}}), [ref("m:A", params)], [{"id": 1}]),
        "SCHEMA_VALIDATION_FAILED", "compose[0].params", execute=execute)


@MODES
@pytest.mark.parametrize("bad", ["statsA", "a::b", "a:b:c", ":A", "a:", ""])
def test_malformed_ref_is_schema_error(execute, bad):
    err(req(lib(a={"b": {"steps": []}}, stats={"A": {"steps": []}}),
            [ref(bad)], [{"id": 1}]),
        "SCHEMA_VALIDATION_FAILED", "compose[0].ref", execute=execute)


@MODES
def test_ref_not_string(execute):
    err(req(lib(m={"A": {"steps": []}}), [{"ref": 5}], [{"id": 1}]),
        "SCHEMA_VALIDATION_FAILED", "compose[0].ref", execute=execute)


@MODES
def test_compose_and_pipeline_steps_mutually_exclusive(execute):
    r = req(lib(m={"A": {"steps": []}}), [ref("m:A")], [{"id": 1}],
            pipeline={"steps": [{"op": "limit", "n": 1}]})
    err(r, "SCHEMA_VALIDATION_FAILED", execute=execute)


@MODES
def test_compose_not_array(execute):
    err(req(lib(m={}), {"ref": "m:A"}, [{"id": 1}]),
        "SCHEMA_VALIDATION_FAILED", "compose", execute=execute)


@MODES
def test_compose_item_not_object(execute):
    out = err(req(lib(m={}), ["m:A"], [{"id": 1}]),
              "SCHEMA_VALIDATION_FAILED", execute=execute)
    assert out["path"].startswith("compose[0]"), out


@MODES
def test_unknown_op_in_inline_fragment(execute):
    out = err(req(None, [inline({"op": "transpose"})], [{"id": 1}]),
              "UNKNOWN_OP", execute=execute)
    assert out["path"].startswith("compose[0]"), out


@MODES
def test_bad_expr_in_inline_fragment(execute):
    out = err(req(None, [inline({"op": "filter", "where": "x >"})], [{"x": 1}]),
              "BAD_EXPR", execute=execute)
    assert out["path"].startswith("compose[0]"), out


@MODES
def test_unknown_op_in_library_def(execute):
    err(req(lib(m={"A": {"steps": [{"op": "transpose"}]}}), [ref("m:A")], [{"id": 1}]),
        "UNKNOWN_OP", execute=execute)


@MODES
def test_bad_expr_in_library_def(execute):
    err(req(lib(m={"A": {"steps": [{"op": "map", "as": "y", "expr": "x +"}]}}),
            [ref("m:A")], [{"x": 1}]),
        "BAD_EXPR", execute=execute)


def test_missing_column_in_library_def():
    err(req(lib(m={"K": {"steps": [{"op": "select", "columns": ["id", "zz"]}]}}),
            [ref("m:K")], [{"id": 1}]),
        "MISSING_COLUMN")


def test_execution_failure_in_library_def():
    err(req(lib(m={"M": {"steps": [{"op": "map", "as": "y", "expr": "x + params.s"}]}}),
            [ref("m:M", {"s": "a"})], [{"x": 1}]),
        "EXECUTION_FAILED")


@MODES
def test_missing_dataset_with_compose(execute):
    r = {"library": lib(m={"A": {"steps": []}}), "compose": [ref("m:A")]}
    err(r, "SCHEMA_VALIDATION_FAILED", "dataset", execute=execute)


# ---------------------------------------------------------------- regression

def test_pipeline_steps_still_work_without_compose():
    code, out = run({"pipeline": {"steps": [{"op": "limit", "n": 1}]},
                     "dataset": [{"id": 1}, {"id": 2}]})
    assert code == 0, out
    assert out == {"status": "ok", "data": [{"id": 1}],
                   "metrics": {"rows_in": 2, "rows_out": 1}}
