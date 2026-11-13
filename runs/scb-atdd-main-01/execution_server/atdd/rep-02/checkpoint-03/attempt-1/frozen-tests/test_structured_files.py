"""Acceptance tests for checkpoint 3: structured JSON values in the `files` map."""

import pytest

from test_execute import assert_error, assert_run_shape


def _ok(r):
    assert r.status == 201, (r.status, r.payload)
    assert "application/json" in r.content_type
    b = r.json()
    assert_run_shape(b)
    return b


def _cat(client, name, value, command=None):
    b = _ok(client.execute({"command": command or f"cat {name}", "files": {name: value}}))
    assert b["exit_code"] == 0, b
    return b["stdout"]


# ---------- JSON ----------


def test_json_object_tracked_spec_example(client):
    b = _ok(
        client.execute(
            {
                "command": "cat doc.json > out.txt",
                "files": {"doc.json": {"foo": [1, 2, 3], "bar": {"a": 1}}},
                "track": ["out.txt"],
            }
        )
    )
    assert b["stdout"] == ""
    assert b["stderr"] == ""
    assert b["exit_code"] == 0
    assert b["files"] == {"out.txt": '{"foo": [1, 2, 3], "bar": {"a": 1}}\n'}


def test_json_array_value(client):
    assert _cat(client, "list.json", [1, "two", None, True]) == '[1, "two", null, true]\n'


def test_json_in_subdirectory(client):
    assert _cat(client, "cfg/app.json", {"k": "v"}) == '{"k": "v"}\n'


# ---------- JSONL / NDJSON ----------


def test_jsonl_line_count_spec_example(client):
    out = _cat(
        client,
        "events.jsonl",
        [{"id": 1, "ok": True}, {"id": 2, "ok": False}],
        command="wc -l < events.jsonl | tr -d ' '",
    )
    assert out == "2\n"


def test_jsonl_contents(client):
    out = _cat(client, "events.jsonl", [{"id": 1, "ok": True}, {"id": 2, "ok": False}])
    assert out == '{"id": 1, "ok": true}\n{"id": 2, "ok": false}\n'


def test_ndjson_contents(client):
    out = _cat(client, "events.ndjson", [{"a": 1}, {"b": [2]}])
    assert out == '{"a": 1}\n{"b": [2]}\n'


# ---------- CSV / TSV ----------


def test_csv_list_of_rows_spec_example(client):
    assert _cat(client, "table.csv", [{"id": 1}, {"name": "x"}]) == "id,name\n1,\n,x\n"


def test_csv_columns_sorted_lexicographically(client):
    out = _cat(client, "t.csv", [{"zeta": 1, "alpha": 2, "mid": 3}, {"alpha": 4, "mid": 5, "zeta": 6}])
    assert out == "alpha,mid,zeta\n2,3,1\n4,5,6\n"


def test_csv_dict_of_columns(client):
    out = _cat(client, "cols.csv", {"b": [1, 2], "a": ["x", "y"]})
    assert out == "a,b\nx,1\ny,2\n"


def test_csv_empty_string_spec_example(client):
    assert _cat(client, "empty.csv", "") == "\n"


def test_tsv_list_of_rows(client):
    out = _cat(client, "t.tsv", [{"b": "q", "a": 1}, {"a": 2, "b": "r"}])
    assert out == "a\tb\n1\tq\n2\tr\n"


def test_tsv_dict_of_columns(client):
    out = _cat(client, "t.tsv", {"y": [1], "x": [2]})
    assert out == "x\ty\n2\t1\n"


# ---------- YAML ----------


@pytest.mark.parametrize("name", ["conf.yaml", "conf.yml"])
def test_yaml_mapping(client, name):
    out = _cat(client, name, {"name": "x", "n": 1})
    assert not out.lstrip().startswith("{")
    lines = {ln.strip() for ln in out.splitlines()} - {"", "---", "..."}
    assert lines == {"name: x", "n: 1"}


# ---------- compression ----------


def test_json_gz(client):
    out = _cat(client, "doc.json.gz", {"a": [1, 2]}, command="gzip -dc doc.json.gz")
    assert out == '{"a": [1, 2]}\n'


def test_json_bz2(client):
    out = _cat(client, "doc.json.bz2", {"a": [1, 2]}, command="bzip2 -dc doc.json.bz2")
    assert out == '{"a": [1, 2]}\n'


def test_csv_gz(client):
    out = _cat(client, "table.csv.gz", [{"id": 1}, {"name": "x"}], command="gzip -dc table.csv.gz")
    assert out == "id,name\n1,\n,x\n"


def test_jsonl_bz2(client):
    out = _cat(client, "e.jsonl.bz2", [{"id": 1}, {"id": 2}], command="bzip2 -dc e.jsonl.bz2")
    assert out == '{"id": 1}\n{"id": 2}\n'


def test_compressed_file_is_really_compressed(client):
    # gzip magic bytes 1f 8b at the start of the written file.
    out = _cat(client, "d.json.gz", {"a": 1}, command="od -An -tx1 -N2 d.json.gz | tr -d ' \\n'")
    assert out == "1f8b"


@pytest.mark.parametrize("name", ["x.json.gz.bz2", "x.csv.bz2.gz", "x.gz.gz"])
def test_multiple_compression_extensions_rejected(client, name):
    r = client.execute({"command": "true", "files": {name: {"a": 1}}})
    assert r.status == 400, (r.status, r.payload)
    assert_error(r)


# ---------- raw text unaffected ----------


def test_raw_text_files_unchanged(client):
    out = _cat(client, "notes.txt", "line1\nline2")
    assert out == "line1\nline2"


def test_mixed_structured_and_raw(client):
    b = _ok(
        client.execute(
            {
                "command": "cat a.txt; cat b.json",
                "files": {"a.txt": "raw\n", "b.json": {"x": 1}},
            }
        )
    )
    assert b["stdout"] == 'raw\n{"x": 1}\n'
