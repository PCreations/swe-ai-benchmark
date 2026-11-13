import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


def run_raw(stdin_text):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM)],
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    return proc


def run(request):
    proc = run_raw(json.dumps(request))
    try:
        out = json.loads(proc.stdout)
        pairs = json.loads(proc.stdout, object_pairs_hook=lambda p: p)
    except json.JSONDecodeError:
        pytest.fail(f"stdout is not JSON: {proc.stdout!r} stderr={proc.stderr!r}")
    return proc.returncode, (out, pairs)


def to_obj(result):
    return result[0]


def req(steps, **extra):
    r = {"pipeline": {"steps": steps}, "dataset": []}
    r.update(extra)
    return r


def ok_steps(request):
    code, raw = run(request)
    out = to_obj(raw)
    assert code == 0, out
    assert out["status"] == "ok"
    assert set(out.keys()) == {"status", "normalized"}
    return out["normalized"]["steps"], raw


def error(request):
    code, raw = run(request)
    out = to_obj(raw)
    assert code == 1, out
    assert out["status"] == "error"
    assert isinstance(out["message"], str)
    assert out["message"].startswith("ETL_ERROR:")
    return out


def step_keys(raw, i):
    """Key order of normalized step i from raw pairs output."""
    normalized = dict(raw[1])["normalized"]
    steps = dict(normalized)["steps"]
    return [k for k, _ in steps[i]]


# ---------------- Spec examples ----------------

def test_example1_casing_and_rename_from_to():
    steps, _ = ok_steps(req([
        {"op": "Select", "columns": ["id", "price", "category"]},
        {"op": "rename", "from": "price", "to": "usd_price"},
    ]))
    assert steps == [
        {"op": "select", "columns": ["id", "price", "category"]},
        {"op": "rename", "mapping": {"price": "usd_price"}},
    ]


def test_example2_unknown_op():
    out = error(req([{"op": "TRANSPOSE"}]))
    assert out["error_code"] == "UNKNOWN_OP"
    assert out["path"] == "pipeline.steps[0].op"


def test_example3_empty_pipeline():
    code, raw = run(req([]))
    assert code == 0
    assert to_obj(raw) == {"status": "ok", "normalized": {"steps": []}}


# ---------------- Normalization ----------------

def test_op_trimmed_and_lowercased():
    steps, _ = ok_steps(req([{"op": "  SeLeCt ", "columns": ["a"]}]))
    assert steps == [{"op": "select", "columns": ["a"]}]


def test_filter_where_trimmed():
    steps, _ = ok_steps(req([{"op": "filter", "where": "  qty > 1  "}]))
    assert steps == [{"op": "filter", "where": "qty > 1"}]


def test_map_as_and_expr_trimmed():
    steps, _ = ok_steps(req([{"op": "MAP", "as": " total ", "expr": " qty * price "}]))
    assert steps == [{"op": "map", "as": "total", "expr": "qty * price"}]


def test_map_key_ordering_op_first_then_alpha():
    _, raw = ok_steps(req([{"expr": "a + b", "as": "c", "op": "map"}]))
    assert step_keys(raw, 0) == ["op", "as", "expr"]


def test_select_key_ordering():
    _, raw = ok_steps(req([{"columns": ["x"], "op": "select"}]))
    assert step_keys(raw, 0) == ["op", "columns"]


def test_column_names_preserved_exactly():
    steps, _ = ok_steps(req([{"op": "select", "columns": [" id ", "Price", "my col"]}]))
    assert steps[0]["columns"] == [" id ", "Price", "my col"]


def test_rename_from_to_trimmed():
    steps, _ = ok_steps(req([{"op": "rename", "from": "  price ", "to": " usd_price  "}]))
    assert steps == [{"op": "rename", "mapping": {"price": "usd_price"}}]


def test_rename_mapping_preserved_exactly():
    mapping = {" a ": "b b", "C": " d"}
    steps, _ = ok_steps(req([{"op": "rename", "mapping": mapping}]))
    assert steps == [{"op": "rename", "mapping": mapping}]


def test_limit_normalized():
    steps, _ = ok_steps(req([{"op": " Limit", "n": 5}]))
    assert steps == [{"op": "limit", "n": 5}]


def test_limit_zero_valid():
    steps, _ = ok_steps(req([{"op": "limit", "n": 0}]))
    assert steps == [{"op": "limit", "n": 0}]


def test_unknown_step_keys_dropped():
    steps, _ = ok_steps(req([
        {"op": "select", "columns": ["a"], "comment": "hi", "extra": 1},
        {"op": "limit", "n": 2, "foo": "bar"},
    ]))
    assert steps == [{"op": "select", "columns": ["a"]}, {"op": "limit", "n": 2}]


def test_unknown_top_level_keys_ignored():
    steps, _ = ok_steps(req([{"op": "limit", "n": 1}], meta={"x": 1}, version="1"))
    assert steps == [{"op": "limit", "n": 1}]


def test_multi_step_pipeline_order_preserved():
    steps, _ = ok_steps(req([
        {"op": "filter", "where": "price > 10 and not (qty == 0)"},
        {"op": "map", "as": "total", "expr": "(qty + 1) * price / 2 - 3"},
        {"op": "select", "columns": ["id", "total"]},
        {"op": "rename", "mapping": {"total": "sum"}},
        {"op": "limit", "n": 10},
    ], dataset=[{"id": 1, "price": 20, "qty": 2}]))
    assert [s["op"] for s in steps] == ["filter", "map", "select", "rename", "limit"]
    assert steps[0]["where"] == "price > 10 and not (qty == 0)"
    assert steps[1]["expr"] == "(qty + 1) * price / 2 - 3"


@pytest.mark.parametrize("expr", [
    "a >= 1", "a <= 1", "a != b", "a < b or b > c", "not a", "-a + 3",
])
def test_valid_expressions_accepted(expr):
    steps, _ = ok_steps(req([{"op": "filter", "where": expr}]))
    assert steps[0]["where"] == expr


# ---------------- Errors ----------------

def test_unknown_op_message_and_index():
    out = error(req([{"op": "limit", "n": 1}, {"op": " Pivot "}]))
    assert out["error_code"] == "UNKNOWN_OP"
    assert out["path"] == "pipeline.steps[1].op"


def test_select_missing_columns():
    out = error(req([{"op": "select"}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0]")


def test_select_columns_not_strings():
    out = error(req([{"op": "select", "columns": ["a", 3]}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0].columns")


def test_select_columns_not_array():
    out = error(req([{"op": "select", "columns": "a"}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].columns"


def test_limit_negative():
    out = error(req([{"op": "limit", "n": -1}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].n"


def test_limit_not_integer():
    out = error(req([{"op": "limit", "n": 1.5}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].n"


def test_limit_string_n():
    out = error(req([{"op": "limit", "n": "3"}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].n"


def test_map_empty_as_after_trim():
    out = error(req([{"op": "map", "as": "   ", "expr": "a + 1"}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].as"


def test_map_missing_expr():
    out = error(req([{"op": "map", "as": "x"}]))
    assert out["error_code"] in ("SCHEMA_VALIDATION_FAILED", "BAD_EXPR")
    assert out["path"].startswith("pipeline.steps[0]")


def test_filter_where_whitespace_only():
    out = error(req([{"op": "filter", "where": "   "}]))
    assert out["error_code"] in ("SCHEMA_VALIDATION_FAILED", "BAD_EXPR")
    assert out["path"] == "pipeline.steps[0].where"


def test_filter_bad_expr_consecutive_operators():
    out = error(req([{"op": "filter", "where": "price ^^ 2"}]))
    assert out["error_code"] == "BAD_EXPR"
    assert out["path"] == "pipeline.steps[0].where"


def test_map_bad_expr():
    out = error(req([
        {"op": "select", "columns": ["a"]},
        {"op": "map", "as": "b", "expr": "a + * 2"},
    ]))
    assert out["error_code"] == "BAD_EXPR"
    assert out["path"] == "pipeline.steps[1].expr"


def test_bad_expr_unbalanced_parens():
    out = error(req([{"op": "filter", "where": "(a > 1"}]))
    assert out["error_code"] == "BAD_EXPR"
    assert out["path"] == "pipeline.steps[0].where"


def test_rename_missing_to():
    out = error(req([{"op": "rename", "from": "a"}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0]")


def test_rename_empty_from_after_trim():
    out = error(req([{"op": "rename", "from": "  ", "to": "b"}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].from"


def test_rename_mapping_non_string_value():
    out = error(req([{"op": "rename", "mapping": {"a": 1}}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0].mapping")


def test_rename_mapping_not_object():
    out = error(req([{"op": "rename", "mapping": ["a", "b"]}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].mapping"


def test_step_missing_op():
    out = error(req([{"columns": ["a"]}]))
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0]")


def test_missing_dataset():
    out = error({"pipeline": {"steps": []}})
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"


def test_dataset_element_not_object():
    out = error({"pipeline": {"steps": []}, "dataset": [1]})
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"


def test_steps_not_array():
    out = error({"pipeline": {"steps": {}}, "dataset": []})
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"


def test_error_output_keys():
    out = error(req([{"op": "transpose"}]))
    assert set(out.keys()) == {"status", "error_code", "message", "path"}


def test_invalid_json_input():
    proc = run_raw("{not json")
    assert proc.returncode == 1
    out = json.loads(proc.stdout)
    assert out["status"] == "error"
    assert out["message"].startswith("ETL_ERROR:")
