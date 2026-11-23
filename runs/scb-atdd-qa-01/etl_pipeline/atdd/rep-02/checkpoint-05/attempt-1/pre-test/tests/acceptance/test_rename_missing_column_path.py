"""QA round 2: a rename `mapping` that references a missing column must report
MISSING_COLUMN with a path pointing at the offending mapping key, i.e.
`pipeline.steps[<i>].mapping.<key>` (spec: `path` locates the error).
"""


def assert_missing_at(r, path):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "error"
    assert r.json["error_code"] == "MISSING_COLUMN"
    assert r.json["message"].startswith("ETL_ERROR:")
    assert r.json["path"] == path


def test_rename_mapping_missing_column_from_dataset_path(etl):
    r = etl({
        "pipeline": {"steps": [{"op": "rename", "mapping": {"cost": "usd"}}]},
        "dataset": [{"id": 1, "price": 10}],
    })
    assert_missing_at(r, "pipeline.steps[0].mapping.cost")


def test_rename_mapping_missing_column_among_valid_keys_path(etl):
    r = etl({
        "pipeline": {"steps": [
            {"op": "rename", "mapping": {"price": "usd_price", "cost": "c"}},
        ]},
        "dataset": [{"id": 1, "price": 10}],
    })
    assert_missing_at(r, "pipeline.steps[0].mapping.cost")


def test_rename_mapping_missing_column_after_select_path(etl):
    r = etl({
        "pipeline": {"steps": [
            {"op": "select", "columns": ["id", "price"]},
            {"op": "rename", "mapping": {"price": "usd", "nope": "x"}},
        ]},
        "dataset": [],
    })
    assert_missing_at(r, "pipeline.steps[1].mapping.nope")
