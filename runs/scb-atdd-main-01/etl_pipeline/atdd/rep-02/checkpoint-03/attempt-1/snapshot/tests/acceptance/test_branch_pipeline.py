"""Acceptance tests for checkpoint 3: branching transformations (branch step)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


def run(request, args=()):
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
    except json.JSONDecodeError:
        pytest.fail(f"stdout is not JSON: {proc.stdout!r} stderr={proc.stderr!r}")
    return proc.returncode, out


def execute(steps, dataset):
    code, out = run({"pipeline": {"steps": steps}, "dataset": dataset},
                    ("--execute",))
    assert code == 0, out
    assert out["status"] == "ok", out
    assert set(out.keys()) == {"status", "data", "metrics"}, out
    assert out["metrics"] == {"rows_in": len(dataset), "rows_out": len(out["data"])}
    return out["data"]


def normalize(steps):
    code, out = run({"pipeline": {"steps": steps}, "dataset": []})
    assert code == 0, out
    assert out["status"] == "ok", out
    return out["normalized"]["steps"]


def error(steps, dataset=(), execute_mode=False):
    args = ("--execute",) if execute_mode else ()
    code, out = run({"pipeline": {"steps": steps}, "dataset": list(dataset)}, args)
    assert code == 1, out
    assert out["status"] == "error", out
    assert set(out.keys()) == {"status", "error_code", "message", "path"}, out
    assert out["message"].startswith("ETL_ERROR:"), out
    return out


def br(*branches, merge=None):
    step = {"op": "branch", "branches": list(branches)}
    if merge is not None:
        step["merge"] = merge
    return step


def b(when, steps=(), id=None):
    d = {"when": when, "steps": list(steps)}
    if id is not None:
        d["id"] = id
    return d


def tag(value):
    return {"op": "map", "as": "tag", "expr": json.dumps(value)}


# ---------------- Spec examples ----------------

def test_example1_basic_routing_with_otherwise():
    steps = [br(
        b("price < 20", [tag("cheap")], id="cheap"),
        b("otherwise", [tag("premium")], id="otherwise"),
        merge={"strategy": "concat"},
    )]
    dataset = [{"id": 1, "price": 10}, {"id": 2, "price": 25}, {"id": 3, "price": 5}]
    assert execute(steps, dataset) == [
        {"id": 1, "price": 10, "tag": "cheap"},
        {"id": 3, "price": 5, "tag": "cheap"},
        {"id": 2, "price": 25, "tag": "premium"},
    ]


def test_example2_error_path_inside_branch():
    steps = [br(
        b("qty >= 1", [{"op": "select", "columns": ["id", "missing"]}], id="s1"),
        b("otherwise", [], id="otherwise"),
        merge={"strategy": "concat"},
    )]
    out = error(steps, [{"id": 1, "qty": 2}], execute_mode=True)
    assert out["error_code"] == "MISSING_COLUMN"
    assert out["path"] == "pipeline.steps[0].branches[0].steps[0].columns[1]"


# ---------------- Execution semantics ----------------

def test_first_match_wins():
    steps = [br(
        b("x > 0", [tag("a")]),
        b("x > 5", [tag("b")]),
        b("otherwise", [tag("c")]),
    )]
    dataset = [{"x": 10}, {"x": 3}, {"x": -1}]
    assert execute(steps, dataset) == [
        {"x": 10, "tag": "a"},
        {"x": 3, "tag": "a"},
        {"x": -1, "tag": "c"},
    ]


def test_unmatched_rows_dropped_without_otherwise():
    steps = [br(b("x == 1", [tag("one")]), b("x == 2", [tag("two")]))]
    dataset = [{"x": 1}, {"x": 3}, {"x": 2}, {"x": 4}]
    assert execute(steps, dataset) == [
        {"x": 1, "tag": "one"},
        {"x": 2, "tag": "two"},
    ]


def test_concat_in_branch_declaration_order():
    steps = [br(b("x >= 10", [tag("big")]), b("x < 10", [tag("small")]))]
    dataset = [{"x": 1}, {"x": 20}, {"x": 2}, {"x": 30}]
    assert execute(steps, dataset) == [
        {"x": 20, "tag": "big"},
        {"x": 30, "tag": "big"},
        {"x": 1, "tag": "small"},
        {"x": 2, "tag": "small"},
    ]


def test_merge_defaults_to_concat_when_missing():
    steps = [br(b("x >= 10", [tag("big")]), b("otherwise", [tag("small")]))]
    dataset = [{"x": 1}, {"x": 20}]
    assert execute(steps, dataset) == [
        {"x": 20, "tag": "big"},
        {"x": 1, "tag": "small"},
    ]


def test_empty_steps_passes_rows_unchanged():
    steps = [br(b("x > 1"), b("otherwise"))]
    dataset = [{"x": 1}, {"x": 2}, {"x": 3}]
    assert execute(steps, dataset) == [{"x": 2}, {"x": 3}, {"x": 1}]


def test_only_otherwise_branch_keeps_all_rows():
    steps = [br(b("otherwise", [tag("all")]))]
    dataset = [{"x": 1}, {"x": 2}]
    assert execute(steps, dataset) == [{"x": 1, "tag": "all"}, {"x": 2, "tag": "all"}]


def test_limit_inside_branch_applies_per_branch():
    steps = [br(
        b("g == \"a\"", [{"op": "limit", "n": 1}]),
        b("otherwise", [{"op": "limit", "n": 2}]),
    )]
    dataset = [
        {"g": "a", "i": 1}, {"g": "b", "i": 2}, {"g": "a", "i": 3},
        {"g": "b", "i": 4}, {"g": "b", "i": 5},
    ]
    assert execute(steps, dataset) == [
        {"g": "a", "i": 1}, {"g": "b", "i": 2}, {"g": "b", "i": 4},
    ]


def test_filter_inside_branch_and_metrics():
    steps = [br(
        b("x > 0", [{"op": "filter", "where": "x > 5"}]),
        b("otherwise", [{"op": "filter", "where": "false"}]),
    )]
    dataset = [{"x": 1}, {"x": 7}, {"x": -3}, {"x": 9}]
    assert execute(steps, dataset) == [{"x": 7}, {"x": 9}]


def test_multiple_steps_inside_branch():
    steps = [br(
        b("qty > 0", [
            {"op": "map", "as": "total", "expr": "price * qty"},
            {"op": "select", "columns": ["id", "total"]},
            {"op": "rename", "from": "total", "to": "amount"},
        ]),
        b("otherwise", [{"op": "select", "columns": ["id"]}]),
    )]
    dataset = [{"id": 1, "price": 2, "qty": 3}, {"id": 2, "price": 5, "qty": 0}]
    assert execute(steps, dataset) == [{"id": 1, "amount": 6}, {"id": 2}]


def test_steps_before_and_after_branch():
    steps = [
        {"op": "map", "as": "double", "expr": "x * 2"},
        br(b("double > 4", [tag("hi")]), b("otherwise", [tag("lo")])),
        {"op": "limit", "n": 2},
    ]
    dataset = [{"x": 1}, {"x": 3}, {"x": 2}, {"x": 5}]
    assert execute(steps, dataset) == [
        {"x": 3, "double": 6, "tag": "hi"},
        {"x": 5, "double": 10, "tag": "hi"},
    ]


def test_nested_branch():
    inner = br(
        b("x > 100", [tag("huge")]),
        b("otherwise", [tag("big")]),
    )
    steps = [br(b("x > 10", [inner]), b("otherwise", [tag("small")]))]
    dataset = [{"x": 5}, {"x": 50}, {"x": 500}, {"x": 20}]
    assert execute(steps, dataset) == [
        {"x": 500, "tag": "huge"},
        {"x": 50, "tag": "big"},
        {"x": 20, "tag": "big"},
        {"x": 5, "tag": "small"},
    ]


def test_null_condition_is_not_a_match():
    steps = [br(b("missing_field > 1", [tag("a")]), b("otherwise", [tag("b")]))]
    dataset = [{"x": 1}]
    assert execute(steps, dataset) == [{"x": 1, "tag": "b"}]


def test_branch_with_logical_condition():
    steps = [br(b("a > 0 && b > 0", [tag("both")]), b("otherwise", [tag("no")]))]
    dataset = [{"a": 1, "b": 1}, {"a": 1, "b": 0}]
    assert execute(steps, dataset) == [
        {"a": 1, "b": 1, "tag": "both"},
        {"a": 1, "b": 0, "tag": "no"},
    ]


def test_empty_dataset_with_branch():
    steps = [br(b("x > 0", [tag("a")]), b("otherwise"))]
    assert execute(steps, []) == []


def test_branch_receiving_no_rows_does_not_error():
    steps = [br(
        b("x > 100", [{"op": "select", "columns": ["nope"]}]),
        b("otherwise"),
    )]
    assert execute(steps, [{"x": 1}]) == [{"x": 1}]


# ---------------- Execution error paths ----------------

def test_missing_column_in_second_branch_path():
    steps = [br(
        b("x > 0"),
        b("otherwise", [tag("t"), {"op": "rename", "from": "zzz", "to": "y"}]),
    )]
    out = error(steps, [{"x": -1}], execute_mode=True)
    assert out["error_code"] == "MISSING_COLUMN"
    assert out["path"] == "pipeline.steps[0].branches[1].steps[1].from"


def test_missing_column_in_nested_branch_path():
    inner = br(b("otherwise", [{"op": "select", "columns": ["nope"]}]))
    steps = [
        {"op": "limit", "n": 10},
        br(b("x > 0", [tag("t"), inner])),
    ]
    out = error(steps, [{"x": 1}], execute_mode=True)
    assert out["error_code"] == "MISSING_COLUMN"
    assert out["path"] == (
        "pipeline.steps[1].branches[0].steps[1].branches[0].steps[0].columns[0]"
    )


# ---------------- Normalization ----------------

def test_normalized_branch_shape():
    steps = [{
        "op": " BRANCH ",
        "branches": [
            {"id": "A", "when": "price < 20",
             "steps": [{"op": "MAP", "as": "tag", "expr": "\"cheap\""}]},
            {"id": "B", "when": "otherwise", "steps": []},
        ],
        "merge": {"strategy": "concat"},
    }]
    norm = normalize(steps)
    assert len(norm) == 1
    step = norm[0]
    assert step["op"] == "branch"
    assert step["merge"] == {"strategy": "concat"}
    assert len(step["branches"]) == 2
    first, second = step["branches"]
    assert first["id"] == "A"
    assert first["when"] == "price < 20"
    assert first["steps"] == [{"op": "map", "as": "tag", "expr": "\"cheap\""}]
    assert second["id"] == "B"
    assert second["when"] == "otherwise"
    assert second["steps"] == []


def test_normalized_merge_default_added():
    norm = normalize([br(b("x > 1"))])
    assert norm[0]["merge"] == {"strategy": "concat"}


def test_normalized_nested_steps_normalized():
    steps = [br(b("otherwise", [
        {"op": "rename", "from": " a ", "to": " b "},
        br(b("x > 1", [{"op": "Limit", "n": 3}])),
    ]))]
    inner_steps = normalize(steps)[0]["branches"][0]["steps"]
    assert inner_steps[0] == {"op": "rename", "mapping": {"a": "b"}}
    assert inner_steps[1]["op"] == "branch"
    assert inner_steps[1]["branches"][0]["steps"] == [{"op": "limit", "n": 3}]


# ---------------- Validation ----------------

def test_otherwise_not_last_is_malformed():
    steps = [br(b("otherwise"), b("x > 1"))]
    out = error(steps)
    assert out["error_code"] == "MALFORMED_STEP"
    assert out["path"] == "pipeline.steps[0].branches"


def test_multiple_otherwise_is_malformed():
    steps = [br(b("x > 1"), b("otherwise"), b("otherwise"))]
    out = error(steps)
    assert out["error_code"] == "MALFORMED_STEP"
    assert out["path"] == "pipeline.steps[0].branches"


def test_malformed_branch_in_nested_branch_path():
    inner = br(b("otherwise"), b("y > 1"))
    steps = [{"op": "limit", "n": 1}, br(b("x > 1", [inner]))]
    out = error(steps)
    assert out["error_code"] == "MALFORMED_STEP"
    assert out["path"] == "pipeline.steps[1].branches[0].steps[0].branches"


def test_malformed_also_reported_in_execute_mode():
    steps = [br(b("otherwise"), b("x > 1"))]
    out = error(steps, [{"x": 1}], execute_mode=True)
    assert out["error_code"] == "MALFORMED_STEP"
    assert out["path"] == "pipeline.steps[0].branches"


def test_missing_branches_field():
    out = error([{"op": "branch"}])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0]")


def test_branches_not_array():
    out = error([{"op": "branch", "branches": {"when": "otherwise", "steps": []}}])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0]")


def test_empty_branches_rejected():
    out = error([{"op": "branch", "branches": []}])
    assert out["error_code"] in {"SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"}
    assert out["path"].startswith("pipeline.steps[0]")


def test_branch_missing_when():
    out = error([br({"steps": []})])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0].branches[0]")


def test_branch_when_not_string():
    out = error([br(b("x > 1"), {"when": 5, "steps": []})])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0].branches[1]")


def test_branch_steps_not_array():
    out = error([br({"when": "x > 1", "steps": "nope"})])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0].branches[0]")


def test_branch_id_not_string():
    out = error([br({"id": 7, "when": "x > 1", "steps": []})])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"].startswith("pipeline.steps[0].branches[0]")


def test_merge_strategy_unsupported_rejected():
    out = error([br(b("x > 1"), merge={"strategy": "zip"})])
    assert out["error_code"] in {"SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"}
    assert out["path"].startswith("pipeline.steps[0].merge")


def test_bad_expr_in_when():
    out = error([br(b("x > 1"), b("x >>> 1"))])
    assert out["error_code"] == "BAD_EXPR"
    assert out["path"] == "pipeline.steps[0].branches[1].when"


def test_schema_error_in_inner_step_path():
    out = error([br(b("x > 1", [tag("ok"), {"op": "limit", "n": -1}]))])
    assert out["error_code"] == "SCHEMA_VALIDATION_FAILED"
    assert out["path"] == "pipeline.steps[0].branches[0].steps[1].n"


def test_unknown_op_in_inner_step_path():
    out = error([br(b("otherwise", [{"op": "explode"}]))])
    assert out["error_code"] == "UNKNOWN_OP"
    assert out["path"] == "pipeline.steps[0].branches[0].steps[0].op"


def test_bad_expr_in_inner_map_path():
    out = error([br(b("otherwise", [{"op": "map", "as": "y", "expr": "1 +"}]))])
    assert out["error_code"] == "BAD_EXPR"
    assert out["path"] == "pipeline.steps[0].branches[0].steps[0].expr"
