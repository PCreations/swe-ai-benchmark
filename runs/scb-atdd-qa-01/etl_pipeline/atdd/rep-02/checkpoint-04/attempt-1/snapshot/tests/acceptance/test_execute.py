"""Checkpoint 2: linear ETL executor (`--execute` flag)."""
import json
import os
import subprocess
import sys
from collections import OrderedDict

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCRIPT = os.path.join(ROOT, "etl_pipeline.py")


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.json = json.loads(proc.stdout)
            self.ordered = json.loads(proc.stdout, object_pairs_hook=OrderedDict)
        except ValueError:
            self.json = None
            self.ordered = None


def run(payload, args=("--execute",)):
    proc = subprocess.run(
        [sys.executable, SCRIPT, *args],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=30,
    )
    return Result(proc)


def execute(steps, dataset):
    return run({"pipeline": {"steps": steps}, "dataset": dataset})


def assert_ok(r, data, rows_in=None):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "data", "metrics"}, r.json
    assert r.json["status"] == "ok"
    assert r.json["data"] == data
    if rows_in is not None:
        assert r.json["metrics"] == {"rows_in": rows_in, "rows_out": len(data)}


def assert_error(r, code, path, message=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "error_code", "message", "path"}
    assert r.json["status"] == "error"
    assert r.json["error_code"] == code
    assert r.json["message"].startswith("ETL_ERROR:")
    assert r.json["path"] == path
    if message is not None:
        assert r.json["message"] == message


def filter_ids(where, dataset):
    r = execute([{"op": "filter", "where": where}], dataset)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    return [row["id"] for row in r.json["data"]]


def map_value(expr, row):
    r = execute([{"op": "map", "as": "out", "expr": expr}], [row])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok", r.json
    return r.json["data"][0]["out"]


# ---------------------------------------------------------------- spec examples

def test_example1_pipeline_execution():
    r = execute(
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
    assert_ok(r, [
        {"id": 1, "price": 12.5, "qty": 8, "total": 100},
        {"id": 3, "price": 40, "qty": 3, "total": 120},
    ], rows_in=4)
    assert r.json["metrics"] == {"rows_in": 4, "rows_out": 2}


def test_example2_missing_column():
    r = execute([{"op": "select", "columns": ["id", "price", "missing"]}],
                [{"id": 1, "price": 9.5}])
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].columns[2]",
                 "ETL_ERROR: column 'missing' not found in row")


def test_example3_bad_expr():
    r = execute([{"op": "map", "as": "bad", "expr": "price ** qty"}],
                [{"price": 10, "qty": 2}])
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].expr",
                 "ETL_ERROR: unsupported operator '**'")


# ---------------------------------------------------------------- CLI flag

def test_without_execute_flag_returns_normalized():
    payload = {"pipeline": {"steps": [{"op": "Limit", "n": 1}]},
               "dataset": [{"a": 1}, {"a": 2}]}
    r = run(payload, args=())
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok",
                      "normalized": {"steps": [{"op": "limit", "n": 1}]}}


def test_execute_has_no_normalized_field():
    r = execute([{"op": "Limit", "n": 1}], [{"a": 1}, {"a": 2}])
    assert_ok(r, [{"a": 1}], rows_in=2)
    assert "normalized" not in r.json


def test_empty_pipeline_returns_dataset_unchanged():
    ds = [{"a": 1, "b": "x"}, {"a": None, "c": [1, 2], "d": {"k": True}}]
    assert_ok(execute([], ds), ds, rows_in=2)


def test_empty_dataset():
    r = execute([{"op": "map", "as": "t", "expr": "a + 1"},
                 {"op": "filter", "where": "t > 1"}], [])
    assert_ok(r, [], rows_in=0)


def test_unknown_top_level_keys_ignored():
    r = run({"pipeline": {"steps": [{"op": "limit", "n": 1}]},
             "dataset": [{"a": 1}], "other": {"x": 1}})
    assert_ok(r, [{"a": 1}], rows_in=1)


def test_non_object_row_is_schema_error():
    r = execute([], [{"a": 1}, 5])
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json["status"] == "error"
    assert r.json["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert r.json["message"].startswith("ETL_ERROR:")


def test_normalization_applied_before_execution():
    r = execute([{"op": " FILTER ", "where": "  a > 1 "},
                 {"op": "Rename", "from": " a ", "to": " b "}],
                [{"a": 1}, {"a": 2}])
    assert_ok(r, [{"b": 2}], rows_in=2)


def test_unknown_op_still_reported_in_execute_mode():
    r = execute([{"op": "pivot"}], [{"a": 1}])
    assert_error(r, "UNKNOWN_OP", "pipeline.steps[0].op")


# ---------------------------------------------------------------- select

def test_select_output_column_order_follows_columns():
    r = execute([{"op": "select", "columns": ["c", "a"]}],
                [{"a": 1, "b": 2, "c": 3}])
    assert_ok(r, [{"c": 3, "a": 1}], rows_in=1)
    assert list(r.ordered["data"][0].keys()) == ["c", "a"]


def test_select_missing_column_in_later_row():
    r = execute([{"op": "limit", "n": 10},
                 {"op": "select", "columns": ["id", "x"]}],
                [{"id": 1, "x": 1}, {"id": 2}])
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[1].columns[1]")


def test_select_column_with_null_value_exists():
    r = execute([{"op": "select", "columns": ["a"]}], [{"a": None, "b": 1}])
    assert_ok(r, [{"a": None}], rows_in=1)


def test_select_after_filter_only_checks_remaining_rows():
    r = execute([{"op": "filter", "where": "id == 1"},
                 {"op": "select", "columns": ["id", "x"]}],
                [{"id": 1, "x": 10}, {"id": 2}])
    assert_ok(r, [{"id": 1, "x": 10}], rows_in=2)


# ---------------------------------------------------------------- map

def test_map_adds_field():
    r = execute([{"op": "map", "as": "t", "expr": "a + b"}],
                [{"a": 1, "b": 2}, {"a": 10, "b": -3}])
    assert_ok(r, [{"a": 1, "b": 2, "t": 3}, {"a": 10, "b": -3, "t": 7}], rows_in=2)


def test_map_overwrites_existing_field():
    r = execute([{"op": "map", "as": "a", "expr": "a * 10"}], [{"a": 2, "b": 1}])
    assert_ok(r, [{"a": 20, "b": 1}], rows_in=1)


def test_map_missing_identifier_resolves_to_null():
    r = execute([{"op": "map", "as": "t", "expr": "nope + 1"}], [{"a": 1}])
    assert_ok(r, [{"a": 1, "t": None}], rows_in=1)


def test_map_chained_uses_previous_result():
    r = execute([{"op": "map", "as": "t", "expr": "a * 2"},
                 {"op": "map", "as": "u", "expr": "t + 1"}], [{"a": 3}])
    assert_ok(r, [{"a": 3, "t": 6, "u": 7}], rows_in=1)


# ---------------------------------------------------------------- rename

def test_rename_from_to():
    r = execute([{"op": "rename", "from": "price", "to": "usd"}],
                [{"id": 1, "price": 5}])
    assert_ok(r, [{"id": 1, "usd": 5}], rows_in=1)


def test_rename_mapping_multiple():
    r = execute([{"op": "rename", "mapping": {"a": "x", "b": "y"}}],
                [{"a": 1, "b": 2, "c": 3}])
    assert_ok(r, [{"x": 1, "y": 2, "c": 3}], rows_in=1)


def test_rename_same_target_later_wins():
    r = execute([{"op": "rename", "mapping": {"a": "t", "b": "t"}}],
                [{"a": 1, "b": 2}])
    assert_ok(r, [{"t": 2}], rows_in=1)


def test_rename_missing_source_mapping_path():
    r = execute([{"op": "rename", "mapping": {"cost": "c"}}], [{"id": 1}])
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].mapping.cost")


def test_rename_missing_source_after_select():
    r = execute([{"op": "select", "columns": ["id"]},
                 {"op": "rename", "mapping": {"id": "key", "price": "p"}}],
                [{"id": 1, "price": 2}])
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[1].mapping.price")


# ---------------------------------------------------------------- filter / limit

def test_filter_basic():
    ds = [{"id": 1, "v": 5}, {"id": 2, "v": 15}, {"id": 3, "v": 25}]
    assert filter_ids("v > 10", ds) == [2, 3]


def test_filter_missing_identifier_drops_rows():
    assert filter_ids("nope > 1", [{"id": 1}, {"id": 2}]) == []


def test_limit_more_than_rows():
    r = execute([{"op": "limit", "n": 10}], [{"a": 1}, {"a": 2}])
    assert_ok(r, [{"a": 1}, {"a": 2}], rows_in=2)


def test_limit_zero():
    r = execute([{"op": "limit", "n": 0}], [{"a": 1}, {"a": 2}])
    assert_ok(r, [], rows_in=2)


def test_metrics_rows_in_is_original_length():
    r = execute([{"op": "filter", "where": "a > 1"}, {"op": "limit", "n": 1}],
                [{"a": 1}, {"a": 2}, {"a": 3}, {"a": 4}])
    assert_ok(r, [{"a": 2}], rows_in=4)


# ---------------------------------------------------------------- expressions

@pytest.mark.parametrize("expr,expected", [
    ("1 + 2 * 3", 7),
    ("(1 + 2) * 3", 9),
    ("10 - 4 - 3", 3),
    ("12 / 4 / 3", 1),
    ("7 / 2", 3.5),
    ("a * b + 1", 13),
    ("2.5 * 2", 5),
])
def test_arithmetic(expr, expected):
    assert map_value(expr, {"a": 3, "b": 4}) == expected


@pytest.mark.parametrize("expr", [
    "a + 1", "1 - a", "a * 2", "a / 2", "2 / a", "a + b * 2",
])
def test_null_arithmetic(expr):
    assert map_value(expr, {"a": None, "b": 1}) is None


@pytest.mark.parametrize("expr", ["a / 0", "a / b", "0 / 0"])
def test_division_by_zero_is_null(expr):
    assert map_value(expr, {"a": 5, "b": 0}) is None


@pytest.mark.parametrize("expr,expected", [
    ("a > 1", True),
    ("a < 1", False),
    ("a >= 3", True),
    ("a <= 2", False),
    ("a == 3", True),
    ("a != 3", False),
    ("s == \"hi\"", True),
    ("s != \"ho\"", True),
    ("\"a\" < \"b\"", True),
    ("true == true", True),
    ("false != true", True),
])
def test_comparisons(expr, expected):
    assert map_value(expr, {"a": 3, "s": "hi"}) is expected


@pytest.mark.parametrize("expr", [
    "n == null", "n == 1", "n < 1", "n > 1", "n <= 1", "n >= 1",
    "1 == n", "null == null", "missing == null",
])
def test_comparisons_with_null_are_false(expr):
    assert map_value(expr, {"n": None}) is False


@pytest.mark.parametrize("expr,expected", [
    ("a == \"1\"", False),
    # spec: "Equality (==, !=): Type mismatch returns false"
    ("a != \"1\"", False),
    ("a < \"5\"", False),
    ("a > \"0\"", False),
    ("a >= \"1\"", False),
    ("a <= \"1\"", False),
    ("t == 1", False),
])
def test_type_mismatch_comparisons(expr, expected):
    assert map_value(expr, {"a": 1, "t": True}) is expected


@pytest.mark.parametrize("where,ids", [
    ("v > 1 && v < 4", [2, 3]),
    ("v < 2 || v > 3", [1, 4]),
    ("!(v > 2)", [1, 2]),
    ("v == 1 || v == 2 && v == 3", [1]),
    ("(v == 1 || v == 2) && v == 2", [2]),
    ("!n", [1, 2, 3, 4]),
    ("n || v == 4", [4]),
    ("n && true", []),
    ("missing || v == 1", [1]),
])
def test_boolean_operators(where, ids):
    ds = [{"id": i, "v": i, "n": None} for i in range(1, 5)]
    assert filter_ids(where, ds) == ids


def test_string_literal_filter():
    ds = [{"id": 1, "cat": "toys"}, {"id": 2, "cat": "food"}]
    assert filter_ids("cat == \"food\"", ds) == [2]


def test_boolean_field_filter():
    ds = [{"id": 1, "ok": True}, {"id": 2, "ok": False}]
    assert filter_ids("ok == true", ds) == [1]


@pytest.mark.parametrize("expr", ["price ** qty", "price ^^ qty"])
def test_unknown_operator_in_filter_is_bad_expr(expr):
    r = execute([{"op": "select", "columns": ["price", "qty"]},
                 {"op": "filter", "where": expr}], [{"price": 1, "qty": 2}])
    assert_error(r, "BAD_EXPR", "pipeline.steps[1].where")


def test_unbalanced_parenthesis_bad_expr():
    r = execute([{"op": "map", "as": "x", "expr": "(a + 1"}], [{"a": 1}])
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].expr")
