"""QA round 1: an empty `branches` array is a MALFORMED_STEP (not a schema error).

The spec requires `branches` to be a non-empty array; branch structural
violations are reported as MALFORMED_STEP at `...steps[i].branches`.
"""
from test_branch import branch, br, execute, normalize, assert_error


def test_empty_branches_execute_is_malformed_step():
    r = execute([{"op": "branch", "branches": []}], [{"a": 1}])
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_empty_branches_normalize_is_malformed_step():
    r = normalize([{"op": "branch", "branches": []}], [{"a": 1}])
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_empty_branches_merge_given_is_malformed_step():
    r = execute([{"op": "branch", "branches": [], "merge": {"strategy": "concat"}}],
                [{"a": 1}])
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_empty_branches_after_other_step_is_malformed_step():
    r = execute([{"op": "map", "as": "b", "expr": "a"},
                 {"op": "branch", "branches": []}], [{"a": 1}])
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[1].branches")


def test_nested_empty_branches_is_malformed_step():
    r = execute([branch(br("otherwise", [{"op": "branch", "branches": []}]))], [{"a": 1}])
    assert_error(r, "MALFORMED_STEP", "pipeline.steps[0].branches[0].steps[0].branches")
