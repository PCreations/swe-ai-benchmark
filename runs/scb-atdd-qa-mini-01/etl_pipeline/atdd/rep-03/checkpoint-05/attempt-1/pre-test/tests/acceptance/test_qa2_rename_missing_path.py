"""QA round 2: a rename mapping that references a column absent from the
dataset must report MISSING_COLUMN with a path pointing at the offending
mapping key: pipeline.steps[<i>].mapping.<key>."""

from test_parse_pipeline import assert_error

DATASET = [{"id": 1, "price": 10.0}, {"id": 2, "price": 5.5}]


def test_rename_mapping_missing_column_path_names_key(run):
    body = {
        "pipeline": {"steps": [{"op": "rename", "mapping": {"cost": "price"}}]},
        "dataset": DATASET,
    }
    r = run(body)
    assert_error(r, code="MISSING_COLUMN", path="pipeline.steps[0].mapping.cost")


def test_rename_mapping_missing_column_path_names_offending_key_only(run):
    body = {
        "pipeline": {
            "steps": [
                {"op": "rename", "mapping": {"price": "usd_price", "cost": "c"}}
            ]
        },
        "dataset": DATASET,
    }
    r = run(body)
    assert_error(r, code="MISSING_COLUMN", path="pipeline.steps[0].mapping.cost")


def test_rename_mapping_missing_column_path_in_later_step(run):
    body = {
        "pipeline": {
            "steps": [
                {"op": "limit", "n": 1},
                {"op": "rename", "mapping": {"cost": "price"}},
            ]
        },
        "dataset": DATASET,
    }
    r = run(body)
    assert_error(r, code="MISSING_COLUMN", path="pipeline.steps[1].mapping.cost")
