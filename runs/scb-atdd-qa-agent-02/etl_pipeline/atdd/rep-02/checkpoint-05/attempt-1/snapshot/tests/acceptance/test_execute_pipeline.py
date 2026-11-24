"""Checkpoint 2: linear ETL executor (`--execute`)."""
import pytest

SCHEMA = "SCHEMA_VALIDATION_FAILED"


def req(steps, dataset):
    return {"pipeline": {"steps": steps}, "dataset": dataset}


def assert_data(r, data, rows_in):
    assert r.returncode == 0, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "ok", r.stdout
    assert "normalized" not in r.json
    assert r.json.get("data") == data
    assert r.json.get("metrics") == {"rows_in": rows_in, "rows_out": len(data)}


def assert_error(r, code, path=None, message=None):
    assert r.returncode != 0, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "error"
    assert r.json.get("error_code") == code, r.stdout
    assert isinstance(r.json.get("message"), str)
    assert r.json["message"].startswith("ETL_ERROR:")
    if path is not None:
        assert r.json.get("path") == path, r.stdout
    if message is not None:
        assert r.json["message"] == message


def filt(where, dataset):
    return req([{"op": "filter", "where": where}], dataset)


def mapped(expr, row):
    return req([{"op": "map", "as": "out", "expr": expr}], [row])


def map_value(execute, expr, row):
    r = execute(mapped(expr, row))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json["status"] == "ok", r.stdout
    assert len(r.json["data"]) == 1
    return r.json["data"][0]["out"]


# ---------- spec examples ----------

EXAMPLE1 = req(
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


def test_example1_execution(execute):
    r = execute(EXAMPLE1)
    assert_data(r, [
        {"id": 1, "price": 12.5, "qty": 8, "total": 100},
        {"id": 3, "price": 40, "qty": 3, "total": 120},
    ], rows_in=4)
    assert set(r.json) == {"status", "data", "metrics"}


def test_example1_map_appends_column_last(execute):
    r = execute(EXAMPLE1)
    rows = dict(r.pairs)["data"]
    assert [k for k, _ in rows[0]] == ["id", "price", "qty", "total"]


def test_example2_missing_column(execute):
    r = execute(req([{"op": "select", "columns": ["id", "price", "missing"]}],
                    [{"id": 1, "price": 9.5}]))
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].columns[2]",
                 "ETL_ERROR: column 'missing' not found in row")


def test_example3_unsupported_operator(execute):
    r = execute(req([{"op": "map", "as": "bad", "expr": "price ** qty"}],
                    [{"price": 10, "qty": 2}]))
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].expr",
                 "ETL_ERROR: unsupported operator '**'")


# ---------- flag behavior ----------

def test_without_flag_returns_normalized(run):
    r = run(EXAMPLE1)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json["status"] == "ok"
    assert "normalized" in r.json
    assert "data" not in r.json and "metrics" not in r.json


def test_empty_pipeline_returns_dataset(execute):
    ds = [{"a": 1}, {"b": "x", "c": None}]
    assert_data(execute(req([], ds)), ds, rows_in=2)


def test_empty_dataset(execute):
    r = execute(req([{"op": "map", "as": "t", "expr": "a + 1"},
                     {"op": "limit", "n": 3}], []))
    assert_data(r, [], rows_in=0)


def test_unknown_top_level_keys_ignored(execute):
    payload = req([{"op": "limit", "n": 1}], [{"a": 1}, {"a": 2}])
    payload["extra"] = {"x": 1}
    assert_data(execute(payload), [{"a": 1}], rows_in=2)


def test_op_case_insensitive_in_execution(execute):
    r = execute(req([{"op": " LIMIT ", "n": 1}], [{"a": 1}, {"a": 2}]))
    assert_data(r, [{"a": 1}], rows_in=2)


# ---------- select ----------

def test_select_orders_columns_as_specified(execute):
    r = execute(req([{"op": "select", "columns": ["c", "a"]}],
                    [{"a": 1, "b": 2, "c": 3}]))
    assert_data(r, [{"c": 3, "a": 1}], rows_in=1)
    rows = dict(r.pairs)["data"]
    assert [k for k, _ in rows[0]] == ["c", "a"]


def test_select_missing_in_some_row(execute):
    r = execute(req([{"op": "select", "columns": ["id", "price"]}],
                    [{"id": 1, "price": 2}, {"id": 2}]))
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].columns[1]")


def test_select_missing_in_later_step(execute):
    r = execute(req([
        {"op": "select", "columns": ["id"]},
        {"op": "select", "columns": ["id", "price"]},
    ], [{"id": 1, "price": 2}]))
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[1].columns[1]")


def test_select_keeps_null_valued_column(execute):
    r = execute(req([{"op": "select", "columns": ["a"]}], [{"a": None, "b": 1}]))
    assert_data(r, [{"a": None}], rows_in=1)


# ---------- map ----------

def test_map_overwrites_existing_field(execute):
    r = execute(req([{"op": "map", "as": "price", "expr": "price * 2"}],
                    [{"id": 1, "price": 5}]))
    assert_data(r, [{"id": 1, "price": 10}], rows_in=1)


def test_map_result_usable_in_later_steps(execute):
    r = execute(req([
        {"op": "map", "as": "t", "expr": "a + b"},
        {"op": "map", "as": "u", "expr": "t * 10"},
        {"op": "select", "columns": ["u"]},
    ], [{"a": 1, "b": 2}, {"a": 3, "b": 4}]))
    assert_data(r, [{"u": 30}, {"u": 70}], rows_in=2)


@pytest.mark.parametrize("expr,expected", [
    ("1 + 2 * 3", 7),
    ("(1 + 2) * 3", 9),
    ("10 - 4 - 3", 3),
    ("12 / 3 / 2", 2),
    ("7 / 2", 3.5),
    ("a * b + c", 14),
    ("a + b * c", 26),
])
def test_map_arithmetic(execute, expr, expected):
    assert map_value(execute, expr, {"a": 2, "b": 3, "c": 8}) == expected


@pytest.mark.parametrize("expr", [
    "x + 1", "1 - x", "x * 2", "x / 2", "2 / x", "missing + 1",
])
def test_map_null_arithmetic(execute, expr):
    assert map_value(execute, expr, {"x": None}) is None


@pytest.mark.parametrize("expr", ["a / 0", "a / b", "a / (b * 3)"])
def test_map_division_by_zero_is_null(execute, expr):
    assert map_value(execute, expr, {"a": 5, "b": 0}) is None


def test_map_missing_identifier_resolves_null(execute):
    assert map_value(execute, "nope", {"a": 1}) is None


@pytest.mark.parametrize("expr,expected", [
    ("true", True), ("false", False), ("null", None),
    ('"hello"', "hello"), ("42", 42), ("2.5", 2.5),
])
def test_map_literals(execute, expr, expected):
    v = map_value(execute, expr, {"a": 1})
    assert v == expected and type(v) is type(expected)


@pytest.mark.parametrize("expr,expected", [
    ("a > 1", True),
    ("a < 1", False),
    ("a == 2", True),
    ("a != 2", False),
    ("1 + 1 == a", True),
    ("a > 1 && a < 3", True),
    ("a > 5 || a < 3", True),
    ("!(a == 2)", False),
])
def test_map_boolean_results(execute, expr, expected):
    assert map_value(execute, expr, {"a": 2}) is expected


def test_map_string_field_copy(execute):
    assert map_value(execute, "name", {"name": "bob"}) == "bob"


# ---------- filter ----------

ROWS = [
    {"id": 1, "price": 10, "qty": 2, "cat": "a", "ok": True},
    {"id": 2, "price": 20, "qty": None, "cat": "b", "ok": False},
    {"id": 3, "price": None, "qty": 5, "cat": "a", "ok": None},
    {"id": 4, "price": 40, "qty": 1, "cat": None},
]


def ids(r):
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json["status"] == "ok", r.stdout
    assert r.json["metrics"] == {"rows_in": len(ROWS), "rows_out": len(r.json["data"])}
    return [row["id"] for row in r.json["data"]]


@pytest.mark.parametrize("where,expected", [
    ("price > 15", [2, 4]),
    ("price >= 20", [2, 4]),
    ("price < 20", [1]),
    ("price <= 20", [1, 2]),
    ("price == 10", [1]),
    ("price != 10", [2, 4]),
    ('cat == "a"', [1, 3]),
    ('cat != "a"', [2]),
    ("price > 15 && qty >= 1", [4]),
    ("price < 15 || qty > 4", [1, 3]),
    ("!(price > 15)", [1, 3]),
    ("price < 15 || price > 30 && qty == 1", [1, 4]),
    ("(price < 15 || price > 30) && qty == 2", [1]),
    ("price * qty >= 40", [4]),
    ("ok", [1]),
    ("!ok", [2, 3, 4]),
    ("ok == true", [1]),
    ("ok == false", [2]),
    ("true", [1, 2, 3, 4]),
    ("false", []),
    ("null", []),
])
def test_filter_expressions(execute, where, expected):
    assert ids(execute(filt(where, ROWS))) == expected


@pytest.mark.parametrize("where", [
    "price > 0", "price < 1000", "price >= 0", "price <= 1000",
])
def test_filter_null_comparison_false(execute, where):
    ds = [{"id": 1, "price": None}, {"id": 2}]
    r = execute(filt(where, ds))
    assert_data(r, [], rows_in=2)


def test_filter_equality_with_null_is_false(execute):
    ds = [{"id": 1, "price": None}, {"id": 2, "price": 3}]
    assert_data(execute(filt("price == null", ds)), [], rows_in=2)


def test_filter_null_is_falsy(execute):
    ds = [{"id": 1, "flag": None}, {"id": 2}, {"id": 3, "flag": True}]
    assert_data(execute(filt("flag", ds)), [{"id": 3, "flag": True}], rows_in=3)


def test_filter_not_null_is_true(execute):
    ds = [{"id": 1, "flag": None}, {"id": 2, "flag": True}]
    assert_data(execute(filt("!flag", ds)), [{"id": 1, "flag": None}], rows_in=2)


def test_filter_null_or_true(execute):
    ds = [{"id": 1, "flag": None}]
    assert_data(execute(filt("flag || true", ds)), ds, rows_in=1)
    assert_data(execute(filt("flag && true", ds)), [], rows_in=1)


@pytest.mark.parametrize("where", [
    'a == "1"', "a == true", "b == 1", 's > 1', 's < 1', "a < \"z\"",
    "b > 0", "s >= 0",
])
def test_filter_type_mismatch_false(execute, where):
    ds = [{"a": 1, "b": True, "s": "x"}]
    assert_data(execute(filt(where, ds)), [], rows_in=1)


def test_filter_type_mismatch_not_equal_does_not_error(execute):
    r = execute(filt('a != "1"', [{"a": 1}]))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json["status"] == "ok"
    assert r.json["metrics"]["rows_in"] == 1


def test_filter_string_ordering(execute):
    ds = [{"n": "apple"}, {"n": "pear"}, {"n": "kiwi"}]
    r = execute(filt('n < "m"', ds))
    assert_data(r, [{"n": "apple"}, {"n": "kiwi"}], rows_in=3)


def test_filter_int_float_equal(execute):
    ds = [{"v": 2}, {"v": 2.0}, {"v": 2.5}]
    r = execute(filt("v == 2", ds))
    assert_data(r, [{"v": 2}, {"v": 2.0}], rows_in=3)


def test_filter_rows_unchanged(execute):
    ds = [{"id": 1, "x": {"nested": [1, 2]}, "y": [None]}]
    assert_data(execute(filt("id == 1", ds)), ds, rows_in=1)


# ---------- rename ----------

def test_rename_from_to(execute):
    r = execute(req([{"op": "rename", "from": "price", "to": "cost"}],
                    [{"id": 1, "price": 5}, {"id": 2, "price": 6}]))
    assert_data(r, [{"id": 1, "cost": 5}, {"id": 2, "cost": 6}], rows_in=2)


def test_rename_mapping_multiple(execute):
    r = execute(req([{"op": "rename", "mapping": {"a": "x", "b": "y"}}],
                    [{"a": 1, "b": 2, "c": 3}]))
    assert_data(r, [{"x": 1, "y": 2, "c": 3}], rows_in=1)


def test_rename_same_target_later_wins(execute):
    r = execute(req([{"op": "rename", "mapping": {"a": "x", "b": "x"}}],
                    [{"a": 1, "b": 2, "c": 3}]))
    assert_data(r, [{"x": 2, "c": 3}], rows_in=1)


def test_rename_missing_source_mapping(execute):
    r = execute(req([{"op": "rename", "mapping": {"price": "p", "cost": "c"}}],
                    [{"price": 1}]))
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].mapping.cost")


def test_rename_missing_source_after_select(execute):
    r = execute(req([
        {"op": "select", "columns": ["id"]},
        {"op": "rename", "mapping": {"price": "p"}},
    ], [{"id": 1, "price": 1}]))
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[1].mapping.price")


def test_rename_missing_source_from_to(execute):
    r = execute(req([{"op": "rename", "from": "cost", "to": "c"}], [{"price": 1}]))
    assert_error(r, "MISSING_COLUMN")
    assert r.json["path"].startswith("pipeline.steps[0]")


def test_rename_then_expression_uses_new_name(execute):
    r = execute(req([
        {"op": "rename", "from": "p", "to": "price"},
        {"op": "map", "as": "old", "expr": "p"},
        {"op": "map", "as": "dbl", "expr": "price * 2"},
    ], [{"p": 3}]))
    assert_data(r, [{"price": 3, "old": None, "dbl": 6}], rows_in=1)


# ---------- limit ----------

@pytest.mark.parametrize("n,expected", [(0, 0), (1, 1), (3, 3), (10, 3)])
def test_limit(execute, n, expected):
    ds = [{"i": 0}, {"i": 1}, {"i": 2}]
    assert_data(execute(req([{"op": "limit", "n": n}], ds)), ds[:expected], rows_in=3)


def test_limit_before_filter(execute):
    ds = [{"i": i} for i in range(6)]
    r = execute(req([{"op": "limit", "n": 3}, {"op": "filter", "where": "i >= 2"}], ds))
    assert_data(r, [{"i": 2}], rows_in=6)


# ---------- errors ----------

@pytest.mark.parametrize("expr,op", [("a ** b", "**"), ("a ^^ b", "^^")])
def test_bad_operator_in_filter(execute, expr, op):
    r = execute(req([{"op": "limit", "n": 1}, {"op": "filter", "where": expr}],
                    [{"a": 1, "b": 2}]))
    assert_error(r, "BAD_EXPR", "pipeline.steps[1].where")
    assert op in r.json["message"]


@pytest.mark.parametrize("expr", ["a +", "(a + 1", "a b", "a == == b"])
def test_malformed_expression(execute, expr):
    r = execute(mapped(expr, {"a": 1, "b": 2}))
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].expr")


def test_bad_expr_with_empty_dataset(execute):
    r = execute(req([{"op": "filter", "where": "a ^^ b"}], []))
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].where")


def test_schema_error_in_execute_mode(execute):
    r = execute(req([{"op": "limit", "n": -1}], [{"a": 1}]))
    assert_error(r, SCHEMA, "pipeline.steps[0].n")


def test_dataset_row_not_object(execute):
    r = execute(req([], [{"a": 1}, 5]))
    assert_error(r, SCHEMA)


def test_error_output_has_no_data(execute):
    r = execute(req([{"op": "select", "columns": ["zzz"]}], [{"a": 1}]))
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].columns[0]")
    assert "data" not in r.json and "metrics" not in r.json


# ---------- additional coverage added during implementation ----------

def test_execute_explicit_false_behaves_like_parse(run):
    r = run(EXAMPLE1, args=("--execute", "false"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "normalized" in r.json and "data" not in r.json


def test_execute_explicit_true(run):
    r = run(req([{"op": "limit", "n": 1}], [{"a": 1}, {"a": 2}]), args=("--execute", "true"))
    assert_data(r, [{"a": 1}], rows_in=2)


def test_unary_minus(execute):
    assert map_value(execute, "-a + 5", {"a": 2}) == 3
    assert map_value(execute, "-x", {"x": None}) is None


def test_arithmetic_on_non_numbers_fails(execute):
    r = execute(mapped("a * 2", {"a": "x"}))
    assert_error(r, "EXECUTION_FAILED", "pipeline.steps[0].expr")


def test_rename_keeps_column_position(execute):
    r = execute(req([{"op": "rename", "from": "b", "to": "z"}], [{"a": 1, "b": 2, "c": 3}]))
    assert [k for k, _ in dict(r.pairs)["data"][0]] == ["a", "z", "c"]
