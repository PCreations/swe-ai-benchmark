"""QA round 1: rename of a source column absent from the dataset -> MISSING_COLUMN.

Team decision: a rename whose source column is not a column of the dataset
rows fails with MISSING_COLUMN, path pipeline.steps[<i>].mapping.<source key>.
"""


def _assert_missing_column(r, path=None):
    assert r.returncode == 1, r.stdout + r.stderr
    j = r.json
    assert isinstance(j, dict), r.stdout
    assert j.get("status") == "error"
    assert j.get("error_code") == "MISSING_COLUMN"
    assert isinstance(j.get("message"), str) and j["message"].startswith("ETL_ERROR:")
    if path is not None:
        assert j.get("path") == path
    else:
        assert isinstance(j.get("path"), str) and j["path"].startswith("pipeline.steps[0]")
    return j


def test_rename_mapping_source_missing_from_dataset(run):
    r = run({"pipeline": {"steps": [{"op": "rename", "mapping": {"cost": "price"}}]},
             "dataset": [{"id": 1, "price": 10}]})
    _assert_missing_column(r, "pipeline.steps[0].mapping.cost")


def test_rename_from_to_source_missing_from_dataset(run):
    r = run({"pipeline": {"steps": [{"op": "rename", "from": "cost", "to": "x"}]},
             "dataset": [{"id": 1, "price": 10}]})
    _assert_missing_column(r)


def test_rename_missing_source_at_later_step(run):
    r = run({"pipeline": {"steps": [
        {"op": "limit", "n": 5},
        {"op": "rename", "mapping": {"id": "key", "cost": "price"}},
    ]}, "dataset": [{"id": 1, "price": 10}]})
    _assert_missing_column(r, "pipeline.steps[1].mapping.cost")


def test_rename_existing_source_in_dataset_ok(run):
    r = run({"pipeline": {"steps": [{"op": "rename", "mapping": {"price": "usd_price"}}]},
             "dataset": [{"id": 1, "price": 10}]})
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {"status": "ok", "normalized": {"steps": [
        {"op": "rename", "mapping": {"price": "usd_price"}}]}}
