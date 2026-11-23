"""Acceptance tests for checkpoint 1: parse & normalize a basic ETL pipeline."""

import pytest


def req(steps, dataset=None, **extra):
    body = {"pipeline": {"steps": steps}, "dataset": [] if dataset is None else dataset}
    body.update(extra)
    return body


def assert_ok(res, expected_steps):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data == {"status": "ok", "normalized": {"steps": expected_steps}}


def assert_error(res, code=None, path=None):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "error"
    assert isinstance(res.data.get("error_code"), str)
    assert isinstance(res.data.get("message"), str)
    assert res.data["message"].startswith("ETL_ERROR:")
    assert "path" in res.data
    if code is not None:
        assert res.data["error_code"] == code, res.data
    if path is not None:
        assert res.data["path"] == path, res.data


# ---------------------------------------------------------------- examples


def test_example_1_normalize_casing_and_rename(run):
    res = run(
        req(
            [
                {"op": "Select", "columns": ["id", "price", "category"]},
                {"op": "rename", "from": "price", "to": "usd_price"},
            ]
        )
    )
    assert_ok(
        res,
        [
            {"op": "select", "columns": ["id", "price", "category"]},
            {"op": "rename", "mapping": {"price": "usd_price"}},
        ],
    )


def test_example_2_unknown_op(run):
    res = run(req([{"op": "TRANSPOSE"}]))
    assert_error(res, "UNKNOWN_OP", "pipeline.steps[0].op")
    assert "transpose" in res.data["message"]


def test_example_3_empty_pipeline(run):
    assert_ok(run(req([])), [])


# ---------------------------------------------------------------- success


def test_all_ops_normalized(run):
    res = run(
        req(
            [
                {"op": " SELECT ", "columns": ["a", " b ", " x "]},
                {"op": "Filter", "where": "  qty > 2 and price <= 10  "},
                {"op": " map", "as": " total ", "expr": " qty * price "},
                {"op": "RENAME", "mapping": {" x ": "y "}},
                {"op": "limit", "n": 5},
            ]
        )
    )
    assert_ok(
        res,
        [
            {"op": "select", "columns": ["a", " b ", " x "]},
            {"op": "filter", "where": "qty > 2 and price <= 10"},
            {"op": "map", "as": "total", "expr": "qty * price"},
            {"op": "rename", "mapping": {" x ": "y "}},
            {"op": "limit", "n": 5},
        ],
    )


def test_rename_from_to_trimmed(run):
    res = run(req([{"op": "rename", "from": " price ", "to": "  usd  "}]))
    assert_ok(res, [{"op": "rename", "mapping": {"price": "usd"}}])


def test_rename_mapping_multiple_keys_preserved(run):
    res = run(req([{"op": "rename", "mapping": {"a": "b", "c d": "e f"}}]))
    assert_ok(res, [{"op": "rename", "mapping": {"a": "b", "c d": "e f"}}])


def test_limit_zero_is_valid(run):
    assert_ok(run(req([{"op": "limit", "n": 0}])), [{"op": "limit", "n": 0}])


def test_unknown_step_keys_dropped(run):
    res = run(
        req(
            [
                {"op": "select", "columns": ["id"], "comment": "hi", "extra": 1},
                {"op": "limit", "n": 1, "foo": "bar"},
            ]
        )
    )
    assert_ok(res, [{"op": "select", "columns": ["id"]}, {"op": "limit", "n": 1}])


def test_unknown_top_level_keys_ignored(run):
    res = run(req([{"op": "limit", "n": 2}], meta={"x": 1}, version="1"))
    assert_ok(res, [{"op": "limit", "n": 2}])


def test_dataset_with_objects_ok(run):
    res = run(req([{"op": "select", "columns": ["id"]}], dataset=[{"id": 1}, {"id": 2}]))
    assert_ok(res, [{"op": "select", "columns": ["id"]}])


def test_key_ordering_op_first_then_alphabetical(run):
    res = run(
        req(
            [
                {"expr": "a + b", "as": "c", "op": "map"},
                {"where": "a > 1", "op": "filter"},
                {"n": 3, "op": "limit"},
                {"columns": ["a"], "op": "select"},
                {"mapping": {"a": "b"}, "op": "rename"},
            ]
        )
    )
    assert res.returncode == 0, (res.stdout, res.stderr)
    steps_pairs = dict(dict(res.pairs)["normalized"])["steps"]
    keys = [[k for k, _ in step] for step in steps_pairs]
    assert keys == [
        ["op", "as", "expr"],
        ["op", "where"],
        ["op", "n"],
        ["op", "columns"],
        ["op", "mapping"],
    ]


@pytest.mark.parametrize(
    "expr",
    [
        "a + b",
        "a - b * c / d",
        "(a + b) * c",
        "a >= 1 and b < 2",
        "a == 1 or b != 2",
        "not (a > 1)",
        "((qty * price) - 3) / 2 > 10 and not flag",
        "price",
        "1",
    ],
)
def test_valid_expressions_accepted(run, expr):
    res = run(req([{"op": "filter", "where": expr}, {"op": "map", "as": "r", "expr": expr}]))
    assert_ok(res, [{"op": "filter", "where": expr}, {"op": "map", "as": "r", "expr": expr}])


# ---------------------------------------------------------------- errors


def test_unknown_op_at_later_index(run):
    res = run(req([{"op": "limit", "n": 1}, {"op": "Pivot"}]))
    assert_error(res, "UNKNOWN_OP", "pipeline.steps[1].op")


@pytest.mark.parametrize(
    "expr",
    ["a ^^ b", "a + * b", "(a + b", "a + b)", "a >", "* a", "a and", "a b"],
)
def test_bad_filter_expression(run, expr):
    res = run(req([{"op": "filter", "where": expr}]))
    assert_error(res, "BAD_EXPR", "pipeline.steps[0].where")


def test_bad_map_expression(run):
    res = run(req([{"op": "select", "columns": ["a"]}, {"op": "map", "as": "t", "expr": "qty ^^ price"}]))
    assert_error(res, "BAD_EXPR", "pipeline.steps[1].expr")


@pytest.mark.parametrize(
    "step,path",
    [
        ({"op": "select", "columns": "id"}, "pipeline.steps[0].columns"),
        ({"op": "select", "columns": ["id", 3]}, None),
        ({"op": "filter", "where": 5}, "pipeline.steps[0].where"),
        ({"op": "filter", "where": "   "}, "pipeline.steps[0].where"),
        ({"op": "map", "as": 1, "expr": "a"}, "pipeline.steps[0].as"),
        ({"op": "map", "as": "  ", "expr": "a"}, "pipeline.steps[0].as"),
        ({"op": "map", "as": "x", "expr": ""}, "pipeline.steps[0].expr"),
        ({"op": "map", "as": "x", "expr": ["a"]}, "pipeline.steps[0].expr"),
        ({"op": "limit", "n": -1}, "pipeline.steps[0].n"),
        ({"op": "limit", "n": "3"}, "pipeline.steps[0].n"),
        ({"op": "limit", "n": 1.5}, "pipeline.steps[0].n"),
        ({"op": "rename", "from": " ", "to": "x"}, "pipeline.steps[0].from"),
        ({"op": "rename", "from": "a", "to": "  "}, "pipeline.steps[0].to"),
        ({"op": "rename", "from": 1, "to": "x"}, "pipeline.steps[0].from"),
        ({"op": "rename", "mapping": {"a": 1}}, None),
        ({"op": "rename", "mapping": ["a", "b"]}, "pipeline.steps[0].mapping"),
    ],
)
def test_schema_validation_wrong_field_values(run, step, path):
    res = run(req([step]))
    assert_error(res, "SCHEMA_VALIDATION_FAILED", path)
    if path is None:
        assert res.data["path"].startswith("pipeline.steps[0]")


@pytest.mark.parametrize(
    "step",
    [
        {"op": "select"},
        {"op": "filter"},
        {"op": "map", "expr": "a"},
        {"op": "map", "as": "x"},
        {"op": "limit"},
        {"op": "rename"},
        {"op": "rename", "from": "a"},
        {"op": "rename", "to": "b"},
    ],
)
def test_missing_required_fields_is_error(run, step):
    res = run(req([{"op": "limit", "n": 1}, step]))
    assert_error(res)
    assert res.data["error_code"] in {"SCHEMA_VALIDATION_FAILED", "MISSING_COLUMN"}
    assert res.data["path"].startswith("pipeline.steps[1]")


def test_step_not_object(run):
    res = run(req([{"op": "limit", "n": 1}, "select"]))
    assert_error(res, "SCHEMA_VALIDATION_FAILED")
    assert res.data["path"].startswith("pipeline.steps[1]")


def test_step_missing_op(run):
    res = run(req([{"columns": ["a"]}]))
    assert_error(res)
    assert res.data["error_code"] in {"SCHEMA_VALIDATION_FAILED", "UNKNOWN_OP"}
    assert res.data["path"].startswith("pipeline.steps[0]")


def test_op_not_string(run):
    res = run(req([{"op": 5}]))
    assert_error(res)
    assert res.data["error_code"] in {"SCHEMA_VALIDATION_FAILED", "UNKNOWN_OP"}
    assert res.data["path"].startswith("pipeline.steps[0]")


def test_missing_dataset(run):
    res = run({"pipeline": {"steps": []}})
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_dataset_not_array(run):
    res = run({"pipeline": {"steps": []}, "dataset": {}})
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_dataset_element_not_object(run):
    res = run({"pipeline": {"steps": []}, "dataset": [{"a": 1}, 2]})
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_missing_pipeline(run):
    res = run({"dataset": []})
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_steps_not_array(run):
    res = run({"pipeline": {"steps": {}}, "dataset": []})
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_invalid_json_input(run):
    res = run("{not json")
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_first_error_reported_in_step_order(run):
    res = run(req([{"op": "limit", "n": 1}, {"op": "filter", "where": "a ^^ b"}, {"op": "nope"}]))
    assert_error(res, "BAD_EXPR", "pipeline.steps[1].where")
