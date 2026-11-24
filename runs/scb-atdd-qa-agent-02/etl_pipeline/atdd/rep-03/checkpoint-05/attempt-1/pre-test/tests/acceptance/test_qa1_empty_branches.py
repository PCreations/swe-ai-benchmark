"""QA round 1: an empty 'branches' array is a structural violation -> MALFORMED_STEP.

Team decision: 'branches' must be non-empty (checkpoint 3 structural rule, like
the 'otherwise' rules). An empty array fails with MALFORMED_STEP at
pipeline.steps[<i>].branches. Type problems (branches missing / not an array)
remain SCHEMA_VALIDATION_FAILED.
"""
import pytest

MODES = pytest.mark.parametrize("args", [(), ("--execute",)], ids=["parse", "execute"])


def _assert_malformed(r, path):
    assert r.returncode != 0, r.stdout + r.stderr
    j = r.json
    assert isinstance(j, dict), r.stdout
    assert j.get("status") == "error", j
    assert j.get("error_code") == "MALFORMED_STEP", j
    assert isinstance(j.get("message"), str) and j["message"].startswith("ETL_ERROR: "), j
    assert j.get("path") == path, j


@pytest.fixture
def run_mode(run, run_exec):
    def _f(args, payload):
        return run_exec(payload) if args else run(payload)
    return _f


@MODES
def test_empty_branches_with_merge_is_malformed(run_mode, args):
    r = run_mode(args, {"pipeline": {"steps": [
        {"op": "branch", "branches": [], "merge": {"strategy": "concat"}}]},
        "dataset": [{"id": 1}]})
    _assert_malformed(r, "pipeline.steps[0].branches")


@MODES
def test_empty_branches_without_merge_is_malformed(run_mode, args):
    r = run_mode(args, {"pipeline": {"steps": [{"op": "branch", "branches": []}]},
                        "dataset": [{"id": 1}]})
    _assert_malformed(r, "pipeline.steps[0].branches")


@MODES
def test_empty_branches_at_later_step_is_malformed(run_mode, args):
    r = run_mode(args, {"pipeline": {"steps": [
        {"op": "limit", "n": 5},
        {"op": "branch", "branches": []}]},
        "dataset": [{"id": 1}]})
    _assert_malformed(r, "pipeline.steps[1].branches")


@MODES
def test_empty_nested_branches_is_malformed(run_mode, args):
    r = run_mode(args, {"pipeline": {"steps": [
        {"op": "branch", "branches": [
            {"id": "a", "when": "otherwise", "steps": [{"op": "branch", "branches": []}]}]}]},
        "dataset": [{"id": 1}]})
    _assert_malformed(r, "pipeline.steps[0].branches[0].steps[0].branches")


@MODES
def test_branches_not_array_still_schema_error(run_mode, args):
    r = run_mode(args, {"pipeline": {"steps": [{"op": "branch", "branches": "x"}]},
                        "dataset": [{"id": 1}]})
    assert r.json.get("error_code") == "SCHEMA_VALIDATION_FAILED", r.stdout
    assert r.json.get("path") == "pipeline.steps[0].branches"
