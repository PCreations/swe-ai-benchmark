import pytest

CODES = {"SCHEMA_VALIDATION_FAILED", "UNKNOWN_OP", "MISSING_COLUMN", "BAD_EXPR"}


def req(steps, **extra):
    body = {"pipeline": {"steps": steps}, "dataset": []}
    body.update(extra)
    return body


def assert_ok(r, steps):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok", "normalized": {"steps": steps}}


def assert_error(r, code=None, path=None, path_prefix=None, codes=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert isinstance(r.json, dict), r.stdout
    assert r.json["status"] == "error"
    assert r.json["error_code"] in CODES
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:")
    if code is not None:
        assert r.json["error_code"] == code, r.json
    if codes is not None:
        assert r.json["error_code"] in codes, r.json
    if path is not None:
        assert r.json["path"] == path, r.json
    if path_prefix is not None:
        assert r.json["path"].startswith(path_prefix), r.json


# ---- spec examples ----

def test_example_normalize_casing_and_rename(run):
    r = run(req([
        {"op": "Select", "columns": ["id", "price", "category"]},
        {"op": "rename", "from": "price", "to": "usd_price"},
    ]))
    assert_ok(r, [
        {"op": "select", "columns": ["id", "price", "category"]},
        {"op": "rename", "mapping": {"price": "usd_price"}},
    ])


def test_example_unknown_op(run):
    r = run(req([{"op": "TRANSPOSE"}]))
    assert_error(r, code="UNKNOWN_OP", path="pipeline.steps[0].op")


def test_example_empty_pipeline(run):
    r = run(req([]))
    assert_ok(r, [])


# ---- normalization ----

def test_op_trimmed_and_lowercased(run):
    r = run(req([{"op": "  SeLeCt ", "columns": ["a"]}, {"op": " LIMIT", "n": 3}]))
    assert_ok(r, [{"op": "select", "columns": ["a"]}, {"op": "limit", "n": 3}])


def test_expression_and_as_trimmed(run):
    r = run(req([
        {"op": "map", "as": " total ", "expr": " qty * price "},
        {"op": "filter", "where": "  total > 10  "},
    ]))
    assert_ok(r, [
        {"op": "map", "as": "total", "expr": "qty * price"},
        {"op": "filter", "where": "total > 10"},
    ])


def test_from_to_trimmed_into_mapping(run):
    r = run(req([{"op": "rename", "from": "  price ", "to": " usd "}]))
    assert_ok(r, [{"op": "rename", "mapping": {"price": "usd"}}])


def test_column_names_preserved_exactly(run):
    r = run(req([{"op": "select", "columns": [" id", "unit price ", "Cat"]}]))
    assert_ok(r, [{"op": "select", "columns": [" id", "unit price ", "Cat"]}])


def test_mapping_preserved_exactly(run):
    r = run(req([{"op": "rename", "mapping": {" a ": " b ", "Price": "USD Price"}}]))
    assert_ok(r, [{"op": "rename", "mapping": {" a ": " b ", "Price": "USD Price"}}])


def test_unknown_step_keys_dropped(run):
    r = run(req([
        {"op": "select", "columns": ["a"], "comment": "x", "extra": 1},
        {"op": "limit", "n": 5, "foo": "bar"},
        {"op": "filter", "where": "a > 1", "note": None},
    ]))
    assert_ok(r, [
        {"op": "select", "columns": ["a"]},
        {"op": "limit", "n": 5},
        {"op": "filter", "where": "a > 1"},
    ])


def test_key_ordering_op_first_then_alphabetical(run):
    r = run(req([
        {"zzz": 1, "expr": "a + 1", "as": "b", "op": "MAP"},
        {"columns": ["x"], "op": "select"},
        {"to": "y", "from": "x", "op": "rename"},
        {"n": 2, "op": "limit"},
        {"where": "a > 0", "op": "filter"},
    ]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    top = dict(r.ordered)
    steps = dict(top["normalized"])["steps"]
    keys = [[k for k, _ in s] for s in steps]
    assert keys == [
        ["op", "as", "expr"],
        ["op", "columns"],
        ["op", "mapping"],
        ["op", "n"],
        ["op", "where"],
    ]


def test_unknown_top_level_keys_ignored(run):
    r = run(req([{"op": "limit", "n": 1}], extra={"a": 1}, version="2"))
    assert_ok(r, [{"op": "limit", "n": 1}])


def test_dataset_with_objects_ok(run):
    body = req([{"op": "select", "columns": ["id"]}])
    body["dataset"] = [{"id": 1}, {"id": 2, "x": "y"}]
    r = run(body)
    assert_ok(r, [{"op": "select", "columns": ["id"]}])


def test_limit_zero_valid(run):
    r = run(req([{"op": "limit", "n": 0}]))
    assert_ok(r, [{"op": "limit", "n": 0}])


@pytest.mark.parametrize("expr", [
    "qty * price",
    "(a + b) / 2",
    "a - b * c",
    "x > 1 and y <= 2",
    "x >= 1 or y < 2",
    "not (a == b)",
    "a != b and not c",
])
def test_valid_expressions_accepted(run, expr):
    r = run(req([{"op": "filter", "where": expr}, {"op": "map", "as": "v", "expr": expr}]))
    assert_ok(r, [{"op": "filter", "where": expr}, {"op": "map", "as": "v", "expr": expr}])


def test_output_is_single_json_document(run):
    r = run(req([]))
    assert r.json is not None
    assert r.stdout.strip().startswith("{")


# ---- errors ----

def test_unknown_op_lowercased_in_later_step(run):
    r = run(req([{"op": "select", "columns": ["a"]}, {"op": " Pivot "}]))
    assert_error(r, code="UNKNOWN_OP", path="pipeline.steps[1].op")


def test_bad_expr_consecutive_operators_filter(run):
    r = run(req([{"op": "filter", "where": "a ^^ b"}]))
    assert_error(r, code="BAD_EXPR", path="pipeline.steps[0].where")


def test_bad_expr_in_map(run):
    r = run(req([{"op": "limit", "n": 1}, {"op": "map", "as": "t", "expr": "qty * * price"}]))
    assert_error(r, code="BAD_EXPR", path="pipeline.steps[1].expr")


@pytest.mark.parametrize("expr", ["(a + b", "a +", "a > > b", "a + b)"])
def test_bad_expr_variants(run, expr):
    r = run(req([{"op": "filter", "where": expr}]))
    assert_error(r, code="BAD_EXPR", path="pipeline.steps[0].where")


def test_select_columns_not_array(run):
    r = run(req([{"op": "select", "columns": "id"}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path="pipeline.steps[0].columns")


def test_select_columns_non_string_element(run):
    r = run(req([{"op": "select", "columns": ["id", 3]}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].columns")


def test_select_missing_columns(run):
    r = run(req([{"op": "select"}]))
    assert_error(r, codes={"SCHEMA_VALIDATION_FAILED", "MISSING_COLUMN"},
                 path_prefix="pipeline.steps[0]")


def test_filter_missing_where(run):
    r = run(req([{"op": "filter"}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0]")


def test_filter_where_not_string(run):
    r = run(req([{"op": "filter", "where": 5}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path="pipeline.steps[0].where")


def test_map_missing_as(run):
    r = run(req([{"op": "map", "expr": "a + 1"}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0]")


def test_map_as_whitespace_only(run):
    r = run(req([{"op": "map", "as": "   ", "expr": "a + 1"}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path="pipeline.steps[0].as")


def test_filter_where_whitespace_only(run):
    r = run(req([{"op": "filter", "where": "   "}]))
    assert_error(r, codes={"SCHEMA_VALIDATION_FAILED", "BAD_EXPR"},
                 path="pipeline.steps[0].where")


def test_rename_to_whitespace_only(run):
    r = run(req([{"op": "rename", "from": "a", "to": "  "}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0]")


def test_rename_neither_form(run):
    r = run(req([{"op": "rename"}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0]")


def test_rename_mapping_non_string_value(run):
    r = run(req([{"op": "rename", "mapping": {"a": 1}}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].mapping")


def test_rename_mapping_not_object(run):
    r = run(req([{"op": "rename", "mapping": ["a", "b"]}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0].mapping")


@pytest.mark.parametrize("n", [-1, 1.5, "3", None])
def test_limit_invalid_n(run, n):
    r = run(req([{"op": "limit", "n": n}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path="pipeline.steps[0].n")


def test_limit_missing_n(run):
    r = run(req([{"op": "limit"}]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0]")


def test_step_not_object(run):
    r = run(req([{"op": "limit", "n": 1}, "select"]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[1]")


def test_step_missing_op(run):
    r = run(req([{"columns": ["a"]}]))
    assert_error(r, path_prefix="pipeline.steps[0]")


def test_first_error_reported_by_step_index(run):
    r = run(req([
        {"op": "select", "columns": ["a"]},
        {"op": "limit", "n": 1},
        {"op": "select", "columns": 7},
        {"op": "bogus"},
    ]))
    assert_error(r, code="SCHEMA_VALIDATION_FAILED", path="pipeline.steps[2].columns")


def test_missing_dataset(run):
    r = run({"pipeline": {"steps": []}})
    assert_error(r, code="SCHEMA_VALIDATION_FAILED")


def test_dataset_not_array(run):
    r = run({"pipeline": {"steps": []}, "dataset": {}})
    assert_error(r, code="SCHEMA_VALIDATION_FAILED")


def test_dataset_element_not_object(run):
    r = run({"pipeline": {"steps": []}, "dataset": [{"a": 1}, 2]})
    assert_error(r, code="SCHEMA_VALIDATION_FAILED")


def test_missing_pipeline(run):
    r = run({"dataset": []})
    assert_error(r, code="SCHEMA_VALIDATION_FAILED")


def test_steps_not_array(run):
    r = run({"pipeline": {"steps": {}}, "dataset": []})
    assert_error(r, code="SCHEMA_VALIDATION_FAILED")


def test_invalid_json_input(run):
    r = run("{not json")
    assert r.returncode == 1
    assert isinstance(r.json, dict)
    assert r.json["status"] == "error"
    assert r.json["message"].startswith("ETL_ERROR:")
