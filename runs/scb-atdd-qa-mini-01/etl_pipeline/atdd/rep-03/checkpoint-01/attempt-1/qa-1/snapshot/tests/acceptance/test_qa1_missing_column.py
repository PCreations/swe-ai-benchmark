"""QA round 1: rename referencing a column absent from the dataset must fail
with MISSING_COLUMN (exit code 1)."""

from test_parse_pipeline import assert_error, assert_ok

DATASET = [{"id": 1, "price": 10.0}, {"id": 2, "price": 5.5}]


def test_rename_mapping_missing_column(run):
    body = {
        "pipeline": {"steps": [{"op": "rename", "mapping": {"cost": "price"}}]},
        "dataset": DATASET,
    }
    r = run(body)
    assert_error(r, code="MISSING_COLUMN", path_prefix="pipeline.steps[0]")


def test_rename_from_to_missing_column(run):
    body = {
        "pipeline": {"steps": [{"op": "rename", "from": "cost", "to": "price"}]},
        "dataset": DATASET,
    }
    r = run(body)
    assert_error(r, code="MISSING_COLUMN", path_prefix="pipeline.steps[0]")


def test_rename_missing_column_in_later_step(run):
    body = {
        "pipeline": {
            "steps": [
                {"op": "limit", "n": 1},
                {"op": "rename", "mapping": {"cost": "price"}},
            ]
        },
        "dataset": DATASET,
    }
    r = run(body)
    assert_error(r, code="MISSING_COLUMN", path_prefix="pipeline.steps[1]")


def test_rename_existing_column_ok(run):
    body = {
        "pipeline": {"steps": [{"op": "rename", "mapping": {"price": "cost"}}]},
        "dataset": DATASET,
    }
    r = run(body)
    assert_ok(r, [{"op": "rename", "mapping": {"price": "cost"}}])
