"""Checkpoint 3: structured JSON values in the `files` map, serialized by extension."""
import json
import sys

import pytest

from test_execute import _assert_error, _assert_run_shape

PY = sys.executable


def _ok(client, payload, timeout=30):
    status, _, body = client.execute(payload, timeout=timeout)
    assert status == 201, (status, body)
    _assert_run_shape(body)
    return body


def _cat(client, name, value):
    body = _ok(client, {"command": f"cat {name}", "files": {name: value}})
    assert body["exit_code"] == 0, body
    return body["stdout"]


def _decompress(client, name, value, module):
    """Decompress the written file with Python's stdlib inside the sandbox."""
    script = (
        f"import {module},sys; "
        f"sys.stdout.write({module}.open(sys.argv[1],'rb').read().decode('utf-8'))"
    )
    body = _ok(
        client,
        {
            "command": f'"$PYBIN" -c "{script}" {name}',
            "env": {"PYBIN": PY},
            "files": {name: value},
        },
    )
    assert body["exit_code"] == 0, body
    return body["stdout"]


# ---------------------------------------------------------------- spec examples


def test_example_json_object_written_and_tracked(client):
    body = _ok(
        client,
        {
            "command": "cat doc.json > out.txt",
            "files": {"doc.json": {"foo": [1, 2, 3], "bar": {"a": 1}}},
            "track": ["out.txt"],
        },
    )
    assert body["stdout"] == ""
    assert body["stderr"] == ""
    assert body["exit_code"] == 0
    assert body["files"] == {"out.txt": '{"foo": [1, 2, 3], "bar": {"a": 1}}\n'}


def test_example_jsonl_line_count(client):
    body = _ok(
        client,
        {
            "command": "wc -l events.jsonl",
            "files": {"events.jsonl": [{"id": 1, "ok": True}, {"id": 2, "ok": False}]},
        },
    )
    assert body["exit_code"] == 0
    assert body["stdout"].split() == ["2", "events.jsonl"]


def test_example_csv_list_of_rows_union_sorted_columns(client):
    out = _cat(client, "table.csv", [{"id": 1}, {"name": "x"}])
    assert out == "id,name\n1,\n,x\n"


def test_example_empty_csv(client):
    assert _cat(client, "empty.csv", "") == "\n"


# ---------------------------------------------------------------- json


def test_json_array_value(client):
    assert _cat(client, "arr.json", [1, "two", None, True]) == '[1, "two", null, true]\n'


def test_json_preserves_key_order_and_nesting(client):
    out = _cat(client, "cfg.json", {"z": 1, "a": {"y": [], "b": {}}})
    assert out == '{"z": 1, "a": {"y": [], "b": {}}}\n'
    assert json.loads(out) == {"z": 1, "a": {"y": [], "b": {}}}


def test_json_in_subdirectory(client):
    out = _cat(client, "conf/settings.json", {"k": "v"})
    assert json.loads(out) == {"k": "v"}


# ---------------------------------------------------------------- jsonl / ndjson


def test_jsonl_content_one_object_per_line(client):
    out = _cat(client, "events.jsonl", [{"id": 1, "ok": True}, {"id": 2, "ok": False}])
    lines = out.split("\n")
    assert lines[-1] == ""
    assert [json.loads(l) for l in lines[:-1]] == [
        {"id": 1, "ok": True},
        {"id": 2, "ok": False},
    ]


def test_ndjson_line_count(client):
    body = _ok(
        client,
        {
            "command": "wc -l < data.ndjson",
            "files": {"data.ndjson": [{"a": 1}, {"a": 2}, {"a": 3}]},
        },
    )
    assert body["stdout"].strip() == "3"


def test_ndjson_content(client):
    out = _cat(client, "data.ndjson", [{"a": 1}, {"b": [1, 2]}])
    assert [json.loads(l) for l in out.splitlines()] == [{"a": 1}, {"b": [1, 2]}]
    assert out.endswith("\n")


# ---------------------------------------------------------------- csv / tsv


def test_csv_dict_of_columns_sorted(client):
    out = _cat(client, "cols.csv", {"b": [1, 2], "a": [3, 4]})
    assert out == "a,b\n3,1\n4,2\n"


def test_csv_rows_columns_sorted_lexicographically(client):
    out = _cat(client, "rows.csv", [{"zeta": 1, "alpha": 2, "mid": 3}])
    assert out == "alpha,mid,zeta\n2,3,1\n"


def test_csv_quotes_values_containing_commas(client):
    out = _cat(client, "q.csv", [{"a": "x,y", "b": "plain"}])
    assert out == 'a,b\n"x,y",plain\n'


def test_tsv_rows(client):
    out = _cat(client, "t.tsv", [{"b": "x", "a": 1}, {"a": 2, "b": "y"}])
    assert out == "a\tb\n1\tx\n2\ty\n"


def test_tsv_dict_of_columns(client):
    out = _cat(client, "t.tsv", {"name": ["p", "q"], "id": [1, 2]})
    assert out == "id\tname\n1\tp\n2\tq\n"


def test_csv_row_count_via_wc(client):
    body = _ok(
        client,
        {
            "command": "wc -l < t.csv",
            "files": {"t.csv": [{"a": i} for i in range(5)]},
        },
    )
    assert body["stdout"].strip() == "6"


# ---------------------------------------------------------------- yaml


@pytest.mark.parametrize("name", ["cfg.yaml", "cfg.yml"])
def test_yaml_mapping(client, name):
    out = _cat(client, name, {"name": "svc", "port": 8080})
    lines = [l.rstrip() for l in out.splitlines() if l.strip()]
    assert "name: svc" in lines
    assert "port: 8080" in lines
    assert "{" not in out


def test_yaml_list(client):
    out = _cat(client, "list.yaml", ["a", "b"])
    lines = [l.rstrip() for l in out.splitlines() if l.strip()]
    assert lines == ["- a", "- b"]


# ---------------------------------------------------------------- compression


def test_gzip_json(client):
    out = _decompress(client, "doc.json.gz", {"foo": [1, 2]}, "gzip")
    assert out == '{"foo": [1, 2]}\n'


def test_bz2_csv(client):
    out = _decompress(client, "table.csv.bz2", [{"id": 1}, {"name": "x"}], "bz2")
    assert out == "id,name\n1,\n,x\n"


def test_gzip_jsonl(client):
    out = _decompress(client, "e.jsonl.gz", [{"a": 1}, {"a": 2}], "gzip")
    assert [json.loads(l) for l in out.splitlines()] == [{"a": 1}, {"a": 2}]


def test_gzip_raw_text(client):
    out = _decompress(client, "notes.txt.gz", "hello\nworld\n", "gzip")
    assert out == "hello\nworld\n"


def test_gzip_file_is_actually_compressed(client):
    body = _ok(
        client,
        {
            "command": "od -An -tx1 -N2 d.json.gz",
            "files": {"d.json.gz": {"a": 1}},
        },
    )
    assert body["stdout"].split() == ["1f", "8b"]


def test_bz2_file_is_actually_compressed(client):
    body = _ok(
        client,
        {
            "command": "head -c 3 d.json.bz2",
            "files": {"d.json.bz2": {"a": 1}},
        },
    )
    assert body["stdout"] == "BZh"


@pytest.mark.parametrize(
    "name", ["data.json.gz.bz2", "data.csv.bz2.gz", "data.gz.gz"]
)
def test_multiple_compression_extensions_rejected(client, name):
    status, hdrs, body = client.execute(
        {"command": "true", "files": {name: {"a": 1}}}
    )
    assert status == 400, (status, body)
    _assert_error(status, hdrs, body)


# ---------------------------------------------------------------- raw text unchanged


def test_raw_text_for_unknown_extension(client):
    assert _cat(client, "notes.txt", "plain text") == "plain text"


def test_mixed_raw_text_and_structured_files(client):
    body = _ok(
        client,
        {
            "command": "cat a.txt b.json",
            "files": {"a.txt": "A\n", "b.json": {"b": 2}},
        },
    )
    assert body["stdout"] == 'A\n{"b": 2}\n'
