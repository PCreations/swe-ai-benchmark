"""QA round 1 (checkpoint 3): error codes for branch-step validation.

- An empty `branches` array is a structural fault of the branch step and
  must be reported as MALFORMED_STEP at `...steps[i].branches` (same kind
  as the otherwise-ordering rules). A wrongly typed `branches` stays a
  schema error.
- Any `merge.strategy` other than "concat" is a schema violation and must be
  reported as SCHEMA_VALIDATION_FAILED at `...steps[i].merge.strategy`.
  A missing merge / strategy still defaults to concat.
"""
import pytest

SCHEMA = "SCHEMA_VALIDATION_FAILED"
MALFORMED = "MALFORMED_STEP"


def assert_error(r, code, path):
    assert r.returncode != 0, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "error", r.stdout
    assert r.json.get("error_code") == code, r.stdout
    assert isinstance(r.json.get("message"), str), r.stdout
    assert r.json["message"].startswith("ETL_ERROR:"), r.stdout
    assert r.json.get("path") == path, r.stdout


# ---------- empty branches -> MALFORMED_STEP ----------

def test_empty_branches_is_malformed_step_qa_scenario(execute):
    payload = {
        "pipeline": {"steps": [
            {"op": "branch", "branches": [], "merge": {"strategy": "concat"}}
        ]},
        "dataset": [{"id": 1}],
    }
    assert_error(execute(payload), MALFORMED, "pipeline.steps[0].branches")


def test_empty_branches_is_malformed_step_without_execute(run):
    payload = {
        "pipeline": {"steps": [
            {"op": "branch", "branches": [], "merge": {"strategy": "concat"}}
        ]},
        "dataset": [{"id": 1}],
    }
    assert_error(run(payload), MALFORMED, "pipeline.steps[0].branches")


def test_empty_branches_nested_is_malformed_step(execute):
    payload = {
        "pipeline": {"steps": [
            {"op": "limit", "n": 5},
            {"op": "branch", "branches": [
                {"when": "otherwise", "steps": [{"op": "branch", "branches": []}]}
            ]},
        ]},
        "dataset": [{"id": 1}],
    }
    assert_error(execute(payload), MALFORMED,
                 "pipeline.steps[1].branches[0].steps[0].branches")


def test_branches_string_stays_schema_error(execute):
    payload = {
        "pipeline": {"steps": [{"op": "branch", "branches": "otherwise"}]},
        "dataset": [{"id": 1}],
    }
    assert_error(execute(payload), SCHEMA, "pipeline.steps[0].branches")


# ---------- unsupported merge strategy -> SCHEMA_VALIDATION_FAILED ----------

@pytest.mark.parametrize("strategy", ["interleave", "union", "CONCAT", ""])
def test_unknown_merge_strategy_is_schema_error(execute, strategy):
    payload = {
        "pipeline": {"steps": [
            {"op": "branch",
             "branches": [{"when": "otherwise", "steps": []}],
             "merge": {"strategy": strategy}}
        ]},
        "dataset": [{"id": 1}],
    }
    assert_error(execute(payload), SCHEMA, "pipeline.steps[0].merge.strategy")


def test_unknown_merge_strategy_is_schema_error_without_execute(run):
    payload = {
        "pipeline": {"steps": [
            {"op": "branch",
             "branches": [{"when": "otherwise", "steps": []}],
             "merge": {"strategy": "interleave"}}
        ]},
        "dataset": [{"id": 1}],
    }
    assert_error(run(payload), SCHEMA, "pipeline.steps[0].merge.strategy")


def test_unknown_merge_strategy_nested_is_schema_error(execute):
    payload = {
        "pipeline": {"steps": [
            {"op": "branch", "branches": [
                {"when": "otherwise", "steps": [
                    {"op": "branch",
                     "branches": [{"when": "otherwise", "steps": []}],
                     "merge": {"strategy": "interleave"}}
                ]}
            ]}
        ]},
        "dataset": [{"id": 1}],
    }
    assert_error(execute(payload), SCHEMA,
                 "pipeline.steps[0].branches[0].steps[0].merge.strategy")


def test_non_string_merge_strategy_is_schema_error(execute):
    payload = {
        "pipeline": {"steps": [
            {"op": "branch",
             "branches": [{"when": "otherwise", "steps": []}],
             "merge": {"strategy": 5}}
        ]},
        "dataset": [{"id": 1}],
    }
    assert_error(execute(payload), SCHEMA, "pipeline.steps[0].merge.strategy")


@pytest.mark.parametrize("merge", [None, {}])
def test_missing_merge_or_strategy_defaults_to_concat(execute, merge):
    step = {"op": "branch",
            "branches": [{"when": "id < 2", "steps": []},
                         {"when": "otherwise", "steps": []}]}
    if merge is not None:
        step["merge"] = merge
    r = execute({"pipeline": {"steps": [step]},
                 "dataset": [{"id": 2}, {"id": 1}]})
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json.get("status") == "ok", r.stdout
    assert r.json.get("data") == [{"id": 1}, {"id": 2}], r.stdout
