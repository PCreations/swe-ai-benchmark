"""QA round 1: rename of a source column absent from a non-empty dataset
must fail with MISSING_COLUMN; path uses the source key exactly as written."""


def assert_missing(r, path):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "error"
    assert r.json["error_code"] == "MISSING_COLUMN"
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:")
    assert r.json["path"] == path


def test_rename_mapping_missing_column(run):
    r = run({"pipeline": {"steps": [{"op": "rename", "mapping": {"cost": "price"}}]},
             "dataset": [{"id": 1, "price": 10}]})
    assert_missing(r, "pipeline.steps[0].mapping.cost")


def test_rename_from_to_missing_column(run):
    r = run({"pipeline": {"steps": [{"op": "rename", "from": "cost", "to": "price"}]},
             "dataset": [{"id": 1, "price": 10}]})
    assert_missing(r, "pipeline.steps[0].mapping.cost")


def test_rename_missing_column_multiple_rows_later_step(run):
    r = run({"pipeline": {"steps": [
                {"op": "limit", "n": 5},
                {"op": "rename", "mapping": {"cost": "price"}},
            ]},
             "dataset": [{"id": 1, "price": 10}, {"id": 2, "price": 20}]})
    assert_missing(r, "pipeline.steps[1].mapping.cost")


def test_rename_missing_key_with_spaces_path_exact(run):
    r = run({"pipeline": {"steps": [{"op": "rename", "mapping": {" price ": "p"}}]},
             "dataset": [{"id": 1, "price": 10}]})
    assert_missing(r, "pipeline.steps[0].mapping. price ")


def test_rename_existing_column_with_spaces_ok(run):
    r = run({"pipeline": {"steps": [{"op": "rename", "mapping": {" price ": "usd"}}]},
             "dataset": [{"id": 1, " price ": 10}]})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok", "normalized": {"steps": [
        {"op": "rename", "mapping": {" price ": "usd"}}]}}


def test_rename_existing_column_from_to_ok(run):
    r = run({"pipeline": {"steps": [{"op": "rename", "from": " price ", "to": "usd"}]},
             "dataset": [{"id": 1, "price": 10}]})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok", "normalized": {"steps": [
        {"op": "rename", "mapping": {"price": "usd"}}]}}


def test_rename_empty_dataset_still_ok(run):
    r = run({"pipeline": {"steps": [{"op": "rename", "mapping": {"cost": "price"}}]},
             "dataset": []})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json == {"status": "ok", "normalized": {"steps": [
        {"op": "rename", "mapping": {"cost": "price"}}]}}
