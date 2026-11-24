"""QA round 1: renaming a column that does not exist must fail with MISSING_COLUMN."""


def _assert_missing_column(res, step_index):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    out = res.json
    assert out["status"] == "error"
    assert out["error_code"] == "MISSING_COLUMN", out
    assert out["message"].startswith("ETL_ERROR:")
    assert out["path"].startswith(f"pipeline.steps[{step_index}]"), out


def test_rename_mapping_missing_column_in_dataset(run):
    res = run({
        "pipeline": {"steps": [{"op": "rename", "mapping": {"cost": "price"}}]},
        "dataset": [{"id": 1, "price": 10}, {"id": 2, "price": 20}],
    })
    _assert_missing_column(res, 0)


def test_rename_from_to_missing_column_in_dataset(run):
    res = run({
        "pipeline": {"steps": [{"op": "rename", "from": "cost", "to": "price"}]},
        "dataset": [{"id": 1, "price": 10}],
    })
    _assert_missing_column(res, 0)


def test_rename_missing_column_after_select(run):
    res = run({
        "pipeline": {"steps": [
            {"op": "select", "columns": ["id", "price"]},
            {"op": "rename", "mapping": {"cost": "usd_cost"}},
        ]},
        "dataset": [{"id": 1, "price": 10, "cost": 3}],
    })
    _assert_missing_column(res, 1)


def test_rename_existing_column_still_ok(run):
    res = run({
        "pipeline": {"steps": [{"op": "rename", "mapping": {"price": "cost"}}]},
        "dataset": [{"id": 1, "price": 10}],
    })
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.json == {
        "status": "ok",
        "normalized": {"steps": [{"op": "rename", "mapping": {"price": "cost"}}]},
    }
