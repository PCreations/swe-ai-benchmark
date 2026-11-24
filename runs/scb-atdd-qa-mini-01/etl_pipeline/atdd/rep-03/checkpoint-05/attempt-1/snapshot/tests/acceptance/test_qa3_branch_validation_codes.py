"""QA round 1 (checkpoint 3): error codes for branch validation.

- An empty `branches` array is a structural branch violation -> MALFORMED_STEP
  at `pipeline.steps[i].branches`.
- An unknown `merge.strategy` value is a schema violation (the field must be
  "concat") -> SCHEMA_VALIDATION_FAILED.
"""
import pytest

from test_execute import run_exec, body

DATA = [{"id": 1, "x": 5}, {"id": 2, "x": 15}]
MODES = [("--execute",), ()]


def _assert_err(r, code, path=None, path_prefix=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert isinstance(r.json, dict), r.stdout
    assert r.json["status"] == "error", r.json
    assert r.json["error_code"] == code, r.json
    assert r.json["message"].startswith("ETL_ERROR:"), r.json
    assert "data" not in r.json
    if path is not None:
        assert r.json["path"] == path, r.json
    if path_prefix is not None:
        assert r.json["path"].startswith(path_prefix), r.json


@pytest.mark.parametrize("args", MODES)
def test_empty_branches_array_is_malformed_step(args):
    r = run_exec(body([{"op": "branch", "branches": []}], DATA), args=args)
    _assert_err(r, "MALFORMED_STEP", path="pipeline.steps[0].branches")


def test_nested_empty_branches_array_is_malformed_step():
    inner = {"op": "branch", "branches": []}
    outer = {"op": "branch",
             "branches": [{"when": "otherwise", "steps": [inner]}]}
    r = run_exec(body([outer], DATA))
    _assert_err(r, "MALFORMED_STEP",
                path="pipeline.steps[0].branches[0].steps[0].branches")


@pytest.mark.parametrize("args", MODES)
@pytest.mark.parametrize("strategy", ["union", "zip", "CONCATENATE"])
def test_unknown_merge_strategy_is_schema_validation_failed(args, strategy):
    step = {"op": "branch",
            "branches": [{"id": "a", "when": "x > 1", "steps": []},
                         {"id": "b", "when": "otherwise", "steps": []}],
            "merge": {"strategy": strategy}}
    r = run_exec(body([step], DATA), args=args)
    _assert_err(r, "SCHEMA_VALIDATION_FAILED", path_prefix="pipeline.steps[0]")
