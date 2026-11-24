"""QA round 2: a MISSING_COLUMN error from a rename mapping must point at the
offending mapping key, e.g. ``pipeline.steps[0].mapping.cost``."""


def _assert_missing(res, expected_path):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.json is not None, res.stdout
    out = res.json
    assert out["status"] == "error"
    assert out["error_code"] == "MISSING_COLUMN", out
    assert out["message"].startswith("ETL_ERROR:")
    assert out["path"] == expected_path, out


def test_rename_mapping_missing_column_path_names_key(run):
    res = run({
        "pipeline": {"steps": [{"op": "rename", "mapping": {"cost": "price"}}]},
        "dataset": [{"id": 1, "price": 10}],
    })
    _assert_missing(res, "pipeline.steps[0].mapping.cost")


def test_rename_mapping_missing_column_path_picks_offending_key(run):
    res = run({
        "pipeline": {"steps": [
            {"op": "rename", "mapping": {"price": "usd_price", "cost": "usd_cost"}},
        ]},
        "dataset": [{"id": 1, "price": 10}],
    })
    _assert_missing(res, "pipeline.steps[0].mapping.cost")


def test_rename_mapping_missing_column_path_after_select(run):
    res = run({
        "pipeline": {"steps": [
            {"op": "select", "columns": ["id", "price"]},
            {"op": "rename", "mapping": {"cost": "usd_cost"}},
        ]},
        "dataset": [{"id": 1, "price": 10, "cost": 3}],
    })
    _assert_missing(res, "pipeline.steps[1].mapping.cost")
