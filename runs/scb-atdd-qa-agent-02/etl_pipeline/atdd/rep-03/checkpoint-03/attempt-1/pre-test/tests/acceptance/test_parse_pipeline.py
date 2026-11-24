import pytest


def req(steps, **extra):
    body = {"pipeline": {"steps": steps}, "dataset": []}
    body.update(extra)
    return body


def assert_ok(r, steps):
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {"status": "ok", "normalized": {"steps": steps}}


def assert_err(r, code=None, path=None):
    assert r.returncode == 1, r.stdout + r.stderr
    j = r.json
    assert isinstance(j, dict), r.stdout
    assert j.get("status") == "error"
    assert isinstance(j.get("message"), str) and j["message"].startswith("ETL_ERROR:")
    assert isinstance(j.get("error_code"), str)
    if code is not None:
        if isinstance(code, (set, tuple, list)):
            assert j["error_code"] in code
        else:
            assert j["error_code"] == code
    if path is not None:
        assert j.get("path") == path
    return j


# ---------- spec examples ----------

def test_example_select_and_rename(run):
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
    j = assert_err(r, "UNKNOWN_OP", "pipeline.steps[0].op")
    assert set(j) >= {"status", "error_code", "message", "path"}


def test_example_empty_pipeline(run):
    assert_ok(run(req([])), [])


# ---------- valid ops & normalization ----------

def test_all_ops_normalized(run):
    r = run(req([
        {"op": " Select ", "columns": [" id ", "price"]},
        {"op": "FILTER", "where": "  price > 10  "},
        {"op": " Map", "as": " total ", "expr": " qty * price "},
        {"op": "rename", "mapping": {" a ": "b c"}},
        {"op": "Limit ", "n": 5},
    ]))
    assert_ok(r, [
        {"op": "select", "columns": [" id ", "price"]},
        {"op": "filter", "where": "price > 10"},
        {"op": "map", "as": "total", "expr": "qty * price"},
        {"op": "rename", "mapping": {" a ": "b c"}},
        {"op": "limit", "n": 5},
    ])


def test_from_to_trimmed_into_mapping(run):
    r = run(req([{"op": "rename", "from": "  price ", "to": " usd_price  "}]))
    assert_ok(r, [{"op": "rename", "mapping": {"price": "usd_price"}}])


def test_key_ordering_op_first_then_alphabetical(run):
    r = run(req([
        {"expr": "a + b", "as": "c", "op": "map"},
        {"columns": ["x"], "op": "select"},
    ]))
    assert r.returncode == 0, r.stdout + r.stderr
    top = dict(r.ordered)
    steps = dict(top["normalized"])["steps"]
    assert [k for k, _ in steps[0]] == ["op", "as", "expr"]
    assert [k for k, _ in steps[1]] == ["op", "columns"]


def test_unknown_step_keys_dropped(run):
    r = run(req([
        {"op": "select", "columns": ["id"], "comment": "hi", "extra": 1},
        {"op": "limit", "n": 2, "foo": "bar"},
    ]))
    assert_ok(r, [
        {"op": "select", "columns": ["id"]},
        {"op": "limit", "n": 2},
    ])


def test_unknown_top_level_keys_ignored(run):
    r = run(req([{"op": "limit", "n": 1}], extra_key={"x": 1}, version=3))
    assert_ok(r, [{"op": "limit", "n": 1}])


def test_limit_zero_valid(run):
    assert_ok(run(req([{"op": "limit", "n": 0}])), [{"op": "limit", "n": 0}])


def test_dataset_with_objects_ok(run):
    r = run({"pipeline": {"steps": [{"op": "select", "columns": ["id"]}]},
             "dataset": [{"id": 1}, {"id": 2, "x": "y"}]})
    assert_ok(r, [{"op": "select", "columns": ["id"]}])


@pytest.mark.parametrize("expr", [
    "qty * price",
    "(a + b) * c - d / 2",
    "price > 10 and qty <= 5",
    "a == 1 or b != 2",
    "not (a < b)",
    "x >= 3",
])
def test_valid_expressions_accepted(run, expr):
    r = run(req([{"op": "filter", "where": expr}, {"op": "map", "as": "o", "expr": expr}]))
    assert_ok(r, [{"op": "filter", "where": expr}, {"op": "map", "as": "o", "expr": expr}])


# ---------- error: unknown op / schema ----------

def test_unknown_op_later_step_path(run):
    r = run(req([{"op": "select", "columns": ["a"]}, {"op": "Pivot"}]))
    assert_err(r, "UNKNOWN_OP", "pipeline.steps[1].op")


def test_unknown_op_message_lowercased_name(run):
    j = assert_err(run(req([{"op": " TRANSPOSE "}])), "UNKNOWN_OP", "pipeline.steps[0].op")
    assert "transpose" in j["message"]


def test_missing_op(run):
    assert_err(run(req([{"columns": ["a"]}])), "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].op")


def test_op_not_string(run):
    assert_err(run(req([{"op": 5}])), "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].op")


def test_step_not_object(run):
    assert_err(run(req(["select"])), "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0]")


def test_select_missing_columns(run):
    assert_err(run(req([{"op": "select"}])),
               {"SCHEMA_VALIDATION_FAILED", "MISSING_COLUMN"}, "pipeline.steps[0].columns")


@pytest.mark.parametrize("cols", ["id", ["id", 3], {"a": 1}, None])
def test_select_columns_bad_type(run, cols):
    r = run(req([{"op": "select", "columns": cols}]))
    j = assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert j["path"].startswith("pipeline.steps[0].columns")


def test_filter_missing_where(run):
    assert_err(run(req([{"op": "filter"}])),
               {"SCHEMA_VALIDATION_FAILED", "MISSING_COLUMN"}, "pipeline.steps[0].where")


def test_filter_where_not_string(run):
    assert_err(run(req([{"op": "filter", "where": 5}])),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].where")


def test_map_missing_as(run):
    assert_err(run(req([{"op": "map", "expr": "a + 1"}])),
               {"SCHEMA_VALIDATION_FAILED", "MISSING_COLUMN"}, "pipeline.steps[0].as")


def test_map_missing_expr(run):
    assert_err(run(req([{"op": "map", "as": "x"}])),
               {"SCHEMA_VALIDATION_FAILED", "MISSING_COLUMN"}, "pipeline.steps[0].expr")


def test_map_as_whitespace_only(run):
    assert_err(run(req([{"op": "map", "as": "   ", "expr": "a + 1"}])),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].as")


def test_filter_where_whitespace_only(run):
    assert_err(run(req([{"op": "filter", "where": "   "}])),
               {"SCHEMA_VALIDATION_FAILED", "BAD_EXPR"}, "pipeline.steps[0].where")


@pytest.mark.parametrize("field", ["from", "to"])
def test_rename_from_to_whitespace_only(run, field):
    step = {"op": "rename", "from": "a", "to": "b"}
    step[field] = "  "
    assert_err(run(req([step])), "SCHEMA_VALIDATION_FAILED", f"pipeline.steps[0].{field}")


def test_rename_missing_everything(run):
    j = assert_err(run(req([{"op": "rename"}])), {"SCHEMA_VALIDATION_FAILED", "MISSING_COLUMN"})
    assert j["path"].startswith("pipeline.steps[0]")


def test_rename_mapping_bad_value(run):
    j = assert_err(run(req([{"op": "rename", "mapping": {"a": 1}}])), "SCHEMA_VALIDATION_FAILED")
    assert j["path"].startswith("pipeline.steps[0].mapping")


def test_rename_mapping_not_object(run):
    assert_err(run(req([{"op": "rename", "mapping": ["a", "b"]}])),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].mapping")


@pytest.mark.parametrize("n", [-1, 1.5, "3", True, None])
def test_limit_bad_n(run, n):
    assert_err(run(req([{"op": "limit", "n": n}])),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_limit_missing_n(run):
    assert_err(run(req([{"op": "limit"}])),
               {"SCHEMA_VALIDATION_FAILED", "MISSING_COLUMN"}, "pipeline.steps[0].n")


def test_first_error_reported_by_step_index(run):
    r = run(req([
        {"op": "select", "columns": ["a"]},
        {"op": "limit", "n": 1},
        {"op": "limit", "n": -5},
        {"op": "bogus"},
    ]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[2].n")


# ---------- error: bad expressions ----------

@pytest.mark.parametrize("expr", ["a ^^ b", "a + * b", "(a + b", "a + b)", "a >", "price > > 3"])
def test_bad_filter_expr(run, expr):
    assert_err(run(req([{"op": "filter", "where": expr}])), "BAD_EXPR", "pipeline.steps[0].where")


@pytest.mark.parametrize("expr", ["qty ^^ price", "qty * * price", "(qty"])
def test_bad_map_expr(run, expr):
    r = run(req([{"op": "select", "columns": ["q"]}, {"op": "map", "as": "t", "expr": expr}]))
    assert_err(r, "BAD_EXPR", "pipeline.steps[1].expr")


# ---------- error: top-level request ----------

def test_missing_dataset(run):
    assert_err(run({"pipeline": {"steps": []}}), "SCHEMA_VALIDATION_FAILED")


def test_dataset_not_array(run):
    assert_err(run({"pipeline": {"steps": []}, "dataset": {}}), "SCHEMA_VALIDATION_FAILED")


def test_dataset_element_not_object(run):
    assert_err(run({"pipeline": {"steps": []}, "dataset": [{"a": 1}, 5]}), "SCHEMA_VALIDATION_FAILED")


def test_missing_pipeline(run):
    assert_err(run({"dataset": []}), "SCHEMA_VALIDATION_FAILED")


def test_steps_not_array(run):
    assert_err(run({"pipeline": {"steps": {}}, "dataset": []}), "SCHEMA_VALIDATION_FAILED")


def test_invalid_json_input(run):
    assert_err(run("{not json"))
