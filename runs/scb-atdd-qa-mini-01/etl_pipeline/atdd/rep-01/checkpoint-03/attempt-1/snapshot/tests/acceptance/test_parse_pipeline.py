import pytest


def req(steps, **extra):
    body = {"pipeline": {"steps": steps}, "dataset": []}
    body.update(extra)
    return body


def assert_ok(res):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    assert res.json["status"] == "ok"
    return res.json["normalized"]["steps"]


def assert_error(res, code=None, path=None):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    out = res.json
    assert out["status"] == "error"
    assert isinstance(out["message"], str)
    assert out["message"].startswith("ETL_ERROR:")
    assert isinstance(out["error_code"], str)
    assert out["error_code"] == out["error_code"].upper()
    assert isinstance(out["path"], str)
    if code is not None:
        assert out["error_code"] == code, out
    if path is not None:
        assert out["path"] == path, out
    return out


# ---------- spec examples ----------

def test_example_select_and_rename_from_to(run):
    res = run(req([
        {"op": "Select", "columns": ["id", "price", "category"]},
        {"op": "rename", "from": "price", "to": "usd_price"},
    ]))
    assert res.returncode == 0
    assert res.json == {
        "status": "ok",
        "normalized": {"steps": [
            {"op": "select", "columns": ["id", "price", "category"]},
            {"op": "rename", "mapping": {"price": "usd_price"}},
        ]},
    }


def test_example_unknown_op(run):
    res = run(req([{"op": "TRANSPOSE"}]))
    out = assert_error(res, "UNKNOWN_OP", "pipeline.steps[0].op")
    assert set(out.keys()) == {"status", "error_code", "message", "path"}


def test_example_empty_pipeline(run):
    res = run(req([]))
    assert res.returncode == 0
    assert res.json == {"status": "ok", "normalized": {"steps": []}}


# ---------- normalization ----------

def test_op_trimmed_and_lowercased(run):
    steps = assert_ok(run(req([{"op": "  LiMiT \t", "n": 3}])))
    assert steps == [{"op": "limit", "n": 3}]


def test_filter_where_trimmed(run):
    steps = assert_ok(run(req([{"op": "FILTER", "where": "  qty > 2  "}])))
    assert steps == [{"op": "filter", "where": "qty > 2"}]


def test_map_expr_and_as_trimmed_and_key_order(run):
    res = run(req([{"op": "map", "expr": " qty * price ", "as": " total "}]))
    steps = assert_ok(res)
    assert steps == [{"op": "map", "as": "total", "expr": "qty * price"}]
    assert list(steps[0].keys()) == ["op", "as", "expr"]


def test_key_order_op_first_then_alphabetical_in_raw_output(run):
    res = run(req([{"expr": "a + 1", "as": "b", "op": "map"}]))
    assert_ok(res)
    raw = res.stdout
    i_op = raw.index('"op"')
    i_as = raw.index('"as"')
    i_expr = raw.index('"expr"')
    assert i_op < i_as < i_expr


def test_select_key_order(run):
    steps = assert_ok(run(req([{"columns": ["a"], "op": "select"}])))
    assert list(steps[0].keys()) == ["op", "columns"]


def test_rename_from_to_trimmed(run):
    steps = assert_ok(run(req([{"op": "rename", "from": "  price ", "to": " usd_price  "}])))
    assert steps == [{"op": "rename", "mapping": {"price": "usd_price"}}]
    assert list(steps[0].keys()) == ["op", "mapping"]


def test_column_names_preserved_exactly(run):
    cols = [" id", "unit price ", "  cat  "]
    steps = assert_ok(run(req([{"op": "select", "columns": cols}])))
    assert steps == [{"op": "select", "columns": cols}]


def test_mapping_keys_and_values_preserved_exactly(run):
    mapping = {" a ": "  b", "unit price": "price "}
    steps = assert_ok(run(req([{"op": "Rename", "mapping": mapping}])))
    assert steps == [{"op": "rename", "mapping": mapping}]


def test_unknown_step_keys_dropped(run):
    steps = assert_ok(run(req([
        {"op": "select", "columns": ["x"], "comment": "hi", "extra": 1},
        {"op": "limit", "n": 0, "foo": {"bar": 1}},
    ])))
    assert steps == [
        {"op": "select", "columns": ["x"]},
        {"op": "limit", "n": 0},
    ]


def test_unknown_top_level_keys_ignored(run):
    body = req([{"op": "limit", "n": 5}], meta={"x": 1}, version="1")
    res = run(body)
    assert res.returncode == 0
    assert res.json == {"status": "ok", "normalized": {"steps": [{"op": "limit", "n": 5}]}}


def test_dataset_with_objects_accepted(run):
    body = {"pipeline": {"steps": [{"op": "select", "columns": ["id"]}]},
            "dataset": [{"id": 1, "price": 2.5}, {"id": 2}]}
    steps = assert_ok(run(body))
    assert steps == [{"op": "select", "columns": ["id"]}]


def test_multi_step_pipeline_order_preserved(run):
    steps = assert_ok(run(req([
        {"op": "filter", "where": "price > 10"},
        {"op": "map", "as": "total", "expr": "qty * price"},
        {"op": "select", "columns": ["id", "total"]},
        {"op": "rename", "mapping": {"total": "sum"}},
        {"op": "limit", "n": 10},
    ])))
    assert [s["op"] for s in steps] == ["filter", "map", "select", "rename", "limit"]
    assert steps[3] == {"op": "rename", "mapping": {"total": "sum"}}


@pytest.mark.parametrize("expr", [
    "qty * price",
    "(qty + 1) * (price - 2) / 3",
    "a > 1 and b < 2",
    "a >= 1 or b <= 2",
    "not (a == 1)",
    "a != b and not c",
    "((a + b) > 10) or (c == 0 and d != 1)",
])
def test_valid_expressions_accepted(run, expr):
    steps = assert_ok(run(req([
        {"op": "filter", "where": expr},
        {"op": "map", "as": "out", "expr": expr},
    ])))
    assert steps[0]["where"] == expr
    assert steps[1]["expr"] == expr


def test_success_output_shape(run):
    res = run(req([{"op": "limit", "n": 1}]))
    assert_ok(res)
    assert set(res.json.keys()) == {"status", "normalized"}
    assert set(res.json["normalized"].keys()) == {"steps"}


# ---------- errors ----------

def test_unknown_op_reported_at_correct_index(run):
    res = run(req([{"op": "select", "columns": ["a"]}, {"op": "  Pivot "}]))
    out = assert_error(res, "UNKNOWN_OP", "pipeline.steps[1].op")
    assert "pivot" in out["message"]


@pytest.mark.parametrize("where", ["qty ^^ 2", "a > > 1", "(a + 1", "a +", "a + * b"])
def test_bad_filter_expression(run, where):
    res = run(req([{"op": "filter", "where": where}]))
    assert_error(res, "BAD_EXPR", "pipeline.steps[0].where")


def test_bad_map_expression(run):
    res = run(req([
        {"op": "select", "columns": ["a"]},
        {"op": "map", "as": "x", "expr": "qty ^^ price"},
    ]))
    assert_error(res, "BAD_EXPR", "pipeline.steps[1].expr")


def test_select_columns_not_array(run):
    res = run(req([{"op": "select", "columns": "id"}]))
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].columns")


def test_select_columns_non_string_element(run):
    res = run(req([{"op": "select", "columns": ["id", 3]}]))
    out = assert_error(res, "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0].columns")


def test_select_missing_columns(run):
    res = run(req([{"op": "limit", "n": 1}, {"op": "limit", "n": 2},
                   {"op": "select"}]))
    assert_error(res, path="pipeline.steps[2].columns")


def test_filter_missing_where(run):
    res = run(req([{"op": "filter"}]))
    assert_error(res, path="pipeline.steps[0].where")


def test_filter_where_not_string(run):
    res = run(req([{"op": "filter", "where": 5}]))
    assert_error(res, path="pipeline.steps[0].where")


def test_filter_where_blank(run):
    res = run(req([{"op": "filter", "where": "   "}]))
    assert_error(res, path="pipeline.steps[0].where")


def test_map_missing_as(run):
    res = run(req([{"op": "map", "expr": "a + 1"}]))
    assert_error(res, path="pipeline.steps[0].as")


def test_map_blank_as(run):
    res = run(req([{"op": "map", "as": "  ", "expr": "a + 1"}]))
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].as")


def test_map_missing_expr(run):
    res = run(req([{"op": "map", "as": "x"}]))
    assert_error(res, path="pipeline.steps[0].expr")


def test_map_blank_expr(run):
    res = run(req([{"op": "map", "as": "x", "expr": " \t "}]))
    assert_error(res, path="pipeline.steps[0].expr")


def test_rename_missing_everything(run):
    res = run(req([{"op": "rename"}]))
    out = assert_error(res)
    assert out["path"].startswith("pipeline.steps[0]")


def test_rename_from_without_to(run):
    res = run(req([{"op": "rename", "from": "a"}]))
    out = assert_error(res)
    assert out["path"].startswith("pipeline.steps[0]")


def test_rename_blank_to(run):
    res = run(req([{"op": "rename", "from": "a", "to": "   "}]))
    assert_error(res, path="pipeline.steps[0].to")


def test_rename_blank_from(run):
    res = run(req([{"op": "rename", "from": " ", "to": "b"}]))
    assert_error(res, path="pipeline.steps[0].from")


def test_rename_mapping_not_object(run):
    res = run(req([{"op": "rename", "mapping": ["a", "b"]}]))
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].mapping")


def test_rename_mapping_non_string_value(run):
    res = run(req([{"op": "rename", "mapping": {"a": 1}}]))
    out = assert_error(res, "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0].mapping")


def test_limit_negative(run):
    res = run(req([{"op": "limit", "n": -1}]))
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


@pytest.mark.parametrize("n", [1.5, "3", None])
def test_limit_non_integer(run, n):
    res = run(req([{"op": "limit", "n": n}]))
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_limit_missing_n(run):
    res = run(req([{"op": "limit"}]))
    assert_error(res, path="pipeline.steps[0].n")


def test_limit_zero_ok(run):
    assert assert_ok(run(req([{"op": "limit", "n": 0}]))) == [{"op": "limit", "n": 0}]


def test_step_missing_op(run):
    res = run(req([{"columns": ["a"]}]))
    assert_error(res, path="pipeline.steps[0].op")


def test_step_not_object(run):
    res = run(req(["select"]))
    out = assert_error(res, "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0]")


def test_missing_dataset(run):
    res = run({"pipeline": {"steps": []}})
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_dataset_not_array(run):
    res = run({"pipeline": {"steps": []}, "dataset": {"a": 1}})
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_dataset_element_not_object(run):
    res = run({"pipeline": {"steps": []}, "dataset": [{"a": 1}, 5]})
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_missing_pipeline(run):
    res = run({"dataset": []})
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_steps_not_array(run):
    res = run({"pipeline": {"steps": {"op": "select"}}, "dataset": []})
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_invalid_json_input(run):
    res = run("{not json")
    assert_error(res)
