"""Acceptance tests for checkpoint 3: structured values in the input `files` map."""
import json

import pytest

from test_execute import RESULT_KEYS, assert_error, is_json


def ok(server, body):
    status, headers, resp = server.execute(body)
    assert status == 201, (status, resp)
    assert is_json(headers)
    assert RESULT_KEYS <= set(resp)
    return resp


def cat(server, name, value, command=None):
    resp = ok(server, {"command": command or f"cat {name}", "files": {name: value}})
    assert resp["exit_code"] == 0, resp
    return resp["stdout"]


# ---------------------------------------------------------------- JSON


def test_json_object_spec_example(server):
    resp = ok(server, {
        "command": "cat doc.json > out.txt",
        "files": {"doc.json": {"foo": [1, 2, 3], "bar": {"a": 1}}},
        "track": ["out.txt"],
    })
    assert resp["stdout"] == ""
    assert resp["stderr"] == ""
    assert resp["exit_code"] == 0
    assert resp["files"] == {"out.txt": "{\"foo\": [1, 2, 3], \"bar\": {\"a\": 1}}\n"}


def test_json_array_value(server):
    out = cat(server, "list.json", [1, "two", None, True])
    assert json.loads(out) == [1, "two", None, True]
    assert out.endswith("\n")


def test_json_in_subdirectory(server):
    out = cat(server, "cfg/settings.json", {"k": {"nested": [1, 2]}})
    assert json.loads(out) == {"k": {"nested": [1, 2]}}


def test_json_preserves_key_order(server):
    out = cat(server, "o.json", {"z": 1, "a": 2, "m": 3})
    assert out == "{\"z\": 1, \"a\": 2, \"m\": 3}\n"


# ---------------------------------------------------------------- YAML


@pytest.mark.parametrize("name", ["conf.yaml", "conf.yml"])
def test_yaml_mapping(server, name):
    out = cat(server, name, {"name": "x", "count": 3})
    lines = sorted(l for l in out.strip().splitlines() if l.strip())
    assert lines == ["count: 3", "name: x"]


def test_yaml_list(server):
    out = cat(server, "items.yaml", ["a", "b"])
    assert [l for l in out.strip().splitlines() if l.strip()] == ["- a", "- b"]


# ---------------------------------------------------------------- JSONL / NDJSON


def test_jsonl_spec_example_line_count(server):
    resp = ok(server, {
        "command": "wc -l < events.jsonl | tr -d ' '",
        "files": {"events.jsonl": [{"id": 1, "ok": True}, {"id": 2, "ok": False}]},
    })
    assert resp["stdout"] == "2\n"


@pytest.mark.parametrize("name", ["events.jsonl", "events.ndjson"])
def test_jsonl_one_json_document_per_line(server, name):
    rows = [{"id": 1, "ok": True}, {"id": 2, "ok": False}, {"id": 3, "tags": ["a"]}]
    out = cat(server, name, rows)
    assert out.endswith("\n")
    lines = out[:-1].split("\n")
    assert [json.loads(l) for l in lines] == rows


# ---------------------------------------------------------------- CSV / TSV


def test_csv_rows_spec_example(server):
    assert cat(server, "table.csv", [{"id": 1}, {"name": "x"}]) == "id,name\n1,\n,x\n"


def test_csv_rows_columns_sorted(server):
    out = cat(server, "t.csv", [{"b": 2, "a": 1, "c": 3}, {"c": 6, "a": 4, "b": 5}])
    assert out == "a,b,c\n1,2,3\n4,5,6\n"


def test_csv_dict_of_columns(server):
    out = cat(server, "cols.csv", {"name": ["x", "y"], "id": [1, 2]})
    assert out == "id,name\n1,x\n2,y\n"


def test_csv_empty_string(server):
    assert cat(server, "empty.csv", "") == "\n"


def test_tsv_rows(server):
    out = cat(server, "t.tsv", [{"b": "y", "a": "x"}, {"a": "z"}])
    assert out == "a\tb\nx\ty\nz\t\n"


def test_tsv_dict_of_columns(server):
    out = cat(server, "t.tsv", {"b": [1], "a": [2]})
    assert out == "a\tb\n2\t1\n"


# ---------------------------------------------------------------- compression


def test_gzip_json(server):
    out = cat(server, "doc.json.gz", {"a": [1, 2]}, command="gunzip -c doc.json.gz")
    assert json.loads(out) == {"a": [1, 2]}


def test_bz2_csv(server):
    out = cat(server, "t.csv.bz2", [{"id": 1}, {"name": "x"}], command="bunzip2 -c t.csv.bz2")
    assert out == "id,name\n1,\n,x\n"


def test_gzip_csv(server):
    out = cat(server, "file.csv.gz", {"a": [1, 2]}, command="gunzip -c file.csv.gz")
    assert out == "a\n1\n2\n"


def test_gzip_jsonl(server):
    rows = [{"x": 1}, {"x": 2}]
    out = cat(server, "e.jsonl.gz", rows, command="gunzip -c e.jsonl.gz")
    assert [json.loads(l) for l in out.splitlines()] == rows


def test_gzip_raw_text(server):
    out = cat(server, "notes.txt.gz", "hello\nworld\n", command="gunzip -c notes.txt.gz")
    assert out == "hello\nworld\n"


def test_gzip_file_is_actually_compressed(server):
    # The gzip magic bytes 1f 8b must be at the start of the written file.
    resp = ok(server, {
        "command": "od -An -tx1 -N2 doc.json.gz | tr -d ' \\n'",
        "files": {"doc.json.gz": {"a": 1}},
    })
    assert resp["stdout"] == "1f8b"


@pytest.mark.parametrize("name", ["x.json.gz.bz2", "x.csv.bz2.gz", "x.txt.gz.gz"])
def test_multiple_compression_extensions_rejected(server, name):
    value = "hello" if name.startswith("x.txt") else {"a": [1]}
    status, headers, body = server.execute({"command": "true", "files": {name: value}})
    assert status == 400, (status, body)
    assert_error(status, headers, body)


# ---------------------------------------------------------------- unchanged behavior


def test_raw_string_still_written_verbatim_for_structured_extension(server):
    # A non-empty string value is still raw text, even for a .json file.
    assert cat(server, "raw.json", "{\"pre\": \"formatted\"}") == "{\"pre\": \"formatted\"}"


def test_raw_text_file_still_verbatim(server):
    assert cat(server, "plain.txt", "line1\nline2") == "line1\nline2"


def test_mixed_raw_and_structured_files(server):
    resp = ok(server, {
        "command": "cat a.txt d.json",
        "files": {"a.txt": "A\n", "d.json": {"k": "v"}},
    })
    assert resp["stdout"] == "A\n{\"k\": \"v\"}\n"
