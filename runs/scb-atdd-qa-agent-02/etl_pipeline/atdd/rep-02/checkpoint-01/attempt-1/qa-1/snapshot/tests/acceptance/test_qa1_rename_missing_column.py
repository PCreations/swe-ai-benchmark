"""QA round 1: rename of a column not available at that step -> MISSING_COLUMN.

Team decision: when the dataset is non-empty, each rename source key must be a
column available at that step (dataset row keys plus columns created by
earlier map/rename steps). With an empty dataset no check is done.
"""


def _req(steps, dataset):
    return {"pipeline": {"steps": steps}, "dataset": dataset}


def _assert_missing_column(r, path=None, path_prefix=None):
    assert r.returncode == 1, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "error"
    assert r.json.get("error_code") == "MISSING_COLUMN"
    assert isinstance(r.json.get("message"), str)
    assert r.json["message"].startswith("ETL_ERROR:")
    if path is not None:
        assert r.json.get("path") == path
    if path_prefix is not None:
        assert isinstance(r.json.get("path"), str)
        assert r.json["path"].startswith(path_prefix)


def test_rename_mapping_missing_column(run):
    r = run(_req([{"op": "rename", "mapping": {"cost": "price"}}],
                 [{"id": 1, "price": 10}]))
    _assert_missing_column(r, path="pipeline.steps[0].mapping.cost")


def test_rename_from_to_missing_column(run):
    r = run(_req([{"op": "rename", "from": "cost", "to": "price"}],
                 [{"id": 1, "price": 10}]))
    _assert_missing_column(r, path_prefix="pipeline.steps[0]")


def test_rename_missing_column_in_later_step(run):
    r = run(_req([
        {"op": "limit", "n": 5},
        {"op": "rename", "mapping": {"id": "key", "cost": "amount"}},
    ], [{"id": 1, "price": 10}]))
    _assert_missing_column(r, path="pipeline.steps[1].mapping.cost")


def test_rename_old_name_unavailable_after_earlier_rename(run):
    r = run(_req([
        {"op": "rename", "mapping": {"price": "usd_price"}},
        {"op": "rename", "mapping": {"price": "eur_price"}},
    ], [{"id": 1, "price": 10}]))
    _assert_missing_column(r, path="pipeline.steps[1].mapping.price")


def test_rename_existing_column_ok(run):
    r = run(_req([{"op": "rename", "mapping": {"price": "cost"}}],
                 [{"id": 1, "price": 10}]))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {"status": "ok", "normalized": {"steps": [
        {"op": "rename", "mapping": {"price": "cost"}}]}}


def test_rename_chain_after_map_ok(run):
    r = run(_req([
        {"op": "map", "as": "total", "expr": "qty * price"},
        {"op": "rename", "from": "total", "to": "grand_total"},
        {"op": "rename", "mapping": {"grand_total": "sum"}},
    ], [{"qty": 2, "price": 10}]))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {"status": "ok", "normalized": {"steps": [
        {"op": "map", "as": "total", "expr": "qty * price"},
        {"op": "rename", "mapping": {"total": "grand_total"}},
        {"op": "rename", "mapping": {"grand_total": "sum"}},
    ]}}


def test_rename_unknown_column_empty_dataset_ok(run):
    r = run(_req([{"op": "rename", "mapping": {"cost": "price"}}], []))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {"status": "ok", "normalized": {"steps": [
        {"op": "rename", "mapping": {"cost": "price"}}]}}
