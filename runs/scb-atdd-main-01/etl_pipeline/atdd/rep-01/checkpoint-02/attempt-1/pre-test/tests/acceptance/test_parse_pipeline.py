import pytest


def req(steps, **extra):
    body = {"pipeline": {"steps": steps}, "dataset": []}
    body.update(extra)
    return body


def assert_ok(r, steps):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok", "normalized": {"steps": steps}}


def assert_error(r, code=None, path=None, codes=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "error"
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:")
    assert isinstance(r.json["error_code"], str)
    if code is not None:
        assert r.json["error_code"] == code
    if codes is not None:
        assert r.json["error_code"] in codes
    if path is not None:
        assert r.json["path"] == path
    return r.json


# ---------- spec examples ----------

def test_example1_normalize_casing_and_rename(run):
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
    j = assert_error(r, "UNKNOWN_OP", "pipeline.steps[0].op")
    assert set(j.keys()) == {"status", "error_code", "message", "path"}


def test_example3_empty_pipeline(run):
    assert_ok(run(req([])), [])


def test_success_has_only_status_and_normalized(run):
    r = run(req([]))
    assert r.returncode == 0
    assert set(r.json.keys()) == {"status", "normalized"}


# ---------- normalization ----------

def test_op_trimmed_and_lowercased(run):
    r = run(req([{"op": "  LiMiT ", "n": 3}]))
    assert_ok(r, [{"op": "limit", "n": 3}])


def test_filter_where_trimmed(run):
    r = run(req([{"op": "filter", "where": "  price > 10  "}]))
    assert_ok(r, [{"op": "filter", "where": "price > 10"}])


def test_map_as_and_expr_trimmed(run):
    r = run(req([{"op": "map", "as": " total ", "expr": " qty * price "}]))
    assert_ok(r, [{"op": "map", "as": "total", "expr": "qty * price"}])


def test_rename_from_to_trimmed(run):
    r = run(req([{"op": "rename", "from": "  price ", "to": " usd_price  "}]))
    assert_ok(r, [{"op": "rename", "mapping": {"price": "usd_price"}}])


def test_select_column_names_preserved_exactly(run):
    cols = [" id", "unit price ", "  category  "]
    r = run(req([{"op": "select", "columns": cols}]))
    assert_ok(r, [{"op": "select", "columns": cols}])


def test_rename_mapping_preserved_exactly(run):
    mapping = {" a ": " b ", "unit price": "usd price", "x": "y"}
    r = run(req([{"op": "rename", "mapping": mapping}]))
    assert_ok(r, [{"op": "rename", "mapping": mapping}])


def test_unknown_step_keys_dropped(run):
    r = run(req([
        {"op": "select", "columns": ["a"], "comment": "hi", "extra": 1},
        {"op": "limit", "n": 2, "foo": None},
    ]))
    assert_ok(r, [
        {"op": "select", "columns": ["a"]},
        {"op": "limit", "n": 2},
    ])


def test_unknown_top_level_keys_ignored(run):
    r = run(req([{"op": "limit", "n": 1}], version=3, meta={"x": 1}))
    assert_ok(r, [{"op": "limit", "n": 1}])


def test_key_ordering_op_first_then_alphabetical(run):
    r = run(req([
        {"expr": "a + b", "as": "c", "op": "map"},
        {"where": "a > 1", "op": "filter"},
        {"columns": ["z", "a"], "op": "select"},
        {"to": "y", "from": "x", "op": "rename"},
        {"n": 5, "op": "limit"},
    ]))
    assert r.returncode == 0, r.stdout
    pairs = dict(r.pairs)
    normalized = dict(pairs["normalized"])
    steps = normalized["steps"]
    keys = [[k for k, _ in step] for step in steps]
    assert keys == [
        ["op", "as", "expr"],
        ["op", "where"],
        ["op", "columns"],
        ["op", "mapping"],
        ["op", "n"],
    ]
    # column order preserved
    assert dict(steps[2])["columns"] == ["z", "a"]


def test_limit_zero_valid(run):
    assert_ok(run(req([{"op": "limit", "n": 0}])), [{"op": "limit", "n": 0}])


def test_expressions_with_supported_syntax(run):
    exprs = [
        "(a + b) * c / 2 - 1",
        "a >= 1 and b <= 2",
        "not (a == b) or c != d",
        "a < b and b > c",
    ]
    steps = [{"op": "filter", "where": e} for e in exprs]
    assert_ok(run(req(steps)), steps)


def test_multiple_steps_order_preserved(run):
    steps = [
        {"op": "filter", "where": "qty > 0"},
        {"op": "map", "as": "total", "expr": "qty * price"},
        {"op": "select", "columns": ["id", "total"]},
        {"op": "rename", "mapping": {"total": "amount"}},
        {"op": "limit", "n": 10},
    ]
    assert_ok(run(req(steps)), steps)


def test_dataset_with_objects_accepted(run):
    r = run({"pipeline": {"steps": [{"op": "limit", "n": 1}]},
             "dataset": [{"id": 1}, {"id": 2, "price": 3.5}]})
    assert_ok(r, [{"op": "limit", "n": 1}])


# ---------- errors ----------

def test_unknown_op_reported_at_correct_index(run):
    r = run(req([{"op": "select", "columns": ["a"]}, {"op": "limit", "n": 1},
                 {"op": " Pivot "}]))
    j = assert_error(r, "UNKNOWN_OP", "pipeline.steps[2].op")
    assert "pivot" in j["message"]


def test_bad_expr_consecutive_operators_filter(run):
    r = run(req([{"op": "filter", "where": "price ^^ 2"}]))
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].where")


def test_bad_expr_in_map(run):
    r = run(req([{"op": "limit", "n": 1},
                 {"op": "map", "as": "x", "expr": "a ^^ b"}]))
    assert_error(r, "BAD_EXPR", "pipeline.steps[1].expr")


def test_bad_expr_unbalanced_parens(run):
    r = run(req([{"op": "filter", "where": "(a + b"}]))
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].where")


def test_select_columns_not_array(run):
    r = run(req([{"op": "select", "columns": "id"}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].columns")


def test_select_columns_non_string_element(run):
    r = run(req([{"op": "select", "columns": ["id", 5]}]))
    j = assert_error(r, "SCHEMA_VALIDATION_FAILED")
    assert j["path"].startswith("pipeline.steps[0].columns")


def test_select_missing_columns(run):
    r = run(req([{"op": "select"}]))
    j = assert_error(r)
    assert j["path"].startswith("pipeline.steps[0]")


def test_filter_where_not_string(run):
    r = run(req([{"op": "filter", "where": 5}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].where")


def test_map_missing_as(run):
    r = run(req([{"op": "map", "expr": "a + 1"}]))
    j = assert_error(r)
    assert j["path"].startswith("pipeline.steps[0]")


def test_map_as_whitespace_only(run):
    r = run(req([{"op": "map", "as": "   ", "expr": "a + 1"}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].as")


def test_filter_where_whitespace_only(run):
    r = run(req([{"op": "filter", "where": "   "}]))
    assert_error(r, codes={"SCHEMA_VALIDATION_FAILED", "BAD_EXPR"},
                 path="pipeline.steps[0].where")


def test_rename_to_whitespace_only(run):
    r = run(req([{"op": "rename", "from": "a", "to": "  "}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].to")


def test_rename_missing_both_forms(run):
    r = run(req([{"op": "rename"}]))
    j = assert_error(r)
    assert j["path"].startswith("pipeline.steps[0]")


def test_rename_mapping_non_string_value(run):
    r = run(req([{"op": "rename", "mapping": {"a": 1}}]))
    j = assert_error(r, "SCHEMA_VALIDATION_FAILED")
    assert j["path"].startswith("pipeline.steps[0].mapping")


def test_limit_negative(run):
    r = run(req([{"op": "limit", "n": -1}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


@pytest.mark.parametrize("n", [1.5, "3"])
def test_limit_non_integer(run, n):
    r = run(req([{"op": "limit", "n": n}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_step_missing_op(run):
    r = run(req([{"columns": ["a"]}]))
    j = assert_error(r)
    assert j["path"].startswith("pipeline.steps[0]")


def test_step_not_object(run):
    r = run(req([{"op": "limit", "n": 1}, "select"]))
    j = assert_error(r, "SCHEMA_VALIDATION_FAILED")
    assert j["path"].startswith("pipeline.steps[1]")


def test_missing_dataset(run):
    r = run({"pipeline": {"steps": []}})
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_dataset_element_not_object(run):
    r = run({"pipeline": {"steps": []}, "dataset": [{"a": 1}, 2]})
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_dataset_not_array(run):
    r = run({"pipeline": {"steps": []}, "dataset": {}})
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_missing_pipeline(run):
    r = run({"dataset": []})
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_steps_not_array(run):
    r = run({"pipeline": {"steps": {}}, "dataset": []})
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_invalid_json_input(run):
    r = run("{not json", raw=True)
    assert_error(r)
