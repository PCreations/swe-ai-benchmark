"""Acceptance tests for checkpoint 3: branching transformations (`branch` step)."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


class Res:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.data = None
        try:
            self.data = json.loads(proc.stdout)
        except Exception:
            pass


def call(steps, dataset, execute=True):
    body = {"pipeline": {"steps": steps}, "dataset": dataset}
    args = ["--execute"] if execute else []
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        input=json.dumps(body),
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    return Res(proc)


def assert_ok(res, data, rows_in):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "ok", res.data
    assert res.data["data"] == data
    assert res.data["metrics"] == {"rows_in": rows_in, "rows_out": len(data)}


def assert_error(res, code, path=None):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "error", res.data
    if isinstance(code, (set, tuple)):
        assert res.data["error_code"] in code, res.data
    else:
        assert res.data["error_code"] == code, res.data
    assert isinstance(res.data.get("message"), str)
    assert res.data["message"].startswith("ETL_ERROR:"), res.data
    if path is not None:
        assert res.data["path"] == path, res.data


def tag(value):
    return {"op": "map", "as": "tag", "expr": json.dumps(value)}


# ---------------------------------------------------------------- spec examples


def test_example_1_basic_routing_with_otherwise():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "cheap", "when": "price < 20",
                     "steps": [{"op": "map", "as": "tag", "expr": "\"cheap\""}]},
                    {"id": "otherwise", "when": "otherwise",
                     "steps": [{"op": "map", "as": "tag", "expr": "\"premium\""}]},
                ],
                "merge": {"strategy": "concat"},
            }
        ],
        [{"id": 1, "price": 10}, {"id": 2, "price": 25}, {"id": 3, "price": 5}],
    )
    assert_ok(
        res,
        [
            {"id": 1, "price": 10, "tag": "cheap"},
            {"id": 3, "price": 5, "tag": "cheap"},
            {"id": 2, "price": 25, "tag": "premium"},
        ],
        rows_in=3,
    )
    assert set(res.data) == {"status", "data", "metrics"}


def test_example_2_error_path_inside_branch():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "s1", "when": "qty >= 1",
                     "steps": [{"op": "select", "columns": ["id", "missing"]}]},
                    {"id": "otherwise", "when": "otherwise", "steps": []},
                ],
                "merge": {"strategy": "concat"},
            }
        ],
        [{"id": 1, "qty": 2}],
    )
    assert_error(res, "MISSING_COLUMN", "pipeline.steps[0].branches[0].steps[0].columns[1]")


# ---------------------------------------------------------------- routing semantics


def test_first_match_wins():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "big", "when": "x > 10", "steps": [tag("big")]},
                    {"id": "pos", "when": "x > 0", "steps": [tag("pos")]},
                    {"when": "otherwise", "steps": [tag("other")]},
                ],
            }
        ],
        [{"x": 5}, {"x": 50}, {"x": -1}, {"x": 1}, {"x": 20}],
    )
    assert_ok(
        res,
        [
            {"x": 50, "tag": "big"},
            {"x": 20, "tag": "big"},
            {"x": 5, "tag": "pos"},
            {"x": 1, "tag": "pos"},
            {"x": -1, "tag": "other"},
        ],
        rows_in=5,
    )


def test_unmatched_rows_dropped_without_otherwise():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "a", "when": "k == \"a\"", "steps": []},
                    {"id": "b", "when": "k == \"b\"", "steps": []},
                ],
                "merge": {"strategy": "concat"},
            }
        ],
        [{"k": "b", "i": 1}, {"k": "c", "i": 2}, {"k": "a", "i": 3}, {"k": "b", "i": 4}],
    )
    assert_ok(
        res,
        [{"k": "a", "i": 3}, {"k": "b", "i": 1}, {"k": "b", "i": 4}],
        rows_in=4,
    )


def test_merge_defaults_to_concat_when_missing():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "odd", "when": "n == 1 || n == 3", "steps": [tag("odd")]},
                    {"id": "rest", "when": "otherwise", "steps": [tag("even")]},
                ],
            }
        ],
        [{"n": 1}, {"n": 2}, {"n": 3}, {"n": 4}],
    )
    assert_ok(
        res,
        [
            {"n": 1, "tag": "odd"},
            {"n": 3, "tag": "odd"},
            {"n": 2, "tag": "even"},
            {"n": 4, "tag": "even"},
        ],
        rows_in=4,
    )


def test_branch_without_id():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"when": "v >= 2", "steps": [tag("hi")]},
                    {"when": "otherwise", "steps": [tag("lo")]},
                ],
            }
        ],
        [{"v": 1}, {"v": 3}],
    )
    assert_ok(res, [{"v": 3, "tag": "hi"}, {"v": 1, "tag": "lo"}], rows_in=2)


def test_null_or_missing_field_in_when_is_not_a_match():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "a", "when": "price > 5", "steps": [tag("a")]},
                    {"id": "z", "when": "otherwise", "steps": [tag("z")]},
                ],
            }
        ],
        [{"id": 1}, {"id": 2, "price": None}, {"id": 3, "price": 9}],
    )
    assert_ok(
        res,
        [
            {"id": 3, "price": 9, "tag": "a"},
            {"id": 1, "tag": "z"},
            {"id": 2, "price": None, "tag": "z"},
        ],
        rows_in=3,
    )


def test_branch_sub_pipelines_can_change_shape_and_filter():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {
                        "id": "a",
                        "when": "kind == \"a\"",
                        "steps": [
                            {"op": "filter", "where": "v > 1"},
                            {"op": "select", "columns": ["v"]},
                            {"op": "rename", "from": "v", "to": "value"},
                        ],
                    },
                    {
                        "id": "b",
                        "when": "otherwise",
                        "steps": [{"op": "map", "as": "dbl", "expr": "v * 2"}, {"op": "limit", "n": 1}],
                    },
                ],
            }
        ],
        [
            {"kind": "b", "v": 1},
            {"kind": "a", "v": 1},
            {"kind": "a", "v": 2},
            {"kind": "b", "v": 3},
            {"kind": "a", "v": 3},
        ],
    )
    assert_ok(
        res,
        [{"value": 2}, {"value": 3}, {"kind": "b", "v": 1, "dbl": 2}],
        rows_in=5,
    )


def test_steps_before_and_after_branch():
    res = call(
        [
            {"op": "map", "as": "total", "expr": "price * qty"},
            {
                "op": "branch",
                "branches": [
                    {"id": "big", "when": "total >= 100", "steps": [tag("big")]},
                    {"id": "small", "when": "otherwise", "steps": [tag("small")]},
                ],
                "merge": {"strategy": "concat"},
            },
            {"op": "select", "columns": ["id", "tag"]},
            {"op": "limit", "n": 3},
        ],
        [
            {"id": 1, "price": 1, "qty": 1},
            {"id": 2, "price": 50, "qty": 3},
            {"id": 3, "price": 2, "qty": 2},
            {"id": 4, "price": 100, "qty": 1},
        ],
    )
    assert_ok(
        res,
        [{"id": 2, "tag": "big"}, {"id": 4, "tag": "big"}, {"id": 1, "tag": "small"}],
        rows_in=4,
    )


def test_nested_branch():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {
                        "id": "pos",
                        "when": "x > 0",
                        "steps": [
                            {
                                "op": "branch",
                                "branches": [
                                    {"id": "big", "when": "x > 100", "steps": [tag("pos-big")]},
                                    {"id": "rest", "when": "otherwise", "steps": [tag("pos-small")]},
                                ],
                                "merge": {"strategy": "concat"},
                            }
                        ],
                    },
                    {"id": "neg", "when": "otherwise", "steps": [tag("nonpos")]},
                ],
            }
        ],
        [{"x": 5}, {"x": -3}, {"x": 500}, {"x": 0}, {"x": 7}],
    )
    assert_ok(
        res,
        [
            {"x": 500, "tag": "pos-big"},
            {"x": 5, "tag": "pos-small"},
            {"x": 7, "tag": "pos-small"},
            {"x": -3, "tag": "nonpos"},
            {"x": 0, "tag": "nonpos"},
        ],
        rows_in=5,
    )


def test_empty_dataset_through_branch():
    res = call(
        [
            {
                "op": "branch",
                "branches": [{"id": "a", "when": "x > 0", "steps": [tag("a")]}],
            }
        ],
        [],
    )
    assert_ok(res, [], rows_in=0)


def test_only_otherwise_branch_keeps_all_rows():
    res = call(
        [{"op": "branch", "branches": [{"when": "otherwise", "steps": [tag("all")]}]}],
        [{"i": 1}, {"i": 2}],
    )
    assert_ok(res, [{"i": 1, "tag": "all"}, {"i": 2, "tag": "all"}], rows_in=2)


def test_op_name_case_insensitive_for_branch():
    res = call(
        [
            {
                "op": " Branch ",
                "branches": [
                    {"id": "a", "when": "x == 1", "steps": [{"op": "MAP", "as": "t", "expr": "1"}]},
                    {"id": "b", "when": "otherwise", "steps": []},
                ],
            }
        ],
        [{"x": 2}, {"x": 1}],
    )
    assert_ok(res, [{"x": 1, "t": 1}, {"x": 2}], rows_in=2)


# ---------------------------------------------------------------- parse mode


def test_parse_mode_normalizes_branch():
    res = call(
        [
            {
                "op": "BRANCH",
                "branches": [
                    {"id": "cheap", "when": "price < 20",
                     "steps": [{"op": "Select", "columns": ["id", "price"]},
                               {"op": "rename", "from": "price", "to": "p"}]},
                    {"id": "other", "when": "otherwise", "steps": []},
                ],
            }
        ],
        [],
        execute=False,
    )
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.data["status"] == "ok", res.data
    steps = res.data["normalized"]["steps"]
    assert len(steps) == 1
    step = steps[0]
    assert step["op"] == "branch"
    assert step["merge"] == {"strategy": "concat"}
    branches = step["branches"]
    assert len(branches) == 2
    assert branches[0]["id"] == "cheap"
    assert branches[0]["when"] == "price < 20"
    assert branches[0]["steps"] == [
        {"op": "select", "columns": ["id", "price"]},
        {"op": "rename", "mapping": {"price": "p"}},
    ]
    assert branches[1]["id"] == "other"
    assert branches[1]["when"] == "otherwise"
    assert branches[1]["steps"] == []


# ---------------------------------------------------------------- validation errors


def test_otherwise_not_last_is_malformed():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "o", "when": "otherwise", "steps": []},
                    {"id": "a", "when": "x > 1", "steps": []},
                ],
            }
        ],
        [{"x": 1}],
    )
    assert_error(res, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_multiple_otherwise_is_malformed():
    res = call(
        [
            {"op": "limit", "n": 10},
            {
                "op": "branch",
                "branches": [
                    {"id": "a", "when": "x > 1", "steps": []},
                    {"id": "o1", "when": "otherwise", "steps": []},
                    {"id": "o2", "when": "otherwise", "steps": []},
                ],
            },
        ],
        [{"x": 1}],
    )
    assert_error(res, "MALFORMED_STEP", "pipeline.steps[1].branches")


def test_nested_otherwise_not_last_is_malformed_with_nested_path():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {
                        "id": "a",
                        "when": "x > 1",
                        "steps": [
                            {"op": "limit", "n": 5},
                            {
                                "op": "branch",
                                "branches": [
                                    {"when": "otherwise", "steps": []},
                                    {"when": "x > 2", "steps": []},
                                ],
                            },
                        ],
                    }
                ],
            }
        ],
        [{"x": 1}],
    )
    assert_error(res, "MALFORMED_STEP", "pipeline.steps[0].branches[0].steps[1].branches")


def test_otherwise_validation_also_in_parse_mode():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"when": "otherwise", "steps": []},
                    {"when": "otherwise", "steps": []},
                ],
            }
        ],
        [],
        execute=False,
    )
    assert_error(res, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_missing_branches_is_schema_error():
    res = call([{"op": "branch"}], [{"x": 1}])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_branches_not_array_is_schema_error():
    res = call([{"op": "branch", "branches": {"when": "otherwise", "steps": []}}], [{"x": 1}])
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_empty_branches_is_rejected():
    # QA round 1: an empty `branches` array is a MALFORMED_STEP (spec: branches
    # must be a non-empty array; structural branch violations -> MALFORMED_STEP).
    res = call([{"op": "branch", "branches": []}], [{"x": 1}])
    assert_error(res, "MALFORMED_STEP")


def test_branch_missing_when_is_schema_error():
    res = call(
        [{"op": "branch", "branches": [{"id": "a", "steps": []}]}],
        [{"x": 1}],
    )
    assert_error(res, "SCHEMA_VALIDATION_FAILED")
    assert res.data["path"].startswith("pipeline.steps[0].branches[0]"), res.data


def test_branch_when_wrong_type_is_schema_error():
    res = call(
        [{"op": "branch", "branches": [{"id": "a", "when": 5, "steps": []}]}],
        [{"x": 1}],
    )
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0].when")


def test_branch_steps_wrong_type_is_schema_error():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "a", "when": "x > 0", "steps": []},
                    {"id": "b", "when": "otherwise", "steps": "nope"},
                ],
            }
        ],
        [{"x": 1}],
    )
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[1].steps")


def test_branch_id_wrong_type_is_schema_error():
    res = call(
        [{"op": "branch", "branches": [{"id": 7, "when": "x > 0", "steps": []}]}],
        [{"x": 1}],
    )
    assert_error(res, "SCHEMA_VALIDATION_FAILED")
    assert res.data["path"].startswith("pipeline.steps[0].branches[0]"), res.data


def test_bad_merge_strategy_is_rejected():
    res = call(
        [
            {
                "op": "branch",
                "branches": [{"when": "otherwise", "steps": []}],
                "merge": {"strategy": "zip"},
            }
        ],
        [{"x": 1}],
    )
    assert_error(res, {"SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"})
    assert res.data["path"].startswith("pipeline.steps[0].merge"), res.data


def test_bad_when_expression_reports_branch_path():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "a", "when": "x > 1", "steps": []},
                    {"id": "b", "when": "x >", "steps": []},
                ],
            }
        ],
        [{"x": 1}],
    )
    assert_error(res, "BAD_EXPR", "pipeline.steps[0].branches[1].when")


def test_unknown_op_inside_branch_reports_nested_path():
    res = call(
        [
            {"op": "limit", "n": 3},
            {
                "op": "branch",
                "branches": [
                    {"id": "a", "when": "x > 1", "steps": [{"op": "limit", "n": 1}]},
                    {"id": "b", "when": "otherwise", "steps": [{"op": "limit", "n": 1}, {"op": "explode"}]},
                ],
            },
        ],
        [{"x": 1}],
    )
    assert_error(res, "UNKNOWN_OP", "pipeline.steps[1].branches[1].steps[1].op")


def test_schema_error_inside_branch_step_reports_nested_path():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "a", "when": "x > 1", "steps": [{"op": "limit", "n": -1}]},
                ],
            }
        ],
        [{"x": 1}],
    )
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0].steps[0].n")


def test_bad_expr_inside_nested_branch_step():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {
                        "when": "otherwise",
                        "steps": [
                            {
                                "op": "branch",
                                "branches": [
                                    {"when": "x > 0", "steps": [{"op": "map", "as": "y", "expr": "x +* 2"}]},
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
        [{"x": 1}],
    )
    assert_error(res, "BAD_EXPR", "pipeline.steps[0].branches[0].steps[0].branches[0].steps[0].expr")


# ---------------------------------------------------------------- runtime errors


def test_runtime_error_in_branch_map_reports_nested_path():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "a", "when": "x > 100", "steps": []},
                    {"id": "b", "when": "otherwise", "steps": [{"op": "map", "as": "y", "expr": "name * 2"}]},
                ],
            }
        ],
        [{"x": 1, "name": "abc"}],
    )
    assert_error(res, "EXECUTION_FAILED", "pipeline.steps[0].branches[1].steps[0].expr")


def test_runtime_error_in_when_expression_reports_when_path():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {"id": "a", "when": "name * 2 > 1", "steps": []},
                    {"id": "b", "when": "otherwise", "steps": []},
                ],
            }
        ],
        [{"name": "abc"}],
    )
    assert_error(res, "EXECUTION_FAILED", "pipeline.steps[0].branches[0].when")


def test_missing_column_in_nested_branch_rename_path():
    res = call(
        [
            {
                "op": "branch",
                "branches": [
                    {
                        "when": "x > 0",
                        "steps": [
                            {
                                "op": "branch",
                                "branches": [
                                    {"when": "otherwise", "steps": [{"op": "rename", "mapping": {"nope": "z"}}]},
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
        [{"x": 1}],
    )
    assert_error(
        res, "MISSING_COLUMN", "pipeline.steps[0].branches[0].steps[0].branches[0].steps[0].mapping.nope"
    )
