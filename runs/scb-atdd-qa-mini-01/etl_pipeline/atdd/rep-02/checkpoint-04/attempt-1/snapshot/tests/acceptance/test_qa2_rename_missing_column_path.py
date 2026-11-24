"""QA round 2: a MISSING_COLUMN error from a rename `mapping` must locate the
offending mapping key, e.g. "pipeline.steps[0].mapping.cost"
(QA scenario "rename missing column error")."""

from test_parse_pipeline import assert_err, steps_req

DATASET = [{"id": 1, "price": 10.0}, {"id": 2, "price": 5.5}]


def test_rename_mapping_missing_column_path_names_key(run):
    out = assert_err(run, steps_req([{"op": "rename", "mapping": {"cost": "price"}}],
                                    dataset=DATASET), error_code="MISSING_COLUMN")
    assert out["path"] == "pipeline.steps[0].mapping.cost", out
    assert out["message"].startswith("ETL_ERROR:"), out


def test_rename_mapping_missing_column_path_with_step_index(run):
    out = assert_err(run, steps_req([
        {"op": "limit", "n": 5},
        {"op": "rename", "mapping": {"price": "usd_price", "cost": "usd_cost"}},
    ], dataset=DATASET), error_code="MISSING_COLUMN")
    assert out["path"] == "pipeline.steps[1].mapping.cost", out
