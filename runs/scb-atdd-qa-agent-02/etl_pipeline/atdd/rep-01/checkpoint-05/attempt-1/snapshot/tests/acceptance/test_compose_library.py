"""Checkpoint 5: composable pipeline library (top-level library + compose)."""
import pytest


def lib(**namespaces):
    """lib(ns={"Name": [steps], ...}) -> library object."""
    return {
        ns: {"defs": {name: {"steps": steps} for name, steps in defs.items()}}
        for ns, defs in namespaces.items()
    }


def ref(r, params=None):
    entry = {"ref": r}
    if params is not None:
        entry["params"] = params
    return entry


def inline(*steps):
    return {"steps": list(steps)}


def req(compose, dataset, library=None, **extra):
    body = {"compose": compose, "dataset": dataset}
    if library is not None:
        body["library"] = library
    body.update(extra)
    return body


def assert_data(r, data, rows_in=None):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "data", "metrics"}, r.json
    assert r.json["status"] == "ok"
    assert r.json["data"] == data
    if rows_in is not None:
        assert r.json["metrics"] == {"rows_in": rows_in, "rows_out": len(data)}


def assert_normalized(r, steps):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json == {"status": "ok", "normalized": {"steps": steps}}, r.json


def assert_err(r, code, path=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "error"
    assert r.json["error_code"] == code, r.json
    assert isinstance(r.json.get("message"), str)
    assert r.json["message"].startswith("ETL_ERROR:")
    assert isinstance(r.json["path"], str)
    if path is not None:
        assert r.json["path"] == path, r.json


# ---------- spec examples ----------

EX1 = req(
    [ref("stats:Normalize", {"mu": 10, "s": 5}), ref("stats:KeepZ")],
    [{"id": 1, "x": 15}, {"id": 2, "x": 5}],
    library=lib(stats={
        "Normalize": [{"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}],
        "KeepZ": [{"op": "select", "columns": ["id", "z"]}],
    }),
)


def test_example1_basic_composition_with_params(run_exec):
    r = run_exec(EX1)
    assert_data(r, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], rows_in=2)


def test_example1_key_order_preserved(run_exec):
    r = run_exec(EX1)
    assert r.returncode == 0, (r.stdout, r.stderr)
    data = dict(r.pairs)["data"]
    assert [[k for k, _ in row] for row in data] == [["id", "z"], ["id", "z"]]


def test_example2_inline_then_library_ref(run_exec):
    r = run_exec(req(
        [inline({"op": "map", "as": "y", "expr": "x * 2"}),
         ref("tags:Label", {"label": "A"})],
        [{"id": 1, "x": 3}],
        library=lib(tags={"Label": [{"op": "map", "as": "tag", "expr": "params.label"}]}),
    ))
    assert_data(r, [{"id": 1, "x": 3, "y": 6, "tag": "A"}], rows_in=1)
    assert [k for k, _ in dict(r.pairs)["data"][0]] == ["id", "x", "y", "tag"]


def test_example3_unknown_namespace(run_exec):
    r = run_exec(req([ref("metrics:Normalize")], [{"id": 1, "x": 0}],
                     library={"stats": {"defs": {}}}))
    assert_err(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_example3_unknown_namespace_parse_mode(run):
    r = run(req([ref("metrics:Normalize")], [{"id": 1, "x": 0}],
                library={"stats": {"defs": {}}}))
    assert_err(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


EX4 = req(
    [ref("ops:AddX"), inline({"op": "Select", "columns": ["x"]})],
    [],
    library=lib(ops={"AddX": [{"op": "map", "as": "x", "expr": "1"}]}),
)


def test_example4_normalize_mode(run):
    r = run(EX4)
    assert_normalized(r, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ])


def test_example4_normalize_mode_explicit_false(run):
    r = run(EX4, ["--execute=false"])
    assert_normalized(r, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ])


def test_example4_executed(run_exec):
    r = run_exec(EX4)
    assert_data(r, [], rows_in=0)


# ---------- reference resolution ----------

def test_unknown_lib_ref(run_exec):
    r = run_exec(req([ref("stats:Missing")], [{"id": 1}],
                     library=lib(stats={"Other": []})))
    assert_err(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_unknown_lib_ref_parse_mode(run):
    r = run(req([ref("stats:Missing")], [{"id": 1}],
                library=lib(stats={"Other": []})))
    assert_err(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_unknown_lib_ref_at_later_entry(run_exec):
    r = run_exec(req(
        [inline({"op": "limit", "n": 5}), ref("a:One"), ref("a:Two")],
        [{"id": 1}],
        library=lib(a={"One": []}),
    ))
    assert_err(r, "UNKNOWN_LIB_REF", "compose[2].ref")


def test_unknown_namespace_at_later_entry(run_exec):
    r = run_exec(req(
        [ref("a:One"), ref("b:One")], [{"id": 1}],
        library=lib(a={"One": []}),
    ))
    assert_err(r, "UNKNOWN_NAMESPACE", "compose[1].ref")


def test_missing_library_unknown_namespace(run_exec):
    r = run_exec(req([ref("stats:Normalize")], [{"id": 1}]))
    assert_err(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_namespace_case_sensitive(run_exec):
    r = run_exec(req([ref("Stats:Keep")], [{"id": 1}],
                     library=lib(stats={"Keep": []})))
    assert_err(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_def_name_case_sensitive(run_exec):
    r = run_exec(req([ref("stats:keep")], [{"id": 1}],
                     library=lib(stats={"Keep": []})))
    assert_err(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_case_distinct_definitions(run_exec):
    r = run_exec(req(
        [ref("t:tag"), ref("t:Tag"), ref("T:tag")], [{"id": 1}],
        library=lib(
            t={"tag": [{"op": "map", "as": "a", "expr": "1"}],
               "Tag": [{"op": "map", "as": "b", "expr": "2"}]},
            T={"tag": [{"op": "map", "as": "c", "expr": "3"}]},
        ),
    ))
    assert_data(r, [{"id": 1, "a": 1, "b": 2, "c": 3}], rows_in=1)


def test_multiple_namespaces(run_exec):
    r = run_exec(req(
        [ref("clean:Pos"), ref("shape:Id")],
        [{"id": 1, "x": 5}, {"id": 2, "x": -1}, {"id": 3, "x": 2}],
        library=lib(
            clean={"Pos": [{"op": "filter", "where": "x > 0"}]},
            shape={"Id": [{"op": "select", "columns": ["id"]}]},
        ),
    ))
    assert_data(r, [{"id": 1}, {"id": 3}], rows_in=3)


# ---------- params ----------

def test_missing_params_defaults_to_empty(run_exec):
    r = run_exec(req(
        [ref("p:Get")], [{"id": 1}],
        library=lib(p={"Get": [{"op": "map", "as": "v", "expr": "params.k"}]}),
    ))
    assert_data(r, [{"id": 1, "v": None}], rows_in=1)


def test_missing_param_key_yields_null(run_exec):
    r = run_exec(req(
        [ref("p:Get", {"other": 3})], [{"id": 1}],
        library=lib(p={"Get": [{"op": "map", "as": "v", "expr": "params.k"}]}),
    ))
    assert_data(r, [{"id": 1, "v": None}], rows_in=1)


def test_same_ref_with_different_params(run_exec):
    r = run_exec(req(
        [ref("p:Set", {"v": 1}), inline({"op": "rename", "mapping": {"out": "first"}}),
         ref("p:Set", {"v": "two"})],
        [{"id": 1}],
        library=lib(p={"Set": [{"op": "map", "as": "out", "expr": "params.v"}]}),
    ))
    assert_data(r, [{"id": 1, "first": 1, "out": "two"}], rows_in=1)


def test_params_in_filter(run_exec):
    r = run_exec(req(
        [ref("f:Min", {"min": 3})],
        [{"id": 1, "x": 1}, {"id": 2, "x": 3}, {"id": 3, "x": 7}],
        library=lib(f={"Min": [{"op": "filter", "where": "x >= params.min"}]}),
    ))
    assert_data(r, [{"id": 2, "x": 3}, {"id": 3, "x": 7}], rows_in=3)


def test_params_not_visible_in_inline_steps(run_exec):
    r = run_exec(req(
        [ref("p:Noop", {"k": 5}), inline({"op": "map", "as": "v", "expr": "params.k"})],
        [{"id": 1}],
        library=lib(p={"Noop": []}),
    ))
    assert_data(r, [{"id": 1, "v": None}], rows_in=1)


def test_params_not_leaking_between_refs(run_exec):
    r = run_exec(req(
        [ref("p:Noop", {"k": 5}), ref("p:Get")],
        [{"id": 1}],
        library=lib(p={"Noop": [], "Get": [{"op": "map", "as": "v", "expr": "params.k"}]}),
    ))
    assert_data(r, [{"id": 1, "v": None}], rows_in=1)


def test_params_in_branch_inside_library_def(run_exec):
    r = run_exec(req(
        [ref("b:Split", {"t": 10, "hi": "H", "lo": "L"})],
        [{"id": 1, "x": 20}, {"id": 2, "x": 5}],
        library=lib(b={"Split": [{
            "op": "branch",
            "branches": [
                {"when": "x > params.t",
                 "steps": [{"op": "map", "as": "c", "expr": "params.hi"}]},
                {"when": "otherwise",
                 "steps": [{"op": "map", "as": "c", "expr": "params.lo"}]},
            ],
        }]}),
    ))
    assert_data(r, [{"id": 1, "x": 20, "c": "H"}, {"id": 2, "x": 5, "c": "L"}], rows_in=2)


@pytest.mark.parametrize("bad", [[1, 2], "x", 3, True])
def test_params_not_object(run_exec, bad):
    r = run_exec(req([ref("p:Noop", bad)], [{"id": 1}], library=lib(p={"Noop": []})))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "compose[0].params")


def test_params_not_object_parse_mode(run):
    r = run(req([ref("p:Noop", [1])], [{"id": 1}], library=lib(p={"Noop": []})))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "compose[0].params")


# ---------- normalize mode ----------

def test_normalize_keeps_params_expressions(run):
    r = run(req(
        [ref("stats:Normalize", {"mu": 10, "s": 5}), ref("stats:KeepZ")],
        [{"id": 1, "x": 15}],
        library=lib(stats={
            "Normalize": [{"op": "MAP", "as": "z", "expr": "  (x - params.mu) / params.s "}],
            "KeepZ": [{"op": "select", "columns": ["id", "z"]}],
        }),
    ))
    assert_normalized(r, [
        {"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"},
        {"op": "select", "columns": ["id", "z"]},
    ])


def test_normalize_flattens_in_order(run):
    r = run(req(
        [inline({"op": "filter", "where": "x > 0"}, {"op": "limit", "n": 2}),
         ref("a:Two"),
         inline(),
         ref("a:Two")],
        [],
        library=lib(a={"Two": [{"op": "map", "as": "y", "expr": "x"},
                               {"op": "rename", "mapping": {"y": "w"}}]}),
    ))
    two = [{"op": "map", "as": "y", "expr": "x"},
           {"op": "rename", "mapping": {"y": "w"}}]
    assert_normalized(r, [
        {"op": "filter", "where": "x > 0"},
        {"op": "limit", "n": 2},
        *two,
        *two,
    ])


def test_normalize_empty_compose(run):
    r = run(req([], [{"id": 1}]))
    assert_normalized(r, [])


def test_execute_empty_compose_passthrough(run_exec):
    r = run_exec(req([], [{"id": 1}, {"id": 2}]))
    assert_data(r, [{"id": 1}, {"id": 2}], rows_in=2)


def test_unused_library_defs_not_emitted(run):
    r = run(req(
        [inline({"op": "limit", "n": 1})], [],
        library=lib(a={"Unused": [{"op": "map", "as": "q", "expr": "1"}]}),
    ))
    assert_normalized(r, [{"op": "limit", "n": 1}])


def test_library_def_with_empty_steps(run_exec):
    r = run_exec(req([ref("a:Empty")], [{"id": 1}], library=lib(a={"Empty": []})))
    assert_data(r, [{"id": 1}], rows_in=1)


# ---------- execution of mixed pipelines ----------

def test_inline_and_refs_execute(run_exec):
    r = run_exec(req(
        [inline({"op": "filter", "where": "x > 0"}),
         ref("a:Scale", {"f": 3}),
         inline({"op": "select", "columns": ["id", "s"]}, {"op": "limit", "n": 1})],
        [{"id": 1, "x": 0}, {"id": 2, "x": 2}, {"id": 3, "x": 4}],
        library=lib(a={"Scale": [{"op": "map", "as": "s", "expr": "x * params.f"}]}),
    ))
    assert_data(r, [{"id": 2, "s": 6}], rows_in=3)


def test_unknown_top_level_keys_ignored(run_exec):
    r = run_exec(req([ref("a:One")], [{"id": 1}],
                     library=lib(a={"One": [{"op": "map", "as": "k", "expr": "7"}]}),
                     extra={"anything": True}))
    assert_data(r, [{"id": 1, "k": 7}], rows_in=1)


# ---------- validation ----------

def test_compose_and_pipeline_mutually_exclusive(run_exec):
    body = req([inline({"op": "limit", "n": 1})], [{"id": 1}])
    body["pipeline"] = {"steps": []}
    r = run_exec(body)
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


def test_compose_and_pipeline_mutually_exclusive_parse_mode(run):
    body = req([], [{"id": 1}])
    body["pipeline"] = {"steps": [{"op": "limit", "n": 1}]}
    r = run(body)
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


def test_pipeline_without_compose_still_works(run_exec):
    r = run_exec({
        "pipeline": {"steps": [{"op": "map", "as": "y", "expr": "x + 1"}]},
        "dataset": [{"x": 1}],
        "library": lib(a={"One": []}),
    })
    assert_data(r, [{"x": 1, "y": 2}], rows_in=1)


@pytest.mark.parametrize("bad", [{}, "a:B", 1, None])
def test_compose_not_array(run_exec, bad):
    r = run_exec({"compose": bad, "dataset": [{"id": 1}]})
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


@pytest.mark.parametrize("bad", [1, "a:B", [], None])
def test_compose_entry_not_object(run_exec, bad):
    r = run_exec(req([bad], [{"id": 1}], library=lib(a={"B": []})))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "compose[0]")


@pytest.mark.parametrize("bad", ["nocolon", "a:b:c", ":B", "a:", "", "a::B"])
def test_malformed_ref(run_exec, bad):
    r = run_exec(req([ref(bad)], [{"id": 1}],
                     library=lib(a={"B": [], "b:c": []})))
    assert r.json is not None, r.stdout
    assert r.json["status"] == "error"
    assert r.returncode == 1


@pytest.mark.parametrize("bad", [1, None, ["a:B"], {"ns": "a"}])
def test_ref_not_string(run_exec, bad):
    r = run_exec(req([{"ref": bad}], [{"id": 1}], library=lib(a={"B": []})))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "compose[0].ref")


@pytest.mark.parametrize("bad", [{}, "x", 1])
def test_inline_steps_not_array(run_exec, bad):
    r = run_exec(req([{"steps": bad}], [{"id": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "compose[0].steps")


def test_inline_step_error_reported(run_exec):
    r = run_exec(req([inline({"op": "limit", "n": -1})], [{"id": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("compose[0]"), r.json


def test_inline_unknown_op(run):
    r = run(req([inline({"op": "limit", "n": 1}), inline({"op": "explode"})], [{"id": 1}]))
    assert_err(r, "UNKNOWN_OP")


def test_library_def_unknown_op(run_exec):
    r = run_exec(req([ref("a:Bad")], [{"id": 1}],
                     library=lib(a={"Bad": [{"op": "explode"}]})))
    assert_err(r, "UNKNOWN_OP")


def test_library_def_bad_expression(run):
    r = run(req([ref("a:Bad")], [{"id": 1}],
                library=lib(a={"Bad": [{"op": "map", "as": "y", "expr": "(x +"}]})))
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json["status"] == "error"


def test_library_not_object(run_exec):
    r = run_exec(req([inline()], [{"id": 1}], library=[1]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


def test_execution_error_inside_library_def(run_exec):
    r = run_exec(req([ref("a:Pick")], [{"id": 1}],
                     library=lib(a={"Pick": [{"op": "select", "columns": ["nope"]}]})))
    assert_err(r, "MISSING_COLUMN")


def test_missing_dataset_with_compose(run_exec):
    r = run_exec({"compose": [], "library": {}})
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "dataset")


def test_execution_error_path_points_into_library_def(run_exec):
    r = run_exec(req([inline(), ref("a:Pick")], [{"id": 1}],
                     library=lib(a={"Pick": [{"op": "limit", "n": 5},
                                             {"op": "select", "columns": ["nope"]}]})))
    assert_err(r, "MISSING_COLUMN", "library.a.defs.Pick.steps[1].columns[0]")


def test_execution_error_path_points_into_inline_steps(run_exec):
    r = run_exec(req([ref("a:Noop"), inline({"op": "rename", "mapping": {"q": "w"}})],
                     [{"id": 1}], library=lib(a={"Noop": []})))
    assert_err(r, "MISSING_COLUMN", "compose[1].steps[0].mapping.q")


def test_normalize_mode_rename_missing_column_in_compose(run):
    r = run(req([inline({"op": "rename", "mapping": {"q": "w"}})], [{"id": 1}]))
    assert_err(r, "MISSING_COLUMN", "compose[0].steps[0].mapping.q")


def test_ref_and_steps_together_rejected(run_exec):
    r = run_exec(req([{"ref": "a:Noop", "steps": []}], [{"id": 1}],
                     library=lib(a={"Noop": []})))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "compose[0]")


def test_entry_without_ref_or_steps_rejected(run_exec):
    r = run_exec(req([{"params": {}}], [{"id": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "compose[0]")
