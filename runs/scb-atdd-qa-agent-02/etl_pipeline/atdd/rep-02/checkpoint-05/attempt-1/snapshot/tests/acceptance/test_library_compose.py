"""Checkpoint 5: composable pipeline library (top-level `library` + `compose`)."""
import pytest

SCHEMA = "SCHEMA_VALIDATION_FAILED"


def lib(**namespaces):
    """lib(stats={"Normalize": [steps...]}) -> library object."""
    return {
        ns: {"defs": {name: {"steps": steps} for name, steps in defs.items()}}
        for ns, defs in namespaces.items()
    }


def ref(r, params="absent"):
    item = {"ref": r}
    if params != "absent":
        item["params"] = params
    return item


def inline(*steps):
    return {"steps": list(steps)}


def req(compose, dataset, library=None, **extra):
    r = {"compose": compose, "dataset": dataset}
    if library is not None:
        r["library"] = library
    r.update(extra)
    return r


def assert_data(r, data, rows_in):
    assert r.returncode == 0, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "ok", r.stdout
    assert r.json.get("data") == data, r.stdout
    assert r.json.get("metrics") == {"rows_in": rows_in, "rows_out": len(data)}, r.stdout


def assert_normalized(r, steps):
    assert r.returncode == 0, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "ok", r.stdout
    assert r.json.get("normalized") == {"steps": steps}, r.stdout


def assert_error(r, code, path=None):
    assert r.returncode != 0, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "error", r.stdout
    assert r.json.get("error_code") == code, r.stdout
    assert isinstance(r.json.get("message"), str), r.stdout
    assert r.json["message"].startswith("ETL_ERROR:"), r.stdout
    if path is not None:
        assert r.json.get("path") == path, r.stdout


@pytest.fixture
def normalize(run):
    def _n(payload):
        return run(payload, args=("--execute=false",))
    return _n


# ---------- spec examples ----------

EXAMPLE1 = {
    "library": {
        "stats": {"defs": {
            "Normalize": {"steps": [
                {"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}
            ]},
            "KeepZ": {"steps": [{"op": "select", "columns": ["id", "z"]}]},
        }}
    },
    "compose": [
        {"ref": "stats:Normalize", "params": {"mu": 10, "s": 5}},
        {"ref": "stats:KeepZ"},
    ],
    "dataset": [{"id": 1, "x": 15}, {"id": 2, "x": 5}],
}


def test_example1_basic_composition_with_params(execute):
    r = execute(EXAMPLE1)
    assert_data(r, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], rows_in=2)


def test_example1_with_execute_true_flag(run):
    r = run(EXAMPLE1, args=("--execute=true",))
    assert_data(r, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], rows_in=2)


def test_example2_inline_then_library_ref(execute):
    r = execute({
        "library": {"tags": {"defs": {
            "Label": {"steps": [{"op": "map", "as": "tag", "expr": "params.label"}]}
        }}},
        "compose": [
            {"steps": [{"op": "map", "as": "y", "expr": "x * 2"}]},
            {"ref": "tags:Label", "params": {"label": "A"}},
        ],
        "dataset": [{"id": 1, "x": 3}],
    })
    assert_data(r, [{"id": 1, "x": 3, "y": 6, "tag": "A"}], rows_in=1)


def test_example3_unknown_namespace(execute):
    r = execute({
        "library": {"stats": {"defs": {}}},
        "compose": [{"ref": "metrics:Normalize"}],
        "dataset": [{"id": 1, "x": 0}],
    })
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_example4_normalize_mode(normalize):
    r = normalize({
        "library": {"ops": {"defs": {
            "AddX": {"steps": [{"op": "map", "as": "x", "expr": "1"}]}
        }}},
        "compose": [
            {"ref": "ops:AddX"},
            {"steps": [{"op": "Select", "columns": ["x"]}]},
        ],
        "dataset": [],
    })
    assert_normalized(r, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ])


def test_example4_normalize_mode_without_flag(run):
    r = run({
        "library": {"ops": {"defs": {
            "AddX": {"steps": [{"op": "map", "as": "x", "expr": "1"}]}
        }}},
        "compose": [
            {"ref": "ops:AddX"},
            {"steps": [{"op": "Select", "columns": ["x"]}]},
        ],
        "dataset": [],
    })
    assert_normalized(r, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ])


# ---------- execution semantics ----------

def test_inline_only_compose(execute):
    r = execute(req(
        [inline({"op": "filter", "where": "x > 1"}), inline({"op": "select", "columns": ["id"]})],
        [{"id": 1, "x": 1}, {"id": 2, "x": 2}],
    ))
    assert_data(r, [{"id": 2}], rows_in=2)


def test_missing_param_yields_null(execute):
    r = execute(req(
        [ref("ns:Get", {"a": 1})],
        [{"id": 1}],
        library=lib(ns={"Get": [{"op": "map", "as": "v", "expr": "params.missing"}]}),
    ))
    assert_data(r, [{"id": 1, "v": None}], rows_in=1)


def test_absent_params_defaults_to_empty(execute):
    r = execute(req(
        [ref("ns:Get")],
        [{"id": 1}],
        library=lib(ns={"Get": [{"op": "map", "as": "v", "expr": "params.k"}]}),
    ))
    assert_data(r, [{"id": 1, "v": None}], rows_in=1)


def test_empty_params_object(execute):
    r = execute(req(
        [ref("ns:Keep", {})],
        [{"id": 1, "x": 2}],
        library=lib(ns={"Keep": [{"op": "select", "columns": ["id"]}]}),
    ))
    assert_data(r, [{"id": 1}], rows_in=1)


def test_params_in_filter(execute):
    r = execute(req(
        [ref("f:AtLeast", {"min": 10})],
        [{"id": 1, "v": 5}, {"id": 2, "v": 10}, {"id": 3, "v": 15}],
        library=lib(f={"AtLeast": [{"op": "filter", "where": "v >= params.min"}]}),
    ))
    assert_data(r, [{"id": 2, "v": 10}, {"id": 3, "v": 15}], rows_in=3)


def test_same_ref_twice_with_different_params(execute):
    r = execute(req(
        [ref("m:Add", {"n": 1}), ref("m:Add", {"n": 10})],
        [{"v": 0}, {"v": 5}],
        library=lib(m={"Add": [{"op": "map", "as": "v", "expr": "v + params.n"}]}),
    ))
    assert_data(r, [{"v": 11}, {"v": 16}], rows_in=2)


def test_params_scoped_to_each_reference(execute):
    r = execute(req(
        [ref("m:SetA", {"val": 1}), ref("m:SetB")],
        [{"id": 1}],
        library=lib(m={
            "SetA": [{"op": "map", "as": "a", "expr": "params.val"}],
            "SetB": [{"op": "map", "as": "b", "expr": "params.val"}],
        }),
    ))
    assert_data(r, [{"id": 1, "a": 1, "b": None}], rows_in=1)


def test_multiple_namespaces(execute):
    r = execute(req(
        [ref("a:Step", {"k": "x"}), ref("b:Step", {"k": "y"})],
        [{"id": 1}],
        library=lib(
            a={"Step": [{"op": "map", "as": "from_a", "expr": "params.k"}]},
            b={"Step": [{"op": "map", "as": "from_b", "expr": "params.k"}]},
        ),
    ))
    assert_data(r, [{"id": 1, "from_a": "x", "from_b": "y"}], rows_in=1)


def test_multistep_definition_and_interleaving(execute):
    r = execute(req(
        [
            inline({"op": "filter", "where": "id != 2"}),
            ref("ops:DoubleThenTag", {"k": 2, "t": "done"}),
            inline({"op": "limit", "n": 1}),
        ],
        [{"id": 1, "v": 3}, {"id": 2, "v": 4}, {"id": 3, "v": 5}],
        library=lib(ops={"DoubleThenTag": [
            {"op": "map", "as": "v", "expr": "v * params.k"},
            {"op": "map", "as": "t", "expr": "params.t"},
        ]}),
    ))
    assert_data(r, [{"id": 1, "v": 6, "t": "done"}], rows_in=3)


def test_library_def_with_branch(execute):
    r = execute(req(
        [ref("s:Split", {"cut": 10})],
        [{"id": 1, "v": 20}, {"id": 2, "v": 3}],
        library=lib(s={"Split": [{"op": "branch", "branches": [
            {"when": "v < params.cut", "steps": [{"op": "map", "as": "t", "expr": "\"lo\""}]},
            {"when": "otherwise", "steps": [{"op": "map", "as": "t", "expr": "\"hi\""}]},
        ]}]}),
    ))
    assert_data(r, [{"id": 2, "v": 3, "t": "lo"}, {"id": 1, "v": 20, "t": "hi"}], rows_in=2)


def test_library_def_with_rename_and_limit(execute):
    r = execute(req(
        [ref("s:Tidy")],
        [{"a": 1}, {"a": 2}, {"a": 3}],
        library=lib(s={"Tidy": [
            {"op": "rename", "mapping": {"a": "b"}},
            {"op": "limit", "n": 2},
        ]}),
    ))
    assert_data(r, [{"b": 1}, {"b": 2}], rows_in=3)


def test_empty_library_definition_is_identity(execute):
    r = execute(req([ref("ns:Nothing")], [{"id": 1}], library=lib(ns={"Nothing": []})))
    assert_data(r, [{"id": 1}], rows_in=1)


def test_empty_dataset_execute(execute):
    r = execute(req(
        [ref("ns:Keep")], [],
        library=lib(ns={"Keep": [{"op": "select", "columns": ["id"]}]}),
    ))
    assert_data(r, [], rows_in=0)


def test_unused_library_entries_allowed(execute):
    r = execute(req(
        [inline({"op": "select", "columns": ["id"]})],
        [{"id": 1, "x": 2}],
        library=lib(ns={"Unused": [{"op": "limit", "n": 0}]}, other={}),
    ))
    assert_data(r, [{"id": 1}], rows_in=1)


def test_params_reserved_over_row_field(execute):
    r = execute(req(
        [ref("ns:Get", {"k": 7})],
        [{"id": 1, "params": 5}],
        library=lib(ns={"Get": [{"op": "map", "as": "out", "expr": "params.k"}]}),
    ))
    assert_data(r, [{"id": 1, "params": 5, "out": 7}], rows_in=1)


# ---------- normalization ----------

def test_normalized_keeps_params_expressions(normalize):
    r = normalize(req(
        [ref("stats:Normalize", {"mu": 10, "s": 5})],
        [{"id": 1, "x": 15}],
        library=lib(stats={"Normalize": [
            {"op": "map", "as": "z", "expr": "x - params.mu"},
        ]}),
    ))
    assert_normalized(r, [{"op": "map", "as": "z", "expr": "x - params.mu"}])


def test_normalized_canonicalizes_library_steps(normalize):
    r = normalize(req(
        [ref("ns:Steps"), inline({"op": "LIMIT", "n": 3})],
        [],
        library=lib(ns={"Steps": [
            {"op": "Map", "as": " total ", "expr": " qty * price "},
            {"op": "FILTER", "where": "total > 1"},
        ]}),
    ))
    assert_normalized(r, [
        {"op": "map", "as": "total", "expr": "qty * price"},
        {"op": "filter", "where": "total > 1"},
        {"op": "limit", "n": 3},
    ])


def test_normalized_expands_repeated_refs_in_order(normalize):
    r = normalize(req(
        [ref("ns:A"), inline({"op": "select", "columns": ["x"]}), ref("ns:A")],
        [],
        library=lib(ns={"A": [{"op": "map", "as": "x", "expr": "1"}]}),
    ))
    assert_normalized(r, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
        {"op": "map", "as": "x", "expr": "1"},
    ])


def test_normalized_empty_compose(normalize):
    r = normalize(req([], []))
    assert_normalized(r, [])


# ---------- reference errors ----------

def test_unknown_lib_ref(execute):
    r = execute(req(
        [ref("stats:Missing")], [{"id": 1}],
        library=lib(stats={"Normalize": []}),
    ))
    assert_error(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_unknown_lib_ref_in_normalize_mode(normalize):
    r = normalize(req(
        [ref("stats:Missing")], [{"id": 1}],
        library=lib(stats={"Normalize": []}),
    ))
    assert_error(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_unknown_namespace_in_normalize_mode(normalize):
    r = normalize(req([ref("nope:X")], [], library=lib(stats={"X": []})))
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_unknown_namespace_path_index(execute):
    r = execute(req(
        [inline({"op": "limit", "n": 1}), ref("ns:A"), ref("ghost:A")],
        [{"id": 1}],
        library=lib(ns={"A": []}),
    ))
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[2].ref")


def test_unknown_namespace_without_library(execute):
    r = execute(req([ref("ns:A")], [{"id": 1}]))
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_namespace_is_case_sensitive(execute):
    r = execute(req([ref("Stats:Normalize")], [{"id": 1}], library=lib(stats={"Normalize": []})))
    assert_error(r, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_def_name_is_case_sensitive(execute):
    r = execute(req([ref("stats:normalize")], [{"id": 1}], library=lib(stats={"Normalize": []})))
    assert_error(r, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_unknown_lib_ref_with_empty_dataset(execute):
    r = execute(req([ref("stats:Missing")], [], library=lib(stats={})))
    assert_error(r, "UNKNOWN_LIB_REF", "compose[0].ref")


# ---------- schema errors ----------

def test_compose_and_pipeline_steps_mutually_exclusive(execute):
    r = execute({
        "library": lib(ns={"A": []}),
        "compose": [ref("ns:A")],
        "pipeline": {"steps": [{"op": "limit", "n": 1}]},
        "dataset": [{"id": 1}],
    })
    assert_error(r, SCHEMA)


def test_compose_and_pipeline_steps_mutually_exclusive_normalize(normalize):
    r = normalize({
        "compose": [inline({"op": "limit", "n": 1})],
        "pipeline": {"steps": [{"op": "limit", "n": 1}]},
        "dataset": [],
    })
    assert_error(r, SCHEMA)


@pytest.mark.parametrize("params", [[1, 2], "x", 5, True])
def test_params_not_object_is_schema_error(execute, params):
    r = execute(req([ref("ns:A", params)], [{"id": 1}], library=lib(ns={"A": []})))
    assert_error(r, SCHEMA)
    assert r.json.get("path", "").startswith("compose[0].params"), r.stdout


@pytest.mark.parametrize("bad", ["nocolon", "a:b:c", "a::b"])
def test_malformed_ref_is_error(execute, bad):
    r = execute(req([ref(bad)], [{"id": 1}], library=lib(a={"b": []}, nocolon={})))
    assert r.returncode != 0, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "error", r.stdout


def test_bad_expr_in_inline_fragment(execute):
    r = execute(req([inline({"op": "map", "as": "x", "expr": "1 +"})], [{"id": 1}]))
    assert_error(r, "BAD_EXPR")


def test_bad_expr_in_library_definition(execute):
    r = execute(req(
        [ref("ns:Bad")], [{"id": 1}],
        library=lib(ns={"Bad": [{"op": "map", "as": "x", "expr": "1 +"}]}),
    ))
    assert_error(r, "BAD_EXPR")


def test_unknown_op_in_library_definition(execute):
    r = execute(req([ref("ns:Bad")], [{"id": 1}], library=lib(ns={"Bad": [{"op": "explode"}]})))
    assert_error(r, "UNKNOWN_OP")


def test_unknown_op_in_inline_fragment(execute):
    r = execute(req([inline({"op": "explode"})], [{"id": 1}]))
    assert_error(r, "UNKNOWN_OP")


def test_missing_column_in_library_definition(execute):
    r = execute(req(
        [ref("ns:Keep")], [{"id": 1}],
        library=lib(ns={"Keep": [{"op": "select", "columns": ["id", "z"]}]}),
    ))
    assert_error(r, "MISSING_COLUMN")
