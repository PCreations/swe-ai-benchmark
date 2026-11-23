"""Checkpoint 3: `branch` step routing rows to sub-pipelines."""
import json
import os
import subprocess
import sys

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
        except ValueError:
            self.json = None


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


def normalize(steps, dataset=()):
    return run({"pipeline": {"steps": steps}, "dataset": list(dataset)}, args=())


def assert_ok(r, data, rows_in):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "ok", r.json
    assert r.json["data"] == data
    assert r.json["metrics"] == {"rows_in": rows_in, "rows_out": len(data)}


def assert_error(r, code=None, path=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "error_code", "message", "path"}
    assert r.json["status"] == "error"
    assert r.json["message"].startswith("ETL_ERROR:")
    if code is not None:
        assert r.json["error_code"] == code, r.json
    if path is not None:
        assert r.json["path"] == path, r.json


def branch(*branches, merge=None):
    step = {"op": "branch", "branches": list(branches)}
    if merge is not None:
        step["merge"] = merge
    return step


def br(when, steps, id_=None):
    b = {"when": when, "steps": steps}
    if id_ is not None:
        b["id"] = id_
    return b


# ---------------------------------------------------------------- spec examples

def test_example1_basic_routing_with_otherwise():
    r = execute(
        [branch(
            br("price < 20", [{"op": "map", "as": "tag", "expr": "\"cheap\""}], "cheap"),
            br("otherwise", [{"op": "map", "as": "tag", "expr": "\"premium\""}], "otherwise"),
            merge={"strategy": "concat"},
        )],
        [{"id": 1, "price": 10}, {"id": 2, "price": 25}, {"id": 3, "price": 5}],
    )
    assert_ok(r, [
        {"id": 1, "price": 10, "tag": "cheap"},
        {"id": 3, "price": 5, "tag": "cheap"},
        {"id": 2, "price": 25, "tag": "premium"},
    ], rows_in=3)


def test_example2_error_path_inside_branch():
    r = execute(
        [branch(
            br("qty >= 1", [{"op": "select", "columns": ["id", "missing"]}], "s1"),
            br("otherwise", [], "otherwise"),
            merge={"strategy": "concat"},
        )],
        [{"id": 1, "qty": 2}],
    )
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].branches[0].steps[0].columns[1]")


# ---------------------------------------------------------------- routing semantics

def test_first_match_wins():
    r = execute(
        [branch(
            br("v > 1", [{"op": "map", "as": "b", "expr": "\"A\""}]),
            br("v > 0", [{"op": "map", "as": "b", "expr": "\"B\""}]),
        )],
        [{"v": 2}, {"v": 1}, {"v": 3}],
    )
    assert_ok(r, [{"v": 2, "b": "A"}, {"v": 3, "b": "A"}, {"v": 1, "b": "B"}], rows_in=3)


def test_unmatched_rows_dropped_without_otherwise():
    r = execute(
        [branch(br("v == 1", []), br("v == 3", []))],
        [{"v": 1}, {"v": 2}, {"v": 3}, {"v": 4}],
    )
    assert_ok(r, [{"v": 1}, {"v": 3}], rows_in=4)


def test_concat_order_is_branch_declaration_order():
    ds = [{"id": i, "g": g} for i, g in enumerate(["b", "a", "c", "a", "b", "c"])]
    r = execute(
        [branch(br("g == \"c\"", []), br("g == \"a\"", []), br("otherwise", []))],
        ds,
    )
    assert_ok(r, [
        {"id": 2, "g": "c"}, {"id": 5, "g": "c"},
        {"id": 1, "g": "a"}, {"id": 3, "g": "a"},
        {"id": 0, "g": "b"}, {"id": 4, "g": "b"},
    ], rows_in=6)


def test_merge_defaults_to_concat_when_missing():
    r = execute(
        [branch(br("v < 2", []), br("otherwise", [{"op": "map", "as": "w", "expr": "v * 10"}]))],
        [{"v": 3}, {"v": 1}],
    )
    assert_ok(r, [{"v": 1}, {"v": 3, "w": 30}], rows_in=2)


def test_only_otherwise_branch_passes_all_rows():
    r = execute([branch(br("otherwise", [{"op": "limit", "n": 2}]))],
                [{"a": 1}, {"a": 2}, {"a": 3}])
    assert_ok(r, [{"a": 1}, {"a": 2}], rows_in=3)


def test_branch_steps_apply_independently_per_branch():
    r = execute(
        [branch(
            br("k == 1", [{"op": "limit", "n": 1}]),
            br("k == 2", [{"op": "select", "columns": ["id"]}]),
            br("otherwise", [{"op": "rename", "from": "id", "to": "key"}]),
        )],
        [
            {"id": 1, "k": 1}, {"id": 2, "k": 2}, {"id": 3, "k": 1},
            {"id": 4, "k": 3}, {"id": 5, "k": 2},
        ],
    )
    assert_ok(r, [
        {"id": 1, "k": 1},
        {"id": 2}, {"id": 5},
        {"key": 4, "k": 3},
    ], rows_in=5)


def test_branch_filter_inside_branch():
    r = execute(
        [branch(
            br("a > 0", [{"op": "filter", "where": "a > 5"}]),
            br("otherwise", []),
        )],
        [{"a": 1}, {"a": 6}, {"a": -1}, {"a": 9}],
    )
    assert_ok(r, [{"a": 6}, {"a": 9}, {"a": -1}], rows_in=4)


def test_steps_after_branch_operate_on_merged_rows():
    r = execute(
        [
            {"op": "map", "as": "t", "expr": "a * 2"},
            branch(
                br("t >= 4", [{"op": "map", "as": "big", "expr": "true"}]),
                br("otherwise", [{"op": "map", "as": "big", "expr": "false"}]),
            ),
            {"op": "limit", "n": 2},
        ],
        [{"a": 1}, {"a": 2}, {"a": 3}],
    )
    assert_ok(r, [{"a": 2, "t": 4, "big": True}, {"a": 3, "t": 6, "big": True}], rows_in=3)


def test_when_null_or_missing_field_does_not_match():
    r = execute(
        [branch(br("x > 1", [{"op": "map", "as": "m", "expr": "1"}]),
                br("otherwise", [{"op": "map", "as": "m", "expr": "2"}]))],
        [{"id": 1}, {"id": 2, "x": None}, {"id": 3, "x": 5}],
    )
    assert_ok(r, [{"id": 3, "x": 5, "m": 1}, {"id": 1, "m": 2}, {"id": 2, "x": None, "m": 2}],
              rows_in=3)


def test_when_with_boolean_operators():
    r = execute(
        [branch(br("a > 1 && b == \"y\"", []))],
        [{"a": 2, "b": "y"}, {"a": 2, "b": "n"}, {"a": 0, "b": "y"}],
    )
    assert_ok(r, [{"a": 2, "b": "y"}], rows_in=3)


def test_nested_branch():
    r = execute(
        [branch(
            br("a > 0", [branch(
                br("b > 0", [{"op": "map", "as": "q", "expr": "\"pp\""}]),
                br("otherwise", [{"op": "map", "as": "q", "expr": "\"pn\""}]),
            )]),
            br("otherwise", [{"op": "map", "as": "q", "expr": "\"n\""}]),
        )],
        [{"a": 1, "b": -1}, {"a": -1, "b": 1}, {"a": 1, "b": 1}, {"a": 2, "b": 0}],
    )
    assert_ok(r, [
        {"a": 1, "b": 1, "q": "pp"},
        {"a": 1, "b": -1, "q": "pn"},
        {"a": 2, "b": 0, "q": "pn"},
        {"a": -1, "b": 1, "q": "n"},
    ], rows_in=4)


def test_empty_dataset_branch():
    r = execute([branch(br("a > 1", []), br("otherwise", []))], [])
    assert_ok(r, [], rows_in=0)


def test_branch_case_insensitive_op():
    r = execute([{"op": " Branch ", "branches": [br("a == 1", [])]}],
                [{"a": 1}, {"a": 2}])
    assert_ok(r, [{"a": 1}], rows_in=2)


# ---------------------------------------------------------------- runtime error paths

def test_runtime_error_in_second_branch_path():
    r = execute(
        [{"op": "limit", "n": 10},
         branch(
             br("a == 1", []),
             br("otherwise", [{"op": "map", "as": "x", "expr": "a"},
                              {"op": "select", "columns": ["nope"]}]),
         )],
        [{"a": 1}, {"a": 2}],
    )
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[1].branches[1].steps[1].columns[0]")


def test_runtime_error_in_nested_branch_path():
    r = execute(
        [branch(
            br("otherwise", [branch(
                br("a == 5", []),
                br("a == 1", [{"op": "select", "columns": ["a", "zz"]}]),
            )]),
        )],
        [{"a": 1}],
    )
    assert_error(r, "MISSING_COLUMN",
                 "pipeline.steps[0].branches[0].steps[0].branches[1].steps[0].columns[1]")


def test_no_error_when_no_rows_reach_failing_branch():
    r = execute(
        [branch(
            br("a == 1", []),
            br("otherwise", [{"op": "select", "columns": ["nope"]}]),
        )],
        [{"a": 1}],
    )
    assert_ok(r, [{"a": 1}], rows_in=1)


def test_unknown_op_inside_branch_path():
    r = execute([branch(br("a > 1", [{"op": "limit", "n": 1}, {"op": "pivot"}]))],
                [{"a": 2}])
    assert_error(r, "UNKNOWN_OP", "pipeline.steps[0].branches[0].steps[1].op")


def test_bad_expr_inside_branch_step_path():
    r = execute([{"op": "limit", "n": 5},
                 branch(br("otherwise", [{"op": "map", "as": "x", "expr": "a ** 2"}]))],
                [{"a": 2}])
    assert_error(r, "BAD_EXPR", "pipeline.steps[1].branches[0].steps[0].expr")


def test_bad_when_expression_path():
    r = execute([branch(br("a > 1", []), br("a ** 2", []))], [{"a": 2}])
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].branches[1].when")


def test_schema_error_inside_branch_step_path():
    r = execute([branch(br("a > 1", [{"op": "limit", "n": -1}]))], [{"a": 2}])
    assert_error(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0].steps[0].n")


# ---------------------------------------------------------------- validation

def test_otherwise_not_last_is_malformed():
    r = execute([branch(br("otherwise", []), br("a > 1", []))], [{"a": 2}])
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_two_otherwise_is_malformed():
    r = execute([{"op": "limit", "n": 1},
                 branch(br("a > 1", []), br("otherwise", []), br("otherwise", []))],
                [{"a": 2}])
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[1].branches")


def test_otherwise_not_last_malformed_in_normalize_mode():
    r = normalize([branch(br("otherwise", []), br("a > 1", []))])
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_nested_malformed_branch_path():
    r = execute([branch(br("otherwise", [branch(br("otherwise", []), br("otherwise", []))]))],
                [{"a": 1}])
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[0].branches[0].steps[0].branches")


def test_empty_branches_is_error():
    r = execute([{"op": "branch", "branches": []}], [{"a": 1}])
    assert_error(r)


def test_missing_branches_is_schema_error():
    r = execute([{"op": "branch"}], [{"a": 1}])
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_branches_not_array_is_schema_error():
    r = execute([{"op": "branch", "branches": {"when": "otherwise", "steps": []}}], [{"a": 1}])
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_branch_missing_steps_is_schema_error():
    r = execute([{"op": "branch", "branches": [{"when": "a > 1"}]}], [{"a": 1}])
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_branch_missing_when_is_schema_error():
    r = execute([{"op": "branch", "branches": [{"steps": []}]}], [{"a": 1}])
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_branch_when_not_string_is_schema_error():
    r = execute([{"op": "branch", "branches": [{"when": 5, "steps": []}]}], [{"a": 1}])
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_branch_steps_not_array_is_schema_error():
    r = execute([{"op": "branch", "branches": [{"when": "a > 1", "steps": "x"}]}], [{"a": 1}])
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_branch_id_not_string_is_schema_error():
    r = execute([{"op": "branch", "branches": [{"id": 3, "when": "a > 1", "steps": []}]}],
                [{"a": 1}])
    assert_error(r, "SCHEMA_VALIDATION_FAILED")


def test_unsupported_merge_strategy_is_error():
    r = execute([branch(br("otherwise", []), merge={"strategy": "union"})], [{"a": 1}])
    assert_error(r)


# ---------------------------------------------------------------- normalization

def test_normalize_branch_step():
    r = normalize([
        {"op": "BRANCH", "branches": [
            {"id": "A", "when": "a > 1",
             "steps": [{"op": "Limit", "n": 1, "junk": 1}]},
            {"id": "B", "when": "otherwise", "steps": []},
        ], "merge": {"strategy": "concat"}},
    ])
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok", "normalized": {"steps": [
        {"op": "branch", "branches": [
            {"id": "A", "when": "a > 1", "steps": [{"op": "limit", "n": 1}]},
            {"id": "B", "when": "otherwise", "steps": []},
        ], "merge": {"strategy": "concat"}},
    ]}}


def test_normalize_branch_default_merge():
    r = normalize([branch(br("otherwise", [], "X"))])
    assert r.returncode == 0, (r.stdout, r.stderr)
    step = r.json["normalized"]["steps"][0]
    assert step["op"] == "branch"
    assert step["merge"] == {"strategy": "concat"}
    assert step["branches"][0]["when"] == "otherwise"
    assert step["branches"][0]["steps"] == []
