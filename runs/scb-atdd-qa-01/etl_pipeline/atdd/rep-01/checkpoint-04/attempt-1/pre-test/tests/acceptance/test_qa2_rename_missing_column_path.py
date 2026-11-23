"""QA round 2: a MISSING_COLUMN error raised by a `rename` mapping must locate
the offending mapping key, i.e. `pipeline.steps[i].mapping.<missing_column>`,
not just `pipeline.steps[i].mapping` (spec: "path locates the error").
"""


def req(steps, dataset=None):
    return {"pipeline": {"steps": steps}, "dataset": [] if dataset is None else dataset}


def assert_missing_column_at(res, path):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "error"
    assert res.data["error_code"] == "MISSING_COLUMN", res.data
    assert res.data["message"].startswith("ETL_ERROR:")
    assert res.data["path"] == path, res.data


def test_rename_mapping_missing_column_first_step_with_dataset(run):
    res = run(req(
        [{"op": "rename", "mapping": {"cost": "usd_cost"}}],
        dataset=[{"id": 1, "price": 2.5}],
    ))
    assert_missing_column_at(res, "pipeline.steps[0].mapping.cost")


def test_rename_mapping_second_key_missing_with_dataset(run):
    res = run(req(
        [{"op": "rename", "mapping": {"price": "usd_price", "cost": "usd_cost"}}],
        dataset=[{"id": 1, "price": 2.5}, {"id": 2, "price": 3.0}],
    ))
    assert_missing_column_at(res, "pipeline.steps[0].mapping.cost")


def test_rename_mapping_missing_column_after_select_path(run):
    res = run(req([
        {"op": "select", "columns": ["id", "price"]},
        {"op": "rename", "mapping": {"cost": "usd_cost"}},
    ]))
    assert_missing_column_at(res, "pipeline.steps[1].mapping.cost")
