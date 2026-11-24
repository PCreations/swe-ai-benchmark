"""Checkpoint 5: composable pipeline library (top-level library + compose)."""
import pytest


def lib(**namespaces):
    return {ns: {"defs": defs} for ns, defs in namespaces.items()}


def d(*steps):
    return {"steps": list(steps)}


def ref(name, params=None):
    e = {"ref": name}
    if params is not None:
        e["params"] = params
    return e


def inline(*steps):
    return {"steps": list(steps)}


def req(compose, dataset, library=None):
    r = {"compose": compose, "dataset": dataset}
    if library is not None:
        r["library"] = library
    return r


def assert_ok(r, data=None, rows_in=None):
    assert r.returncode == 0, r.stdout + r.stderr
    j = r.json
    assert isinstance(j, dict), r.stdout
    assert j.get("status") == "ok", j
    assert isinstance(j.get("data"), list), j
    assert j["metrics"]["rows_out"] == len(j["data"])
    if rows_in is not None:
        assert j["metrics"]["rows_in"] == rows_in
    if data is not None:
        assert j["data"] == data
    return j


def assert_norm(r, steps):
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {"status": "ok", "normalized": {"steps": steps}}, r.stdout


def assert_err(r, code, path=None):
    assert r.returncode != 0, r.stdout + r.stderr
    j = r.json
    assert isinstance(j, dict), r.stdout
    assert j.get("status") == "error", j
    assert j.get("error_code") == code, j
    assert isinstance(j.get("message"), str) and j["message"].startswith("ETL_ERROR:")
    if path is not None:
        assert j.get("path") == path, j
    assert "data" not in j
    return j


@pytest.fixture
def run_true(run):
    return lambda payload: run(payload, ("--execute=true",))


@pytest.fixture
def run_false(run):
    return lambda payload: run(payload, ("--execute=false",))


MODES = pytest.mark.parametrize("mode", ["parse", "execute"])


def runner(run_false, run_true, mode):
    return run_true if mode == "execute" else run_false


STATS = lib(stats={
    "Normalize": d({"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}),
    "KeepZ": d({"op": "select", "columns": ["id", "z"]}),
})


# ---------- spec examples ----------

def test_example_basic_library_composition(run_true):
    r = run_true(req(
        [ref("stats:Normalize", {"mu": 10, "s": 5}), ref("stats:KeepZ")],
        [{"id": 1, "x": 15}, {"id": 2, "x": 5}],
        STATS,
    ))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {
        "status": "ok",
        "data": [{"id": 1, "z": 1}, {"id": 2, "z": -1}],
        "metrics": {"rows_in": 2, "rows_out": 2},
    }


def test_example_mix_inline_and_ref(run_true):
    r = run_true(req(
        [inline({"op": "map", "as": "y", "expr": "x * 2"}),
         ref("tags:Label", {"label": "A"})],
        [{"id": 1, "x": 3}],
        lib(tags={"Label": d({"op": "map", "as": "tag", "expr": "params.label"})}),
    ))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {
        "status": "ok",
        "data": [{"id": 1, "x": 3, "y": 6, "tag": "A"}],
        "metrics": {"rows_in": 1, "rows_out": 1},
    }


@MODES
def test_example_unknown_namespace(run_false, run_true, mode):
    r = runner(run_false, run_true, mode)(req(
        [ref("metrics:Normalize")], [{"id": 1, "x": 0}], {"stats": {"defs": {}}},
    ))
    assert_err(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_example_normalize_mode(run_false):
    r = run_false(req(
        [ref("ops:AddX"), inline({"op": "Select", "columns": ["x"]})],
        [],
        lib(ops={"AddX": d({"op": "map", "as": "x", "expr": "1"})}),
    ))
    assert_norm(r, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ])


# ---------- normalization ----------

def test_normalize_keeps_params_expressions(run_false):
    r = run_false(req(
        [ref("stats:Normalize", {"mu": 10, "s": 5}), ref("stats:KeepZ")],
        [],
        STATS,
    ))
    assert_norm(r, [
        {"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"},
        {"op": "select", "columns": ["id", "z"]},
    ])


def test_normalize_without_flag_is_parse_mode(run):
    r = run(req([ref("ops:AddX")], [],
                lib(ops={"AddX": d({"op": "map", "as": "x", "expr": "1"})})))
    assert_norm(r, [{"op": "map", "as": "x", "expr": "1"}])


def test_normalize_inline_steps_canonicalized(run_false):
    r = run_false(req(
        [inline({"op": " FILTER ", "where": "  v > 1  "},
                {"op": "rename", "from": "v", "to": "w"},
                {"op": "Limit", "n": 3})],
        [],
    ))
    assert_norm(r, [
        {"op": "filter", "where": "v > 1"},
        {"op": "rename", "mapping": {"v": "w"}},
        {"op": "limit", "n": 3},
    ])


def test_normalize_preserves_compose_order(run_false):
    library = lib(a={"One": d({"op": "limit", "n": 1})},
                  b={"Two": d({"op": "limit", "n": 2}, {"op": "limit", "n": 3})})
    r = run_false(req(
        [ref("b:Two"), inline({"op": "limit", "n": 4}), ref("a:One")], [], library,
    ))
    assert_norm(r, [
        {"op": "limit", "n": 2},
        {"op": "limit", "n": 3},
        {"op": "limit", "n": 4},
        {"op": "limit", "n": 1},
    ])


def test_normalize_empty_compose(run_false):
    assert_norm(run_false(req([], [])), [])


# ---------- execution semantics ----------

def test_execute_flag_without_value(run_exec):
    r = run_exec(req([ref("stats:Normalize", {"mu": 0, "s": 1})],
                     [{"id": 1, "x": 3}], STATS))
    assert_ok(r, [{"id": 1, "x": 3, "z": 3}], rows_in=1)


def test_same_ref_twice_with_different_params(run_true):
    library = lib(m={"Add": d({"op": "map", "as": "v", "expr": "v + params.n"})})
    r = run_true(req(
        [ref("m:Add", {"n": 1}), ref("m:Add", {"n": 10})],
        [{"id": 1, "v": 0}, {"id": 2, "v": 5}], library,
    ))
    assert_ok(r, [{"id": 1, "v": 11}, {"id": 2, "v": 16}], rows_in=2)


def test_missing_param_is_null(run_true):
    library = lib(m={"P": d({"op": "map", "as": "p", "expr": "params.nope"})})
    r = run_true(req([ref("m:P", {"other": 1})], [{"id": 1}], library))
    assert_ok(r, [{"id": 1, "p": None}])


def test_missing_params_defaults_to_empty(run_true):
    library = lib(m={"P": d({"op": "map", "as": "p", "expr": "params.k"})})
    r = run_true(req([ref("m:P")], [{"id": 1}], library))
    assert_ok(r, [{"id": 1, "p": None}])


def test_params_in_filter(run_true):
    library = lib(f={"AtLeast": d({"op": "filter", "where": "v >= params.min"})})
    r = run_true(req(
        [ref("f:AtLeast", {"min": 10})],
        [{"id": 1, "v": 5}, {"id": 2, "v": 10}, {"id": 3, "v": 15}], library,
    ))
    assert_ok(r, [{"id": 2, "v": 10}, {"id": 3, "v": 15}], rows_in=3)


def test_params_do_not_leak_between_refs(run_true):
    library = lib(m={
        "A": d({"op": "map", "as": "a", "expr": "params.k"}),
        "B": d({"op": "map", "as": "b", "expr": "params.k"}),
    })
    r = run_true(req([ref("m:A", {"k": 1}), ref("m:B", {"k": 2})], [{"id": 1}], library))
    assert_ok(r, [{"id": 1, "a": 1, "b": 2}])


def test_params_row_field_not_used(run_true):
    library = lib(m={"P": d({"op": "map", "as": "out", "expr": "params.k"})})
    r = run_true(req([ref("m:P", {"k": 7})], [{"id": 1, "params": 99}], library))
    j = assert_ok(r)
    assert j["data"][0]["out"] == 7


def test_multiple_namespaces(run_true):
    library = lib(
        one={"Tag": d({"op": "map", "as": "t1", "expr": '"one"'})},
        two={"Tag": d({"op": "map", "as": "t2", "expr": '"two"'})},
    )
    r = run_true(req([ref("one:Tag"), ref("two:Tag")], [{"id": 1}], library))
    assert_ok(r, [{"id": 1, "t1": "one", "t2": "two"}])


def test_inline_only_compose(run_true):
    r = run_true(req(
        [inline({"op": "filter", "where": "x > 1"}),
         inline({"op": "map", "as": "y", "expr": "x + 1"})],
        [{"id": 1, "x": 1}, {"id": 2, "x": 2}],
    ))
    assert_ok(r, [{"id": 2, "x": 2, "y": 3}], rows_in=2)


def test_library_def_with_branch(run_true):
    library = lib(r={"Route": d({"op": "branch", "branches": [
        {"when": "price < params.cut", "steps": [{"op": "map", "as": "tag", "expr": '"cheap"'}]},
        {"when": "otherwise", "steps": [{"op": "map", "as": "tag", "expr": '"premium"'}]},
    ]})})
    r = run_true(req([ref("r:Route", {"cut": 20})],
                     [{"id": 1, "price": 10}, {"id": 2, "price": 25}], library))
    assert_ok(r, [{"id": 1, "price": 10, "tag": "cheap"},
                  {"id": 2, "price": 25, "tag": "premium"}])


def test_library_def_multiple_steps(run_true):
    library = lib(p={"Prep": d(
        {"op": "filter", "where": "v > params.min"},
        {"op": "rename", "from": "v", "to": "w"},
        {"op": "limit", "n": 1},
    )})
    r = run_true(req([ref("p:Prep", {"min": 1})],
                     [{"id": 1, "v": 1}, {"id": 2, "v": 2}, {"id": 3, "v": 3}], library))
    assert_ok(r, [{"id": 2, "w": 2}], rows_in=3)


def test_empty_dataset(run_true):
    r = run_true(req([ref("stats:Normalize", {"mu": 0, "s": 1})], [], STATS))
    assert_ok(r, [], rows_in=0)


def test_empty_compose_passes_rows(run_true):
    assert_ok(run_true(req([], [{"id": 1}, {"id": 2}])), [{"id": 1}, {"id": 2}], rows_in=2)


def test_unused_library_definitions_allowed(run_true):
    r = run_true(req([inline({"op": "limit", "n": 1})], [{"id": 1}, {"id": 2}], STATS))
    assert_ok(r, [{"id": 1}])


def test_empty_library_def_steps(run_true):
    r = run_true(req([ref("n:Noop")], [{"id": 1}], lib(n={"Noop": d()})))
    assert_ok(r, [{"id": 1}])


# ---------- errors ----------

@MODES
def test_unknown_lib_ref(run_false, run_true, mode):
    r = runner(run_false, run_true, mode)(req(
        [ref("stats:Normalize", {"mu": 0, "s": 1}), ref("stats:Missing")],
        [{"id": 1, "x": 0}], STATS,
    ))
    assert_err(r, "UNKNOWN_LIB_REF", "compose[1].ref")


@MODES
def test_namespace_case_sensitive(run_false, run_true, mode):
    r = runner(run_false, run_true, mode)(req(
        [ref("Stats:KeepZ")], [{"id": 1, "z": 0}], STATS,
    ))
    assert_err(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


@MODES
def test_def_name_case_sensitive(run_false, run_true, mode):
    r = runner(run_false, run_true, mode)(req(
        [ref("stats:keepz")], [{"id": 1, "z": 0}], STATS,
    ))
    assert_err(r, "UNKNOWN_LIB_REF", "compose[0].ref")


@MODES
def test_unknown_namespace_without_library(run_false, run_true, mode):
    r = runner(run_false, run_true, mode)(req([ref("x:Y")], [{"id": 1}]))
    assert_err(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


@MODES
def test_compose_and_pipeline_steps_mutually_exclusive(run_false, run_true, mode):
    body = req([inline({"op": "limit", "n": 1})], [{"id": 1}])
    body["pipeline"] = {"steps": [{"op": "limit", "n": 1}]}
    assert_err(runner(run_false, run_true, mode)(body), "SCHEMA_VALIDATION_FAILED")


@MODES
def test_params_not_object(run_false, run_true, mode):
    r = runner(run_false, run_true, mode)(req(
        [ref("n:Noop", [1, 2])], [{"id": 1}], lib(n={"Noop": d()}),
    ))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "compose[0].params")


@MODES
@pytest.mark.parametrize("bad", ["noColon", "a::b", "a:b:c"])
def test_malformed_ref(run_false, run_true, mode, bad):
    library = {"a": {"defs": {"b": d(), "noColon": d()}},
               "noColon": {"defs": {}}}
    r = runner(run_false, run_true, mode)(req([ref(bad)], [{"id": 1}], library))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "compose[0].ref")


@MODES
def test_unknown_op_in_inline_fragment(run_false, run_true, mode):
    r = runner(run_false, run_true, mode)(req(
        [inline({"op": "limit", "n": 1}, {"op": "explode"})], [{"id": 1}],
    ))
    assert_err(r, "UNKNOWN_OP")


@MODES
def test_unknown_op_in_library_def(run_false, run_true, mode):
    r = runner(run_false, run_true, mode)(req(
        [ref("x:Bad")], [{"id": 1}], lib(x={"Bad": d({"op": "explode"})}),
    ))
    assert_err(r, "UNKNOWN_OP")


@MODES
def test_bad_expr_in_library_def(run_false, run_true, mode):
    r = runner(run_false, run_true, mode)(req(
        [ref("x:Bad")], [{"id": 1}],
        lib(x={"Bad": d({"op": "map", "as": "y", "expr": "(1 +"})}),
    ))
    assert_err(r, "BAD_EXPR")


def test_execution_failure_in_library_def(run_true):
    r = run_true(req(
        [ref("x:Mul", {"s": "text"})], [{"id": 1, "v": 2}],
        lib(x={"Mul": d({"op": "map", "as": "y", "expr": "v * params.s"})}),
    ))
    assert_err(r, "EXECUTION_FAILED")


def test_missing_column_in_library_def(run_true):
    r = run_true(req([ref("stats:KeepZ")], [{"id": 1}], STATS))
    assert_err(r, "MISSING_COLUMN")


# ---------- backward compatibility ----------

def test_pipeline_steps_still_works_with_library_present(run_true):
    body = {"pipeline": {"steps": [{"op": "limit", "n": 1}]},
            "dataset": [{"id": 1}, {"id": 2}], "library": STATS}
    assert_ok(run_true(body), [{"id": 1}], rows_in=2)
