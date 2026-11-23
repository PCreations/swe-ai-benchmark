"""QA round 1: `.jsonl` / `.ndjson` files must accept a dict of columns.

The spec lists `.jsonl`, `.ndjson`, `.csv`, `.tsv` together with
"valid formats are dict of columns or list of rows, columns sorted
lexicographically". A dict of columns for a JSON Lines file therefore must be
accepted (201) and serialized as one JSON record per row, with keys in sorted
column order.
"""
import json
import shlex
import sys

import pytest

PY = shlex.quote(sys.executable)


def _records(stdout):
    assert stdout.endswith("\n"), stdout
    return [json.loads(line) for line in stdout[:-1].split("\n")]


@pytest.mark.parametrize("name", ["events.jsonl", "events.ndjson"])
def test_jsonl_dict_of_columns_accepted(server, name):
    columns = {"name": ["a", "b", "c"], "id": [1, 2, 3]}
    status, _, body = server.execute({"command": f"cat {name}", "files": {name: columns}})
    assert status == 201, (status, body)
    assert body["exit_code"] == 0, body
    records = _records(body["stdout"])
    assert records == [
        {"id": 1, "name": "a"},
        {"id": 2, "name": "b"},
        {"id": 3, "name": "c"},
    ]
    # columns sorted lexicographically
    assert all(list(r.keys()) == ["id", "name"] for r in records)


@pytest.mark.parametrize("name", ["events.jsonl", "events.ndjson"])
def test_jsonl_dict_of_columns_line_count(server, name):
    status, _, body = server.execute(
        {"command": f"wc -l {name}", "files": {name: {"id": [1, 2], "ok": [True, False]}}}
    )
    assert status == 201, (status, body)
    assert body["exit_code"] == 0, body
    assert body["stdout"].split() == ["2", name]


def test_gzip_jsonl_dict_of_columns(server):
    code = (
        "import gzip,sys;"
        "sys.stdout.buffer.write(gzip.open('ev.jsonl.gz','rb').read())"
    )
    status, _, body = server.execute(
        {
            "command": f"{PY} -c {shlex.quote(code)}",
            "files": {"ev.jsonl.gz": {"id": [1, 2]}},
        }
    )
    assert status == 201, (status, body)
    assert body["exit_code"] == 0, body
    assert _records(body["stdout"]) == [{"id": 1}, {"id": 2}]
