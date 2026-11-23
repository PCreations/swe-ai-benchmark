"""QA round 1: renaming a column that does not exist must fail with MISSING_COLUMN.

After a `select`, the set of available columns is known exactly. A later
`rename` whose source column is not among them refers to a missing column.
"""

import pytest


def req(steps, dataset=None):
    return {"pipeline": {"steps": steps}, "dataset": [] if dataset is None else dataset}


def assert_missing_column(res, step_index):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "error"
    assert res.data["error_code"] == "MISSING_COLUMN", res.data
    assert isinstance(res.data.get("message"), str)
    assert res.data["message"].startswith("ETL_ERROR:")
    assert res.data["path"].startswith(f"pipeline.steps[{step_index}]"), res.data


def test_rename_from_to_missing_column_after_select(run):
    res = run(req([
        {"op": "select", "columns": ["id", "price"]},
        {"op": "rename", "from": "cost", "to": "usd_cost"},
    ]))
    assert_missing_column(res, 1)


def test_rename_mapping_missing_column_after_select(run):
    res = run(req([
        {"op": "select", "columns": ["id", "price"]},
        {"op": "rename", "mapping": {"price": "usd_price", "cost": "usd_cost"}},
    ]))
    assert_missing_column(res, 1)


def test_rename_missing_column_with_dataset_rows(run):
    res = run(req(
        [
            {"op": "select", "columns": ["id", "price"]},
            {"op": "rename", "from": "category", "to": "cat"},
        ],
        dataset=[{"id": 1, "price": 2.5, "category": "a"}],
    ))
    assert_missing_column(res, 1)


def test_rename_of_already_renamed_column_is_missing(run):
    res = run(req([
        {"op": "select", "columns": ["id", "price"]},
        {"op": "rename", "from": "price", "to": "usd_price"},
        {"op": "rename", "from": "price", "to": "eur_price"},
    ]))
    assert_missing_column(res, 2)


@pytest.mark.parametrize(
    "steps",
    [
        [
            {"op": "select", "columns": ["id", "price"]},
            {"op": "rename", "from": "price", "to": "usd_price"},
        ],
        [
            {"op": "select", "columns": ["id", "price"]},
            {"op": "rename", "from": "price", "to": "usd_price"},
            {"op": "rename", "mapping": {"usd_price": "eur_price"}},
        ],
    ],
)
def test_rename_of_existing_column_still_ok(run, steps):
    res = run(req(steps))
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.data["status"] == "ok"
