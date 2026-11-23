"""Acceptance tests for checkpoint 2: linear ETL executor (`--execute`)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


class Res:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.data = None
        self.pairs = None
        try:
            self.data = json.loads(proc.stdout)
            self.pairs = json.loads(proc.stdout, object_pairs_hook=lambda p: p)
        except Exception:
            pass


def execute(steps, dataset, *args, extra=None):
    body = {"pipeline": {"steps": steps}, "dataset": dataset}
    if extra:
        body.update(extra)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *(args or ("--execute",))],
        input=json.dumps(body),
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    return Res(proc)


def assert_ok(res, data, rows_in=None):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "ok", res.data
    assert "normalized" not in res.data
    assert res.data["data"] == data
    assert res.data["metrics"] == {
        "rows_in": rows_in if rows_in is not None else len(data),
        "rows_out": len(data),
    }


def assert_error(res, code, path, message=None):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "error", res.data
    assert res.data["error_code"] == code, res.data
    assert isinstance(res.data.get("message"), str)
    assert res.data["message"].startswith("ETL_ERROR:"), res.data
    assert res.data["path"] == path, res.data
    if message is not None:
        assert res.data["message"] == message, res.data


def run_map(expr, row):
    """Execute a single map step and return the computed value."""
    res = execute([{"op": "map", "as": "out", "expr": expr}], [row])
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.data["status"] == "ok", res.data
    return res.data["data"][0]["out"]


def run_filter(where, rows):
    res = execute([{"op": "filter", "where": where}], rows)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.data["status"] == "ok", res.data
    return res.data["data"]


# ---------------------------------------------------------------- spec examples


def test_example_1_pipeline_execution():
    res = execute(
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
    assert_ok(
        res,
        [
            {"id": 1, "price": 12.5, "qty": 8, "total": 100},
            {"id": 3, "price": 40, "qty": 3, "total": 120},
        ],
        rows_in=4,
    )
    assert set(res.data) == {"status", "data", "metrics"}


def test_example_2_missing_column_error():
    res = execute(
        [{"op": "select", "columns": ["id", "price", "missing"]}],
        [{"id": 1, "price": 9.5}],
    )
    assert_error(
        res,
        "MISSING_COLUMN",
        "pipeline.steps[0].columns[2]",
        "ETL_ERROR: column 'missing' not found in row",
    )


def test_example_3_expression_parse_error():
    res = execute(
        [{"op": "map", "as": "bad", "expr": "price ** qty"}],
        [{"price": 10, "qty": 2}],
    )
    assert_error(
        res,
        "BAD_EXPR",
        "pipeline.steps[0].expr",
        "ETL_ERROR: unsupported operator '**'",
    )


# ---------------------------------------------------------------- flag behaviour


def test_without_execute_flag_returns_normalized():
    proc = subprocess.run(
        [sys.executable, str(PROGRAM)],
        input=json.dumps(
            {"pipeline": {"steps": [{"op": "Select", "columns": ["id"]}]},
             "dataset": [{"id": 1, "x": 2}]}
        ),
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    out = json.loads(proc.stdout)
    assert out == {"status": "ok", "normalized": {"steps": [{"op": "select", "columns": ["id"]}]}}


def test_execute_empty_pipeline_returns_dataset_unchanged():
    rows = [{"a": 1, "b": "x"}, {"a": None, "c": [1, 2], "d": {"k": True}}]
    assert_ok(execute([], rows), rows)


def test_execute_empty_dataset():
    assert_ok(execute([{"op": "limit", "n": 3}], []), [], rows_in=0)


def test_execute_unknown_top_level_keys_ignored():
    res = execute([{"op": "limit", "n": 1}], [{"a": 1}, {"a": 2}], extra={"foo": 1})
    assert_ok(res, [{"a": 1}], rows_in=2)


def test_execute_normalizes_op_casing_and_from_to_rename():
    res = execute(
        [{"op": " RENAME ", "from": "a", "to": "b"}, {"op": "Limit", "n": 5}],
        [{"a": 1}, {"a": 2}],
    )
    assert_ok(res, [{"b": 1}, {"b": 2}])


def test_execute_schema_error_still_reported():
    res = execute([{"op": "limit", "n": -1}], [{"a": 1}])
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_execute_dataset_row_not_object_is_schema_error():
    res = execute([], [{"a": 1}, 5])
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.data["status"] == "error"
    assert res.data["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert res.data["message"].startswith("ETL_ERROR:")


# ---------------------------------------------------------------- select


def test_select_orders_columns_as_specified():
    res = execute(
        [{"op": "select", "columns": ["c", "a"]}],
        [{"a": 1, "b": 2, "c": 3}, {"c": 6, "b": 5, "a": 4}],
    )
    assert_ok(res, [{"c": 3, "a": 1}, {"c": 6, "a": 4}])
    rows = dict(res.pairs)["data"]
    assert [k for k, _ in rows[0]] == ["c", "a"]
    assert [k for k, _ in rows[1]] == ["c", "a"]


def test_select_missing_column_in_later_row():
    res = execute(
        [{"op": "select", "columns": ["id", "price"]}],
        [{"id": 1, "price": 2}, {"id": 2}],
    )
    assert_error(res, "MISSING_COLUMN", "pipeline.steps[0].columns[1]")
    assert "price" in res.data["message"]


def test_select_missing_column_in_later_step():
    res = execute(
        [{"op": "limit", "n": 10}, {"op": "select", "columns": ["zzz"]}],
        [{"id": 1}],
    )
    assert_error(
        res,
        "MISSING_COLUMN",
        "pipeline.steps[1].columns[0]",
        "ETL_ERROR: column 'zzz' not found in row",
    )


def test_select_column_with_null_value_exists():
    res = execute([{"op": "select", "columns": ["a"]}], [{"a": None, "b": 1}])
    assert_ok(res, [{"a": None}])


# ---------------------------------------------------------------- map


def test_map_overwrites_existing_field():
    res = execute(
        [{"op": "map", "as": "price", "expr": "price * 2"}],
        [{"id": 1, "price": 3}],
    )
    assert_ok(res, [{"id": 1, "price": 6}])


def test_map_adds_new_field_at_end():
    res = execute([{"op": "map", "as": "z", "expr": "1"}], [{"b": 1, "a": 2}])
    assert_ok(res, [{"b": 1, "a": 2, "z": 1}])
    assert [k for k, _ in dict(res.pairs)["data"][0]] == ["b", "a", "z"]


@pytest.mark.parametrize(
    "expr,row,expected",
    [
        ("1 + 2 * 3", {}, 7),
        ("(1 + 2) * 3", {}, 9),
        ("10 - 4 - 3", {}, 3),
        ("10 / 4", {}, 2.5),
        ("a - b", {"a": 5, "b": 8}, -3),
        ("-a + 1", {"a": 5}, -4),
        ("price * qty", {"price": 1.5, "qty": 4}, 6),
        ("\"hello\"", {}, "hello"),
        ("true", {}, True),
        ("false", {}, False),
        ("null", {}, None),
        ("name", {"name": "bob"}, "bob"),
    ],
)
def test_map_expression_values(expr, row, expected):
    value = run_map(expr, row)
    assert value == expected
    assert type(value) is type(expected) or (
        isinstance(expected, (int, float)) and not isinstance(expected, bool)
        and isinstance(value, (int, float)) and not isinstance(value, bool)
    )


@pytest.mark.parametrize(
    "expr,row",
    [
        ("a + 1", {"a": None}),
        ("missing * 2", {}),
        ("1 - null", {}),
        ("a / b", {"a": None, "b": 2}),
        ("a / 0", {"a": 5}),
        ("a / b", {"a": 5, "b": 0}),
        ("(a + 1) * 3", {}),
    ],
)
def test_map_null_arithmetic_and_div_by_zero(expr, row):
    assert run_map(expr, row) is None


@pytest.mark.parametrize(
    "expr,row,expected",
    [
        ("a == 1", {"a": 1}, True),
        ("a != 1", {"a": 1}, False),
        ("a != 2", {"a": 1}, True),
        ("a == \"x\"", {"a": "x"}, True),
        ("a < b", {"a": 1, "b": 2}, True),
        ("a >= b", {"a": 1, "b": 2}, False),
        ("a <= 1", {"a": 1}, True),
        ("a > 0.5", {"a": 1}, True),
        ("a < b", {"a": "apple", "b": "banana"}, True),
        # null comparisons are false
        ("a == null", {"a": None}, False),
        ("a != null", {"a": None}, False),
        ("missing == 1", {}, False),
        ("missing != 1", {}, False),
        ("missing < 1", {}, False),
        ("missing >= 1", {}, False),
        # type mismatch
        ("a == \"1\"", {"a": 1}, False),
        ("a != \"1\"", {"a": 1}, False),
        ("a < \"5\"", {"a": 1}, False),
        ("a > \"5\"", {"a": 10}, False),
        ("a == 1", {"a": True}, False),
        # boolean operators
        ("true && false", {}, False),
        ("true || false", {}, True),
        ("!true", {}, False),
        ("!missing", {}, True),
        ("!a", {"a": None}, True),
        ("a > 1 && a < 5", {"a": 3}, True),
        ("a > 1 && a < 5", {"a": 7}, False),
        ("a < 1 || a > 5", {"a": 7}, True),
        ("false || true && false", {}, False),
        ("!(a > 1)", {"a": 3}, False),
        ("1 + 2 == 3", {}, True),
    ],
)
def test_map_boolean_and_comparison_values(expr, row, expected):
    value = run_map(expr, row)
    assert value is expected


# ---------------------------------------------------------------- filter


def test_filter_keeps_matching_rows_in_order():
    rows = [{"q": 1}, {"q": 5}, {"q": 3}, {"q": 9}]
    assert run_filter("q >= 3", rows) == [{"q": 5}, {"q": 3}, {"q": 9}]


def test_filter_null_and_missing_are_excluded():
    rows = [{"q": None}, {"x": 1}, {"q": 4}]
    assert run_filter("q > 2", rows) == [{"q": 4}]


def test_filter_null_result_is_falsy():
    rows = [{"q": None}, {"q": 1}]
    assert run_filter("q + 1", rows) == [{"q": 1}]


def test_filter_negation_of_missing_keeps_row():
    rows = [{"flag": True}, {"other": 1}, {"flag": None}]
    assert run_filter("!flag", rows) == [{"other": 1}, {"flag": None}]


def test_filter_boolean_combination():
    rows = [
        {"cat": "a", "p": 5},
        {"cat": "b", "p": 50},
        {"cat": "a", "p": 50},
        {"cat": "c", "p": 1},
    ]
    assert run_filter("cat == \"a\" && p > 10 || cat == \"c\"", rows) == [
        {"cat": "a", "p": 50},
        {"cat": "c", "p": 1},
    ]


def test_filter_metrics():
    res = execute(
        [{"op": "filter", "where": "x > 1"}],
        [{"x": 1}, {"x": 2}, {"x": 3}],
    )
    assert_ok(res, [{"x": 2}, {"x": 3}], rows_in=3)


# ---------------------------------------------------------------- expression errors


@pytest.mark.parametrize("op", ["**", "^^"])
def test_unsupported_operator_in_filter(op):
    res = execute([{"op": "filter", "where": f"a {op} 2"}], [{"a": 1}])
    assert_error(
        res,
        "BAD_EXPR",
        "pipeline.steps[0].where",
        f"ETL_ERROR: unsupported operator '{op}'",
    )


def test_bad_expr_in_later_step_path():
    res = execute(
        [{"op": "limit", "n": 5}, {"op": "map", "as": "x", "expr": "a ^^ b"}],
        [{"a": 1, "b": 2}],
    )
    assert_error(res, "BAD_EXPR", "pipeline.steps[1].expr")


def test_bad_expr_unbalanced_paren():
    res = execute([{"op": "map", "as": "x", "expr": "(a + 1"}], [{"a": 1}])
    assert_error(res, "BAD_EXPR", "pipeline.steps[0].expr")


# ---------------------------------------------------------------- rename


def test_rename_mapping_applies_to_rows():
    res = execute(
        [{"op": "rename", "mapping": {"price": "usd_price", "qty": "quantity"}}],
        [{"id": 1, "price": 2, "qty": 3}],
    )
    assert_ok(res, [{"id": 1, "usd_price": 2, "quantity": 3}])


def test_rename_missing_source_column():
    res = execute(
        [{"op": "rename", "mapping": {"price": "p", "cost": "c"}}],
        [{"id": 1, "price": 2}],
    )
    assert_error(res, "MISSING_COLUMN", "pipeline.steps[0].mapping.cost")


def test_rename_missing_source_after_select_at_execution():
    res = execute(
        [
            {"op": "select", "columns": ["id"]},
            {"op": "rename", "from": "price", "to": "p"},
        ],
        [{"id": 1, "price": 2}],
    )
    assert res.data is not None, res.stdout
    assert res.data["status"] == "error"
    assert res.data["error_code"] == "MISSING_COLUMN"
    assert res.data["path"].startswith("pipeline.steps[1]")


def test_rename_later_mapping_overwrites_same_target():
    res = execute(
        [{"op": "rename", "mapping": {"a": "x", "b": "x"}}],
        [{"a": 1, "b": 2, "c": 3}],
    )
    assert_ok(res, [{"x": 2, "c": 3}])


def test_rename_then_use_new_name():
    res = execute(
        [
            {"op": "rename", "from": "p", "to": "price"},
            {"op": "map", "as": "double", "expr": "price * 2"},
            {"op": "select", "columns": ["double", "price"]},
        ],
        [{"p": 4}],
    )
    assert_ok(res, [{"double": 8, "price": 4}])


# ---------------------------------------------------------------- limit


@pytest.mark.parametrize("n,expected", [(0, 0), (1, 1), (3, 3), (10, 3)])
def test_limit(n, expected):
    rows = [{"i": 1}, {"i": 2}, {"i": 3}]
    res = execute([{"op": "limit", "n": n}], rows)
    assert_ok(res, rows[:expected], rows_in=3)


def test_limit_before_filter_metrics():
    res = execute(
        [{"op": "limit", "n": 2}, {"op": "filter", "where": "i > 1"}],
        [{"i": 1}, {"i": 2}, {"i": 3}],
    )
    assert_ok(res, [{"i": 2}], rows_in=3)
