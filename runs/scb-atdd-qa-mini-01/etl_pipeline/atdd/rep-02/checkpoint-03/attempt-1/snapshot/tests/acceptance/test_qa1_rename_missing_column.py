"""QA round 1: renaming a column that does not exist in the dataset must fail
with MISSING_COLUMN (QA scenario "rename missing column error")."""

from test_parse_pipeline import assert_err, assert_ok, steps_req

DATASET = [{"id": 1, "price": 10.0}, {"id": 2, "price": 5.5}]


def _check_missing(run, step):
    out = assert_err(run, steps_req([step], dataset=DATASET), error_code="MISSING_COLUMN")
    assert out["path"].startswith("pipeline.steps[0]"), out
    return out


def test_rename_mapping_missing_column(run):
    _check_missing(run, {"op": "rename", "mapping": {"cost": "price"}})


def test_rename_from_to_missing_column(run):
    _check_missing(run, {"op": "rename", "from": "cost", "to": "price"})


def test_rename_missing_column_index_in_path(run):
    out = assert_err(run, steps_req([
        {"op": "limit", "n": 5},
        {"op": "rename", "mapping": {"cost": "usd_cost"}},
    ], dataset=DATASET), error_code="MISSING_COLUMN")
    assert out["path"].startswith("pipeline.steps[1]"), out


def test_rename_existing_column_ok(run):
    out = assert_ok(run, steps_req([{"op": "rename", "mapping": {"price": "usd_price"}}],
                                   dataset=DATASET))
    assert out["normalized"]["steps"] == [{"op": "rename", "mapping": {"price": "usd_price"}}]
