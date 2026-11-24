import pytest


def req(steps, **extra):
    body = {"pipeline": {"steps": steps}, "dataset": []}
    body.update(extra)
    return body


def assert_ok(r, steps):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok", "normalized": {"steps": steps}}


def assert_err(r, code, path=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "error"
    assert r.json["error_code"] == code
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:")
    assert isinstance(r.json["path"], str)
    if path is not None:
        assert r.json["path"] == path


# ---------- spec examples ----------

def test_example1_casing_and_rename_from_to(run):
    r = run(req([
        {"op": "Select", "columns": ["id", "price", "category"]},
        {"op": "rename", "from": "price", "to": "usd_price"},
    ]))
    assert_ok(r, [
        {"op": "select", "columns": ["id", "price", "category"]},
        {"op": "rename", "mapping": {"price": "usd_price"}},
    ])


def test_example2_unknown_op(run):
    r = run(req([{"op": "TRANSPOSE"}]))
    assert_err(r, "UNKNOWN_OP", "pipeline.steps[0].op")
    assert set(r.json.keys()) == {"status", "error_code", "message", "path"}


def test_example3_empty_pipeline(run):
    r = run(req([]))
    assert_ok(r, [])


# ---------- normalization ----------

def test_op_trimmed_and_lowercased(run):
    r = run(req([{"op": "  SeLeCt  ", "columns": ["a"]}]))
    assert_ok(r, [{"op": "select", "columns": ["a"]}])


def test_all_ops_normalized(run):
    r = run(req([
        {"op": "select", "columns": ["qty", "price"]},
        {"op": "FILTER", "where": "  qty > 0  "},
        {"op": "Map", "as": " total ", "expr": " qty * price "},
        {"op": "rename", "mapping": {"total": "sum"}},
        {"op": "LIMIT", "n": 10},
    ]))
    assert_ok(r, [
        {"op": "select", "columns": ["qty", "price"]},
        {"op": "filter", "where": "qty > 0"},
        {"op": "map", "as": "total", "expr": "qty * price"},
        {"op": "rename", "mapping": {"total": "sum"}},
        {"op": "limit", "n": 10},
    ])


def test_column_names_preserved_exactly(run):
    r = run(req([{"op": "select", "columns": [" id ", "unit price", "x"]}]))
    assert_ok(r, [{"op": "select", "columns": [" id ", "unit price", "x"]}])


def test_rename_from_to_trimmed(run):
    r = run(req([{"op": "rename", "from": "  price ", "to": " usd_price  "}]))
    assert_ok(r, [{"op": "rename", "mapping": {"price": "usd_price"}}])


def test_rename_mapping_preserved_exactly(run):
    r = run(req([{"op": "rename", "mapping": {" a ": "b c ", "x": "y"}}]))
    assert_ok(r, [{"op": "rename", "mapping": {" a ": "b c ", "x": "y"}}])


def test_unknown_step_keys_dropped(run):
    r = run(req([
        {"op": "limit", "n": 3, "comment": "hi", "extra": [1, 2]},
        {"op": "select", "columns": ["a"], "zzz": True},
    ]))
    assert_ok(r, [
        {"op": "limit", "n": 3},
        {"op": "select", "columns": ["a"]},
    ])


def test_unknown_top_level_keys_ignored(run):
    r = run(req([{"op": "limit", "n": 1}], extra_key={"x": 1}, version=2))
    assert_ok(r, [{"op": "limit", "n": 1}])


def test_key_ordering_op_first_then_alphabetical(run):
    r = run(req([
        {"expr": "a + b", "as": "c", "op": "map"},
        {"columns": ["a"], "op": "select"},
        {"to": "y", "from": "x", "op": "rename"},
    ]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    top = dict(r.pairs)
    assert top["status"] == "ok"
    normalized = dict(top["normalized"])
    steps = normalized["steps"]
    assert [k for k, _ in steps[0]] == ["op", "as", "expr"]
    assert [k for k, _ in steps[1]] == ["op", "columns"]
    assert [k for k, _ in steps[2]] == ["op", "mapping"]


def test_limit_zero_valid(run):
    r = run(req([{"op": "limit", "n": 0}]))
    assert_ok(r, [{"op": "limit", "n": 0}])


def test_dataset_with_objects_ok(run):
    r = run({"pipeline": {"steps": [{"op": "limit", "n": 1}]},
             "dataset": [{"id": 1}, {"id": 2, "price": 3.5}]})
    assert_ok(r, [{"op": "limit", "n": 1}])


@pytest.mark.parametrize("expr", [
    "qty * price",
    "price / 2 - 1",
    "(a + b) * c",
    "qty > 5 and not (price <= 2)",
    "a != b or c == d",
    "a >= 1 and b < 2",
])
def test_valid_expressions_accepted(run, expr):
    r = run(req([
        {"op": "filter", "where": expr},
        {"op": "map", "as": "out", "expr": expr},
    ]))
    assert_ok(r, [
        {"op": "filter", "where": expr},
        {"op": "map", "as": "out", "expr": expr},
    ])


# ---------- schema errors ----------

def test_missing_select_columns(run):
    r = run(req([{"op": "select"}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].columns")


def test_error_path_uses_step_index(run):
    r = run(req([
        {"op": "limit", "n": 1},
        {"op": "filter", "where": "a > 1"},
        {"op": "select", "columns": "id"},
    ]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[2].columns")


def test_select_columns_non_string_element(run):
    r = run(req([{"op": "select", "columns": ["a", 1]}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].columns")


def test_missing_filter_where(run):
    r = run(req([{"op": "filter"}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].where")


def test_filter_where_not_string(run):
    r = run(req([{"op": "filter", "where": 5}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].where")


def test_filter_where_whitespace_only(run):
    r = run(req([{"op": "filter", "where": "   "}]))
    assert r.returncode == 1
    assert r.json["status"] == "error"
    assert r.json["error_code"] in ("SCHEMA_VALIDATION_FAILED", "BAD_EXPR")
    assert r.json["message"].startswith("ETL_ERROR:")
    assert r.json["path"] == "pipeline.steps[0].where"


def test_map_missing_as(run):
    r = run(req([{"op": "map", "expr": "a + 1"}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].as")


def test_map_as_whitespace_only(run):
    r = run(req([{"op": "map", "as": "   ", "expr": "a + 1"}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].as")


def test_map_missing_expr(run):
    r = run(req([{"op": "map", "as": "x"}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].expr")


def test_rename_missing_everything(run):
    r = run(req([{"op": "rename"}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_rename_from_without_to(run):
    r = run(req([{"op": "rename", "from": "a"}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_rename_to_whitespace_only(run):
    r = run(req([{"op": "rename", "from": "a", "to": "  "}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].to")


def test_rename_mapping_non_string_value(run):
    r = run(req([{"op": "rename", "mapping": {"a": 1}}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].mapping")


def test_rename_mapping_not_object(run):
    r = run(req([{"op": "rename", "mapping": ["a", "b"]}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].mapping")


@pytest.mark.parametrize("n", [-1, 1.5, "3", None])
def test_limit_bad_n(run, n):
    r = run(req([{"op": "limit", "n": n}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_limit_missing_n(run):
    r = run(req([{"op": "limit"}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_missing_op(run):
    r = run(req([{"columns": ["a"]}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_step_not_object(run):
    r = run(req(["select"]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_unknown_op_lowercased_in_message_path(run):
    r = run(req([{"op": "limit", "n": 1}, {"op": " Pivot "}]))
    assert_err(r, "UNKNOWN_OP", "pipeline.steps[1].op")


def test_missing_dataset(run):
    r = run({"pipeline": {"steps": []}})
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


def test_dataset_not_array(run):
    r = run({"pipeline": {"steps": []}, "dataset": {"a": 1}})
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


def test_dataset_element_not_object(run):
    r = run({"pipeline": {"steps": []}, "dataset": [{"a": 1}, 5]})
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


def test_missing_pipeline(run):
    r = run({"dataset": []})
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


def test_steps_not_array(run):
    r = run({"pipeline": {"steps": {"op": "select"}}, "dataset": []})
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


def test_invalid_json_input(run):
    r = run("{not json")
    assert r.returncode == 1
    assert r.json is not None
    assert r.json["status"] == "error"
    assert r.json["message"].startswith("ETL_ERROR:")


# ---------- expression errors ----------

@pytest.mark.parametrize("expr", [
    "qty ^^ price",
    "a + * b",
    "(a + b",
    "a + b)",
    "a >",
])
def test_bad_filter_expression(run, expr):
    r = run(req([{"op": "filter", "where": expr}]))
    assert_err(r, "BAD_EXPR", "pipeline.steps[0].where")


def test_bad_map_expression(run):
    r = run(req([
        {"op": "select", "columns": ["qty"]},
        {"op": "map", "as": "t", "expr": "qty ^^ 2"},
    ]))
    assert_err(r, "BAD_EXPR", "pipeline.steps[1].expr")
