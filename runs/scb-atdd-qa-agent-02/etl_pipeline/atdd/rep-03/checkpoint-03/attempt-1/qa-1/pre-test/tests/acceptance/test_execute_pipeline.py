"""Checkpoint 2: linear ETL executor (--execute flag)."""
import pytest


def body(steps, dataset):
    return {"pipeline": {"steps": steps}, "dataset": dataset}


def assert_ok(r, data=None, rows_in=None):
    assert r.returncode == 0, r.stdout + r.stderr
    j = r.json
    assert isinstance(j, dict), r.stdout
    assert j.get("status") == "ok", j
    assert "normalized" not in j
    assert isinstance(j.get("data"), list)
    assert isinstance(j.get("metrics"), dict)
    assert j["metrics"].get("rows_out") == len(j["data"])
    if rows_in is not None:
        assert j["metrics"].get("rows_in") == rows_in
    if data is not None:
        assert j["data"] == data
    return j


def assert_err(r, code, path=None, message=None):
    assert r.returncode != 0, r.stdout + r.stderr
    j = r.json
    assert isinstance(j, dict), r.stdout
    assert j.get("status") == "error"
    assert j.get("error_code") == code, j
    assert isinstance(j.get("message"), str) and j["message"].startswith("ETL_ERROR:")
    if path is not None:
        assert j.get("path") == path, j
    if message is not None:
        assert j["message"] == message
    assert "data" not in j
    return j


def map_value(run_exec, expr, row):
    """Evaluate expr via a map step on a single row and return the result."""
    r = run_exec(body([{"op": "map", "as": "out", "expr": expr}], [row]))
    j = assert_ok(r, rows_in=1)
    assert len(j["data"]) == 1
    assert "out" in j["data"][0]
    return j["data"][0]["out"]


def filter_keeps(run_exec, expr, row):
    r = run_exec(body([{"op": "filter", "where": expr}], [row]))
    j = assert_ok(r, rows_in=1)
    return len(j["data"]) == 1


# ---------- spec examples ----------

EXAMPLE1 = body(
    [
        {"op": "select", "columns": ["id", "price", "qty"]},
        {"op": "map", "as": "total", "expr": "price * qty"},
        {"op": "filter", "where": "total >= 100"},
        {"op": "limit", "n": 2},
    ],
    [
        {"id": 1, "price": 12.5, "qty": 8},
        {"id": 2, "price": 5, "qty": 10},
        {"id": 3, "price": 40, "qty": 3},
        {"id": 4, "price": 20, "qty": 4},
    ],
)


def test_example_pipeline_execution(run_exec):
    r = run_exec(EXAMPLE1)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {
        "status": "ok",
        "data": [
            {"id": 1, "price": 12.5, "qty": 8, "total": 100},
            {"id": 3, "price": 40, "qty": 3, "total": 120},
        ],
        "metrics": {"rows_in": 4, "rows_out": 2},
    }


def test_example_map_appends_new_column_last(run_exec):
    r = run_exec(EXAMPLE1)
    assert r.returncode == 0, r.stdout + r.stderr
    top = dict(r.ordered)
    rows = top["data"]
    for row in rows:
        assert [k for k, _ in row] == ["id", "price", "qty", "total"]


def test_example_missing_column(run_exec):
    r = run_exec(body([{"op": "select", "columns": ["id", "price", "missing"]}],
                      [{"id": 1, "price": 9.5}]))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[0].columns[2]",
               "ETL_ERROR: column 'missing' not found in row")
    assert set(r.json) == {"status", "error_code", "message", "path"}


def test_example_bad_expr(run_exec):
    r = run_exec(body([{"op": "map", "as": "bad", "expr": "price ** qty"}],
                      [{"price": 10, "qty": 2}]))
    assert_err(r, "BAD_EXPR", "pipeline.steps[0].expr",
               "ETL_ERROR: unsupported operator '**'")


# ---------- flag behaviour ----------

def test_without_execute_flag_still_normalizes(run):
    r = run(EXAMPLE1)
    assert r.returncode == 0, r.stdout + r.stderr
    j = r.json
    assert j["status"] == "ok"
    assert "normalized" in j
    assert "data" not in j and "metrics" not in j


def test_execute_empty_pipeline_returns_dataset(run_exec):
    ds = [{"a": 1}, {"b": "x", "c": None}]
    j = assert_ok(run_exec(body([], ds)), ds, rows_in=2)
    assert j["metrics"] == {"rows_in": 2, "rows_out": 2}


def test_execute_empty_dataset(run_exec):
    j = assert_ok(run_exec(body([{"op": "select", "columns": ["a"]},
                                 {"op": "filter", "where": "a > 1"}], [])), [], rows_in=0)
    assert j["metrics"] == {"rows_in": 0, "rows_out": 0}


def test_execute_unknown_top_level_keys_ignored(run_exec):
    req = body([{"op": "limit", "n": 1}], [{"a": 1}, {"a": 2}])
    req["extra"] = {"anything": True}
    assert_ok(run_exec(req), [{"a": 1}], rows_in=2)


def test_execute_dataset_row_not_object(run_exec):
    r = run_exec(body([], [{"a": 1}, [1, 2]]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


def test_execute_schema_error_still_reported(run_exec):
    r = run_exec(body([{"op": "limit", "n": -1}], [{"a": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_execute_normalizes_op_names(run_exec):
    r = run_exec(body([{"op": " LIMIT ", "n": 1}], [{"a": 1}, {"a": 2}]))
    assert_ok(r, [{"a": 1}], rows_in=2)


# ---------- select ----------

def test_select_output_order_follows_columns(run_exec):
    r = run_exec(body([{"op": "select", "columns": ["c", "a"]}],
                      [{"a": 1, "b": 2, "c": 3}]))
    assert_ok(r, [{"c": 3, "a": 1}], rows_in=1)
    row = dict(r.ordered)["data"][0]
    assert [k for k, _ in row] == ["c", "a"]


def test_select_missing_column_in_later_row(run_exec):
    r = run_exec(body([{"op": "limit", "n": 10},
                       {"op": "select", "columns": ["id", "x"]}],
                      [{"id": 1, "x": 1}, {"id": 2}]))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[1].columns[1]")


def test_select_null_value_column_exists(run_exec):
    r = run_exec(body([{"op": "select", "columns": ["a"]}], [{"a": None, "b": 1}]))
    assert_ok(r, [{"a": None}])


def test_select_column_created_by_map(run_exec):
    r = run_exec(body([{"op": "map", "as": "t", "expr": "a + 1"},
                       {"op": "select", "columns": ["t"]}], [{"a": 1}, {"a": 2}]))
    assert_ok(r, [{"t": 2}, {"t": 3}], rows_in=2)


def test_select_removed_column_later_missing(run_exec):
    r = run_exec(body([{"op": "select", "columns": ["a"]},
                       {"op": "select", "columns": ["a", "b"]}], [{"a": 1, "b": 2}]))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[1].columns[1]")


# ---------- map ----------

def test_map_overwrites_existing_field(run_exec):
    r = run_exec(body([{"op": "map", "as": "price", "expr": "price * 2"}],
                      [{"id": 1, "price": 5}]))
    j = assert_ok(r, [{"id": 1, "price": 10}])
    assert len(j["data"][0]) == 2


def test_map_missing_identifier_is_null(run_exec):
    assert map_value(run_exec, "nope", {"a": 1}) is None


def test_map_bad_expr_operator_caret(run_exec):
    r = run_exec(body([{"op": "map", "as": "x", "expr": "a ^^ b"}], [{"a": 1, "b": 2}]))
    j = assert_err(r, "BAD_EXPR", "pipeline.steps[0].expr")
    assert "^^" in j["message"]


def test_filter_bad_expr_path(run_exec):
    r = run_exec(body([{"op": "limit", "n": 1}, {"op": "filter", "where": "a ** 2 > 1"}],
                      [{"a": 1}]))
    assert_err(r, "BAD_EXPR", "pipeline.steps[1].where")


def test_bad_expr_with_empty_dataset(run_exec):
    r = run_exec(body([{"op": "filter", "where": "a ** 2"}], []))
    assert_err(r, "BAD_EXPR", "pipeline.steps[0].where")


# ---------- rename ----------

def test_rename_from_to(run_exec):
    r = run_exec(body([{"op": "rename", "from": "price", "to": "usd"}],
                      [{"id": 1, "price": 5}]))
    assert_ok(r, [{"id": 1, "usd": 5}])


def test_rename_mapping_multiple(run_exec):
    r = run_exec(body([{"op": "rename", "mapping": {"a": "x", "b": "y"}}],
                      [{"a": 1, "b": 2, "c": 3}]))
    assert_ok(r, [{"x": 1, "y": 2, "c": 3}])


def test_rename_later_mapping_overwrites_same_target(run_exec):
    r = run_exec(body([{"op": "rename", "mapping": {"a": "t", "b": "t"}}],
                      [{"a": 1, "b": 2}]))
    assert_ok(r, [{"t": 2}])


def test_rename_missing_source(run_exec):
    r = run_exec(body([{"op": "rename", "mapping": {"cost": "price"}}],
                      [{"id": 1, "price": 10}]))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[0].mapping.cost")


def test_rename_source_removed_by_select(run_exec):
    r = run_exec(body([{"op": "select", "columns": ["id"]},
                       {"op": "rename", "mapping": {"price": "p"}}],
                      [{"id": 1, "price": 10}]))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[1].mapping.price")


def test_rename_then_filter_uses_new_name(run_exec):
    r = run_exec(body([{"op": "rename", "from": "p", "to": "price"},
                       {"op": "filter", "where": "price > 1"}],
                      [{"p": 1}, {"p": 2}]))
    assert_ok(r, [{"price": 2}], rows_in=2)


# ---------- limit ----------

def test_limit_zero(run_exec):
    assert_ok(run_exec(body([{"op": "limit", "n": 0}], [{"a": 1}, {"a": 2}])), [], rows_in=2)


def test_limit_larger_than_dataset(run_exec):
    ds = [{"a": 1}, {"a": 2}]
    assert_ok(run_exec(body([{"op": "limit", "n": 50}], ds)), ds, rows_in=2)


def test_limit_before_filter_order_matters(run_exec):
    ds = [{"a": 1}, {"a": 5}, {"a": 7}]
    r = run_exec(body([{"op": "limit", "n": 2}, {"op": "filter", "where": "a > 3"}], ds))
    assert_ok(r, [{"a": 5}], rows_in=3)


# ---------- filter ----------

def test_filter_preserves_order(run_exec):
    ds = [{"a": 3}, {"a": 1}, {"a": 4}, {"a": 1}, {"a": 5}]
    r = run_exec(body([{"op": "filter", "where": "a != 1"}], ds))
    assert_ok(r, [{"a": 3}, {"a": 4}, {"a": 5}], rows_in=5)


def test_filter_missing_identifier_drops_rows(run_exec):
    r = run_exec(body([{"op": "filter", "where": "missing > 0"}], [{"a": 1}]))
    assert_ok(r, [], rows_in=1)


def test_filter_string_equality(run_exec):
    ds = [{"name": "bob"}, {"name": "alice"}]
    r = run_exec(body([{"op": "filter", "where": 'name == "bob"'}], ds))
    assert_ok(r, [{"name": "bob"}], rows_in=2)


# ---------- expression evaluation ----------

@pytest.mark.parametrize("expr,expected", [
    ("1 + 2 * 3", 7),
    ("(1 + 2) * 3", 9),
    ("10 - 4 - 3", 3),
    ("12 / 4 / 3", 1),
    ("7 / 2", 3.5),
    ("-a + 10", 7),
    ("a * b", 12),
    ("2.5 * 2", 5),
])
def test_arithmetic(run_exec, expr, expected):
    assert map_value(run_exec, expr, {"a": 3, "b": 4}) == expected


@pytest.mark.parametrize("expr", ["n + 1", "1 - n", "n * 2", "n / 2", "2 / n", "missing * 3"])
def test_arithmetic_with_null_is_null(run_exec, expr):
    assert map_value(run_exec, expr, {"n": None}) is None


@pytest.mark.parametrize("expr", ["a / 0", "a / z", "0 / 0"])
def test_division_by_zero_is_null(run_exec, expr):
    assert map_value(run_exec, expr, {"a": 5, "z": 0}) is None


@pytest.mark.parametrize("expr,expected", [
    ("a < b", True), ("a <= 3", True), ("a > b", False), ("b >= 4", True),
    ("a == 3", True), ("a != 3", False), ("a != b", True),
    ("s == \"x\"", True), ("s < \"y\"", True), ("s > \"y\"", False),
    ("t == true", True), ("f == false", True),
])
def test_comparisons(run_exec, expr, expected):
    row = {"a": 3, "b": 4, "s": "x", "t": True, "f": False}
    assert map_value(run_exec, expr, row) is expected


@pytest.mark.parametrize("expr", [
    "n == null", "n != null", "n < 1", "n >= 0", "a == n", "a != n",
    "missing == null", "missing != 1", "a > null",
])
def test_comparisons_with_null_are_false(run_exec, expr):
    assert map_value(run_exec, expr, {"a": 1, "n": None}) is False


@pytest.mark.parametrize("expr", [
    'a == "1"', 'a != "1"', 'a < "2"', 'a >= "0"', "t == 1", "t != 1", "a > t",
])
def test_type_mismatch_is_false(run_exec, expr):
    assert map_value(run_exec, expr, {"a": 1, "t": True}) is False


@pytest.mark.parametrize("expr,expected", [
    ("t && t", True), ("t && f", False), ("f || t", True), ("f || f", False),
    ("!f", True), ("!t", False), ("!n", True), ("n || t", True), ("n && t", False),
    ("!missing", True), ("t || f && f", True), ("(t || f) && f", False),
    ("!(a > 1)", True), ("a > 0 && a < 2", True), ("a == 2 || a == 1", True),
])
def test_boolean_operators(run_exec, expr, expected):
    row = {"t": True, "f": False, "n": None, "a": 1}
    assert map_value(run_exec, expr, row) is expected


def test_comparison_binds_tighter_than_and(run_exec):
    assert filter_keeps(run_exec, "a + 1 > 1 && b * 2 == 4", {"a": 1, "b": 2})
    assert not filter_keeps(run_exec, "a + 1 > 1 && b * 2 == 5", {"a": 1, "b": 2})


def test_literals(run_exec):
    assert map_value(run_exec, "null", {}) is None
    assert map_value(run_exec, "true", {}) is True
    assert map_value(run_exec, '"hi"', {}) == "hi"
    assert map_value(run_exec, "42", {}) == 42


def test_filter_null_where_value_falsy(run_exec):
    assert not filter_keeps(run_exec, "n", {"n": None})
    assert filter_keeps(run_exec, "t", {"t": True})
