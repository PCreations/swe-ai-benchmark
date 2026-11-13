"""Acceptance tests for checkpoint 5: composable pipeline library (`library` + `compose`)."""

EXEC = ("--execute",)
NOEXEC = ("--execute=false",)


def req(compose, dataset=None, library=None, **extra):
    r = {"compose": compose, "dataset": [] if dataset is None else dataset}
    if library is not None:
        r["library"] = library
    r.update(extra)
    return r


def execute(run, compose, dataset, library=None, **extra):
    return run(req(compose, dataset, library, **extra), args=EXEC)


def assert_data(r, data, rows_in=None):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "data", "metrics"}, r.json
    assert r.json["status"] == "ok"
    assert r.json["data"] == data
    assert r.json["metrics"]["rows_out"] == len(data)
    if rows_in is not None:
        assert r.json["metrics"]["rows_in"] == rows_in
    return r.json


def assert_normalized(r, steps):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json == {"status": "ok", "normalized": {"steps": steps}}, r.json


def assert_error(r, code=None, path=None, path_prefix=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "error_code", "message", "path"}, r.json
    assert r.json["status"] == "error"
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:")
    if code is not None:
        assert r.json["error_code"] == code, r.json
    if path is not None:
        assert r.json["path"] == path, r.json
    if path_prefix is not None:
        assert r.json["path"].startswith(path_prefix), r.json
    return r.json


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


# ---------- spec examples ----------

def test_example1_library_composition_with_params(run):
    library = lib(stats={
        "Normalize": d({"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}),
        "KeepZ": d({"op": "select", "columns": ["id", "z"]}),
    })
    r = execute(run, [ref("stats:Normalize", {"mu": 10, "s": 5}), ref("stats:KeepZ")],
                [{"id": 1, "x": 15}, {"id": 2, "x": 5}], library)
    j = assert_data(r, [{"id": 1, "z": 1}, {"id": 2, "z": -1}])
    assert j["metrics"] == {"rows_in": 2, "rows_out": 2}


def test_example2_inline_and_library_ref(run):
    library = lib(tags={"Label": d({"op": "map", "as": "tag", "expr": "params.label"})})
    r = execute(run, [
        inline({"op": "map", "as": "y", "expr": "x * 2"}),
        ref("tags:Label", {"label": "A"}),
    ], [{"id": 1, "x": 3}], library)
    j = assert_data(r, [{"id": 1, "x": 3, "y": 6, "tag": "A"}])
    assert j["metrics"] == {"rows_in": 1, "rows_out": 1}
    # key order of output row preserved
    row_keys = [k for k, _ in dict(r.pairs)["data"][0]]
    assert row_keys == ["id", "x", "y", "tag"]


def test_example3_unknown_namespace(run):
    r = execute(run, [ref("metrics:Normalize")], [{"id": 1, "x": 0}], {"stats": {"defs": {}}})
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_example4_normalize_mode(run):
    library = lib(ops={"AddX": d({"op": "map", "as": "x", "expr": "1"})})
    r = run(req([ref("ops:AddX"), inline({"op": "Select", "columns": ["x"]})], [], library),
            args=NOEXEC)
    assert_normalized(r, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ])


def test_example4_normalize_mode_default_no_flag(run):
    library = lib(ops={"AddX": d({"op": "map", "as": "x", "expr": "1"})})
    r = run(req([ref("ops:AddX"), inline({"op": "Select", "columns": ["x"]})], [], library))
    assert_normalized(r, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ])


# ---------- normalization ----------

def test_normalize_keeps_params_expressions(run):
    library = lib(tags={"Label": d({"op": "map", "as": "tag", "expr": "params.label"})})
    r = run(req([ref("tags:Label", {"label": "A"})], [{"id": 1}], library), args=NOEXEC)
    assert_normalized(r, [{"op": "map", "as": "tag", "expr": "params.label"}])


def test_normalize_canonicalizes_library_steps(run):
    library = lib(ns={"Def": d(
        {"op": " MAP ", "as": " total ", "expr": " qty * price "},
        {"op": "Limit", "n": 3},
    )})
    r = run(req([ref("ns:Def")], [], library), args=NOEXEC)
    assert_normalized(r, [
        {"op": "map", "as": "total", "expr": "qty * price"},
        {"op": "limit", "n": 3},
    ])


def test_normalize_flattens_in_compose_order(run):
    library = lib(a={"One": d({"op": "limit", "n": 1})},
                  b={"Two": d({"op": "select", "columns": ["id"]})})
    r = run(req([
        ref("b:Two"),
        inline({"op": "filter", "where": "true"}, {"op": "limit", "n": 5}),
        ref("a:One"),
        ref("b:Two"),
    ], [], library), args=NOEXEC)
    assert_normalized(r, [
        {"op": "select", "columns": ["id"]},
        {"op": "filter", "where": "true"},
        {"op": "limit", "n": 5},
        {"op": "limit", "n": 1},
        {"op": "select", "columns": ["id"]},
    ])


def test_normalize_output_key_order(run):
    library = lib(ns={"M": d({"expr": "a + b", "as": "c", "op": "map"})})
    r = run(req([ref("ns:M")], [], library), args=NOEXEC)
    assert r.returncode == 0, (r.stdout, r.stderr)
    steps = dict(r.pairs)["normalized"][0][1]
    assert [k for k, _ in steps[0]] == ["op", "as", "expr"]


# ---------- execution semantics ----------

def test_only_inline_fragments_without_library(run):
    r = execute(run, [
        inline({"op": "map", "as": "y", "expr": "x + 1"}),
        inline({"op": "filter", "where": "y > 2"}),
    ], [{"x": 1}, {"x": 2}, {"x": 3}])
    assert_data(r, [{"x": 2, "y": 3}, {"x": 3, "y": 4}], rows_in=3)


def test_same_ref_multiple_times_different_params(run):
    library = lib(m={"Add": d({"op": "map", "as": "x", "expr": "x + params.n"})})
    r = execute(run, [ref("m:Add", {"n": 1}), ref("m:Add", {"n": 10})], [{"x": 0}], library)
    assert_data(r, [{"x": 11}])


def test_missing_param_is_null(run):
    library = lib(m={"P": d({"op": "map", "as": "v", "expr": "params.missing"})})
    r = execute(run, [ref("m:P", {"other": 1})], [{"id": 1}], library)
    assert_data(r, [{"id": 1, "v": None}])


def test_missing_params_defaults_to_empty(run):
    library = lib(m={"P": d({"op": "map", "as": "v", "expr": "params.k"})})
    r = execute(run, [ref("m:P")], [{"id": 1}], library)
    assert_data(r, [{"id": 1, "v": None}])


def test_params_do_not_leak_between_refs(run):
    library = lib(m={
        "Set": d({"op": "map", "as": "a", "expr": "params.v"}),
        "Read": d({"op": "map", "as": "b", "expr": "params.v"}),
    })
    r = execute(run, [ref("m:Set", {"v": 5}), ref("m:Read")], [{"id": 1}], library)
    assert_data(r, [{"id": 1, "a": 5, "b": None}])


def test_params_in_filter_and_various_types(run):
    library = lib(m={
        "Min": d({"op": "filter", "where": "price >= params.min"}),
        "Tag": d(
            {"op": "map", "as": "s", "expr": "params.s + \"!\""},
            {"op": "map", "as": "b", "expr": "!params.b"},
        ),
    })
    r = execute(run, [ref("m:Min", {"min": 20}), ref("m:Tag", {"s": "hi", "b": True})],
                [{"price": 10}, {"price": 20}, {"price": 30}], library)
    assert_data(r, [
        {"price": 20, "s": "hi!", "b": False},
        {"price": 30, "s": "hi!", "b": False},
    ], rows_in=3)


def test_multiple_namespaces_same_def_name(run):
    library = lib(a={"T": d({"op": "map", "as": "t", "expr": "\"from_a\""})},
                  b={"T": d({"op": "map", "as": "t", "expr": "\"from_b\""})})
    r = execute(run, [ref("b:T")], [{"id": 1}], library)
    assert_data(r, [{"id": 1, "t": "from_b"}])
    r = execute(run, [ref("a:T")], [{"id": 1}], library)
    assert_data(r, [{"id": 1, "t": "from_a"}])


def test_multi_step_def_with_rename_and_limit(run):
    library = lib(ns={"Prep": d(
        {"op": "rename", "mapping": {"x": "val"}},
        {"op": "limit", "n": 2},
    )})
    r = execute(run, [ref("ns:Prep")], [{"x": 1}, {"x": 2}, {"x": 3}], library)
    assert_data(r, [{"val": 1}, {"val": 2}], rows_in=3)


def test_branch_inside_library_def_with_params(run):
    library = lib(r={"Route": d({"op": "branch", "branches": [
        {"id": "a", "when": "v < params.cut", "steps": [{"op": "map", "as": "k", "expr": '"lo"'}]},
        {"id": "otherwise", "when": "otherwise",
         "steps": [{"op": "map", "as": "k", "expr": '"hi"'}]},
    ]})})
    r = execute(run, [ref("r:Route", {"cut": 5})], [{"v": 7}, {"v": 2}], library)
    assert_data(r, [{"v": 2, "k": "lo"}, {"v": 7, "k": "hi"}])


def test_empty_def_steps_is_identity(run):
    library = lib(ns={"Nop": d()})
    r = execute(run, [ref("ns:Nop"), inline()], [{"id": 1}, {"id": 2}], library)
    assert_data(r, [{"id": 1}, {"id": 2}])


def test_unused_library_definitions_allowed(run):
    library = lib(ns={
        "Unused": d({"op": "limit", "n": 0}),
        "Used": d({"op": "map", "as": "k", "expr": "id * 2"}),
    }, other={"X": d({"op": "limit", "n": 0})})
    r = execute(run, [ref("ns:Used")], [{"id": 1}, {"id": 2}], library)
    assert_data(r, [{"id": 1, "k": 2}, {"id": 2, "k": 4}])


def test_compose_without_pipeline_key(run):
    library = lib(ns={"L": d({"op": "limit", "n": 1})})
    payload = req([ref("ns:L")], [{"id": 1}, {"id": 2}], library)
    assert "pipeline" not in payload
    r = run(payload, args=EXEC)
    assert_data(r, [{"id": 1}], rows_in=2)


def test_empty_dataset(run):
    library = lib(ns={"M": d({"op": "map", "as": "y", "expr": "x + 1"})})
    r = execute(run, [ref("ns:M")], [], library)
    j = assert_data(r, [])
    assert j["metrics"] == {"rows_in": 0, "rows_out": 0}


def test_existing_pipeline_mode_still_works_with_library_present(run):
    library = lib(ns={"L": d({"op": "limit", "n": 0})})
    r = run({"pipeline": {"steps": [{"op": "limit", "n": 1}]},
             "dataset": [{"id": 1}, {"id": 2}], "library": library}, args=EXEC)
    assert_data(r, [{"id": 1}], rows_in=2)


# ---------- errors ----------

def test_unknown_lib_ref(run):
    library = lib(stats={"Normalize": d()})
    r = execute(run, [ref("stats:Missing")], [{"id": 1}], library)
    assert_error(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_unknown_lib_ref_path_index(run):
    library = lib(stats={"Normalize": d()})
    r = execute(run, [ref("stats:Normalize"), inline({"op": "limit", "n": 1}),
                      ref("stats:Nope")], [{"id": 1}], library)
    assert_error(r, "UNKNOWN_LIB_REF", "compose[2].ref")


def test_unknown_namespace_path_index(run):
    library = lib(stats={"Normalize": d()})
    r = execute(run, [ref("stats:Normalize"), ref("other:Normalize")], [{"id": 1}], library)
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[1].ref")


def test_unknown_namespace_without_library_key(run):
    r = execute(run, [ref("stats:Normalize")], [{"id": 1}])
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_namespace_case_sensitive(run):
    library = lib(stats={"Normalize": d()})
    r = execute(run, [ref("Stats:Normalize")], [{"id": 1}], library)
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_def_name_case_sensitive(run):
    library = lib(stats={"Normalize": d()})
    r = execute(run, [ref("stats:normalize")], [{"id": 1}], library)
    assert_error(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_unknown_namespace_in_normalize_mode(run):
    r = run(req([ref("nope:X")], [], lib(stats={})), args=NOEXEC)
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_unknown_lib_ref_in_normalize_mode(run):
    r = run(req([ref("stats:X")], [], lib(stats={"Y": d()})), args=NOEXEC)
    assert_error(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_compose_and_pipeline_steps_mutually_exclusive(run):
    library = lib(ns={"L": d({"op": "limit", "n": 1})})
    payload = req([ref("ns:L")], [{"id": 1}], library)
    payload["pipeline"] = {"steps": [{"op": "limit", "n": 1}]}
    r = run(payload, args=EXEC)
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_compose_and_pipeline_steps_mutually_exclusive_normalize(run):
    payload = req([inline({"op": "limit", "n": 1})], [])
    payload["pipeline"] = {"steps": []}
    r = run(payload, args=NOEXEC)
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_params_not_object_rejected(run):
    library = lib(ns={"A": d()})
    r = execute(run, [{"ref": "ns:A", "params": [1, 2]}], [{"id": 1}], library)
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="compose[0].params")


def test_params_string_rejected(run):
    library = lib(ns={"A": d()})
    r = execute(run, [{"ref": "ns:A", "params": "x"}], [{"id": 1}], library)
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="compose[0].params")


def test_ref_without_colon_rejected(run):
    library = lib(ns={"A": d()})
    r = execute(run, [ref("nsA")], [{"id": 1}], library)
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="compose[0]")


def test_ref_with_two_colons_rejected(run):
    library = lib(ns={"A": d()})
    r = execute(run, [ref("ns:A:B")], [{"id": 1}], library)
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="compose[0]")


def test_ref_not_string_rejected(run):
    library = lib(ns={"A": d()})
    r = execute(run, [{"ref": 5}], [{"id": 1}], library)
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="compose[0]")


def test_compose_not_array_rejected(run):
    r = run({"compose": {"ref": "ns:A"}, "dataset": [], "library": lib(ns={"A": d()})},
            args=EXEC)
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="compose")


def test_compose_item_not_object_rejected(run):
    r = execute(run, ["ns:A"], [], lib(ns={"A": d()}))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="compose[0]")


def test_inline_steps_not_array_rejected(run):
    r = execute(run, [{"steps": {"op": "limit", "n": 1}}], [])
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path_prefix="compose[0]")


def test_unknown_op_in_inline_fragment(run):
    r = execute(run, [inline({"op": "limit", "n": 1}, {"op": "explode"})], [{"id": 1}])
    assert_error(r, "UNKNOWN_OP")


def test_unknown_op_in_library_def(run):
    library = lib(ns={"M": d({"op": "explode"})})
    r = execute(run, [ref("ns:M")], [{"id": 1}], library)
    assert_error(r, "UNKNOWN_OP")


def test_bad_expr_in_library_def(run):
    library = lib(ns={"M": d({"op": "map", "as": "z", "expr": "a + * b"})})
    r = execute(run, [ref("ns:M")], [{"a": 1}], library)
    assert_error(r, "BAD_EXPR")


def test_missing_column_in_library_def(run):
    library = lib(ns={"K": d({"op": "select", "columns": ["id", "nope"]})})
    r = execute(run, [ref("ns:K")], [{"id": 1}], library)
    assert_error(r, "MISSING_COLUMN")


def test_missing_column_in_inline_fragment(run):
    r = execute(run, [inline({"op": "select", "columns": ["nope"]})], [{"id": 1}])
    assert_error(r, "MISSING_COLUMN")


def test_dataset_still_required(run):
    r = run({"compose": [inline({"op": "limit", "n": 1})]}, args=EXEC)
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "dataset")
