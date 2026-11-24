"""QA round 1: an empty 'branches' array must be MALFORMED_STEP (not a schema
error), at path ...steps[i].branches. Missing / non-array 'branches' remain
SCHEMA_VALIDATION_FAILED."""


def req(steps, dataset):
    return {"pipeline": {"steps": steps}, "dataset": dataset}


def empty_branch():
    return {"op": "branch", "branches": [], "merge": {"strategy": "concat"}}


def assert_err(r, code, path):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "error_code", "message", "path"}, r.json
    assert r.json["status"] == "error"
    assert r.json["message"].startswith("ETL_ERROR:"), r.json
    assert r.json["error_code"] == code, r.json
    assert r.json["path"] == path, r.json


def test_qa_report_exact_input(run_exec):
    raw = ('{"pipeline":{"steps":[{"op":"branch","branches":[],'
           '"merge":{"strategy":"concat"}}]},"dataset":[{"id":1}]}')
    r = run_exec(raw)
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_empty_branches_without_merge(run_exec):
    r = run_exec(req([{"op": "branch", "branches": []}], [{"id": 1}]))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_empty_branches_with_empty_dataset(run_exec):
    r = run_exec(req([empty_branch()], []))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_empty_branches_after_other_steps(run_exec):
    steps = [{"op": "map", "as": "y", "expr": "id + 1"}, empty_branch()]
    r = run_exec(req(steps, [{"id": 1}]))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[1].branches")


def test_empty_branches_nested(run_exec):
    outer = {"op": "branch", "branches": [
        {"id": "a", "when": "otherwise", "steps": [empty_branch()]},
    ]}
    r = run_exec(req([outer], [{"id": 1}]))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches[0].steps[0].branches")


def test_empty_branches_nested_after_other_steps(run_exec):
    outer = {"op": "branch", "branches": [
        {"id": "a", "when": "otherwise", "steps": [empty_branch()]},
    ]}
    steps = [{"op": "map", "as": "y", "expr": "id + 1"}, outer]
    r = run_exec(req(steps, [{"id": 1}]))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[1].branches[0].steps[0].branches")


def test_empty_branches_without_execute_flag(run):
    r = run(req([empty_branch()], [{"id": 1}]))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_missing_branches_still_schema_error(run_exec):
    r = run_exec(req([{"op": "branch"}], [{"id": 1}]))
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json["error_code"] == "SCHEMA_VALIDATION_FAILED", r.json


def test_non_array_branches_still_schema_error(run_exec):
    for bad in ({}, "x", 3, None):
        r = run_exec(req([{"op": "branch", "branches": bad}], [{"id": 1}]))
        assert r.returncode == 1, (bad, r.stdout, r.stderr)
        assert r.json["error_code"] == "SCHEMA_VALIDATION_FAILED", (bad, r.json)
