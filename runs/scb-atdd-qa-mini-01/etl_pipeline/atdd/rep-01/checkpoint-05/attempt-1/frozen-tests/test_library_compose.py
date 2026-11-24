"""Checkpoint 5: composable pipeline library (top-level ``library`` + ``compose``)."""

import pytest

BOTH_MODES = pytest.mark.parametrize("args", [[], ["--execute"]])
EXEC = ["--execute"]


def req(library, compose, dataset, **extra):
    body = {"compose": compose, "dataset": dataset}
    if library is not None:
        body["library"] = library
    body.update(extra)
    return body


def lib(**namespaces):
    return {ns: {"defs": defs} for ns, defs in namespaces.items()}


def ref(name, params=None):
    item = {"ref": name}
    if params is not None:
        item["params"] = params
    return item


def assert_ok_data(res, rows_in=None):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    out = res.json
    assert out["status"] == "ok", out
    assert out["metrics"]["rows_out"] == len(out["data"])
    if rows_in is not None:
        assert out["metrics"]["rows_in"] == rows_in
    return out["data"]


def assert_ok_norm(res):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    assert res.json["status"] == "ok", res.json
    return res.json["normalized"]["steps"]


def assert_error(res, code=None, path=None, codes=None):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    out = res.json
    assert out["status"] == "error", out
    assert isinstance(out["path"], str)
    if code is not None:
        assert out["error_code"] == code, out
    if codes is not None:
        assert out["error_code"] in codes, out
    if path is not None:
        assert out["path"] == path, out
    return out


# ---------- spec examples ----------

def test_example_basic_composition_with_params(run):
    res = run(req(
        lib(stats={
            "Normalize": {"steps": [{"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}]},
            "KeepZ": {"steps": [{"op": "select", "columns": ["id", "z"]}]},
        }),
        [ref("stats:Normalize", {"mu": 10, "s": 5}), ref("stats:KeepZ")],
        [{"id": 1, "x": 15}, {"id": 2, "x": 5}],
    ), args=EXEC)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {
        "status": "ok",
        "data": [{"id": 1, "z": 1}, {"id": 2, "z": -1}],
        "metrics": {"rows_in": 2, "rows_out": 2},
    }


def test_example_mix_inline_and_ref(run):
    res = run(req(
        lib(tags={"Label": {"steps": [{"op": "map", "as": "tag", "expr": "params.label"}]}}),
        [{"steps": [{"op": "map", "as": "y", "expr": "x * 2"}]}, ref("tags:Label", {"label": "A"})],
        [{"id": 1, "x": 3}],
    ), args=EXEC)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {
        "status": "ok",
        "data": [{"id": 1, "x": 3, "y": 6, "tag": "A"}],
        "metrics": {"rows_in": 1, "rows_out": 1},
    }


@BOTH_MODES
def test_example_unknown_namespace(run, args):
    res = run(req({"stats": {"defs": {}}}, [ref("metrics:Normalize")], [{"id": 1, "x": 0}]), args=args)
    assert_error(res, code="UNKNOWN_NAMESPACE", path="compose[0].ref")


def test_example_normalize_mode(run):
    res = run(req(
        lib(ops={"AddX": {"steps": [{"op": "map", "as": "x", "expr": "1"}]}}),
        [ref("ops:AddX"), {"steps": [{"op": "Select", "columns": ["x"]}]}],
        [],
    ))
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {
        "status": "ok",
        "normalized": {"steps": [
            {"op": "map", "as": "x", "expr": "1"},
            {"op": "select", "columns": ["x"]},
        ]},
    }


def test_example_normalize_mode_explicit_false(run):
    res = run(req(
        lib(ops={"AddX": {"steps": [{"op": "map", "as": "x", "expr": "1"}]}}),
        [ref("ops:AddX"), {"steps": [{"op": "Select", "columns": ["x"]}]}],
        [],
    ), args=["--execute=false"])
    assert assert_ok_norm(res) == [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ]


# ---------- semantics ----------

@BOTH_MODES
def test_unknown_lib_ref(run, args):
    res = run(req(
        lib(stats={"Normalize": {"steps": []}}),
        [ref("stats:Missing")],
        [{"id": 1}],
    ), args=args)
    assert_error(res, code="UNKNOWN_LIB_REF", path="compose[0].ref")


@BOTH_MODES
def test_unknown_lib_ref_later_index(run, args):
    res = run(req(
        lib(stats={"A": {"steps": []}}),
        [ref("stats:A"), {"steps": [{"op": "limit", "n": 1}]}, ref("stats:B")],
        [{"id": 1}],
    ), args=args)
    assert_error(res, code="UNKNOWN_LIB_REF", path="compose[2].ref")


@BOTH_MODES
def test_unknown_namespace_later_index(run, args):
    res = run(req(
        lib(stats={"A": {"steps": []}}),
        [ref("stats:A"), ref("other:A")],
        [{"id": 1}],
    ), args=args)
    assert_error(res, code="UNKNOWN_NAMESPACE", path="compose[1].ref")


@BOTH_MODES
def test_namespace_is_case_sensitive(run, args):
    res = run(req(lib(Stats={"A": {"steps": []}}), [ref("stats:A")], [{"id": 1}]), args=args)
    assert_error(res, code="UNKNOWN_NAMESPACE", path="compose[0].ref")


@BOTH_MODES
def test_def_name_is_case_sensitive(run, args):
    res = run(req(lib(stats={"Normalize": {"steps": []}}), [ref("stats:normalize")], [{"id": 1}]), args=args)
    assert_error(res, code="UNKNOWN_LIB_REF", path="compose[0].ref")


@BOTH_MODES
def test_unknown_namespace_without_library_key(run, args):
    res = run(req(None, [ref("stats:A")], [{"id": 1}]), args=args)
    assert_error(res, code="UNKNOWN_NAMESPACE", path="compose[0].ref")


def test_missing_params_yield_null(run):
    res = run(req(
        lib(t={"Tag": {"steps": [{"op": "map", "as": "t", "expr": "params.label"}]}}),
        [ref("t:Tag")],
        [{"id": 1}],
    ), args=EXEC)
    assert assert_ok_data(res, rows_in=1) == [{"id": 1, "t": None}]


def test_unbound_param_key_yields_null(run):
    res = run(req(
        lib(t={"Tag": {"steps": [{"op": "map", "as": "t", "expr": "params.other"}]}}),
        [ref("t:Tag", {"label": "A"})],
        [{"id": 1}],
    ), args=EXEC)
    assert assert_ok_data(res) == [{"id": 1, "t": None}]


def test_empty_params_object(run):
    res = run(req(
        lib(t={"Tag": {"steps": [{"op": "map", "as": "t", "expr": "\"x\""}]}}),
        [ref("t:Tag", {})],
        [{"id": 1}],
    ), args=EXEC)
    assert assert_ok_data(res) == [{"id": 1, "t": "x"}]


def test_same_ref_twice_with_different_params(run):
    res = run(req(
        lib(m={"Add": {"steps": [{"op": "map", "as": "v", "expr": "v + params.n"}]}}),
        [ref("m:Add", {"n": 1}), ref("m:Add", {"n": 10})],
        [{"v": 0}, {"v": 5}],
    ), args=EXEC)
    assert assert_ok_data(res, rows_in=2) == [{"v": 11}, {"v": 16}]


def test_params_in_filter(run):
    res = run(req(
        lib(f={"AtLeast": {"steps": [{"op": "filter", "where": "price >= params.min"}]}}),
        [ref("f:AtLeast", {"min": 10})],
        [{"price": 5}, {"price": 10}, {"price": 20}],
    ), args=EXEC)
    assert assert_ok_data(res, rows_in=3) == [{"price": 10}, {"price": 20}]


def test_multiple_namespaces(run):
    res = run(req(
        {
            "a": {"defs": {"Step": {"steps": [{"op": "map", "as": "p", "expr": "1"}]}}},
            "b": {"defs": {"Step": {"steps": [{"op": "map", "as": "q", "expr": "2"}]}}},
        },
        [ref("b:Step"), ref("a:Step")],
        [{"id": 1}],
    ), args=EXEC)
    assert assert_ok_data(res) == [{"id": 1, "q": 2, "p": 1}]


def test_order_of_fragments_is_preserved(run):
    res = run(req(
        lib(m={"Double": {"steps": [{"op": "map", "as": "x", "expr": "x * 2"}]}}),
        [
            {"steps": [{"op": "map", "as": "x", "expr": "x + 1"}]},
            ref("m:Double"),
            {"steps": [{"op": "map", "as": "x", "expr": "x + 3"}]},
        ],
        [{"x": 1}],
    ), args=EXEC)
    assert assert_ok_data(res) == [{"x": 7}]


def test_def_with_multiple_steps(run):
    res = run(req(
        lib(p={"P": {"steps": [
            {"op": "filter", "where": "x > params.t"},
            {"op": "map", "as": "y", "expr": "x * 2"},
            {"op": "select", "columns": ["y"]},
        ]}}),
        [ref("p:P", {"t": 1}), {"steps": [{"op": "limit", "n": 5}]}],
        [{"x": 1}, {"x": 2}, {"x": 3}],
    ), args=EXEC)
    assert assert_ok_data(res, rows_in=3) == [{"y": 4}, {"y": 6}]


def test_library_def_with_branch(run):
    res = run(req(
        lib(r={"Route": {"steps": [{"op": "branch", "branches": [
            {"when": "price < params.cut", "steps": [{"op": "map", "as": "tag", "expr": "\"cheap\""}]},
            {"when": "otherwise", "steps": [{"op": "map", "as": "tag", "expr": "\"premium\""}]},
        ], "merge": {"strategy": "concat"}}]}}),
        [ref("r:Route", {"cut": 20})],
        [{"price": 10}, {"price": 25}],
    ), args=EXEC)
    assert assert_ok_data(res, rows_in=2) == [
        {"price": 10, "tag": "cheap"},
        {"price": 25, "tag": "premium"},
    ]


def test_inline_only_compose(run):
    res = run(req(
        None,
        [{"steps": [{"op": "filter", "where": "x > 1"}]}, {"steps": [{"op": "limit", "n": 1}]}],
        [{"x": 1}, {"x": 2}, {"x": 3}],
    ), args=EXEC)
    assert assert_ok_data(res, rows_in=3) == [{"x": 2}]


def test_empty_compose_passes_rows_through(run):
    res = run(req(None, [], [{"id": 1}, {"id": 2}]), args=EXEC)
    assert assert_ok_data(res, rows_in=2) == [{"id": 1}, {"id": 2}]


def test_empty_compose_normalizes_to_no_steps(run):
    res = run(req(None, [], [{"id": 1}]))
    assert assert_ok_norm(res) == []


def test_empty_library_def_steps(run):
    res = run(req(lib(n={"Noop": {"steps": []}}), [ref("n:Noop")], [{"id": 1}]), args=EXEC)
    assert assert_ok_data(res) == [{"id": 1}]


def test_unused_library_defs_allowed(run):
    res = run(req(
        lib(n={"Unused": {"steps": [{"op": "limit", "n": 0}]}}),
        [{"steps": [{"op": "limit", "n": 1}]}],
        [{"id": 1}, {"id": 2}],
    ), args=EXEC)
    assert assert_ok_data(res, rows_in=2) == [{"id": 1}]


def test_empty_dataset(run):
    res = run(req(
        lib(m={"A": {"steps": [{"op": "map", "as": "y", "expr": "x * 2"}]}}),
        [ref("m:A")],
        [],
    ), args=EXEC)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {"status": "ok", "data": [], "metrics": {"rows_in": 0, "rows_out": 0}}


# ---------- normalization ----------

def test_normalize_keeps_params_references_as_expressions(run):
    res = run(req(
        lib(stats={"Normalize": {"steps": [{"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}]}}),
        [ref("stats:Normalize", {"mu": 10, "s": 5})],
        [{"x": 1}],
    ))
    steps = assert_ok_norm(res)
    assert len(steps) == 1
    step = steps[0]
    assert step["op"] == "map"
    assert step["as"] == "z"
    assert "params.mu" in step["expr"] and "params.s" in step["expr"], step


def test_normalize_flattens_fragments_in_order(run):
    res = run(req(
        lib(m={"Two": {"steps": [
            {"op": "filter", "where": "x > 0"},
            {"op": "LIMIT", "n": 3},
        ]}}),
        [
            {"steps": [{"op": " Map ", "as": "x", "expr": "1"}]},
            ref("m:Two"),
            {"steps": [{"op": "select", "columns": ["x"]}]},
        ],
        [],
    ))
    steps = assert_ok_norm(res)
    assert [s["op"] for s in steps] == ["map", "filter", "limit", "select"]
    assert steps[2]["n"] == 3
    assert steps[3] == {"op": "select", "columns": ["x"]}


# ---------- validation errors ----------

@BOTH_MODES
def test_compose_and_pipeline_steps_mutually_exclusive(run, args):
    body = req(None, [{"steps": [{"op": "limit", "n": 1}]}], [{"id": 1}])
    body["pipeline"] = {"steps": [{"op": "limit", "n": 1}]}
    res = run(body, args=args)
    assert_error(res, code="SCHEMA_VALIDATION_FAILED")


@BOTH_MODES
@pytest.mark.parametrize("params", [[1, 2], "x", 3, True])
def test_params_must_be_object(run, args, params):
    res = run(req(
        lib(m={"A": {"steps": []}}),
        [{"ref": "m:A", "params": params}],
        [{"id": 1}],
    ), args=args)
    out = assert_error(res, code="SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("compose[0].params"), out


@BOTH_MODES
@pytest.mark.parametrize("bad_ref", ["noColon", "a::b", "a:b:c", 5, None])
def test_malformed_ref_rejected(run, args, bad_ref):
    res = run(req(
        lib(a={"b": {"steps": []}}),
        [{"ref": bad_ref}],
        [{"id": 1}],
    ), args=args)
    assert_error(res, code="SCHEMA_VALIDATION_FAILED", path="compose[0].ref")


@BOTH_MODES
def test_compose_must_be_array(run, args):
    res = run({"compose": {"ref": "a:b"}, "dataset": [{"id": 1}]}, args=args)
    assert_error(res, code="SCHEMA_VALIDATION_FAILED", path="compose")


@BOTH_MODES
def test_unknown_op_in_inline_fragment(run, args):
    res = run(req(None, [{"steps": [{"op": "explode"}]}], [{"id": 1}]), args=args)
    assert_error(res, code="UNKNOWN_OP")


@BOTH_MODES
def test_unknown_op_in_library_def(run, args):
    res = run(req(lib(m={"A": {"steps": [{"op": "explode"}]}}), [ref("m:A")], [{"id": 1}]), args=args)
    assert_error(res, code="UNKNOWN_OP")


def test_bad_expr_in_library_def(run):
    res = run(req(
        lib(m={"A": {"steps": [{"op": "map", "as": "z", "expr": "x +"}]}}),
        [ref("m:A")],
        [{"x": 1}],
    ), args=EXEC)
    assert_error(res, code="BAD_EXPR")


def test_execution_failure_in_library_def(run):
    res = run(req(
        lib(m={"A": {"steps": [{"op": "map", "as": "z", "expr": "x * params.f"}]}}),
        [ref("m:A", {"f": "abc"})],
        [{"x": 2}],
    ), args=EXEC)
    assert_error(res, code="EXECUTION_FAILED")


def test_missing_column_after_composition(run):
    res = run(req(
        lib(m={"Keep": {"steps": [{"op": "select", "columns": ["id"]}]}}),
        [ref("m:Keep"), {"steps": [{"op": "select", "columns": ["x"]}]}],
        [{"id": 1, "x": 2}],
    ), args=EXEC)
    assert_error(res, code="MISSING_COLUMN")


# ---------- backward compatibility ----------

def test_pipeline_steps_still_work_with_library_present(run):
    res = run({
        "library": lib(m={"A": {"steps": []}}),
        "pipeline": {"steps": [{"op": "limit", "n": 1}]},
        "dataset": [{"id": 1}, {"id": 2}],
    }, args=EXEC)
    assert assert_ok_data(res, rows_in=2) == [{"id": 1}]
