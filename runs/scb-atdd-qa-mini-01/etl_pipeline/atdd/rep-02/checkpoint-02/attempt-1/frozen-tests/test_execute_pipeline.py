"""Checkpoint 2: linear ETL executor (`--execute` flag)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


def execute(steps, dataset, args=("--execute",), extra=None):
    req = {"pipeline": {"steps": steps}, "dataset": dataset}
    if extra:
        req.update(extra)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        input=json.dumps(req),
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        timeout=30,
    )
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        out = None
    assert out is not None, f"stdout not JSON: {proc.stdout!r} stderr={proc.stderr!r}"
    return proc.returncode, out


def ok(steps, dataset, **kw):
    code, out = execute(steps, dataset, **kw)
    assert out.get("status") == "ok", out
    assert code == 0, out
    assert "normalized" not in out, out
    assert set(out) == {"status", "data", "metrics"}, out
    assert out["metrics"] == {"rows_in": len(dataset), "rows_out": len(out["data"])}, out
    return out


def err(steps, dataset, error_code, path=None, message=None):
    code, out = execute(steps, dataset)
    assert out.get("status") == "error", out
    assert code != 0, out
    assert set(out) == {"status", "error_code", "message", "path"}, out
    assert out["message"].startswith("ETL_ERROR:"), out
    assert out["error_code"] == error_code, out
    if path is not None:
        assert out["path"] == path, out
    if message is not None:
        assert out["message"] == message, out
    return out


def where(expr, dataset):
    return ok([{"op": "filter", "where": expr}], dataset)["data"]


def mapped(expr, row):
    out = ok([{"op": "map", "as": "r", "expr": expr}], [row])
    return out["data"][0]["r"]


# ---------- spec examples ----------

def test_example1_pipeline_execution():
    out = ok([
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
    assert out == {
        "status": "ok",
        "data": [
            {"id": 1, "price": 12.5, "qty": 8, "total": 100},
            {"id": 3, "price": 40, "qty": 3, "total": 120},
        ],
        "metrics": {"rows_in": 4, "rows_out": 2},
    }


def test_example2_missing_column():
    err([{"op": "select", "columns": ["id", "price", "missing"]}],
        [{"id": 1, "price": 9.5}],
        "MISSING_COLUMN", "pipeline.steps[0].columns[2]",
        "ETL_ERROR: column 'missing' not found in row")


def test_example3_bad_operator():
    err([{"op": "map", "as": "bad", "expr": "price ** qty"}],
        [{"price": 10, "qty": 2}],
        "BAD_EXPR", "pipeline.steps[0].expr",
        "ETL_ERROR: unsupported operator '**'")


# ---------- flag behavior ----------

def test_without_execute_flag_returns_normalized():
    code, out = execute([{"op": "LIMIT", "n": 1}], [{"a": 1}, {"a": 2}], args=())
    assert code == 0, out
    assert out == {"status": "ok", "normalized": {"steps": [{"op": "limit", "n": 1}]}}


def test_empty_pipeline_returns_dataset():
    ds = [{"a": 1}, {"b": "x", "c": None}]
    out = ok([], ds)
    assert out["data"] == ds
    assert out["metrics"] == {"rows_in": 2, "rows_out": 2}


def test_empty_dataset():
    out = ok([{"op": "map", "as": "y", "expr": "x + 1"}, {"op": "limit", "n": 3}], [])
    assert out["data"] == []
    assert out["metrics"] == {"rows_in": 0, "rows_out": 0}


def test_unknown_top_level_keys_ignored():
    out = ok([{"op": "limit", "n": 1}], [{"a": 1}, {"a": 2}], extra={"meta": {"x": 1}})
    assert out["data"] == [{"a": 1}]


def test_schema_error_still_reported_in_execute_mode():
    err([{"op": "limit", "n": -1}], [{"a": 1}],
        "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].n")


def test_dataset_row_not_object_in_execute_mode():
    err([], [{"a": 1}, 3], "SCHEMA_VALIDATION_FAILED")


# ---------- select ----------

def test_select_column_order_follows_spec():
    out = ok([{"op": "select", "columns": ["c", "a"]}],
             [{"a": 1, "b": 2, "c": 3}, {"c": 6, "b": 5, "a": 4}])
    assert out["data"] == [{"c": 3, "a": 1}, {"c": 6, "a": 4}]
    for row in out["data"]:
        assert list(row.keys()) == ["c", "a"]


def test_select_missing_in_some_row():
    err([{"op": "limit", "n": 10}, {"op": "select", "columns": ["a", "b"]}],
        [{"a": 1, "b": 2}, {"a": 3}],
        "MISSING_COLUMN", "pipeline.steps[1].columns[1]")


def test_select_null_value_is_present():
    out = ok([{"op": "select", "columns": ["a"]}], [{"a": None, "b": 1}])
    assert out["data"] == [{"a": None}]


def test_select_after_map_can_use_new_column():
    out = ok([{"op": "map", "as": "t", "expr": "a + 1"}, {"op": "select", "columns": ["t"]}],
             [{"a": 1}])
    assert out["data"] == [{"t": 2}]


# ---------- map ----------

def test_map_overwrites_existing_field():
    out = ok([{"op": "map", "as": "price", "expr": "price * 2"}], [{"id": 1, "price": 5}])
    assert out["data"] == [{"id": 1, "price": 10}]


def test_map_chained():
    out = ok([
        {"op": "map", "as": "t", "expr": "a * b"},
        {"op": "map", "as": "u", "expr": "t - 1"},
    ], [{"a": 3, "b": 4}])
    assert out["data"] == [{"a": 3, "b": 4, "t": 12, "u": 11}]


def test_map_string_literal():
    assert mapped('"hello"', {"a": 1}) == "hello"


@pytest.mark.parametrize("expr,expected", [
    ("1 + 2 * 3", 7),
    ("(1 + 2) * 3", 9),
    ("10 - 4 - 3", 3),
    ("12 / 3 / 2", 2),
    ("10 / 4", 2.5),
    ("a * b + c", 23),
    ("a + b * c", 38),
])
def test_arithmetic_precedence(expr, expected):
    assert mapped(expr, {"a": 5, "b": 4, "c": 3}) == expected


@pytest.mark.parametrize("expr", [
    "x * null", "null + 1", "x + missing", "missing - 1", "a / missing", "n * 2",
])
def test_arithmetic_with_null_is_null(expr):
    assert mapped(expr, {"x": 3, "a": 1, "n": None}) is None


@pytest.mark.parametrize("expr", ["a / 0", "a / z", "0 / 0"])
def test_division_by_zero_is_null(expr):
    assert mapped(expr, {"a": 5, "z": 0}) is None


def test_missing_identifier_resolves_to_null():
    out = ok([{"op": "map", "as": "y", "expr": "nope"}], [{"a": 1}])
    assert out["data"] == [{"a": 1, "y": None}]


# ---------- filter / comparisons ----------

DS = [
    {"id": 1, "v": 5, "s": "a", "f": True},
    {"id": 2, "v": None, "s": "b", "f": False},
    {"id": 3, "s": "5", "f": True},
    {"id": 4, "v": 10, "s": "c", "f": False},
]


def ids(rows):
    return [r["id"] for r in rows]


def test_filter_preserves_rows_and_order():
    rows = where("v > 1", DS)
    assert rows == [DS[0], DS[3]]


@pytest.mark.parametrize("expr,expected", [
    ("v == 5", [1]),
    ("v != 5", [4]),
    ("v < 10", [1]),
    ("v <= 10", [1, 4]),
    ("v >= 5", [1, 4]),
    ("v == null", []),
    ("v != null", []),
    ("missing == null", []),
    ("missing < 1", []),
    ("missing >= 0", []),
])
def test_comparisons_involving_null_false(expr, expected):
    assert ids(where(expr, DS)) == expected


@pytest.mark.parametrize("expr,expected", [
    ('s == "b"', [2]),
    ('s != "b"', [1, 3, 4]),
    ('s == 5', []),
    ('s != 5', []),
    ('v == "5"', []),
    ('v < "z"', []),
    ('s > 0', []),
    ('f == true', [1, 3]),
    ('f == 1', []),
    ('f != 1', []),
])
def test_type_semantics(expr, expected):
    assert ids(where(expr, DS)) == expected


@pytest.mark.parametrize("expr,expected", [
    ("f && v > 1", [1]),
    ("f || v > 6", [1, 3, 4]),
    ("!f", [2, 4]),
    ("!(v > 6)", [1, 2, 3]),
    ("f && true", [1, 3]),
    ("missing || f", [1, 3]),
    ("!missing && id == 2", [2]),
    ("v == null || id == 3", [3]),
    ("false", []),
    ("true", [1, 2, 3, 4]),
])
def test_boolean_operators(expr, expected):
    assert ids(where(expr, DS)) == expected


def test_or_and_precedence():
    # && binds tighter than ||: true || (false && false) -> true
    ds = [{"id": 1, "a": True, "b": False, "c": False}]
    assert ids(where("a || b && c", ds)) == [1]
    assert ids(where("(a || b) && c", ds)) == []


def test_comparison_binds_tighter_than_logical_and_arithmetic():
    ds = [{"id": 1, "a": 2, "b": 3}]
    assert ids(where("a + 1 == b && b * 2 > 5", ds)) == [1]


def test_null_literal_in_filter_is_falsy():
    assert where("null", [{"id": 1}]) == []


@pytest.mark.parametrize("expr", ["a ^^ b", "a ** b"])
def test_filter_unknown_operator_bad_expr(expr):
    err([{"op": "limit", "n": 5}, {"op": "filter", "where": expr}],
        [{"a": 1, "b": 2}], "BAD_EXPR", "pipeline.steps[1].where")


# ---------- rename ----------

def test_rename_from_to():
    out = ok([{"op": "rename", "from": "price", "to": "usd"}], [{"id": 1, "price": 3}])
    assert out["data"] == [{"id": 1, "usd": 3}]


def test_rename_mapping_multiple():
    out = ok([{"op": "rename", "mapping": {"a": "x", "b": "y"}}], [{"a": 1, "b": 2, "c": 3}])
    assert out["data"] == [{"x": 1, "y": 2, "c": 3}]


def test_rename_later_mapping_overwrites_same_target():
    out = ok([{"op": "rename", "mapping": {"a": "t", "b": "t"}}], [{"a": 1, "b": 2, "c": 3}])
    assert out["data"] == [{"t": 2, "c": 3}]


def test_rename_missing_source_mapping():
    err([{"op": "rename", "mapping": {"cost": "price"}}], [{"id": 1, "price": 9}],
        "MISSING_COLUMN", "pipeline.steps[0].mapping.cost")


def test_rename_missing_source_from_to():
    out = err([{"op": "rename", "from": "cost", "to": "c"}], [{"id": 1}], "MISSING_COLUMN")
    assert out["path"].startswith("pipeline.steps[0]")


def test_rename_after_select_drops_column():
    err([{"op": "select", "columns": ["id"]}, {"op": "rename", "mapping": {"price": "p"}}],
        [{"id": 1, "price": 9}], "MISSING_COLUMN", "pipeline.steps[1].mapping.price")


# ---------- limit ----------

def test_limit_zero():
    out = ok([{"op": "limit", "n": 0}], [{"a": 1}, {"a": 2}])
    assert out["data"] == []
    assert out["metrics"] == {"rows_in": 2, "rows_out": 0}


def test_limit_larger_than_dataset():
    out = ok([{"op": "limit", "n": 10}], [{"a": 1}, {"a": 2}])
    assert out["data"] == [{"a": 1}, {"a": 2}]


def test_metrics_after_filter_and_limit():
    ds = [{"v": i} for i in range(10)]
    out = ok([{"op": "filter", "where": "v >= 3"}, {"op": "limit", "n": 4}], ds)
    assert out["data"] == [{"v": 3}, {"v": 4}, {"v": 5}, {"v": 6}]
    assert out["metrics"] == {"rows_in": 10, "rows_out": 4}
