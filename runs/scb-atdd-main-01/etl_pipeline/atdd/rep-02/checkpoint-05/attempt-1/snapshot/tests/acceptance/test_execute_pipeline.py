"""Acceptance tests for checkpoint 2: linear ETL executor (--execute)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


def run(request, args=("--execute",)):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    try:
        out = json.loads(proc.stdout)
        pairs = json.loads(proc.stdout, object_pairs_hook=lambda p: p)
    except json.JSONDecodeError:
        pytest.fail(f"stdout is not JSON: {proc.stdout!r} stderr={proc.stderr!r}")
    return proc.returncode, out, pairs


def execute(steps, dataset, **extra):
    request = {"pipeline": {"steps": steps}, "dataset": dataset}
    request.update(extra)
    code, out, pairs = run(request)
    assert code == 0, out
    assert out["status"] == "ok", out
    assert set(out.keys()) == {"status", "data", "metrics"}, out
    assert out["metrics"] == {"rows_in": len(dataset), "rows_out": len(out["data"])}
    return out, pairs


def data(steps, dataset):
    return execute(steps, dataset)[0]["data"]


def exec_error(steps, dataset):
    code, out, _ = run({"pipeline": {"steps": steps}, "dataset": dataset})
    assert code == 1, out
    assert out["status"] == "error", out
    assert set(out.keys()) == {"status", "error_code", "message", "path"}, out
    assert out["message"].startswith("ETL_ERROR:"), out
    return out


def eval_expr(expr, row=None):
    """Evaluate expr via map on a single row, return the computed value."""
    rows = data([{"op": "map", "as": "__r", "expr": expr}], [dict(row or {})])
    assert len(rows) == 1
    return rows[0]["__r"]


def passes(where, row=None):
    rows = data([{"op": "filter", "where": where}], [dict(row or {})])
    return len(rows) == 1


# ---------------- Spec examples ----------------

def test_example1_pipeline_execution():
    out, _ = execute(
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
    assert out == {
        "status": "ok",
        "data": [
            {"id": 1, "price": 12.5, "qty": 8, "total": 100},
            {"id": 3, "price": 40, "qty": 3, "total": 120},
        ],
        "metrics": {"rows_in": 4, "rows_out": 2},
    }


def test_example2_missing_column():
    out = exec_error(
        [{"op": "select", "columns": ["id", "price", "missing"]}],
        [{"id": 1, "price": 9.5}],
    )
    assert out == {
        "status": "error",
        "error_code": "MISSING_COLUMN",
        "message": "ETL_ERROR: column 'missing' not found in row",
        "path": "pipeline.steps[0].columns[2]",
    }


def test_example3_bad_expr_unsupported_operator():
    out = exec_error(
        [{"op": "map", "as": "bad", "expr": "price ** qty"}],
        [{"price": 10, "qty": 2}],
    )
    assert out == {
        "status": "error",
        "error_code": "BAD_EXPR",
        "message": "ETL_ERROR: unsupported operator '**'",
        "path": "pipeline.steps[0].expr",
    }


# ---------------- CLI flag ----------------

def test_without_execute_flag_returns_normalized():
    code, out, _ = run(
        {"pipeline": {"steps": [{"op": "LIMIT", "n": 1}]}, "dataset": [{"a": 1}]},
        args=(),
    )
    assert code == 0, out
    assert out == {"status": "ok", "normalized": {"steps": [{"op": "limit", "n": 1}]}}


def test_execute_output_has_no_normalized_field():
    out, _ = execute([{"op": "limit", "n": 5}], [{"a": 1}, {"a": 2}])
    assert "normalized" not in out
    assert out["data"] == [{"a": 1}, {"a": 2}]
    assert out["metrics"] == {"rows_in": 2, "rows_out": 2}


def test_empty_pipeline_passes_rows_through():
    rows = [{"a": 1, "b": "x"}, {"a": None}]
    assert data([], rows) == rows


def test_empty_dataset_metrics():
    out, _ = execute([{"op": "map", "as": "x", "expr": "a + 1"}], [])
    assert out["data"] == []
    assert out["metrics"] == {"rows_in": 0, "rows_out": 0}


def test_unknown_top_level_keys_ignored():
    out, _ = execute([{"op": "limit", "n": 1}], [{"a": 1}, {"a": 2}],
                     extra_key={"anything": True})
    assert out["data"] == [{"a": 1}]


def test_schema_error_still_reported_in_execute_mode():
    out = exec_error([{"op": "limit", "n": -1}], [{"a": 1}])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].n"


def test_bad_expr_in_filter_path():
    out = exec_error([{"op": "limit", "n": 3}, {"op": "filter", "where": "a ^^ 2"}],
                     [{"a": 1}])
    assert out["error_code"] == "BAD_EXPR"
    assert out["path"] == "pipeline.steps[1].where"


def test_bad_expr_unsupported_operator_message_mentions_operator():
    out = exec_error([{"op": "filter", "where": "a ^^ 2"}], [{"a": 1}])
    assert out["error_code"] == "BAD_EXPR"
    assert "^^" in out["message"]


# ---------------- select ----------------

def test_select_orders_columns_as_specified():
    _, pairs = execute(
        [{"op": "select", "columns": ["c", "a"]}],
        [{"a": 1, "b": 2, "c": 3}],
    )
    data_rows = dict(pairs)["data"]
    assert [list(r) for r in data_rows] == [[("c", 3), ("a", 1)]]


def test_select_missing_column_in_later_row():
    out = exec_error(
        [{"op": "limit", "n": 10}, {"op": "select", "columns": ["id", "x"]}],
        [{"id": 1, "x": 1}, {"id": 2}],
    )
    assert out["error_code"] == "MISSING_COLUMN"
    assert out["path"] == "pipeline.steps[1].columns[1]"


def test_select_keeps_null_valued_column():
    assert data([{"op": "select", "columns": ["a"]}], [{"a": None, "b": 1}]) == [{"a": None}]


# ---------------- map ----------------

def test_map_overwrites_existing_field():
    rows = data([{"op": "map", "as": "a", "expr": "a + 1"}], [{"a": 1, "b": 2}])
    assert rows == [{"a": 2, "b": 2}]


def test_map_missing_identifier_yields_null():
    rows = data([{"op": "map", "as": "y", "expr": "nope + 1"}], [{"a": 1}])
    assert rows == [{"a": 1, "y": None}]


def test_map_string_literal():
    assert eval_expr('"hello"') == "hello"


@pytest.mark.parametrize("expr,expected", [
    ("true", True),
    ("false", False),
    ("null", None),
    ("1 + 2 * 3", 7),
    ("(1 + 2) * 3", 9),
    ("10 - 4 - 3", 3),
    ("7 / 2", 3.5),
    ("-a + 3", 1),
    ("2.5 * 2", 5),
    ("1 < 2", True),
    ("2 <= 2", True),
    ("3 > 4", False),
    ("3 >= 4", False),
    ("1 == 1", True),
    ("1 != 2", True),
    ("2 == 2.0", True),
    ('"abc" == "abc"', True),
    ('"b" > "a"', True),
    ("true && false", False),
    ("true || false", True),
    ("!true", False),
    ("!false", True),
    ("true || false && false", True),
    ("(true || false) && false", False),
    ("1 + 1 == 2 && 3 > 2", True),
])
def test_expression_evaluation(expr, expected):
    value = eval_expr(expr, {"a": 2})
    assert value == expected
    assert type(value) is type(expected) or (
        isinstance(expected, (int, float)) and not isinstance(expected, bool)
        and isinstance(value, (int, float)) and not isinstance(value, bool)
    )


# ---------------- null handling ----------------

@pytest.mark.parametrize("expr", [
    "n + 1", "1 - n", "n * 2", "n / 2", "2 / n", "-n", "missing * 3", "null + 1",
])
def test_arithmetic_with_null_is_null(expr):
    assert eval_expr(expr, {"n": None}) is None


@pytest.mark.parametrize("expr", ["5 / 0", "5 / z", "0 / 0", "5.5 / 0.0"])
def test_division_by_zero_is_null(expr):
    assert eval_expr(expr, {"z": 0}) is None


@pytest.mark.parametrize("expr", [
    "n == 1", "n != 1", "n < 1", "n <= 1", "n > 1", "n >= 1",
    "n == null", "missing == 1", "missing != 1",
])
def test_comparisons_with_null_are_false(expr):
    assert eval_expr(expr, {"n": None}) is False
    assert not passes(expr, {"n": None})


def test_null_is_falsy_in_boolean_ops():
    assert eval_expr("n || false", {"n": None}) is False
    assert eval_expr("n && true", {"n": None}) is False
    assert eval_expr("!n", {"n": None}) is True
    assert eval_expr("!missing", {}) is True


def test_filter_on_null_field_drops_row():
    rows = data([{"op": "filter", "where": "flag"}],
                [{"id": 1, "flag": True}, {"id": 2, "flag": None}, {"id": 3}])
    assert rows == [{"id": 1, "flag": True}]


# ---------------- type semantics ----------------

@pytest.mark.parametrize("expr", [
    'a == "1"', 'a != "1"', 'a < "5"', 'a <= "5"', 'a > "0"', 'a >= "0"',
    "t == 1", "t != 1",
])
def test_type_mismatch_comparisons_are_false(expr):
    assert eval_expr(expr, {"a": 1, "t": True}) is False


# ---------------- filter ----------------

def test_filter_with_logical_operators():
    rows = data(
        [{"op": "filter", "where": 'price > 10 && !(qty == 0) || cat == "x"'}],
        [
            {"id": 1, "price": 20, "qty": 1, "cat": "y"},
            {"id": 2, "price": 20, "qty": 0, "cat": "y"},
            {"id": 3, "price": 5, "qty": 1, "cat": "x"},
            {"id": 4, "price": 5, "qty": 1, "cat": "y"},
        ],
    )
    assert [r["id"] for r in rows] == [1, 3]


def test_filter_preserves_row_order():
    out, _ = execute([{"op": "filter", "where": "v >= 2"}],
                     [{"v": 3}, {"v": 1}, {"v": 2}, {"v": 5}])
    assert out["data"] == [{"v": 3}, {"v": 2}, {"v": 5}]
    assert out["metrics"] == {"rows_in": 4, "rows_out": 3}


# ---------------- rename ----------------

def test_rename_from_to():
    rows = data([{"op": "rename", "from": "price", "to": "usd"}], [{"id": 1, "price": 3}])
    assert rows == [{"id": 1, "usd": 3}]


def test_rename_mapping_multiple():
    rows = data([{"op": "rename", "mapping": {"a": "x", "b": "y"}}],
                [{"a": 1, "b": 2, "c": 3}])
    assert rows == [{"x": 1, "y": 2, "c": 3}]


def test_rename_mapping_same_target_later_wins():
    rows = data([{"op": "rename", "mapping": {"a": "t", "b": "t"}}],
                [{"a": 1, "b": 2}])
    assert rows == [{"t": 2}]


def test_rename_missing_source_mapping_path():
    out = exec_error([{"op": "rename", "mapping": {"price": "p", "cost": "c"}}],
                     [{"price": 1}])
    assert out["error_code"] == "MISSING_COLUMN"
    assert out["path"] == "pipeline.steps[0].mapping.cost"


def test_rename_missing_source_from_to():
    out = exec_error([{"op": "rename", "from": "nope", "to": "x"}], [{"a": 1}])
    assert out["error_code"] == "MISSING_COLUMN"
    assert out["path"].startswith("pipeline.steps[0]")


# ---------------- limit ----------------

def test_limit_zero():
    out, _ = execute([{"op": "limit", "n": 0}], [{"a": 1}, {"a": 2}])
    assert out["data"] == []
    assert out["metrics"] == {"rows_in": 2, "rows_out": 0}


def test_limit_larger_than_dataset():
    assert data([{"op": "limit", "n": 10}], [{"a": 1}]) == [{"a": 1}]


def test_limit_then_filter_order_matters():
    rows = data([{"op": "limit", "n": 2}, {"op": "filter", "where": "a > 1"}],
                [{"a": 1}, {"a": 2}, {"a": 3}])
    assert rows == [{"a": 2}]
