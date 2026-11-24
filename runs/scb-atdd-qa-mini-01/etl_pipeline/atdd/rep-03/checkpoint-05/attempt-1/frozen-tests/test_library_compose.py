"""Checkpoint 5: composable pipeline library (top-level `library` + `compose`)."""
import pytest

from test_execute import run_exec, assert_data

EXEC = ("--execute=true",)
VALIDATE = ("--execute=false",)
MODES = [EXEC, VALIDATE]


def lib(**namespaces):
    return {ns: {"defs": defs} for ns, defs in namespaces.items()}


def d(*steps):
    return {"steps": list(steps)}


def ref(name, params=None):
    item = {"ref": name}
    if params is not None:
        item["params"] = params
    return item


def inline(*steps):
    return {"steps": list(steps)}


def req(compose, dataset, library=None, **extra):
    b = {"compose": compose, "dataset": dataset}
    if library is not None:
        b["library"] = library
    b.update(extra)
    return b


def assert_err(r, code, path=None, path_prefix=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert isinstance(r.json, dict), r.stdout
    assert r.json["status"] == "error", r.json
    assert r.json["error_code"] == code, r.json
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:"), r.json
    assert "data" not in r.json
    if path is not None:
        assert r.json["path"] == path, r.json
    if path_prefix is not None:
        assert r.json["path"].startswith(path_prefix), r.json


def normalized(r):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert isinstance(r.json, dict), r.stdout
    assert r.json["status"] == "ok", r.json
    assert "data" not in r.json
    return r.json["normalized"]["steps"]


STATS = lib(stats={
    "Normalize": d({"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}),
    "KeepZ": d({"op": "select", "columns": ["id", "z"]}),
})


# ---------------------------------------------------------------- spec examples

def test_example_basic_library_composition_with_params():
    r = run_exec(req(
        [ref("stats:Normalize", {"mu": 10, "s": 5}), ref("stats:KeepZ")],
        [{"id": 1, "x": 15}, {"id": 2, "x": 5}],
        library=STATS,
    ), args=EXEC)
    assert_data(r, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], rows_in=2)


def test_example_mix_inline_and_library_ref():
    library = lib(tags={"Label": d({"op": "map", "as": "tag", "expr": "params.label"})})
    r = run_exec(req(
        [inline({"op": "map", "as": "y", "expr": "x * 2"}),
         ref("tags:Label", {"label": "A"})],
        [{"id": 1, "x": 3}],
        library=library,
    ), args=EXEC)
    assert_data(r, [{"id": 1, "x": 3, "y": 6, "tag": "A"}], rows_in=1)


def test_example_mix_preserves_key_order():
    library = lib(tags={"Label": d({"op": "map", "as": "tag", "expr": "params.label"})})
    r = run_exec(req(
        [inline({"op": "map", "as": "y", "expr": "x * 2"}),
         ref("tags:Label", {"label": "A"})],
        [{"id": 1, "x": 3}],
        library=library,
    ), args=EXEC)
    top = dict(r.ordered)
    rows = top["data"]
    assert [k for k, _ in rows[0]] == ["id", "x", "y", "tag"]


@pytest.mark.parametrize("args", MODES)
def test_example_unknown_namespace(args):
    r = run_exec(req([ref("metrics:Normalize")], [{"id": 1, "x": 0}],
                     library=lib(stats={})), args=args)
    assert_err(r, "UNKNOWN_NAMESPACE", path="compose[0].ref")


def test_example_normalize_mode():
    library = lib(ops={"AddX": d({"op": "map", "as": "x", "expr": "1"})})
    r = run_exec(req(
        [ref("ops:AddX"), inline({"op": "Select", "columns": ["x"]})],
        [], library=library,
    ), args=VALIDATE)
    assert normalized(r) == [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ]


# ---------------------------------------------------------------- normalize mode

def test_normalize_keeps_params_references_as_expressions():
    r = run_exec(req(
        [ref("stats:Normalize", {"mu": 10, "s": 5}), ref("stats:KeepZ")],
        [{"id": 1, "x": 15}], library=STATS,
    ), args=VALIDATE)
    assert normalized(r) == [
        {"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"},
        {"op": "select", "columns": ["id", "z"]},
    ]


def test_normalize_default_mode_without_flag():
    library = lib(ops={"AddX": d({"op": "MAP", "as": "x", "expr": "1"})})
    r = run_exec(req([ref("ops:AddX")], [], library=library), args=())
    assert normalized(r) == [{"op": "map", "as": "x", "expr": "1"}]


def test_normalize_preserves_compose_order_and_multiple_steps():
    library = lib(a={"Two": d({"op": "limit", "n": 3},
                              {"op": "map", "as": "k", "expr": "1"})})
    r = run_exec(req(
        [inline({"op": "filter", "where": "x > 0"}),
         ref("a:Two"),
         inline({"op": "select", "columns": ["k"]}),
         ref("a:Two")],
        [], library=library,
    ), args=VALIDATE)
    assert normalized(r) == [
        {"op": "filter", "where": "x > 0"},
        {"op": "limit", "n": 3},
        {"op": "map", "as": "k", "expr": "1"},
        {"op": "select", "columns": ["k"]},
        {"op": "limit", "n": 3},
        {"op": "map", "as": "k", "expr": "1"},
    ]


# ---------------------------------------------------------------- execution

def test_missing_param_yields_null():
    library = lib(t={"Tag": d({"op": "map", "as": "tag", "expr": "params.nope"})})
    r = run_exec(req([ref("t:Tag", {"other": 1})], [{"id": 1}],
                     library=library), args=EXEC)
    assert_data(r, [{"id": 1, "tag": None}], rows_in=1)


def test_missing_params_defaults_to_empty_object():
    library = lib(t={"Tag": d({"op": "map", "as": "tag", "expr": "params.label"})})
    r = run_exec(req([ref("t:Tag")], [{"id": 1}], library=library), args=EXEC)
    assert_data(r, [{"id": 1, "tag": None}], rows_in=1)


def test_params_in_filter_metrics():
    library = lib(f={"AtLeast": d({"op": "filter", "where": "v >= params.min"})})
    data = [{"id": 1, "v": 5}, {"id": 2, "v": 10}, {"id": 3, "v": 15}]
    r = run_exec(req([ref("f:AtLeast", {"min": 10})], data, library=library),
                 args=EXEC)
    assert_data(r, [{"id": 2, "v": 10}, {"id": 3, "v": 15}], rows_in=3)


def test_same_ref_twice_with_different_params():
    library = lib(m={"Add": d({"op": "map", "as": "v", "expr": "v + params.n"})})
    r = run_exec(req([ref("m:Add", {"n": 1}), ref("m:Add", {"n": 10})],
                     [{"v": 0}], library=library), args=EXEC)
    assert_data(r, [{"v": 11}], rows_in=1)


def test_params_scoped_per_reference():
    library = lib(m={
        "SetA": d({"op": "map", "as": "a", "expr": "params.k"}),
        "SetB": d({"op": "map", "as": "b", "expr": "params.k"}),
    })
    r = run_exec(req([ref("m:SetA", {"k": 1}), ref("m:SetB")],
                     [{"id": 1}], library=library), args=EXEC)
    assert_data(r, [{"id": 1, "a": 1, "b": None}], rows_in=1)


def test_multiple_namespaces():
    library = lib(
        one={"Step": d({"op": "map", "as": "a", "expr": "1"})},
        two={"Step": d({"op": "map", "as": "b", "expr": "2"})},
    )
    r = run_exec(req([ref("two:Step"), ref("one:Step")], [{"id": 1}],
                     library=library), args=EXEC)
    assert_data(r, [{"id": 1, "b": 2, "a": 1}], rows_in=1)


def test_inline_only_compose():
    r = run_exec(req(
        [inline({"op": "map", "as": "y", "expr": "x + 1"}),
         inline({"op": "filter", "where": "y > 2"}, {"op": "limit", "n": 5})],
        [{"x": 1}, {"x": 2}, {"x": 3}],
    ), args=EXEC)
    assert_data(r, [{"x": 2, "y": 3}, {"x": 3, "y": 4}], rows_in=3)


def test_library_ref_with_branch_step():
    step = {"op": "branch", "branches": [
        {"id": "lo", "when": "x < params.cut", "steps": [
            {"op": "map", "as": "tag", "expr": '"lo"'}]},
        {"id": "otherwise", "when": "otherwise", "steps": [
            {"op": "map", "as": "tag", "expr": '"hi"'}]},
    ]}
    library = lib(b={"Split": d(step)})
    r = run_exec(req([ref("b:Split", {"cut": 10})], [{"x": 1}, {"x": 20}],
                     library=library), args=EXEC)
    assert_data(r, [{"x": 1, "tag": "lo"}, {"x": 20, "tag": "hi"}], rows_in=2)


def test_empty_dataset_executes():
    r = run_exec(req([ref("stats:Normalize", {"mu": 0, "s": 1})], [],
                     library=STATS), args=EXEC)
    assert_data(r, [], rows_in=0)


@pytest.mark.parametrize("args", MODES)
def test_unused_library_definitions_allowed(args):
    library = lib(x={"Unused": d({"op": "map", "as": "q", "expr": "1"})},
                  y={})
    r = run_exec(req([inline({"op": "limit", "n": 1})], [{"id": 1}, {"id": 2}],
                     library=library), args=args)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    if args == EXEC:
        assert r.json["data"] == [{"id": 1}]


# ---------------------------------------------------------------- errors

@pytest.mark.parametrize("args", MODES)
def test_unknown_lib_ref(args):
    r = run_exec(req([ref("stats:Nope")], [{"id": 1, "x": 0}], library=STATS),
                 args=args)
    assert_err(r, "UNKNOWN_LIB_REF", path="compose[0].ref")


@pytest.mark.parametrize("args", MODES)
def test_unknown_lib_ref_path_uses_compose_index(args):
    r = run_exec(req([inline({"op": "limit", "n": 1}), ref("stats:KeepZ"),
                      ref("stats:Missing")],
                     [{"id": 1, "x": 0}], library=STATS), args=args)
    assert_err(r, "UNKNOWN_LIB_REF", path="compose[2].ref")


@pytest.mark.parametrize("args", MODES)
def test_unknown_namespace_path_uses_compose_index(args):
    r = run_exec(req([ref("stats:KeepZ"), ref("other:KeepZ")],
                     [{"id": 1, "x": 0}], library=STATS), args=args)
    assert_err(r, "UNKNOWN_NAMESPACE", path="compose[1].ref")


@pytest.mark.parametrize("args", MODES)
def test_namespace_is_case_sensitive(args):
    r = run_exec(req([ref("Stats:KeepZ")], [{"id": 1, "x": 0}], library=STATS),
                 args=args)
    assert_err(r, "UNKNOWN_NAMESPACE", path="compose[0].ref")


@pytest.mark.parametrize("args", MODES)
def test_definition_name_is_case_sensitive(args):
    r = run_exec(req([ref("stats:keepz")], [{"id": 1, "x": 0}], library=STATS),
                 args=args)
    assert_err(r, "UNKNOWN_LIB_REF", path="compose[0].ref")


@pytest.mark.parametrize("args", MODES)
def test_unknown_namespace_when_library_missing(args):
    r = run_exec(req([ref("stats:KeepZ")], [{"id": 1}]), args=args)
    assert_err(r, "UNKNOWN_NAMESPACE", path="compose[0].ref")


@pytest.mark.parametrize("args", MODES)
def test_compose_and_pipeline_steps_mutually_exclusive(args):
    b = req([inline({"op": "limit", "n": 1})], [{"id": 1}])
    b["pipeline"] = {"steps": [{"op": "limit", "n": 1}]}
    r = run_exec(b, args=args)
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


@pytest.mark.parametrize("args", MODES)
@pytest.mark.parametrize("params", [[1, 2], "str", 3, True])
def test_params_must_be_object(args, params):
    r = run_exec(req([{"ref": "stats:KeepZ", "params": params}],
                     [{"id": 1, "z": 0}], library=STATS), args=args)
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="compose[0]")


@pytest.mark.parametrize("args", MODES)
@pytest.mark.parametrize("bad_ref", ["statsKeepZ", "stats::KeepZ", "a:b:c", 5, None])
def test_malformed_ref_rejected(args, bad_ref):
    r = run_exec(req([{"ref": bad_ref}], [{"id": 1, "z": 0}], library=STATS),
                 args=args)
    assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="compose[0]")


@pytest.mark.parametrize("args", MODES)
def test_unknown_op_inside_inline_fragment(args):
    r = run_exec(req([inline({"op": "explode"})], [{"id": 1}]), args=args)
    assert_err(r, "UNKNOWN_OP")


@pytest.mark.parametrize("args", MODES)
def test_bad_expr_inside_library_definition(args):
    library = lib(b={"Bad": d({"op": "map", "as": "z", "expr": "(1 +"})})
    r = run_exec(req([ref("b:Bad")], [{"id": 1}], library=library), args=args)
    assert_err(r, "BAD_EXPR")


def test_missing_column_inside_library_definition():
    r = run_exec(req([ref("stats:KeepZ")], [{"id": 1}], library=STATS),
                 args=EXEC)
    assert_err(r, "MISSING_COLUMN")


# ---------------------------------------------------------------- regression

def test_plain_pipeline_still_works_with_library_present():
    b = {"pipeline": {"steps": [{"op": "limit", "n": 1}]},
         "dataset": [{"id": 1}, {"id": 2}], "library": STATS}
    r = run_exec(b, args=EXEC)
    assert_data(r, [{"id": 1}], rows_in=2)
