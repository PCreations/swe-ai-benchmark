"""QA round 1 (checkpoint 3): a `branch` step whose `branches` array is empty
must be rejected with MALFORMED_STEP (not SCHEMA_VALIDATION_FAILED), located at
the step's `branches` field, like the other structural branch violations.
"""


def req(steps, dataset=None):
    return {"pipeline": {"steps": steps}, "dataset": [] if dataset is None else dataset}


def assert_malformed(res, path):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "error"
    assert res.data["error_code"] == "MALFORMED_STEP", res.data
    assert res.data["message"].startswith("ETL_ERROR:")
    assert res.data["path"] == path, res.data


def test_empty_branches_top_level(run):
    res = run(req(
        [{"op": "branch", "branches": [], "merge": {"strategy": "concat"}}],
        [{"id": 1}],
    ))
    assert_malformed(res, "pipeline.steps[0].branches")


def test_empty_branches_without_merge_and_empty_dataset(run):
    res = run(req([{"op": "branch", "branches": []}]))
    assert_malformed(res, "pipeline.steps[0].branches")


def test_empty_branches_after_other_step(run):
    res = run(req(
        [{"op": "select", "columns": ["id"]}, {"op": "branch", "branches": []}],
        [{"id": 1}],
    ))
    assert_malformed(res, "pipeline.steps[1].branches")


def test_empty_branches_nested(run):
    res = run(req(
        [{"op": "branch", "branches": [
            {"id": "a", "when": "otherwise", "steps": [{"op": "branch", "branches": []}]},
        ]}],
        [{"id": 1}],
    ))
    assert_malformed(res, "pipeline.steps[0].branches[0].steps[0].branches")
