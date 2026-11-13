import pytest

EXEC = ("--execute",)


def req(steps, dataset):
    return {"pipeline": {"steps": steps}, "dataset": dataset}


def execute(run, steps, dataset):
    return run(req(steps, dataset), args=EXEC)


def assert_data(r, data, rows_in=None):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "data", "metrics"}, r.json
    assert r.json["status"] == "ok"
    assert r.json["data"] == data
    assert r.json["metrics"]["rows_out"] == len(data)
    if rows_in is not None:
        assert r.json["metrics"]["rows_in"] == rows_in
    return r.json


def assert_error(r, code, path=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "error_code", "message", "path"}
    assert r.json["status"] == "error"
    assert r.json["error_code"] == code, r.json
    assert r.json["message"].startswith("ETL_ERROR:")
    if path is not None:
        assert r.json["path"] == path, r.json
    return r.json


def map_value(run, expr, row):
    """Evaluate expr via a map step on a single row; return the result."""
    r = execute(run, [{"op": "map", "as": "out", "expr": expr}], [row])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    return r.json["data"][0]["out"]


def filter_keeps(run, where, row):
    r = execute(run, [{"op": "filter", "where": where}], [row])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    return len(r.json["data"]) == 1


# ---------- spec examples ----------

def test_example1_pipeline_execution(run):
    r = execute(run, [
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
    j = assert_data(r, [
        {"id": 1, "price": 12.5, "qty": 8, "total": 100},
        {"id": 3, "price": 40, "qty": 3, "total": 120},
    ], rows_in=4)
    assert j["metrics"] == {"rows_in": 4, "rows_out": 2}


def test_example2_missing_column(run):
    r = execute(run, [{"op": "select", "columns": ["id", "price", "missing"]}],
                [{"id": 1, "price": 9.5}])
    j = assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].columns[2]")
    assert "missing" in j["message"]


def test_example3_bad_expr_unsupported_operator(run):
    r = execute(run, [{"op": "map", "as": "bad", "expr": "price ** qty"}],
                [{"price": 10, "qty": 2}])
    j = assert_error(r, "BAD_EXPR", "pipeline.steps[0].expr")
    assert "**" in j["message"]


# ---------- flag behavior ----------

def test_without_execute_flag_returns_normalized(run):
    r = run(req([{"op": "LIMIT", "n": 1}], [{"a": 1}, {"a": 2}]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok", "normalized": {"steps": [{"op": "limit", "n": 1}]}}


def test_execute_output_has_no_normalized(run):
    r = execute(run, [], [{"a": 1}])
    assert r.returncode == 0
    assert "normalized" not in r.json


def test_empty_pipeline_returns_dataset_unchanged(run):
    rows = [{"a": 1, "b": "x"}, {"a": None, "c": [1, 2], "d": {"e": True}}]
    assert_data(execute(run, [], rows), rows, rows_in=2)


def test_empty_dataset(run):
    j = assert_data(execute(run, [{"op": "map", "as": "x", "expr": "a + 1"}], []), [], rows_in=0)
    assert j["metrics"] == {"rows_in": 0, "rows_out": 0}


def test_unknown_top_level_keys_ignored(run):
    body = req([], [{"a": 1}])
    body["extra"] = {"anything": 1}
    assert_data(run(body, args=EXEC), [{"a": 1}])


def test_normalization_applies_before_execution(run):
    r = execute(run, [
        {"op": "  MAP ", "as": " t ", "expr": " a + 1 "},
        {"op": "Rename", "from": " a ", "to": " b "},
    ], [{"a": 1}])
    assert_data(r, [{"b": 1, "t": 2}])


def test_validation_errors_still_reported_in_execute_mode(run):
    r = execute(run, [{"op": "limit", "n": 1}, {"op": "TRANSPOSE"}], [{"a": 1}])
    assert_error(r, "UNKNOWN_OP", "pipeline.steps[1].op")


def test_schema_error_in_execute_mode(run):
    r = execute(run, [{"op": "limit", "n": -1}], [{"a": 1}])
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


# ---------- select ----------

def test_select_column_order_follows_columns(run):
    r = execute(run, [{"op": "select", "columns": ["c", "a"]}],
                [{"a": 1, "b": 2, "c": 3}])
    assert_data(r, [{"c": 3, "a": 1}])
    assert dict(r.pairs)["data"][0] == [("c", 3), ("a", 1)]


def test_select_missing_in_later_row(run):
    r = execute(run, [{"op": "select", "columns": ["a", "b"]}],
                [{"a": 1, "b": 2}, {"a": 3}])
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].columns[1]")


def test_select_missing_column_path_at_later_step(run):
    r = execute(run, [
        {"op": "limit", "n": 5},
        {"op": "select", "columns": ["zzz"]},
    ], [{"a": 1}])
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[1].columns[0]")


def test_select_column_with_null_value_exists(run):
    r = execute(run, [{"op": "select", "columns": ["a"]}], [{"a": None, "b": 1}])
    assert_data(r, [{"a": None}])


# ---------- map ----------

def test_map_adds_field(run):
    r = execute(run, [{"op": "map", "as": "d", "expr": "a - b"}],
                [{"a": 10, "b": 4}])
    assert_data(r, [{"a": 10, "b": 4, "d": 6}])


def test_map_overwrites_existing_field(run):
    r = execute(run, [{"op": "map", "as": "a", "expr": "a * 2"}],
                [{"a": 3, "b": 1}])
    assert_data(r, [{"a": 6, "b": 1}])


def test_map_uses_previous_map_result(run):
    r = execute(run, [
        {"op": "map", "as": "x", "expr": "a + 1"},
        {"op": "map", "as": "y", "expr": "x * 10"},
    ], [{"a": 1}])
    assert_data(r, [{"a": 1, "x": 2, "y": 20}])


def test_map_missing_identifier_is_null(run):
    assert map_value(run, "nope", {"a": 1}) is None


def test_map_boolean_result(run):
    r = execute(run, [{"op": "map", "as": "big", "expr": "a > 5"}],
                [{"a": 10}, {"a": 1}])
    assert_data(r, [{"a": 10, "big": True}, {"a": 1, "big": False}])


# ---------- rename ----------

def test_rename_from_to(run):
    r = execute(run, [{"op": "rename", "from": "a", "to": "z"}], [{"a": 1, "b": 2}])
    assert_data(r, [{"z": 1, "b": 2}])


def test_rename_mapping_multiple(run):
    r = execute(run, [{"op": "rename", "mapping": {"a": "x", "b": "y"}}],
                [{"a": 1, "b": 2, "c": 3}])
    assert_data(r, [{"x": 1, "y": 2, "c": 3}])


def test_rename_multiple_sources_same_target_later_wins(run):
    r = execute(run, [{"op": "rename", "mapping": {"a": "t", "b": "t"}}],
                [{"a": 1, "b": 2, "c": 3}])
    assert_data(r, [{"t": 2, "c": 3}])


def test_rename_onto_existing_field_overwrites(run):
    r = execute(run, [{"op": "rename", "from": "a", "to": "b"}], [{"a": 1, "b": 2}])
    assert_data(r, [{"b": 1}])


def test_rename_missing_source_mapping_path(run):
    r = execute(run, [{"op": "rename", "mapping": {"price": "usd", "cost": "c"}}],
                [{"price": 1}])
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].mapping.cost")


def test_rename_missing_source_from_to(run):
    r = execute(run, [{"op": "rename", "from": "cost", "to": "c"}], [{"price": 1}])
    assert_error(r, "MISSING_COLUMN")


# ---------- filter / limit ----------

def test_filter_keeps_matching_rows_in_order(run):
    rows = [{"a": 5}, {"a": 1}, {"a": 7}, {"a": 3}]
    r = execute(run, [{"op": "filter", "where": "a >= 3"}], rows)
    assert_data(r, [{"a": 5}, {"a": 7}, {"a": 3}], rows_in=4)


def test_filter_on_missing_identifier_drops_rows(run):
    r = execute(run, [{"op": "filter", "where": "nope > 1"}], [{"a": 1}, {"a": 2}])
    assert_data(r, [], rows_in=2)


def test_limit_truncates(run):
    rows = [{"i": i} for i in range(5)]
    assert_data(execute(run, [{"op": "limit", "n": 3}], rows), rows[:3], rows_in=5)


def test_limit_zero(run):
    assert_data(execute(run, [{"op": "limit", "n": 0}], [{"i": 1}]), [], rows_in=1)


def test_limit_larger_than_dataset(run):
    rows = [{"i": 1}, {"i": 2}]
    assert_data(execute(run, [{"op": "limit", "n": 10}], rows), rows)


def test_steps_applied_in_order(run):
    rows = [{"i": i} for i in range(6)]
    r = execute(run, [
        {"op": "limit", "n": 4},
        {"op": "filter", "where": "i > 1"},
    ], rows)
    assert_data(r, [{"i": 2}, {"i": 3}], rows_in=6)


# ---------- expression semantics ----------

@pytest.mark.parametrize("expr,expected", [
    ("1 + 2 * 3", 7),
    ("(1 + 2) * 3", 9),
    ("10 - 4 - 3", 3),
    ("12 / 4 / 3", 1),
    ("7 / 2", 3.5),
    ("2 * 3 + 4 * 5", 26),
    ("a * b + 1", 7),
    ("1 + 2 > 2", True),
    ("1 < 2 && 3 < 2", False),
    ("1 > 2 || 2 > 1", True),
    ("false || true && false", False),
    ("true || false && false", True),
    ("!false", True),
    ("!(1 < 2)", False),
    ("a == 2 && b == 3", True),
    ("a != 2", False),
    ("true", True),
    ("false", False),
    ("null", None),
    ("\"hi\"", "hi"),
    ("2.5", 2.5),
])
def test_expression_evaluation(run, expr, expected):
    v = map_value(run, expr, {"a": 2, "b": 3})
    assert v == expected
    assert type(v) is type(expected) or (
        isinstance(expected, (int, float)) and not isinstance(expected, bool)
        and isinstance(v, (int, float)) and not isinstance(v, bool))


@pytest.mark.parametrize("expr", ["a + n", "n * 2", "n - a", "a / n", "n / 2"])
def test_arithmetic_with_null_is_null(run, expr):
    assert map_value(run, expr, {"a": 2, "n": None}) is None


def test_arithmetic_with_missing_identifier_is_null(run):
    assert map_value(run, "a + missing", {"a": 2}) is None


@pytest.mark.parametrize("expr", ["a / 0", "a / z", "0 / 0"])
def test_division_by_zero_is_null(run, expr):
    assert map_value(run, expr, {"a": 5, "z": 0}) is None


@pytest.mark.parametrize("expr", ["n < 1", "n <= 1", "n > 1", "n >= 1",
                                  "1 > n", "n == 1", "missing > 0"])
def test_comparisons_with_null_false(run, expr):
    assert map_value(run, expr, {"n": None}) is False


@pytest.mark.parametrize("expr,expected", [
    ("n || true", True),
    ("n && true", False),
    ("!n", True),
    ("!missing", True),
    ("missing || false", False),
])
def test_null_is_falsy_in_boolean_ops(run, expr, expected):
    assert map_value(run, expr, {"n": None}) is expected


def test_filter_null_falsy_keeps_with_or(run):
    assert filter_keeps(run, "n || flag", {"n": None, "flag": True})
    assert not filter_keeps(run, "n && flag", {"n": None, "flag": True})
    assert filter_keeps(run, "!n", {"n": None})


@pytest.mark.parametrize("expr", [
    "a == \"1\"",
    "a != \"1\"",
    "s == 1",
    "f == 1",
    "f != 1",
    "a < \"5\"",
    "a <= \"5\"",
    "s > 0",
    "s >= 0",
])
def test_type_mismatch_comparisons_false(run, expr):
    assert map_value(run, expr, {"a": 1, "s": "x", "f": True}) is False


@pytest.mark.parametrize("expr,expected", [
    ("s == \"bob\"", True),
    ("s != \"bob\"", False),
    ("s != \"amy\"", True),
    ("i == 2.0", True),
    ("f == true", True),
    ("f != false", True),
])
def test_same_type_equality(run, expr, expected):
    assert map_value(run, expr, {"s": "bob", "i": 2, "f": True}) is expected


def test_filter_string_equality(run):
    rows = [{"name": "bob"}, {"name": "amy"}, {"name": "bob"}]
    r = execute(run, [{"op": "filter", "where": "name == \"bob\""}], rows)
    assert_data(r, [{"name": "bob"}, {"name": "bob"}], rows_in=3)


# ---------- expression errors ----------

@pytest.mark.parametrize("expr", ["a ** b", "a ^^ b"])
def test_unsupported_operator_in_filter(run, expr):
    r = execute(run, [{"op": "filter", "where": expr}], [{"a": 1, "b": 2}])
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].where")


def test_bad_expr_at_later_step_index(run):
    r = execute(run, [
        {"op": "limit", "n": 1},
        {"op": "map", "as": "x", "expr": "(a + b"},
    ], [{"a": 1, "b": 2}])
    assert_error(r, "BAD_EXPR", "pipeline.steps[1].expr")
