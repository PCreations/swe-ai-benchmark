"""Checkpoint 3: `branch` step (conditional routing to sub-pipelines)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


def run(steps, dataset, execute=True):
    req = {"pipeline": {"steps": steps}, "dataset": dataset}
    args = ["--execute"] if execute else []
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


def ok(steps, dataset):
    code, out = run(steps, dataset)
    assert out.get("status") == "ok", out
    assert code == 0, out
    assert set(out) == {"status", "data", "metrics"}, out
    assert out["metrics"] == {"rows_in": len(dataset), "rows_out": len(out["data"])}, out
    return out


def err(steps, dataset, error_code=None, path=None, execute=True):
    code, out = run(steps, dataset, execute=execute)
    assert out.get("status") == "error", out
    assert code != 0, out
    assert set(out) == {"status", "error_code", "message", "path"}, out
    assert out["message"].startswith("ETL_ERROR:"), out
    if error_code is not None:
        assert out["error_code"] == error_code, out
    if path is not None:
        assert out["path"] == path, out
    return out


def br(*branches, merge=None):
    step = {"op": "branch", "branches": list(branches)}
    if merge is not None:
        step["merge"] = merge
    return step


def b(when, steps=None, id=None):
    d = {"when": when, "steps": steps if steps is not None else []}
    if id is not None:
        d["id"] = id
    return d


def tag(value):
    return {"op": "map", "as": "tag", "expr": json.dumps(value)}


# ---------- spec examples ----------

def test_example1_basic_routing_with_otherwise():
    out = ok([
        br(
            b("price < 20", [tag("cheap")], id="cheap"),
            b("otherwise", [tag("premium")], id="otherwise"),
            merge={"strategy": "concat"},
        )
    ], [
        {"id": 1, "price": 10},
        {"id": 2, "price": 25},
        {"id": 3, "price": 5},
    ])
    assert out == {
        "status": "ok",
        "data": [
            {"id": 1, "price": 10, "tag": "cheap"},
            {"id": 3, "price": 5, "tag": "cheap"},
            {"id": 2, "price": 25, "tag": "premium"},
        ],
        "metrics": {"rows_in": 3, "rows_out": 3},
    }


def test_example2_error_path_inside_branch():
    err([
        br(
            b("qty >= 1", [{"op": "select", "columns": ["id", "missing"]}], id="s1"),
            b("otherwise", [], id="otherwise"),
            merge={"strategy": "concat"},
        )
    ], [{"id": 1, "qty": 2}], "MISSING_COLUMN",
        "pipeline.steps[0].branches[0].steps[0].columns[1]")


# ---------- execution semantics ----------

def test_first_match_wins():
    out = ok([
        br(b("x > 0", [tag("a")]), b("x > 5", [tag("b")]), b("otherwise", [tag("c")]))
    ], [{"x": 10}, {"x": 3}, {"x": -1}])
    assert out["data"] == [
        {"x": 10, "tag": "a"}, {"x": 3, "tag": "a"}, {"x": -1, "tag": "c"},
    ]


def test_unmatched_rows_dropped_without_otherwise():
    out = ok([
        br(b("x == 1", [tag("one")]), b("x == 2", [tag("two")]))
    ], [{"x": 2}, {"x": 3}, {"x": 1}, {"x": 2}])
    assert out["data"] == [
        {"x": 1, "tag": "one"}, {"x": 2, "tag": "two"}, {"x": 2, "tag": "two"},
    ]
    assert out["metrics"] == {"rows_in": 4, "rows_out": 3}


def test_concat_order_by_branch_declaration_then_encounter():
    ds = [{"id": i, "g": g} for i, g in enumerate(["b", "a", "c", "a", "b", "c"])]
    out = ok([
        br(b('g == "c"'), b('g == "a"'), b('g == "b"'))
    ], ds)
    assert [r["id"] for r in out["data"]] == [2, 5, 1, 3, 0, 4]


def test_empty_branch_steps_pass_rows_through():
    ds = [{"id": 1}, {"id": 2}]
    out = ok([br(b("otherwise"))], ds)
    assert out["data"] == ds


def test_merge_defaults_to_concat_when_missing():
    out = ok([
        br(b("x < 2", [tag("lo")]), b("otherwise", [tag("hi")]))
    ], [{"x": 5}, {"x": 1}])
    assert out["data"] == [{"x": 1, "tag": "lo"}, {"x": 5, "tag": "hi"}]


def test_null_condition_routes_to_otherwise():
    out = ok([
        br(b("x > 1", [tag("big")]), b("otherwise", [tag("other")]))
    ], [{"x": None}, {"y": 1}, {"x": 2}])
    assert out["data"] == [
        {"x": 2, "tag": "big"},
        {"x": None, "tag": "other"},
        {"y": 1, "tag": "other"},
    ]


def test_branch_sub_pipeline_multiple_steps_and_limit_per_branch():
    ds = [{"id": i, "k": i % 2} for i in range(6)]
    out = ok([
        br(
            b("k == 0", [{"op": "limit", "n": 2}, {"op": "select", "columns": ["id"]}]),
            b("otherwise", [{"op": "filter", "where": "id > 1"},
                            {"op": "rename", "from": "id", "to": "odd_id"}]),
        )
    ], ds)
    assert out["data"] == [
        {"id": 0}, {"id": 2},
        {"odd_id": 3, "k": 1}, {"odd_id": 5, "k": 1},
    ]


def test_steps_after_branch_apply_to_merged_rows():
    out = ok([
        br(b("x < 3", [tag("lo")]), b("otherwise", [tag("hi")])),
        {"op": "map", "as": "y", "expr": "x * 10"},
        {"op": "limit", "n": 2},
    ], [{"x": 5}, {"x": 1}, {"x": 2}])
    assert out["data"] == [
        {"x": 1, "tag": "lo", "y": 10}, {"x": 2, "tag": "lo", "y": 20},
    ]


def test_steps_before_branch_feed_branch():
    out = ok([
        {"op": "map", "as": "total", "expr": "price * qty"},
        br(b("total >= 100", [tag("big")]), b("otherwise", [tag("small")])),
    ], [{"price": 10, "qty": 5}, {"price": 50, "qty": 3}])
    assert out["data"] == [
        {"price": 50, "qty": 3, "total": 150, "tag": "big"},
        {"price": 10, "qty": 5, "total": 50, "tag": "small"},
    ]


def test_nested_branch():
    out = ok([
        br(
            b("x > 0", [
                br(b("x > 10", [tag("huge")]), b("otherwise", [tag("pos")]))
            ]),
            b("otherwise", [tag("nonpos")]),
        )
    ], [{"x": 5}, {"x": -1}, {"x": 20}, {"x": 1}])
    assert out["data"] == [
        {"x": 20, "tag": "huge"},
        {"x": 5, "tag": "pos"},
        {"x": 1, "tag": "pos"},
        {"x": -1, "tag": "nonpos"},
    ]


def test_branch_on_empty_dataset():
    out = ok([br(b("x > 1", [tag("a")]), b("otherwise"))], [])
    assert out["data"] == []


def test_branch_without_id():
    out = ok([br(b("true", [tag("t")]))], [{"a": 1}])
    assert out["data"] == [{"a": 1, "tag": "t"}]


def test_only_otherwise_branch():
    out = ok([br(b("otherwise", [tag("all")]))], [{"a": 1}, {"a": 2}])
    assert out["data"] == [{"a": 1, "tag": "all"}, {"a": 2, "tag": "all"}]


# ---------- error paths inside branches ----------

def test_missing_column_in_second_branch_path():
    err([
        br(
            b("x == 1"),
            b("otherwise", [{"op": "map", "as": "z", "expr": "1"},
                            {"op": "select", "columns": ["nope"]}]),
        )
    ], [{"x": 2}], "MISSING_COLUMN",
        "pipeline.steps[0].branches[1].steps[1].columns[0]")


def test_branch_at_later_step_index_path():
    err([
        {"op": "limit", "n": 10},
        br(b("otherwise", [{"op": "select", "columns": ["missing"]}])),
    ], [{"x": 2}], "MISSING_COLUMN",
        "pipeline.steps[1].branches[0].steps[0].columns[0]")


def test_rename_missing_column_in_branch_path():
    err([
        br(b("otherwise", [{"op": "rename", "mapping": {"ghost": "g"}}]))
    ], [{"x": 2}], "MISSING_COLUMN",
        "pipeline.steps[0].branches[0].steps[0].mapping.ghost")


def test_nested_branch_error_path():
    err([
        br(b("otherwise", [
            br(b("x > 0"), b("otherwise", [{"op": "select", "columns": ["x", "q"]}]))
        ]))
    ], [{"x": -3}], "MISSING_COLUMN",
        "pipeline.steps[0].branches[0].steps[0].branches[1].steps[0].columns[1]")


def test_unknown_op_inside_branch():
    err([
        br(b("otherwise", [{"op": "explode"}]))
    ], [{"x": 1}], "UNKNOWN_OP", "pipeline.steps[0].branches[0].steps[0].op")


def test_bad_expr_in_when():
    err([br(b("x >< 1"), b("otherwise"))], [{"x": 1}], "BAD_EXPR",
        "pipeline.steps[0].branches[0].when")


def test_bad_expr_in_nested_map():
    err([br(b("x > 1"), b("otherwise", [{"op": "map", "as": "y", "expr": "x +"}]))],
        [{"x": 1}], "BAD_EXPR", "pipeline.steps[0].branches[1].steps[0].expr")


def test_schema_error_inside_branch_step():
    err([br(b("otherwise", [{"op": "limit", "n": "3"}]))], [{"x": 1}],
        "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0].steps[0].n")


# ---------- validation ----------

@pytest.mark.parametrize("execute", [True, False])
def test_otherwise_not_last_is_malformed(execute):
    err([br(b("otherwise"), b("x > 1"))], [{"x": 1}], "MALFORMED_STEP",
        "pipeline.steps[0].branches", execute=execute)


@pytest.mark.parametrize("execute", [True, False])
def test_two_otherwise_is_malformed(execute):
    err([br(b("x > 1"), b("otherwise"), b("otherwise"))], [{"x": 1}],
        "MALFORMED_STEP", "pipeline.steps[0].branches", execute=execute)


def test_malformed_nested_branch_path():
    err([
        {"op": "limit", "n": 1},
        br(b("otherwise", [br(b("otherwise"), b("x == 1"))])),
    ], [{"x": 1}], "MALFORMED_STEP",
        "pipeline.steps[1].branches[0].steps[0].branches")


def test_empty_branches_is_malformed():
    # QA round 1: an empty `branches` array violates the branch-structure rule
    # ("non-empty array") and is reported as MALFORMED_STEP, like the other
    # branch-structure violations, not SCHEMA_VALIDATION_FAILED.
    err([br()], [{"x": 1}], "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_missing_branches_is_schema_error():
    out = err([{"op": "branch"}], [{"x": 1}], "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0]"), out


def test_branches_not_array_is_schema_error():
    out = err([{"op": "branch", "branches": {"when": "otherwise", "steps": []}}],
              [{"x": 1}], "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0].branches"), out


def test_branch_missing_when_is_schema_error():
    out = err([{"op": "branch", "branches": [{"steps": []}]}], [{"x": 1}],
              "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0].branches[0]"), out


def test_branch_when_not_string_is_schema_error():
    out = err([{"op": "branch", "branches": [{"when": 5, "steps": []}]}], [{"x": 1}],
              "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0].branches[0]"), out


def test_branch_steps_not_array_is_schema_error():
    out = err([{"op": "branch", "branches": [{"when": "otherwise", "steps": "x"}]}],
              [{"x": 1}], "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0].branches[0]"), out


def test_branch_id_not_string_is_schema_error():
    out = err([{"op": "branch", "branches": [{"id": 7, "when": "otherwise", "steps": []}]}],
              [{"x": 1}], "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0].branches[0]"), out


def test_branch_element_not_object_is_schema_error():
    out = err([{"op": "branch", "branches": ["otherwise"]}], [{"x": 1}],
              "SCHEMA_VALIDATION_FAILED")
    assert out["path"].startswith("pipeline.steps[0].branches[0]"), out


def test_unsupported_merge_strategy_is_error():
    out = err([br(b("otherwise"), merge={"strategy": "zip"})], [{"x": 1}])
    assert out["error_code"] in ("SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"), out
    assert out["path"].startswith("pipeline.steps[0].merge"), out


# ---------- normalization (parse mode, no --execute) ----------

def test_normalized_branch_shape():
    code, out = run([
        br(
            b("price < 20", [{"op": " MAP ", "as": " tag ", "expr": '"cheap"'}], id="cheap"),
            b("otherwise", [], id="rest"),
            merge={"strategy": "concat"},
        )
    ], [{"price": 1}], execute=False)
    assert code == 0, out
    assert out == {"status": "ok", "normalized": {"steps": [{
        "op": "branch",
        "branches": [
            {"id": "cheap", "when": "price < 20",
             "steps": [{"op": "map", "as": "tag", "expr": '"cheap"'}]},
            {"id": "rest", "when": "otherwise", "steps": []},
        ],
        "merge": {"strategy": "concat"},
    }]}}


def test_normalized_branch_merge_default_added():
    code, out = run([br(b("otherwise"))], [{"x": 1}], execute=False)
    assert code == 0, out
    step = out["normalized"]["steps"][0]
    assert step["op"] == "branch"
    assert step["merge"] == {"strategy": "concat"}
    assert step["branches"][0]["when"] == "otherwise"
    assert step["branches"][0]["steps"] == []


def test_normalized_nested_branch():
    code, out = run([
        br(b("otherwise", [br(b("a > 1", [{"op": "LIMIT", "n": 1}]))]))
    ], [{"a": 1}], execute=False)
    assert code == 0, out
    inner = out["normalized"]["steps"][0]["branches"][0]["steps"][0]
    assert inner["op"] == "branch"
    assert inner["branches"][0]["when"] == "a > 1"
    assert inner["branches"][0]["steps"] == [{"op": "limit", "n": 1}]
    assert inner["merge"] == {"strategy": "concat"}
