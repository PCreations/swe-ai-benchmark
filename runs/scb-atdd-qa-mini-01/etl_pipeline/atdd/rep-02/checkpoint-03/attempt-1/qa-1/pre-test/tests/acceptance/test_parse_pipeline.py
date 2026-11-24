import pytest


def steps_req(steps, dataset=None):
    return {"pipeline": {"steps": steps}, "dataset": [] if dataset is None else dataset}


def assert_ok(run, req):
    code, out, proc = run(req)
    assert out is not None, f"stdout not JSON: {proc.stdout!r} stderr={proc.stderr!r}"
    assert code == 0, out
    assert out["status"] == "ok", out
    return out


def assert_err(run, req, error_code=None, path=None):
    code, out, proc = run(req)
    assert out is not None, f"stdout not JSON: {proc.stdout!r} stderr={proc.stderr!r}"
    assert code == 1, out
    assert out["status"] == "error", out
    assert isinstance(out.get("message"), str) and out["message"].startswith("ETL_ERROR:"), out
    assert isinstance(out.get("error_code"), str)
    assert isinstance(out.get("path"), str)
    if error_code is not None:
        assert out["error_code"] == error_code, out
    if path is not None:
        assert out["path"] == path, out
    return out


# ---------- spec examples ----------

def test_example1_normalize_casing_and_rename(run):
    out = assert_ok(run, steps_req([
        {"op": "Select", "columns": ["id", "price", "category"]},
        {"op": "rename", "from": "price", "to": "usd_price"},
    ]))
    assert out == {
        "status": "ok",
        "normalized": {"steps": [
            {"op": "select", "columns": ["id", "price", "category"]},
            {"op": "rename", "mapping": {"price": "usd_price"}},
        ]},
    }


def test_example2_unknown_op(run):
    out = assert_err(run, steps_req([{"op": "TRANSPOSE"}]),
                     "UNKNOWN_OP", "pipeline.steps[0].op")
    assert set(out) == {"status", "error_code", "message", "path"}


def test_example3_empty_pipeline(run):
    out = assert_ok(run, steps_req([]))
    assert out == {"status": "ok", "normalized": {"steps": []}}


# ---------- normalization ----------

def test_op_trimmed_and_lowercased(run):
    out = assert_ok(run, steps_req([{"op": "  SeLeCt ", "columns": ["a"]}]))
    assert out["normalized"]["steps"] == [{"op": "select", "columns": ["a"]}]


def test_filter_where_trimmed(run):
    out = assert_ok(run, steps_req([{"op": "filter", "where": "  price > 10  "}]))
    assert out["normalized"]["steps"] == [{"op": "filter", "where": "price > 10"}]


def test_map_fields_trimmed_and_ordered(run):
    out = assert_ok(run, steps_req([{"op": "MAP", "expr": " qty * price ", "as": " total "}]))
    step = out["normalized"]["steps"][0]
    assert step == {"op": "map", "as": "total", "expr": "qty * price"}
    assert list(step.keys()) == ["op", "as", "expr"]


def test_key_ordering_op_first_then_alphabetical(run):
    code, out, proc = run(steps_req([
        {"columns": ["x"], "op": "select"},
        {"n": 3, "op": "limit"},
        {"where": "a > 1", "op": "filter"},
    ]))
    assert code == 0, proc.stdout
    for step in out["normalized"]["steps"]:
        keys = list(step.keys())
        assert keys[0] == "op"
        assert keys[1:] == sorted(keys[1:])


def test_raw_stdout_key_order_map(run):
    code, out, proc = run(steps_req([{"expr": "a+1", "as": "b", "op": "map"}]))
    assert code == 0
    s = proc.stdout
    assert s.index('"op"') < s.index('"as"') < s.index('"expr"')


def test_column_names_preserved_exactly(run):
    cols = [" id ", "Price", "  spaced name"]
    out = assert_ok(run, steps_req([{"op": "select", "columns": cols}]))
    assert out["normalized"]["steps"][0]["columns"] == cols


def test_mapping_keys_values_preserved(run):
    mapping = {" a ": " b ", "Price": "USD Price"}
    out = assert_ok(run, steps_req([{"op": "rename", "mapping": mapping}]))
    assert out["normalized"]["steps"] == [{"op": "rename", "mapping": mapping}]


def test_rename_from_to_trimmed(run):
    out = assert_ok(run, steps_req([{"op": "rename", "from": "  old ", "to": " new  "}]))
    assert out["normalized"]["steps"] == [{"op": "rename", "mapping": {"old": "new"}}]


def test_unknown_step_keys_dropped(run):
    out = assert_ok(run, steps_req([
        {"op": "limit", "n": 5, "comment": "hi", "extra": 1},
        {"op": "select", "columns": ["a"], "foo": "bar"},
    ]))
    assert out["normalized"]["steps"] == [
        {"op": "limit", "n": 5},
        {"op": "select", "columns": ["a"]},
    ]


def test_unknown_top_level_keys_ignored(run):
    req = steps_req([{"op": "limit", "n": 1}])
    req["meta"] = {"x": 1}
    req["version"] = "1"
    out = assert_ok(run, req)
    assert out["normalized"]["steps"] == [{"op": "limit", "n": 1}]


def test_limit_zero_valid(run):
    out = assert_ok(run, steps_req([{"op": "limit", "n": 0}]))
    assert out["normalized"]["steps"] == [{"op": "limit", "n": 0}]


def test_dataset_objects_accepted(run):
    out = assert_ok(run, steps_req([{"op": "select", "columns": ["id"]}],
                                   dataset=[{"id": 1}, {"id": 2}]))
    assert out["normalized"]["steps"] == [{"op": "select", "columns": ["id"]}]


def test_full_pipeline(run):
    out = assert_ok(run, steps_req([
        {"op": " Filter ", "where": " (qty > 1 and price <= 10) or not active "},
        {"op": "map", "as": "total", "expr": "(qty * price) - 2 / 1"},
        {"op": "rename", "mapping": {"total": "sum"}},
        {"op": "select", "columns": ["sum"]},
        {"op": "LIMIT", "n": 10},
    ]))
    assert out == {"status": "ok", "normalized": {"steps": [
        {"op": "filter", "where": "(qty > 1 and price <= 10) or not active"},
        {"op": "map", "as": "total", "expr": "(qty * price) - 2 / 1"},
        {"op": "rename", "mapping": {"total": "sum"}},
        {"op": "select", "columns": ["sum"]},
        {"op": "limit", "n": 10},
    ]}}


@pytest.mark.parametrize("expr", [
    "a + b", "a - b", "a * b", "a / b", "a > 1", "a >= 1", "a < 1",
    "a <= 1", "a == 1", "a != 1", "a > 1 and b < 2", "a or b", "not a",
    "((a + 1) * 2) > 3",
])
def test_valid_expressions_accepted(run, expr):
    out = assert_ok(run, steps_req([{"op": "filter", "where": expr}]))
    assert out["normalized"]["steps"] == [{"op": "filter", "where": expr}]


# ---------- errors ----------

def test_unknown_op_lowercased_in_message_index(run):
    out = assert_err(run, steps_req([
        {"op": "select", "columns": ["a"]},
        {"op": "  Pivot "},
    ]), "UNKNOWN_OP", "pipeline.steps[1].op")
    assert "pivot" in out["message"]


def test_select_missing_columns(run):
    assert_err(run, steps_req([{"op": "select"}]),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].columns")


def test_select_columns_not_array(run):
    assert_err(run, steps_req([{"op": "select", "columns": "id"}]),
               "SCHEMA_VALIDATION_FAILED")


def test_select_columns_non_string_element(run):
    out = assert_err(run, steps_req([{"op": "select", "columns": ["a", 3]}]),
                     "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0].columns")


def test_filter_missing_where(run):
    assert_err(run, steps_req([{"op": "filter"}]),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].where")


def test_filter_where_not_string(run):
    assert_err(run, steps_req([{"op": "filter", "where": 5}]),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].where")


def test_filter_where_whitespace_only(run):
    out = assert_err(run, steps_req([{"op": "filter", "where": "   "}]))
    assert out["path"] == "pipeline.steps[0].where"


def test_map_missing_as(run):
    assert_err(run, steps_req([{"op": "map", "expr": "a + 1"}]),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].as")


def test_map_missing_expr(run):
    assert_err(run, steps_req([{"op": "map", "as": "x"}]),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].expr")


def test_map_as_whitespace_only(run):
    out = assert_err(run, steps_req([{"op": "map", "as": "  ", "expr": "a"}]))
    assert out["path"] == "pipeline.steps[0].as"


def test_rename_missing_fields(run):
    assert_err(run, steps_req([{"op": "rename"}]), "SCHEMA_VALIDATION_FAILED")


def test_rename_from_without_to(run):
    assert_err(run, steps_req([{"op": "rename", "from": "a"}]),
               "SCHEMA_VALIDATION_FAILED")


def test_rename_to_empty_after_trim(run):
    assert_err(run, steps_req([{"op": "rename", "from": "a", "to": "   "}]))


def test_rename_mapping_non_string_value(run):
    assert_err(run, steps_req([{"op": "rename", "mapping": {"a": 1}}]),
               "SCHEMA_VALIDATION_FAILED")


def test_rename_mapping_not_object(run):
    assert_err(run, steps_req([{"op": "rename", "mapping": ["a", "b"]}]),
               "SCHEMA_VALIDATION_FAILED")


def test_limit_missing_n(run):
    assert_err(run, steps_req([{"op": "limit"}]),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_limit_negative(run):
    assert_err(run, steps_req([{"op": "limit", "n": -1}]),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


@pytest.mark.parametrize("n", [1.5, "3"])
def test_limit_non_integer(run, n):
    assert_err(run, steps_req([{"op": "limit", "n": n}]),
               "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_missing_op(run):
    assert_err(run, steps_req([{"columns": ["a"]}]), path="pipeline.steps[0].op")


def test_step_not_object(run):
    out = assert_err(run, steps_req(["select"]), "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0]")


@pytest.mark.parametrize("expr", ["a ^^ b", "a + * b", "(a + b", "a + b)", "a +", "a > > 1"])
def test_bad_expr_filter(run, expr):
    assert_err(run, steps_req([{"op": "filter", "where": expr}]),
               "BAD_EXPR", "pipeline.steps[0].where")


def test_bad_expr_map(run):
    assert_err(run, steps_req([
        {"op": "limit", "n": 1},
        {"op": "map", "as": "x", "expr": "qty ^^ price"},
    ]), "BAD_EXPR", "pipeline.steps[1].expr")


def test_first_error_reported(run):
    assert_err(run, steps_req([
        {"op": "limit", "n": 2},
        {"op": "bogus"},
        {"op": "select"},
    ]), "UNKNOWN_OP", "pipeline.steps[1].op")


def test_missing_dataset(run):
    assert_err(run, {"pipeline": {"steps": []}}, "SCHEMA_VALIDATION_FAILED")


def test_dataset_element_not_object(run):
    assert_err(run, steps_req([], dataset=[{"a": 1}, 5]), "SCHEMA_VALIDATION_FAILED")


def test_dataset_not_array(run):
    assert_err(run, {"pipeline": {"steps": []}, "dataset": {}}, "SCHEMA_VALIDATION_FAILED")


def test_missing_pipeline(run):
    assert_err(run, {"dataset": []}, "SCHEMA_VALIDATION_FAILED")


def test_steps_not_array(run):
    assert_err(run, {"pipeline": {"steps": {}}, "dataset": []}, "SCHEMA_VALIDATION_FAILED")
