"""QA round 1: rename referencing a column that does not exist must fail with
MISSING_COLUMN (exit code 1).

Column availability is known once a `select` step has fixed the column set;
later `map` steps add their `as` column and `rename` steps move columns.
"""


def req(steps):
    return {"pipeline": {"steps": steps}, "dataset": []}


def assert_missing_column(r, step_index):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert r.json["status"] == "error"
    assert r.json["error_code"] == "MISSING_COLUMN"
    assert r.json["message"].startswith("ETL_ERROR:")
    assert r.json["path"].startswith("pipeline.steps[%d]" % step_index)


def test_rename_from_to_missing_column_after_select(etl):
    r = etl(req([
        {"op": "select", "columns": ["id", "price"]},
        {"op": "rename", "from": "category", "to": "cat"},
    ]))
    assert_missing_column(r, 1)


def test_rename_mapping_missing_column_after_select(etl):
    r = etl(req([
        {"op": "select", "columns": ["id", "price"]},
        {"op": "rename", "mapping": {"price": "usd", "nope": "x"}},
    ]))
    assert_missing_column(r, 1)


def test_rename_column_already_renamed_away(etl):
    r = etl(req([
        {"op": "select", "columns": ["id", "price"]},
        {"op": "rename", "from": "price", "to": "usd_price"},
        {"op": "rename", "from": "price", "to": "cost"},
    ]))
    assert_missing_column(r, 2)


def test_rename_existing_columns_still_ok(etl):
    r = etl(req([
        {"op": "select", "columns": ["id", "price"]},
        {"op": "map", "as": "total", "expr": "price * 2"},
        {"op": "rename", "from": "price", "to": "usd_price"},
        {"op": "rename", "mapping": {"total": "sum", "usd_price": "p"}},
    ]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok"
