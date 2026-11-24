"""Checkpoint 2: linear ETL executor (--execute)."""
import pytest


def req(steps, dataset):
    return {"pipeline": {"steps": steps}, "dataset": dataset}


def assert_data(r, data, rows_in=None):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "data", "metrics"}, r.json
    assert r.json["status"] == "ok"
    assert r.json["data"] == data
    if rows_in is not None:
        assert r.json["metrics"] == {"rows_in": rows_in, "rows_out": len(data)}


def assert_err(r, code, path=None, message=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "error_code", "message", "path"}
    assert r.json["status"] == "error"
    assert r.json["error_code"] == code
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:")
    if path is not None:
        assert r.json["path"] == path
    if message is not None:
        assert r.json["message"] == message


def map_values(run_exec, expr, row):
    """Run a single map step and return the computed value."""
    r = run_exec(req([{"op": "map", "as": "out", "expr": expr}], [row]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    return r.json["data"][0]["out"]


def filter_keeps(run_exec, where, row):
    r = run_exec(req([{"op": "filter", "where": where}], [row]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    assert r.json["data"] in ([], [row]), r.json
    return r.json["data"] == [row]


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


def test_example1_pipeline_execution(run_exec):
    r = run_exec(EXAMPLE1)
    assert_data(r, [
        {"id": 1, "price": 12.5, "qty": 8, "total": 100},
        {"id": 3, "price": 40, "qty": 3, "total": 120},
    ], rows_in=4)
    assert r.json["metrics"] == {"rows_in": 4, "rows_out": 2}


def test_example2_missing_column(run_exec):
    r = run_exec(req([{"op": "select", "columns": ["id", "price", "missing"]}],
                     [{"id": 1, "price": 9.5}]))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[0].columns[2]",
               "ETL_ERROR: column 'missing' not found in row")


def test_example3_bad_expr(run_exec):
    r = run_exec(req([{"op": "map", "as": "bad", "expr": "price ** qty"}],
                     [{"price": 10, "qty": 2}]))
    assert_err(r, "BAD_EXPR", "pipeline.steps[0].expr",
               "ETL_ERROR: unsupported operator '**'")


# ---------- flag behavior ----------

def test_without_execute_returns_normalized(run):
    r = run(EXAMPLE1)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert set(r.json.keys()) == {"status", "normalized"}
    assert r.json["normalized"]["steps"][0] == {"op": "select", "columns": ["id", "price", "qty"]}


def test_execute_output_has_no_normalized(run_exec):
    r = run_exec(EXAMPLE1)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "normalized" not in r.json


def test_execute_empty_pipeline_passthrough(run_exec):
    rows = [{"a": 1}, {"b": "x", "c": None}]
    r = run_exec(req([], rows))
    assert_data(r, rows, rows_in=2)


def test_execute_empty_dataset(run_exec):
    r = run_exec(req([{"op": "map", "as": "x", "expr": "a + 1"}, {"op": "limit", "n": 3}], []))
    assert_data(r, [], rows_in=0)


def test_execute_unknown_top_level_keys_ignored(run_exec):
    body = req([{"op": "limit", "n": 1}], [{"a": 1}, {"a": 2}])
    body["extra"] = {"anything": True}
    r = run_exec(body)
    assert_data(r, [{"a": 1}], rows_in=2)


def test_execute_normalizes_op_casing(run_exec):
    r = run_exec(req([{"op": "  LIMIT ", "n": 1}], [{"a": 1}, {"a": 2}]))
    assert_data(r, [{"a": 1}], rows_in=2)


# ---------- schema errors still reported in execute mode ----------

def test_execute_schema_error_limit_negative(run_exec):
    r = run_exec(req([{"op": "limit", "n": -1}], [{"a": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_execute_schema_error_dataset_row_not_object(run_exec):
    r = run_exec(req([], [{"a": 1}, 5]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")


def test_execute_bad_filter_expr_path(run_exec):
    r = run_exec(req([{"op": "limit", "n": 5}, {"op": "filter", "where": "qty ^^ 2"}],
                     [{"qty": 1}]))
    assert_err(r, "BAD_EXPR", "pipeline.steps[1].where")


@pytest.mark.parametrize("expr", ["a ** b", "a ^^ b", "(a + b", "a +", "a + * b"])
def test_execute_bad_map_expr(run_exec, expr):
    r = run_exec(req([{"op": "map", "as": "x", "expr": expr}], [{"a": 1, "b": 2}]))
    assert_err(r, "BAD_EXPR", "pipeline.steps[0].expr")


# ---------- select ----------

def test_select_output_order_follows_columns(run_exec):
    r = run_exec(req([{"op": "select", "columns": ["qty", "id"]}],
                     [{"id": 1, "price": 2, "qty": 3}]))
    assert_data(r, [{"qty": 3, "id": 1}], rows_in=1)
    data = dict(r.pairs)["data"]
    assert [k for k, _ in data[0]] == ["qty", "id"]


def test_select_missing_in_some_row(run_exec):
    r = run_exec(req([{"op": "select", "columns": ["id", "qty"]}],
                     [{"id": 1, "qty": 2}, {"id": 2}]))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[0].columns[1]")


def test_select_null_valued_column_exists(run_exec):
    r = run_exec(req([{"op": "select", "columns": ["a"]}], [{"a": None, "b": 1}]))
    assert_data(r, [{"a": None}], rows_in=1)


def test_select_column_removed_by_earlier_step(run_exec):
    r = run_exec(req([
        {"op": "select", "columns": ["id"]},
        {"op": "select", "columns": ["id", "price"]},
    ], [{"id": 1, "price": 2}]))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[1].columns[1]")


def test_select_column_created_by_map(run_exec):
    r = run_exec(req([
        {"op": "map", "as": "t", "expr": "a + 1"},
        {"op": "select", "columns": ["t"]},
    ], [{"a": 1}]))
    assert_data(r, [{"t": 2}], rows_in=1)


# ---------- map ----------

def test_map_overwrites_existing_field(run_exec):
    r = run_exec(req([{"op": "map", "as": "price", "expr": "price * 2"}],
                     [{"id": 1, "price": 5}]))
    assert_data(r, [{"id": 1, "price": 10}], rows_in=1)


def test_map_appends_new_field(run_exec):
    r = run_exec(req([{"op": "map", "as": "z", "expr": "1"}], [{"a": 1}]))
    assert_data(r, [{"a": 1, "z": 1}], rows_in=1)
    data = dict(r.pairs)["data"]
    assert [k for k, _ in data[0]] == ["a", "z"]


def test_map_missing_identifier_is_null(run_exec):
    assert map_values(run_exec, "nope", {"a": 1}) is None
    assert map_values(run_exec, "nope + 1", {"a": 1}) is None


def test_map_trimmed_as_and_expr(run_exec):
    r = run_exec(req([{"op": "map", "as": " t ", "expr": "  a * 3 "}], [{"a": 2}]))
    assert_data(r, [{"a": 2, "t": 6}], rows_in=1)


# ---------- rename ----------

def test_rename_from_to(run_exec):
    r = run_exec(req([{"op": "rename", "from": "price", "to": "usd"}],
                     [{"id": 1, "price": 5}, {"id": 2, "price": 7}]))
    assert_data(r, [{"id": 1, "usd": 5}, {"id": 2, "usd": 7}], rows_in=2)


def test_rename_mapping_multiple(run_exec):
    r = run_exec(req([{"op": "rename", "mapping": {"a": "x", "b": "y"}}],
                     [{"a": 1, "b": 2, "c": 3}]))
    assert_data(r, [{"x": 1, "y": 2, "c": 3}], rows_in=1)


def test_rename_same_target_later_wins(run_exec):
    r = run_exec(req([{"op": "rename", "mapping": {"a": "x", "b": "x"}}],
                     [{"a": 1, "b": 2}]))
    assert_data(r, [{"x": 2}], rows_in=1)


def test_rename_missing_source(run_exec):
    r = run_exec(req([{"op": "rename", "mapping": {"cost": "price"}}],
                     [{"id": 1, "price": 10}]))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[0].mapping.cost")


def test_rename_missing_source_after_select(run_exec):
    r = run_exec(req([
        {"op": "select", "columns": ["id"]},
        {"op": "rename", "from": "price", "to": "p"},
    ], [{"id": 1, "price": 10}]))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[1].mapping.price")


# ---------- filter / limit ----------

def test_filter_keeps_matching_rows_in_order(run_exec):
    rows = [{"q": 5}, {"q": 1}, {"q": 9}, {"q": 3}]
    r = run_exec(req([{"op": "filter", "where": "q > 2"}], rows))
    assert_data(r, [{"q": 5}, {"q": 9}, {"q": 3}], rows_in=4)


def test_filter_null_comparison_drops_row(run_exec):
    rows = [{"q": None}, {"q": 3}, {}]
    r = run_exec(req([{"op": "filter", "where": "q > 2"}], rows))
    assert_data(r, [{"q": 3}], rows_in=3)


def test_limit_zero(run_exec):
    r = run_exec(req([{"op": "limit", "n": 0}], [{"a": 1}]))
    assert_data(r, [], rows_in=1)


def test_limit_larger_than_dataset(run_exec):
    r = run_exec(req([{"op": "limit", "n": 10}], [{"a": 1}, {"a": 2}]))
    assert_data(r, [{"a": 1}, {"a": 2}], rows_in=2)


def test_limit_then_filter_metrics(run_exec):
    rows = [{"a": i} for i in range(6)]
    r = run_exec(req([{"op": "limit", "n": 4}, {"op": "filter", "where": "a >= 2"}], rows))
    assert_data(r, [{"a": 2}, {"a": 3}], rows_in=6)


# ---------- expression semantics ----------

@pytest.mark.parametrize("expr,expected", [
    ("1 + 2 * 3", 7),
    ("(1 + 2) * 3", 9),
    ("10 - 4 - 3", 3),
    ("20 / 4 / 5", 1),
    ("7 / 2", 3.5),
    ("a * b + 1", 7),
    ("a - b", 1),
    ("2.5 * 2", 5),
])
def test_arithmetic(run_exec, expr, expected):
    assert map_values(run_exec, expr, {"a": 3, "b": 2}) == expected


@pytest.mark.parametrize("expr", ["a + 1", "1 - a", "a * 2", "a / 2", "2 / a", "a + n"])
def test_null_arithmetic_is_null(run_exec, expr):
    assert map_values(run_exec, expr, {"a": None, "n": 5}) is None


@pytest.mark.parametrize("expr", ["a / 0", "a / b", "0 / 0"])
def test_division_by_zero_is_null(run_exec, expr):
    assert map_values(run_exec, expr, {"a": 5, "b": 0}) is None


def test_division_by_zero_row_does_not_fail(run_exec):
    rows = [{"p": 10, "q": 2}, {"p": 3, "q": 0}]
    r = run_exec(req([{"op": "map", "as": "r", "expr": "p / q"}], rows))
    assert_data(r, [{"p": 10, "q": 2, "r": 5}, {"p": 3, "q": 0, "r": None}], rows_in=2)


@pytest.mark.parametrize("expr,expected", [
    ("true", True),
    ("false", False),
    ("null", None),
    ('"hello"', "hello"),
    ("42", 42),
])
def test_literals(run_exec, expr, expected):
    v = map_values(run_exec, expr, {"a": 1})
    if expected is None or isinstance(expected, bool):
        assert v is expected
    else:
        assert v == expected


@pytest.mark.parametrize("where,keep", [
    ("a == 3", True),
    ("a != 3", False),
    ("a < 4", True),
    ("a <= 3", True),
    ("a > 3", False),
    ("a >= 4", False),
    ('s == "bob"', True),
    ('s != "bob"', False),
    ('s < "carl"', True),
    ('s > "carl"', False),
    ("flag == true", True),
])
def test_comparisons(run_exec, where, keep):
    assert filter_keeps(run_exec, where, {"a": 3, "s": "bob", "flag": True}) is keep


@pytest.mark.parametrize("where", [
    "n > 1", "n < 1", "n >= 1", "n <= 1", "n == 1",
    "missing > 0", "missing == 0", "missing < 0",
])
def test_null_comparisons_false(run_exec, where):
    assert filter_keeps(run_exec, where, {"n": None}) is False


@pytest.mark.parametrize("where", [
    's == 5', 's != 5', 's < 5', 's > 5', 's <= 5', 's >= 5',
    'a == "3"', 'a != "3"',
])
def test_type_mismatch_comparisons_false(run_exec, where):
    assert filter_keeps(run_exec, where, {"a": 3, "s": "5"}) is False


@pytest.mark.parametrize("where,keep", [
    ("a > 1 && b > 1", True),
    ("a > 1 && b > 5", False),
    ("a > 5 || b > 1", True),
    ("a > 5 || b > 5", False),
    ("!(a > 5)", True),
    ("!(a > 1)", False),
    ("!flag", False),
    ("!off", True),
    ("!n", True),
    ("n || a > 1", True),
    ("n && a > 1", False),
    ("missing || a > 1", True),
    # && binds tighter than ||
    ("a > 5 && b > 5 || a > 1", True),
    ("a > 1 || b > 5 && a > 5", True),
    ("(a > 1 || b > 5) && a > 5", False),
    # arithmetic binds tighter than comparison, comparison tighter than &&
    ("a + b == 5 && a * b == 6", True),
])
def test_boolean_operators(run_exec, where, keep):
    row = {"a": 3, "b": 2, "flag": True, "off": False, "n": None}
    assert filter_keeps(run_exec, where, row) is keep


def test_filter_on_boolean_field(run_exec):
    rows = [{"id": 1, "ok": True}, {"id": 2, "ok": False}, {"id": 3, "ok": None}, {"id": 4}]
    r = run_exec(req([{"op": "filter", "where": "ok"}], rows))
    assert_data(r, [{"id": 1, "ok": True}], rows_in=4)


def test_map_comparison_produces_boolean(run_exec):
    assert map_values(run_exec, "a > 1", {"a": 3}) is True
    assert map_values(run_exec, "a > 1", {"a": 0}) is False
    assert map_values(run_exec, "a > 1", {"a": None}) is False


def test_full_pipeline_multiple_steps(run_exec):
    rows = [
        {"id": 1, "name": "a", "price": 10, "qty": 2, "x": 0},
        {"id": 2, "name": "b", "price": 3, "qty": None, "x": 0},
        {"id": 3, "name": "c", "price": 7, "qty": 5, "x": 0},
    ]
    r = run_exec(req([
        {"op": "rename", "mapping": {"name": "label"}},
        {"op": "map", "as": "total", "expr": "price * qty"},
        {"op": "filter", "where": "total > 0 && label != \"c\""},
        {"op": "select", "columns": ["label", "total", "id"]},
    ], rows))
    assert_data(r, [{"label": "a", "total": 20, "id": 1}], rows_in=3)
