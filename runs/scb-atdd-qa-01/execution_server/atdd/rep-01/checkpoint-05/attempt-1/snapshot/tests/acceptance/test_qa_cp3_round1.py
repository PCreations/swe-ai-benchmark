"""Checkpoint 3, QA round 1: `.jsonl` / `.ndjson` given as a dict of columns.

The spec says jsonl/ndjson/csv/tsv accept either a dict of columns or a list of
rows. A dict of columns must be expanded into one JSON object per row (one per
line), not dumped as a single JSON object.
"""
import json

import pytest

from test_structured_files import _cat, _decompress


@pytest.mark.parametrize(
    "name, columns, rows",
    [
        (
            "users.jsonl",
            {"id": [1, 2, 3], "name": ["alice", "bob", "charlie"]},
            [
                {"id": 1, "name": "alice"},
                {"id": 2, "name": "bob"},
                {"id": 3, "name": "charlie"},
            ],
        ),
        (
            "points.ndjson",
            {"x": [1, 2, 3], "y": [10, 20, 30]},
            [{"x": 1, "y": 10}, {"x": 2, "y": 20}, {"x": 3, "y": 30}],
        ),
    ],
    ids=["jsonl_columns", "ndjson_columns"],
)
def test_line_json_dict_of_columns_expands_to_rows(client, name, columns, rows):
    out = _cat(client, name, columns)
    assert out.endswith("\n"), out
    lines = out[:-1].split("\n")
    assert [json.loads(l) for l in lines] == rows


def test_line_json_dict_of_columns_line_count(client):
    from test_structured_files import _ok

    body = _ok(
        client,
        {
            "command": "wc -l < data.jsonl",
            "files": {"data.jsonl": {"a": [1, 2, 3, 4], "b": ["p", "q", "r", "s"]}},
        },
    )
    assert body["stdout"].strip() == "4"


def test_gzip_jsonl_dict_of_columns(client):
    out = _decompress(client, "e.jsonl.gz", {"a": [1, 2], "b": [3, 4]}, "gzip")
    assert [json.loads(l) for l in out.splitlines()] == [
        {"a": 1, "b": 3},
        {"a": 2, "b": 4},
    ]
