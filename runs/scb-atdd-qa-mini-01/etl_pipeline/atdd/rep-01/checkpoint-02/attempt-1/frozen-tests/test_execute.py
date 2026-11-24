"""Checkpoint 2: linear ETL executor (``--execute``)."""

import pytest


def execute(run, steps, dataset):
    return run({"pipeline": {"steps": steps}, "dataset": dataset}, args=["--execute"])


def assert_ok(res, rows_in=None):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    out = res.json
    assert out["status"] == "ok", out
    assert "normalized" not in out
    assert isinstance(out["data"], list)
    assert out["metrics"]["rows_out"] == len(out["data"])
    if rows_in is not None:
        assert out["metrics"]["rows_in"] == rows_in
    return out["data"]


def assert_error(res, code, path=None):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    out = res.json
    assert out["status"] == "error"
    assert out["error_code"] == code, out
    assert isinstance(out["message"], str)
    assert out["message"].startswith("ETL_ERROR:"), out
    if path is not None:
        assert out["path"] == path, out
    assert "data" not in out
    return out


def eval_map(run, expr, row):
    """Evaluate expr on a single row via map and return the produced value."""
    data = assert_ok(execute(run, [{"op": "map", "as": "out", "expr": expr}], [row]))
    assert len(data) == 1
    return data[0]["out"]


def filter_keeps(run, where, row):
    data = assert_ok(execute(run, [{"op": "filter", "where": where}], [row]))
    return len(data) == 1


# ---------- spec examples ----------

def test_example_pipeline_execution(run):
    res = execute(run, [
        {"op": "select", "columns": ["id", "price", "qty"]},
        {"op": "map", "as": "total", "expr": "price * qty"},
        {"op": "filter", "where": "total >= 100"},
        {"op": "limit", "n": 2},
    ], [
        {"id": 1, "price": 12.5, "qty": 8},
        {"id": 2, "price": 5, "qty": 10},
        {"id": 3, "price": 40, "qty": 3},
        {"id": 4, "price": 20, "qty": 4},
    ])
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {
        "status": "ok",
        "data": [
            {"id": 1, "price": 12.5, "qty": 8, "total": 100},
            {"id": 3, "price": 40, "qty": 3, "total": 120},
        ],
        "metrics": {"rows_in": 4, "rows_out": 2},
    }
    assert [list(r.keys()) for r in res.json["data"]] == [["id", "price", "qty", "total"]] * 2


def test_example_missing_column(run):
    res = execute(run, [{"op": "select", "columns": ["id", "price", "missing"]}],
                  [{"id": 1, "price": 9.5}])
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.json == {
        "status": "error",
        "error_code": "MISSING_COLUMN",
        "message": "ETL_ERROR: column 'missing' not found in row",
        "path": "pipeline.steps[0].columns[2]",
    }


def test_example_bad_expr(run):
    res = execute(run, [{"op": "map", "as": "bad", "expr": "price ** qty"}],
                  [{"price": 10, "qty": 2}])
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.json == {
        "status": "error",
        "error_code": "BAD_EXPR",
        "message": "ETL_ERROR: unsupported operator '**'",
        "path": "pipeline.steps[0].expr",
    }


# ---------- flag behaviour ----------

def test_without_execute_flag_returns_normalized(run):
    res = run({"pipeline": {"steps": [{"op": "limit", "n": 1}]}, "dataset": [{"a": 1}, {"a": 2}]})
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {"status": "ok", "normalized": {"steps": [{"op": "limit", "n": 1}]}}


def test_execute_output_keys(run):
    res = execute(run, [], [{"a": 1}])
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert set(res.json.keys()) == {"status", "data", "metrics"}
    assert res.json == {"status": "ok", "data": [{"a": 1}], "metrics": {"rows_in": 1, "rows_out": 1}}


def test_execute_empty_dataset(run):
    res = execute(run, [{"op": "map", "as": "x", "expr": "a + 1"}], [])
    assert res.json == {"status": "ok", "data": [], "metrics": {"rows_in": 0, "rows_out": 0}}


def test_execute_unknown_top_level_keys_ignored(run):
    res = run({"pipeline": {"steps": []}, "dataset": [{"a": 1}], "extra": 5}, args=["--execute"])
    assert assert_ok(res, rows_in=1) == [{"a": 1}]


def test_execute_schema_error_still_reported(run):
    res = execute(run, [{"op": "limit", "n": -1}], [{"a": 1}])
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_execute_unknown_op_still_reported(run):
    res = execute(run, [{"op": "transpose"}], [{"a": 1}])
    assert_error(res, "UNKNOWN_OP", "pipeline.steps[0].op")


def test_execute_dataset_row_not_object(run):
    res = execute(run, [], [{"a": 1}, 3])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


# ---------- select ----------

def test_select_column_order_follows_columns(run):
    data = assert_ok(execute(run, [{"op": "select", "columns": ["c", "a"]}],
                             [{"a": 1, "b": 2, "c": 3}, {"a": 4, "b": 5, "c": 6}]), rows_in=2)
    assert data == [{"c": 3, "a": 1}, {"c": 6, "a": 4}]
    assert [list(r.keys()) for r in data] == [["c", "a"], ["c", "a"]]


def test_select_missing_in_some_row(run):
    res = execute(run, [{"op": "select", "columns": ["id", "price"]}],
                  [{"id": 1, "price": 2}, {"id": 2}])
    assert_error(res, "MISSING_COLUMN", "pipeline.steps[0].columns[1]")


def test_select_missing_after_earlier_select(run):
    res = execute(run, [
        {"op": "select", "columns": ["id"]},
        {"op": "select", "columns": ["id", "price"]},
    ], [{"id": 1, "price": 2}])
    assert_error(res, "MISSING_COLUMN", "pipeline.steps[1].columns[1]")


def test_select_column_created_by_map(run):
    data = assert_ok(execute(run, [
        {"op": "map", "as": "t", "expr": "a + 1"},
        {"op": "select", "columns": ["t"]},
    ], [{"a": 1}]))
    assert data == [{"t": 2}]


def test_select_keeps_null_values(run):
    data = assert_ok(execute(run, [{"op": "select", "columns": ["a"]}], [{"a": None, "b": 1}]))
    assert data == [{"a": None}]


# ---------- map ----------

def test_map_adds_column(run):
    data = assert_ok(execute(run, [{"op": "map", "as": "total", "expr": "price * qty"}],
                             [{"price": 5, "qty": 10}, {"price": 2.5, "qty": 2}]))
    assert data == [{"price": 5, "qty": 10, "total": 50}, {"price": 2.5, "qty": 2, "total": 5}]


def test_map_overwrites_existing(run):
    data = assert_ok(execute(run, [{"op": "map", "as": "price", "expr": "price * 2"}],
                             [{"id": 1, "price": 5}]))
    assert data == [{"id": 1, "price": 10}]


def test_map_missing_identifier_is_null(run):
    data = assert_ok(execute(run, [{"op": "map", "as": "t", "expr": "nope + 1"}], [{"a": 1}]))
    assert data == [{"a": 1, "t": None}]


def test_map_string_literal(run):
    assert eval_map(run, '"hello"', {"a": 1}) == "hello"


@pytest.mark.parametrize("expr,expected", [
    ("1 + 2 * 3", 7),
    ("(1 + 2) * 3", 9),
    ("10 - 4 - 3", 3),
    ("12 / 3 / 2", 2),
    ("7 / 2", 3.5),
    ("a * b + c", 7),
    ("a + b * c", 7),
    ("1 + 2 == 3", True),
    ("1 < 2 && 3 < 2", False),
    ("1 < 2 || 3 < 2", True),
    ("false || true && false", False),
    ("(false || true) && false", False),
    ("true || true && false", True),
    ("!true", False),
    ("!(1 > 2)", True),
    ("!false && true", True),
    ("true", True),
    ("false", False),
    ("null", None),
])
def test_expression_evaluation(run, expr, expected):
    got = eval_map(run, expr, {"a": 1, "b": 2, "c": 3})
    if isinstance(expected, bool) or expected is None:
        assert got is expected, got
    else:
        assert got == expected


# ---------- null handling ----------

@pytest.mark.parametrize("expr", [
    "a + 1", "1 - a", "a * 2", "a / 2", "2 / a", "missing * 3", "(a + 1) * 2",
])
def test_null_arithmetic(run, expr):
    assert eval_map(run, expr, {"a": None}) is None


@pytest.mark.parametrize("expr", ["5 / 0", "x / 0", "x / y"])
def test_division_by_zero_is_null(run, expr):
    assert eval_map(run, expr, {"x": 5, "y": 0}) is None


def test_division_by_zero_does_not_fail_pipeline(run):
    data = assert_ok(execute(run, [{"op": "map", "as": "r", "expr": "a / b"}],
                             [{"a": 1, "b": 0}, {"a": 4, "b": 2}]), rows_in=2)
    assert data == [{"a": 1, "b": 0, "r": None}, {"a": 4, "b": 2, "r": 2}]


@pytest.mark.parametrize("expr", [
    "a < 1", "a <= 1", "a > 1", "a >= 1", "a == 1", "1 == a", "missing > 0", "missing < 0",
])
def test_null_comparisons_false(run, expr):
    assert eval_map(run, expr, {"a": None}) is False


@pytest.mark.parametrize("expr,expected", [
    ("!a", True),
    ("a || true", True),
    ("a || false", False),
    ("a && true", False),
    ("!missing", True),
])
def test_null_is_falsy_in_boolean_ops(run, expr, expected):
    assert eval_map(run, expr, {"a": None}) is expected


# ---------- type semantics ----------

@pytest.mark.parametrize("expr,expected", [
    ('s == "1"', True),
    ("s == 1", False),
    ('n == "1"', False),
    ("n == 1", True),
    ("n != 2", True),
    ('s != "2"', True),
    ('s != "1"', False),
    ("s != 1", False),
    ("s < 5", False),
    ("s > 0", False),
    ("s >= 0", False),
    ("s <= 5", False),
    ("b == true", True),
    ("b == 1", False),
    ('name == "bob"', True),
    ('name != "bob"', False),
])
def test_type_semantics(run, expr, expected):
    row = {"s": "1", "n": 1, "b": True, "name": "bob"}
    assert eval_map(run, expr, row) is expected


# ---------- filter ----------

def test_filter_keeps_matching_rows_in_order(run):
    data = assert_ok(execute(run, [{"op": "filter", "where": "qty > 2"}],
                             [{"id": 1, "qty": 3}, {"id": 2, "qty": 1}, {"id": 3, "qty": 5}]),
                     rows_in=3)
    assert data == [{"id": 1, "qty": 3}, {"id": 3, "qty": 5}]


def test_filter_null_comparison_drops_row(run):
    data = assert_ok(execute(run, [{"op": "filter", "where": "qty > 2"}],
                             [{"id": 1, "qty": None}, {"id": 2}, {"id": 3, "qty": 5}]), rows_in=3)
    assert data == [{"id": 3, "qty": 5}]


def test_filter_logical_operators(run):
    rows = [{"id": i, "a": i % 2 == 0, "v": i} for i in range(6)]
    data = assert_ok(execute(run, [{"op": "filter", "where": "a && v > 1 || v == 1"}], rows))
    assert [r["id"] for r in data] == [1, 2, 4]


def test_filter_not_on_missing_field_keeps_row(run):
    assert filter_keeps(run, "!flag", {"id": 1})


def test_filter_boolean_field(run):
    data = assert_ok(execute(run, [{"op": "filter", "where": "active"}],
                             [{"id": 1, "active": True}, {"id": 2, "active": False},
                              {"id": 3, "active": None}]))
    assert data == [{"id": 1, "active": True}]


def test_filter_string_equality(run):
    data = assert_ok(execute(run, [{"op": "filter", "where": 'cat == "x"'}],
                             [{"cat": "x"}, {"cat": "y"}, {"cat": None}]))
    assert data == [{"cat": "x"}]


def test_filter_type_mismatch_drops(run):
    data = assert_ok(execute(run, [{"op": "filter", "where": "v >= 1"}],
                             [{"v": "5"}, {"v": 5}]))
    assert data == [{"v": 5}]


def test_filter_on_mapped_column(run):
    data = assert_ok(execute(run, [
        {"op": "map", "as": "t", "expr": "a * 2"},
        {"op": "filter", "where": "t == 4"},
    ], [{"a": 1}, {"a": 2}]))
    assert data == [{"a": 2, "t": 4}]


# ---------- rename ----------

def test_rename_from_to(run):
    data = assert_ok(execute(run, [{"op": "rename", "from": "price", "to": "cost"}],
                             [{"id": 1, "price": 5}]))
    assert data == [{"id": 1, "cost": 5}]


def test_rename_mapping_multiple(run):
    data = assert_ok(execute(run, [{"op": "rename", "mapping": {"a": "x", "b": "y"}}],
                             [{"a": 1, "b": 2, "c": 3}]))
    assert data == [{"x": 1, "y": 2, "c": 3}]


def test_rename_same_target_later_wins(run):
    data = assert_ok(execute(run, [{"op": "rename", "mapping": {"a": "t", "b": "t"}}],
                             [{"a": 1, "b": 2}]))
    assert data == [{"t": 2}]


def test_rename_missing_source_mapping(run):
    res = execute(run, [{"op": "rename", "mapping": {"cost": "price"}}], [{"id": 1}])
    assert_error(res, "MISSING_COLUMN", "pipeline.steps[0].mapping.cost")


def test_rename_missing_source_in_later_row(run):
    res = execute(run, [{"op": "rename", "mapping": {"cost": "price"}}],
                  [{"id": 1, "cost": 2}, {"id": 2}])
    assert_error(res, "MISSING_COLUMN", "pipeline.steps[0].mapping.cost")


def test_rename_missing_source_from_to(run):
    res = execute(run, [{"op": "rename", "from": "cost", "to": "price"}], [{"id": 1}])
    out = assert_error(res, "MISSING_COLUMN")
    assert out["path"].startswith("pipeline.steps[0]")


def test_rename_then_expression_uses_new_name(run):
    data = assert_ok(execute(run, [
        {"op": "rename", "from": "p", "to": "price"},
        {"op": "map", "as": "old", "expr": "p"},
        {"op": "map", "as": "dbl", "expr": "price * 2"},
    ], [{"p": 3}]))
    assert data == [{"price": 3, "old": None, "dbl": 6}]


# ---------- limit ----------

@pytest.mark.parametrize("n,expected_ids", [(0, []), (1, [1]), (3, [1, 2, 3]), (10, [1, 2, 3])])
def test_limit(run, n, expected_ids):
    res = execute(run, [{"op": "limit", "n": n}], [{"id": 1}, {"id": 2}, {"id": 3}])
    data = assert_ok(res, rows_in=3)
    assert [r["id"] for r in data] == expected_ids
    assert res.json["metrics"] == {"rows_in": 3, "rows_out": len(expected_ids)}


# ---------- expression errors ----------

@pytest.mark.parametrize("expr", ["a ** b", "a ^^ b", "a +", "(a + 1", "a b"])
def test_bad_expr_in_map(run, expr):
    res = execute(run, [{"op": "map", "as": "x", "expr": expr}], [{"a": 1, "b": 2}])
    assert_error(res, "BAD_EXPR", "pipeline.steps[0].expr")


def test_bad_expr_in_filter_later_step(run):
    res = execute(run, [{"op": "limit", "n": 5}, {"op": "filter", "where": "a ^^ 2"}], [{"a": 1}])
    assert_error(res, "BAD_EXPR", "pipeline.steps[1].where")


def test_bad_expr_unsupported_operator_message(run):
    res = execute(run, [{"op": "filter", "where": "a ^^ 2"}], [{"a": 1}])
    out = assert_error(res, "BAD_EXPR", "pipeline.steps[0].where")
    assert "^^" in out["message"]


# ---------- new operators accepted in parse-only mode ----------

@pytest.mark.parametrize("expr", ["a && b", "a || b", "!a", "!(a > 1) && b != null", "a == true"])
def test_new_operators_valid_without_execute(run, expr):
    res = run({"pipeline": {"steps": [{"op": "filter", "where": expr}]}, "dataset": []})
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {"status": "ok", "normalized": {"steps": [{"op": "filter", "where": expr}]}}
