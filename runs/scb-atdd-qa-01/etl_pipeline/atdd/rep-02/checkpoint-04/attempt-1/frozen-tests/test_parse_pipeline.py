import pytest


def req(steps, **extra):
    d = {"pipeline": {"steps": steps}, "dataset": []}
    d.update(extra)
    return d


def assert_ok(r, steps):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok", "normalized": {"steps": steps}}


def assert_error(r, code=None, path=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "error"
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:")
    assert isinstance(r.json["error_code"], str)
    if code is not None:
        assert r.json["error_code"] == code
    if path is not None:
        assert r.json["path"] == path


# ---------- spec examples ----------

def test_example1_casing_and_rename_from_to(etl):
    r = etl(req([
        {"op": "Select", "columns": ["id", "price", "category"]},
        {"op": "rename", "from": "price", "to": "usd_price"},
    ]))
    assert_ok(r, [
        {"op": "select", "columns": ["id", "price", "category"]},
        {"op": "rename", "mapping": {"price": "usd_price"}},
    ])


def test_example2_unknown_op(etl):
    r = etl(req([{"op": "TRANSPOSE"}]))
    assert_error(r, "UNKNOWN_OP", "pipeline.steps[0].op")
    assert set(r.json.keys()) == {"status", "error_code", "message", "path"}


def test_example3_empty_pipeline(etl):
    assert_ok(etl(req([])), [])


# ---------- normalization ----------

def test_op_trimmed_and_lowercased(etl):
    r = etl(req([{"op": "  SeLeCt ", "columns": ["a"]}]))
    assert_ok(r, [{"op": "select", "columns": ["a"]}])


def test_filter_where_trimmed(etl):
    r = etl(req([{"op": "filter", "where": "  price > 10  "}]))
    assert_ok(r, [{"op": "filter", "where": "price > 10"}])


def test_map_as_and_expr_trimmed(etl):
    r = etl(req([{"op": "MAP", "as": " total ", "expr": " qty * price "}]))
    assert_ok(r, [{"op": "map", "as": "total", "expr": "qty * price"}])


def test_rename_from_to_trimmed(etl):
    r = etl(req([{"op": "rename", "from": " price ", "to": " usd_price "}]))
    assert_ok(r, [{"op": "rename", "mapping": {"price": "usd_price"}}])


def test_rename_mapping_preserved_exactly(etl):
    mapping = {" a ": " b ", "x y": "z"}
    r = etl(req([{"op": "rename", "mapping": mapping}]))
    assert_ok(r, [{"op": "rename", "mapping": mapping}])


def test_column_names_preserved_exactly(etl):
    cols = [" id", "unit price ", "Category"]
    r = etl(req([{"op": "select", "columns": cols}]))
    assert_ok(r, [{"op": "select", "columns": cols}])


def test_limit_normalized(etl):
    r = etl(req([{"op": "Limit", "n": 5}]))
    assert_ok(r, [{"op": "limit", "n": 5}])


def test_limit_zero_valid(etl):
    assert_ok(etl(req([{"op": "limit", "n": 0}])), [{"op": "limit", "n": 0}])


def test_unknown_step_keys_dropped(etl):
    r = etl(req([
        {"op": "select", "columns": ["a"], "comment": "x", "extra": 1},
        {"op": "limit", "n": 2, "foo": {"bar": 1}},
    ]))
    assert_ok(r, [
        {"op": "select", "columns": ["a"]},
        {"op": "limit", "n": 2},
    ])


def test_key_ordering_op_first_then_alphabetical(etl):
    r = etl(req([
        {"expr": "a + b", "as": "c", "op": "map"},
        {"columns": ["a"], "op": "select"},
        {"where": "a > 1", "op": "filter"},
        {"n": 1, "op": "limit"},
        {"mapping": {"a": "b"}, "op": "rename"},
    ]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert list(r.ordered.keys()) == ["status", "normalized"] or set(r.ordered.keys()) == {"status", "normalized"}
    steps = r.ordered["normalized"]["steps"]
    assert [list(s.keys()) for s in steps] == [
        ["op", "as", "expr"],
        ["op", "columns"],
        ["op", "where"],
        ["op", "n"],
        ["op", "mapping"],
    ]


def test_unknown_top_level_keys_ignored(etl):
    r = etl(req([{"op": "limit", "n": 1}], extra_key={"x": 1}, version=3))
    assert_ok(r, [{"op": "limit", "n": 1}])


def test_dataset_with_objects_ok(etl):
    r = etl({"pipeline": {"steps": [{"op": "select", "columns": ["id"]}]},
             "dataset": [{"id": 1}, {"id": 2, "x": "y"}]})
    assert_ok(r, [{"op": "select", "columns": ["id"]}])


def test_multi_step_pipeline_order_preserved(etl):
    r = etl(req([
        {"op": "filter", "where": "price >= 10 and qty < 5"},
        {"op": "map", "as": "total", "expr": "(qty + 1) * price"},
        {"op": "rename", "mapping": {"total": "sum"}},
        {"op": "select", "columns": ["id", "sum"]},
        {"op": "limit", "n": 3},
    ]))
    assert_ok(r, [
        {"op": "filter", "where": "price >= 10 and qty < 5"},
        {"op": "map", "as": "total", "expr": "(qty + 1) * price"},
        {"op": "rename", "mapping": {"total": "sum"}},
        {"op": "select", "columns": ["id", "sum"]},
        {"op": "limit", "n": 3},
    ])


@pytest.mark.parametrize("expr", [
    "a + b - c * d / e",
    "a > 1",
    "a >= 1",
    "a < 1",
    "a <= 1",
    "a == 1",
    "a != 1",
    "(a > 1 and b < 2) or not c",
    "not (a == b)",
    "((a + b) * (c - d)) / 2",
])
def test_valid_expressions_accepted(etl, expr):
    r = etl(req([{"op": "filter", "where": expr}]))
    assert_ok(r, [{"op": "filter", "where": expr}])


# ---------- errors ----------

def test_unknown_op_lowercased_in_later_step(etl):
    r = etl(req([
        {"op": "select", "columns": ["a"]},
        {"op": "limit", "n": 1},
        {"op": " Pivot "},
    ]))
    assert_error(r, "UNKNOWN_OP", "pipeline.steps[2].op")


@pytest.mark.parametrize("expr", ["price ^^ 2", "a + * b", "(a + b", "a + b)", "a >"])
def test_bad_filter_expression(etl, expr):
    r = etl(req([{"op": "filter", "where": expr}]))
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].where")


def test_bad_map_expression(etl):
    r = etl(req([
        {"op": "limit", "n": 1},
        {"op": "map", "as": "t", "expr": "qty ^^ price"},
    ]))
    assert_error(r, "BAD_EXPR", "pipeline.steps[1].expr")


def test_select_missing_columns(etl):
    r = etl(req([{"op": "select"}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].columns")


@pytest.mark.parametrize("cols", ["a", [1, "b"], {"a": 1}, None])
def test_select_bad_columns(etl, cols):
    r = etl(req([{"op": "select", "columns": cols}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].columns")


def test_filter_missing_where(etl):
    assert_error(etl(req([{"op": "filter"}])),
                 "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].where")


def test_filter_where_not_string(etl):
    assert_error(etl(req([{"op": "filter", "where": 5}])),
                 "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].where")


def test_filter_where_blank(etl):
    r = etl(req([{"op": "filter", "where": "   "}]))
    assert_error(r)
    assert r.json["path"] == "pipeline.steps[0].where"


def test_map_missing_as(etl):
    assert_error(etl(req([{"op": "map", "expr": "a + 1"}])),
                 "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].as")


def test_map_missing_expr(etl):
    assert_error(etl(req([{"op": "map", "as": "x"}])),
                 "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].expr")


def test_map_blank_as(etl):
    assert_error(etl(req([{"op": "map", "as": "   ", "expr": "a + 1"}])),
                 "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].as")


def test_rename_missing_everything(etl):
    r = etl(req([{"op": "rename"}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_rename_from_without_to(etl):
    r = etl(req([{"op": "rename", "from": "a"}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_rename_blank_to(etl):
    r = etl(req([{"op": "rename", "from": "a", "to": "  "}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].to")


def test_rename_mapping_non_string_value(etl):
    r = etl(req([{"op": "rename", "mapping": {"a": 1}}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].mapping")


def test_rename_mapping_not_object(etl):
    r = etl(req([{"op": "rename", "mapping": ["a", "b"]}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].mapping")


@pytest.mark.parametrize("n", [-1, 1.5, "3", None])
def test_limit_bad_n(etl, n):
    assert_error(etl(req([{"op": "limit", "n": n}])),
                 "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_limit_missing_n(etl):
    assert_error(etl(req([{"op": "limit"}])),
                 "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_step_missing_op(etl):
    r = etl(req([{"columns": ["a"]}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_step_not_object(etl):
    r = etl(req([{"op": "limit", "n": 1}, "select"]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[1]")


def test_missing_dataset(etl):
    assert_error(etl({"pipeline": {"steps": []}}), "SCHEMA_VALIDATION_FAILED")


def test_dataset_not_array(etl):
    assert_error(etl({"pipeline": {"steps": []}, "dataset": {}}),
                 "SCHEMA_VALIDATION_FAILED")


def test_dataset_element_not_object(etl):
    assert_error(etl({"pipeline": {"steps": []}, "dataset": [{"a": 1}, 3]}),
                 "SCHEMA_VALIDATION_FAILED")


def test_missing_pipeline(etl):
    assert_error(etl({"dataset": []}), "SCHEMA_VALIDATION_FAILED")


def test_steps_not_array(etl):
    assert_error(etl({"pipeline": {"steps": {}}, "dataset": []}),
                 "SCHEMA_VALIDATION_FAILED")


def test_invalid_json_input(etl_raw):
    r = etl_raw("{not json")
    assert_error(r)
