"""Checkpoint 2: linear ETL executor (`--execute`)."""
import json
import subprocess
import sys

import pytest

from conftest import PROGRAM, ROOT, Result

CODES = {"MISSING_COLUMN", "BAD_EXPR", "EXECUTION_FAILED",
         "SCHEMA_VALIDATION_FAILED", "UNKNOWN_OP"}


def run_exec(payload, args=("--execute",)):
    data = payload if isinstance(payload, str) else json.dumps(payload)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        input=data,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    return Result(proc)


def body(steps, dataset, **extra):
    b = {"pipeline": {"steps": steps}, "dataset": dataset}
    b.update(extra)
    return b


def assert_data(r, data, rows_in=None):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert isinstance(r.json, dict), r.stdout
    assert r.json["status"] == "ok", r.json
    assert "normalized" not in r.json
    assert r.json["data"] == data, r.json
    metrics = r.json["metrics"]
    if rows_in is not None:
        assert metrics["rows_in"] == rows_in
    assert metrics["rows_out"] == len(data)


def assert_error(r, code, path=None, message=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert isinstance(r.json, dict), r.stdout
    assert r.json["status"] == "error"
    assert r.json["error_code"] == code, r.json
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:"), r.json
    assert "data" not in r.json
    if path is not None:
        assert r.json["path"] == path, r.json
    if message is not None:
        assert r.json["message"] == message, r.json


def map_values(expr, dataset):
    r = run_exec(body([{"op": "map", "as": "v", "expr": expr}], dataset))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    return [row["v"] for row in r.json["data"]]


def filter_ids(where, dataset):
    r = run_exec(body([{"op": "filter", "where": where}], dataset))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    return [row["id"] for row in r.json["data"]]


# ---------------------------------------------------------------- spec examples

def test_example_pipeline_execution():
    r = run_exec(body(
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
    ))
    assert_data(r, [
        {"id": 1, "price": 12.5, "qty": 8, "total": 100},
        {"id": 3, "price": 40, "qty": 3, "total": 120},
    ], rows_in=4)
    assert r.json["metrics"] == {"rows_in": 4, "rows_out": 2}
    assert set(r.json) == {"status", "data", "metrics"}


def test_example_missing_column():
    r = run_exec(body([{"op": "select", "columns": ["id", "price", "missing"]}],
                      [{"id": 1, "price": 9.5}]))
    assert_error(r, "MISSING_COLUMN", path="pipeline.steps[0].columns[2]",
                 message="ETL_ERROR: column 'missing' not found in row")


def test_example_bad_expr():
    r = run_exec(body([{"op": "map", "as": "bad", "expr": "price ** qty"}],
                      [{"price": 10, "qty": 2}]))
    assert_error(r, "BAD_EXPR", path="pipeline.steps[0].expr",
                 message="ETL_ERROR: unsupported operator '**'")


# ---------------------------------------------------------------- CLI flag

def test_without_flag_returns_normalized():
    r = run_exec(body([{"op": "LIMIT", "n": 1}], [{"a": 1}, {"a": 2}]), args=())
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok", "normalized": {"steps": [{"op": "limit", "n": 1}]}}


def test_execute_empty_pipeline_passes_rows_through():
    ds = [{"a": 1, "b": "x"}, {"a": 2, "b": None}]
    r = run_exec(body([], ds))
    assert_data(r, ds, rows_in=2)


def test_execute_empty_dataset():
    r = run_exec(body([{"op": "map", "as": "t", "expr": "a + 1"}], []))
    assert_data(r, [], rows_in=0)
    assert r.json["metrics"] == {"rows_in": 0, "rows_out": 0}


def test_execute_unknown_top_level_keys_ignored():
    r = run_exec(body([{"op": "limit", "n": 1}], [{"a": 1}, {"a": 2}], extra_key={"z": 1}))
    assert_data(r, [{"a": 1}], rows_in=2)


def test_execute_normalizes_op_case():
    r = run_exec(body([{"op": "  FILTER ", "where": " a > 1 "}], [{"a": 1}, {"a": 2}]))
    assert_data(r, [{"a": 2}], rows_in=2)


def test_execute_schema_error_still_reported():
    r = run_exec(body([{"op": "limit", "n": -1}], [{"a": 1}]))
    assert_error(r, "SCHEMA_VALIDATION_FAILED", path="pipeline.steps[0].n")


def test_execute_dataset_row_not_object():
    r = run_exec(body([], [{"a": 1}, 5]))
    assert r.returncode == 1
    assert r.json["status"] == "error"
    assert r.json["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert r.json["message"].startswith("ETL_ERROR:")


def test_execute_unknown_operator_in_filter():
    r = run_exec(body([{"op": "limit", "n": 5}, {"op": "filter", "where": "a ^^ b"}],
                      [{"a": 1, "b": 2}]))
    assert_error(r, "BAD_EXPR", path="pipeline.steps[1].where")


# ---------------------------------------------------------------- select

def test_select_column_order_follows_spec():
    r = run_exec(body([{"op": "select", "columns": ["c", "a"]}],
                      [{"a": 1, "b": 2, "c": 3}, {"a": 4, "b": 5, "c": 6}]))
    assert_data(r, [{"c": 3, "a": 1}, {"c": 6, "a": 4}], rows_in=2)
    data = dict(r.ordered)["data"]
    assert [[k for k, _ in row] for row in data] == [["c", "a"], ["c", "a"]]


def test_select_missing_in_some_rows():
    r = run_exec(body([{"op": "select", "columns": ["id", "price"]}],
                      [{"id": 1, "price": 2}, {"id": 2}]))
    assert_error(r, "MISSING_COLUMN", path="pipeline.steps[0].columns[1]")


def test_select_null_valued_column_exists():
    r = run_exec(body([{"op": "select", "columns": ["a"]}], [{"a": None, "b": 1}]))
    assert_data(r, [{"a": None}], rows_in=1)


def test_select_missing_column_in_later_step():
    r = run_exec(body([
        {"op": "map", "as": "t", "expr": "a + 1"},
        {"op": "select", "columns": ["t", "zz"]},
    ], [{"a": 1}]))
    assert_error(r, "MISSING_COLUMN", path="pipeline.steps[1].columns[1]")


def test_select_after_map_uses_new_column():
    r = run_exec(body([
        {"op": "map", "as": "t", "expr": "a * 2"},
        {"op": "select", "columns": ["t"]},
    ], [{"a": 1}, {"a": 3}]))
    assert_data(r, [{"t": 2}, {"t": 6}], rows_in=2)


# ---------------------------------------------------------------- map

def test_map_overwrites_existing_field():
    r = run_exec(body([{"op": "map", "as": "price", "expr": "price * 2"}],
                      [{"id": 1, "price": 5}]))
    assert_data(r, [{"id": 1, "price": 10}], rows_in=1)


def test_map_missing_identifier_is_null():
    assert map_values("missing + 1", [{"a": 1}]) == [None]


def test_map_literal_values():
    assert map_values("\"hello\"", [{"a": 1}]) == ["hello"]
    assert map_values("true", [{"a": 1}]) == [True]
    assert map_values("null", [{"a": 1}]) == [None]
    assert map_values("2.5", [{"a": 1}]) == [2.5]


def test_map_arithmetic():
    ds = [{"a": 7, "b": 2}]
    assert map_values("a + b", ds) == [9]
    assert map_values("a - b", ds) == [5]
    assert map_values("a * b", ds) == [14]
    assert map_values("a / b", ds) == [3.5]


def test_map_precedence():
    ds = [{"a": 1}]
    assert map_values("1 + 2 * 3", ds) == [7]
    assert map_values("(1 + 2) * 3", ds) == [9]
    assert map_values("10 - 4 - 3", ds) == [3]
    assert map_values("12 / 2 / 3", ds) == [2]


def test_map_null_arithmetic():
    ds = [{"a": None, "b": 3}]
    assert map_values("a + b", ds) == [None]
    assert map_values("b * a", ds) == [None]
    assert map_values("b - null", ds) == [None]


def test_map_division_by_zero_is_null():
    assert map_values("a / b", [{"a": 5, "b": 0}, {"a": 6, "b": 3}]) == [None, 2]


def test_map_comparison_result():
    assert map_values("a > 2", [{"a": 1}, {"a": 3}]) == [False, True]


# ---------------------------------------------------------------- filter

IDS = [
    {"id": 1, "x": 5, "s": "a", "f": True},
    {"id": 2, "x": None, "s": "b", "f": False},
    {"id": 3, "x": 10, "s": None, "f": None},
    {"id": 4, "x": "5", "s": "a", "f": True},
]


def test_filter_comparisons():
    assert filter_ids("x > 5", IDS) == [3]
    assert filter_ids("x >= 5", IDS) == [1, 3]
    assert filter_ids("x < 10", IDS) == [1]
    assert filter_ids("x <= 10", IDS) == [1, 3]
    assert filter_ids("x == 5", IDS) == [1]
    assert filter_ids("id != 2", IDS) == [1, 3, 4]


def test_filter_string_equality():
    assert filter_ids("s == \"a\"", IDS) == [1, 4]
    assert filter_ids("x == \"5\"", IDS) == [4]


def test_filter_type_mismatch_is_false():
    # "5" (string) vs number: neither equal nor ordered
    assert 4 not in filter_ids("x == 5", IDS)
    assert 4 not in filter_ids("x > 1", IDS)
    assert 4 not in filter_ids("x < 100", IDS)


def test_filter_null_comparisons_false():
    assert 2 not in filter_ids("x > 0", IDS)
    assert 2 not in filter_ids("x < 0", IDS)
    assert 2 not in filter_ids("x == 0", IDS)
    assert filter_ids("missing > 0", IDS) == []
    assert filter_ids("missing < 0", IDS) == []


def test_filter_boolean_operators():
    assert filter_ids("x > 1 && s == \"a\"", IDS) == [1]
    assert filter_ids("id == 1 || id == 3", IDS) == [1, 3]
    assert filter_ids("!(id == 1)", IDS) == [2, 3, 4]
    assert filter_ids("f", IDS) == [1, 4]
    assert filter_ids("!f", IDS) == [2, 3]


def test_filter_null_is_falsy():
    assert filter_ids("f && id > 0", IDS) == [1, 4]
    assert filter_ids("f || id == 2", IDS) == [1, 2, 4]
    assert filter_ids("missing || id == 3", IDS) == [3]
    assert filter_ids("!missing", IDS) == [1, 2, 3, 4]


def test_filter_logic_precedence():
    # && binds tighter than ||
    assert filter_ids("id == 1 || id == 2 && id == 3", IDS) == [1]
    assert filter_ids("(id == 1 || id == 2) && id == 2", IDS) == [2]
    assert filter_ids("id + 1 * 2 == 5", IDS) == [3]


def test_filter_boolean_literal_equality():
    assert filter_ids("f == true", IDS) == [1, 4]
    assert filter_ids("f == false", IDS) == [2]


def test_filter_division_by_zero_row_dropped():
    ds = [{"id": 1, "a": 1, "b": 0}, {"id": 2, "a": 4, "b": 2}]
    assert filter_ids("a / b > 1", ds) == [2]


# ---------------------------------------------------------------- rename

def test_rename_from_to():
    r = run_exec(body([{"op": "rename", "from": "price", "to": "cost"}],
                      [{"id": 1, "price": 3}]))
    assert_data(r, [{"id": 1, "cost": 3}], rows_in=1)


def test_rename_mapping_multiple():
    r = run_exec(body([{"op": "rename", "mapping": {"a": "x", "b": "y"}}],
                      [{"a": 1, "b": 2, "c": 3}]))
    assert_data(r, [{"x": 1, "y": 2, "c": 3}], rows_in=1)


def test_rename_mapping_same_target_later_wins():
    r = run_exec(body([{"op": "rename", "mapping": {"a": "t", "b": "t"}}],
                      [{"a": 1, "b": 2}]))
    assert_data(r, [{"t": 2}], rows_in=1)


def test_rename_missing_source_mapping():
    r = run_exec(body([{"op": "rename", "mapping": {"cost": "price"}}],
                      [{"id": 1, "price": 2}]))
    assert_error(r, "MISSING_COLUMN", path="pipeline.steps[0].mapping.cost")


def test_rename_missing_source_after_select():
    r = run_exec(body([
        {"op": "select", "columns": ["id"]},
        {"op": "rename", "mapping": {"price": "cost"}},
    ], [{"id": 1, "price": 2}]))
    assert_error(r, "MISSING_COLUMN", path="pipeline.steps[1].mapping.price")


def test_rename_then_expression_uses_new_name():
    r = run_exec(body([
        {"op": "rename", "from": "p", "to": "price"},
        {"op": "map", "as": "double", "expr": "price * 2"},
    ], [{"p": 4}]))
    assert_data(r, [{"price": 4, "double": 8}], rows_in=1)


# ---------------------------------------------------------------- limit

@pytest.mark.parametrize("n,expected", [(0, []), (1, [1]), (3, [1, 2, 3]), (10, [1, 2, 3])])
def test_limit(n, expected):
    r = run_exec(body([{"op": "limit", "n": n}], [{"id": 1}, {"id": 2}, {"id": 3}]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert [row["id"] for row in r.json["data"]] == expected
    assert r.json["metrics"] == {"rows_in": 3, "rows_out": len(expected)}


def test_filter_then_limit_metrics():
    ds = [{"id": i} for i in range(1, 11)]
    r = run_exec(body([{"op": "filter", "where": "id > 3"}, {"op": "limit", "n": 4}], ds))
    assert_data(r, [{"id": 4}, {"id": 5}, {"id": 6}, {"id": 7}], rows_in=10)
