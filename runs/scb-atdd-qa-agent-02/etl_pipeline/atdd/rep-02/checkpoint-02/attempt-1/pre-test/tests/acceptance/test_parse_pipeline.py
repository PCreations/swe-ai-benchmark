import pytest

SCHEMA = "SCHEMA_VALIDATION_FAILED"


def req(steps, **extra):
    d = {"pipeline": {"steps": steps}, "dataset": []}
    d.update(extra)
    return d


def assert_ok(r, steps):
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {"status": "ok", "normalized": {"steps": steps}}


def assert_error(r, code=None, path=None):
    assert r.returncode == 1, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "error"
    assert isinstance(r.json.get("error_code"), str)
    assert isinstance(r.json.get("message"), str)
    assert r.json["message"].startswith("ETL_ERROR:")
    if code is not None:
        if isinstance(code, (set, tuple, list)):
            assert r.json["error_code"] in code
        else:
            assert r.json["error_code"] == code
    if path is not None:
        assert r.json.get("path") == path


# ---------- spec examples ----------

def test_example1_casing_and_rename(run):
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
    assert_error(r, "UNKNOWN_OP", "pipeline.steps[0].op")
    assert set(r.json) >= {"status", "error_code", "message", "path"}


def test_example3_empty_pipeline(run):
    assert_ok(run(req([])), [])


# ---------- normalization ----------

def test_op_trimmed_and_lowercased(run):
    r = run(req([{"op": "  LiMiT ", "n": 3}]))
    assert_ok(r, [{"op": "limit", "n": 3}])


def test_filter_where_trimmed(run):
    r = run(req([{"op": "filter", "where": "  price > 10  "}]))
    assert_ok(r, [{"op": "filter", "where": "price > 10"}])


def test_map_expr_and_as_trimmed(run):
    r = run(req([{"op": "Map", "as": " total ", "expr": " qty * price "}]))
    assert_ok(r, [{"op": "map", "as": "total", "expr": "qty * price"}])


def test_rename_from_to_trimmed(run):
    r = run(req([{"op": "rename", "from": "  price ", "to": " usd_price  "}]))
    assert_ok(r, [{"op": "rename", "mapping": {"price": "usd_price"}}])


def test_select_column_names_preserved_exactly(run):
    cols = [" id", "price ", " my col ", "Category"]
    r = run(req([{"op": "select", "columns": cols}]))
    assert_ok(r, [{"op": "select", "columns": cols}])


def test_rename_mapping_preserved_exactly(run):
    mapping = {" a ": "b ", "Price": " USD price"}
    r = run(req([{"op": "rename", "mapping": mapping}]))
    assert_ok(r, [{"op": "rename", "mapping": mapping}])


def test_unknown_step_keys_dropped(run):
    r = run(req([
        {"op": "select", "columns": ["a"], "comment": "x", "extra": 1},
        {"op": "limit", "n": 0, "foo": "bar"},
    ]))
    assert_ok(r, [
        {"op": "select", "columns": ["a"]},
        {"op": "limit", "n": 0},
    ])


def test_key_ordering_op_first_then_alphabetical(run):
    r = run(req([
        {"expr": "a + b", "as": "c", "op": "map"},
        {"columns": ["x"], "op": "select"},
        {"where": "a > 1", "op": "filter"},
        {"n": 5, "op": "limit"},
        {"mapping": {"z": "y", "a": "b"}, "op": "rename"},
    ]))
    assert r.returncode == 0, r.stdout + r.stderr
    top = dict(r.pairs)
    assert top["status"] == "ok"
    steps = dict(top["normalized"])["steps"]
    keys = [[k for k, _ in s] for s in steps]
    assert keys == [
        ["op", "as", "expr"],
        ["op", "columns"],
        ["op", "where"],
        ["op", "n"],
        ["op", "mapping"],
    ]


def test_unknown_top_level_keys_ignored(run):
    r = run(req([{"op": "limit", "n": 1}], extra="ignored", version=2))
    assert_ok(r, [{"op": "limit", "n": 1}])


def test_dataset_with_objects_accepted(run):
    r = run(req([{"op": "select", "columns": ["id"]}],
                dataset=[{"id": 1, "price": 2.5}, {"id": 2}]))
    assert_ok(r, [{"op": "select", "columns": ["id"]}])


def test_limit_zero_valid(run):
    assert_ok(run(req([{"op": "limit", "n": 0}])), [{"op": "limit", "n": 0}])


def test_select_multiple_columns_valid(run):
    r = run(req([{"op": "select", "columns": ["a", "b"]}]))
    assert_ok(r, [{"op": "select", "columns": ["a", "b"]}])


@pytest.mark.parametrize("expr", [
    "a + b * c - d / 2",
    "(a + b) * c",
    "price >= 10 and qty < 5",
    "not (a == 1) or b != 2",
    "x <= 3",
    "a > 1 and (b < 2 or not c)",
])
def test_valid_expressions_accepted(run, expr):
    r = run(req([{"op": "filter", "where": expr}]))
    assert_ok(r, [{"op": "filter", "where": expr}])


def test_valid_map_expression_accepted(run):
    r = run(req([{"op": "map", "as": "t", "expr": "(qty * price) - discount"}]))
    assert_ok(r, [{"op": "map", "as": "t", "expr": "(qty * price) - discount"}])


def test_multiple_steps_all_normalized(run):
    r = run(req([
        {"op": " SELECT", "columns": ["id", "qty", "price"]},
        {"op": "Filter", "where": " qty > 0 "},
        {"op": "MAP", "as": " total", "expr": "qty * price "},
        {"op": "Rename", "mapping": {"total": "sum"}},
        {"op": "LIMIT ", "n": 10},
    ]))
    assert_ok(r, [
        {"op": "select", "columns": ["id", "qty", "price"]},
        {"op": "filter", "where": "qty > 0"},
        {"op": "map", "as": "total", "expr": "qty * price"},
        {"op": "rename", "mapping": {"total": "sum"}},
        {"op": "limit", "n": 10},
    ])


# ---------- errors ----------

def test_unknown_op_in_later_step_path(run):
    r = run(req([{"op": "limit", "n": 1}, {"op": "select", "columns": ["a"]},
                 {"op": "Pivot"}]))
    assert_error(r, "UNKNOWN_OP", "pipeline.steps[2].op")


def test_unknown_op_message_lowercased(run):
    r = run(req([{"op": " TRANSPOSE "}]))
    assert_error(r, "UNKNOWN_OP", "pipeline.steps[0].op")
    assert "transpose" in r.json["message"]


@pytest.mark.parametrize("expr", ["a ^^ b", "a + * b", "(a + b", "a > > b", "a +"])
def test_bad_filter_expression(run, expr):
    r = run(req([{"op": "filter", "where": expr}]))
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].where")


def test_bad_map_expression(run):
    r = run(req([{"op": "limit", "n": 1},
                 {"op": "map", "as": "x", "expr": "qty ^^ price"}]))
    assert_error(r, "BAD_EXPR", "pipeline.steps[1].expr")


def test_select_columns_not_array(run):
    r = run(req([{"op": "select", "columns": "id"}]))
    assert_error(r, SCHEMA, "pipeline.steps[0].columns")


def test_select_columns_with_non_string(run):
    r = run(req([{"op": "limit", "n": 1}, {"op": "select", "columns": ["a", 3]}]))
    assert_error(r, SCHEMA)
    assert r.json["path"].startswith("pipeline.steps[1].columns")


def test_select_missing_columns(run):
    r = run(req([{"op": "select"}]))
    assert_error(r, {SCHEMA, "MISSING_COLUMN"})
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_filter_missing_where(run):
    r = run(req([{"op": "filter"}]))
    assert_error(r)
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_filter_where_not_string(run):
    r = run(req([{"op": "filter", "where": 5}]))
    assert_error(r, SCHEMA, "pipeline.steps[0].where")


@pytest.mark.parametrize("where", ["", "   "])
def test_filter_where_empty_after_trim(run, where):
    r = run(req([{"op": "filter", "where": where}]))
    assert_error(r, {SCHEMA, "BAD_EXPR"}, "pipeline.steps[0].where")


def test_map_missing_as(run):
    r = run(req([{"op": "map", "expr": "a + b"}]))
    assert_error(r)
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_map_as_empty_after_trim(run):
    r = run(req([{"op": "map", "as": "   ", "expr": "a + b"}]))
    assert_error(r, SCHEMA, "pipeline.steps[0].as")


def test_map_expr_empty_after_trim(run):
    r = run(req([{"op": "map", "as": "x", "expr": "  "}]))
    assert_error(r, {SCHEMA, "BAD_EXPR"}, "pipeline.steps[0].expr")


def test_map_as_not_string(run):
    r = run(req([{"op": "map", "as": 1, "expr": "a"}]))
    assert_error(r, SCHEMA, "pipeline.steps[0].as")


def test_rename_missing_fields(run):
    r = run(req([{"op": "rename"}]))
    assert_error(r)
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_rename_from_without_to(run):
    r = run(req([{"op": "rename", "from": "a"}]))
    assert_error(r)
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_rename_to_empty_after_trim(run):
    r = run(req([{"op": "rename", "from": "a", "to": "  "}]))
    assert_error(r, SCHEMA, "pipeline.steps[0].to")


def test_rename_from_empty_after_trim(run):
    r = run(req([{"op": "rename", "from": " ", "to": "b"}]))
    assert_error(r, SCHEMA, "pipeline.steps[0].from")


def test_rename_mapping_not_object(run):
    r = run(req([{"op": "rename", "mapping": ["a", "b"]}]))
    assert_error(r, SCHEMA)
    assert r.json["path"].startswith("pipeline.steps[0].mapping")


def test_rename_mapping_non_string_value(run):
    r = run(req([{"op": "rename", "mapping": {"a": 1}}]))
    assert_error(r, SCHEMA)
    assert r.json["path"].startswith("pipeline.steps[0].mapping")


def test_limit_negative(run):
    r = run(req([{"op": "limit", "n": -1}]))
    assert_error(r, SCHEMA, "pipeline.steps[0].n")


@pytest.mark.parametrize("n", ["5", 2.5, True, None])
def test_limit_non_integer(run, n):
    r = run(req([{"op": "limit", "n": n}]))
    assert_error(r, SCHEMA, "pipeline.steps[0].n")


def test_limit_missing_n(run):
    r = run(req([{"op": "limit"}]))
    assert_error(r)
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_step_missing_op(run):
    r = run(req([{"columns": ["a"]}]))
    assert_error(r)
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_step_not_object(run):
    r = run(req([{"op": "limit", "n": 1}, "select"]))
    assert_error(r, SCHEMA)
    assert r.json["path"].startswith("pipeline.steps[1]")


def test_missing_dataset(run):
    r = run({"pipeline": {"steps": []}})
    assert_error(r, SCHEMA)


def test_dataset_not_array(run):
    r = run({"pipeline": {"steps": []}, "dataset": {}})
    assert_error(r, SCHEMA)


def test_dataset_element_not_object(run):
    r = run({"pipeline": {"steps": []}, "dataset": [{"a": 1}, 5]})
    assert_error(r, SCHEMA)


def test_missing_pipeline(run):
    r = run({"dataset": []})
    assert_error(r, SCHEMA)


def test_steps_not_array(run):
    r = run({"pipeline": {"steps": {}}, "dataset": []})
    assert_error(r, SCHEMA)


def test_invalid_json_input(run):
    r = run("{not json")
    assert_error(r)
