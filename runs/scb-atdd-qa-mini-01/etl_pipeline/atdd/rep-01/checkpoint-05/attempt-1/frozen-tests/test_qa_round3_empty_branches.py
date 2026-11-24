"""QA: a ``branch`` step whose ``branches`` array is empty violates the
branch-structure rule (``branches`` must be non-empty) and must be reported
as ``MALFORMED_STEP`` at ``...steps[i].branches``, not as a schema error."""

import pytest


def _assert_malformed(res, expected_path):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    out = res.json
    assert out["status"] == "error", out
    assert out["error_code"] == "MALFORMED_STEP", out
    assert out["message"].startswith("ETL_ERROR:"), out
    assert out["path"] == expected_path, out


@pytest.mark.parametrize("args", [[], ["--execute"]])
def test_empty_branches_is_malformed_step(run, args):
    res = run(
        {
            "pipeline": {"steps": [{"op": "branch", "branches": [], "merge": {"strategy": "concat"}}]},
            "dataset": [{"id": 1, "price": 10}],
        },
        args=args,
    )
    _assert_malformed(res, "pipeline.steps[0].branches")


def test_empty_branches_without_merge_is_malformed_step(run):
    res = run({
        "pipeline": {"steps": [{"op": "branch", "branches": []}]},
        "dataset": [],
    })
    _assert_malformed(res, "pipeline.steps[0].branches")


def test_empty_branches_at_later_step_is_malformed_step(run):
    res = run({
        "pipeline": {"steps": [
            {"op": "select", "columns": ["id"]},
            {"op": "branch", "branches": []},
        ]},
        "dataset": [{"id": 1}],
    })
    _assert_malformed(res, "pipeline.steps[1].branches")


def test_nested_empty_branches_is_malformed_step(run):
    res = run({
        "pipeline": {"steps": [
            {"op": "branch", "branches": [
                {"id": "a", "when": "otherwise", "steps": [
                    {"op": "branch", "branches": []},
                ]},
            ]},
        ]},
        "dataset": [{"id": 1}],
    })
    _assert_malformed(res, "pipeline.steps[0].branches[0].steps[0].branches")
