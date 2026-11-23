"""Checkpoint 3: structured JSON values in the `files` input map."""
import json
import re
import shlex
import sys

import pytest

CODE_RE = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")
PY = shlex.quote(sys.executable)


def _ok(status, body):
    assert status == 201, (status, body)
    assert isinstance(body, dict)
    assert body["exit_code"] == 0, body
    return body


def _assert_client_error(status, hdrs, body):
    assert status == 400, (status, body)
    assert "application/json" in (hdrs.get("Content-Type") or "")
    assert isinstance(body, dict)
    assert isinstance(body.get("error"), str) and body["error"]
    assert isinstance(body.get("code"), str) and CODE_RE.match(body["code"]), body.get("code")


def _decompress_cmd(module, name):
    code = (
        f"import {module},sys;"
        f"sys.stdout.buffer.write({module}.open({name!r},'rb').read())"
    )
    return f"{PY} -c {shlex.quote(code)}"


# ------------------------------------------------------------------ JSON / YAML


def test_json_object_example_tracked(server):
    status, _, body = server.execute(
        {
            "command": "cat doc.json > out.txt",
            "files": {"doc.json": {"foo": [1, 2, 3], "bar": {"a": 1}}},
            "track": ["out.txt"],
        }
    )
    body = _ok(status, body)
    assert body["stdout"] == ""
    assert body["stderr"] == ""
    assert body["files"] == {"out.txt": '{"foo": [1, 2, 3], "bar": {"a": 1}}\n'}


def test_json_array_value(server):
    status, _, body = server.execute(
        {"command": "cat list.json", "files": {"list.json": [1, "two", None, True]}}
    )
    body = _ok(status, body)
    assert body["stdout"].endswith("\n")
    assert json.loads(body["stdout"]) == [1, "two", None, True]


def test_json_in_subdirectory(server):
    status, _, body = server.execute(
        {"command": "cat cfg/settings.json", "files": {"cfg/settings.json": {"k": "v"}}}
    )
    body = _ok(status, body)
    assert json.loads(body["stdout"]) == {"k": "v"}


@pytest.mark.parametrize("name", ["conf.yaml", "conf.yml"])
def test_yaml_object_serialized(server, name):
    status, _, body = server.execute(
        {"command": f"cat {name}", "files": {name: {"name": "alpha", "count": 3}}}
    )
    body = _ok(status, body)
    out = body["stdout"]
    assert "name: alpha" in out
    assert "count: 3" in out
    assert "{" not in out or '"' not in out  # not JSON-encoded


# ------------------------------------------------------------------ JSONL / NDJSON


@pytest.mark.parametrize("name", ["events.jsonl", "events.ndjson"])
def test_jsonl_line_count_example(server, name):
    status, _, body = server.execute(
        {
            "command": f"wc -l {name}",
            "files": {name: [{"id": 1, "ok": True}, {"id": 2, "ok": False}]},
        }
    )
    body = _ok(status, body)
    assert body["stdout"].split() == ["2", name]


@pytest.mark.parametrize("name", ["events.jsonl", "events.ndjson"])
def test_jsonl_lines_are_json_records(server, name):
    rows = [{"id": 1, "ok": True}, {"id": 2, "ok": False}, {"id": 3, "tags": ["a"]}]
    status, _, body = server.execute({"command": f"cat {name}", "files": {name: rows}})
    body = _ok(status, body)
    out = body["stdout"]
    assert out.endswith("\n")
    lines = out[:-1].split("\n")
    assert [json.loads(line) for line in lines] == rows


# ------------------------------------------------------------------ CSV / TSV


def test_csv_list_of_rows_example(server):
    status, _, body = server.execute(
        {"command": "cat table.csv", "files": {"table.csv": [{"id": 1}, {"name": "x"}]}}
    )
    body = _ok(status, body)
    assert body["stdout"] == "id,name\n1,\n,x\n"


def test_csv_columns_sorted_lexicographically(server):
    status, _, body = server.execute(
        {
            "command": "cat t.csv",
            "files": {"t.csv": [{"zeta": 1, "alpha": 2, "mid": 3}, {"mid": 6, "zeta": 4, "alpha": 5}]},
        }
    )
    body = _ok(status, body)
    assert body["stdout"] == "alpha,mid,zeta\n2,3,1\n5,6,4\n"


def test_csv_dict_of_columns(server):
    status, _, body = server.execute(
        {"command": "cat cols.csv", "files": {"cols.csv": {"b": [1, 2], "a": ["x", "y"]}}}
    )
    body = _ok(status, body)
    assert body["stdout"] == "a,b\nx,1\ny,2\n"


def test_csv_empty_string(server):
    status, _, body = server.execute({"command": "cat empty.csv", "files": {"empty.csv": ""}})
    body = _ok(status, body)
    assert body["stdout"] == "\n"


def test_tsv_list_of_rows(server):
    status, _, body = server.execute(
        {"command": "cat t.tsv", "files": {"t.tsv": [{"name": "x", "id": 1}, {"id": 2}]}}
    )
    body = _ok(status, body)
    assert body["stdout"] == "id\tname\n1\tx\n2\t\n"


def test_tsv_dict_of_columns(server):
    status, _, body = server.execute(
        {"command": "cat t.tsv", "files": {"t.tsv": {"y": [3], "x": [4]}}}
    )
    body = _ok(status, body)
    assert body["stdout"] == "x\ty\n4\t3\n"


# ------------------------------------------------------------------ compression


def test_gzip_json(server):
    status, _, body = server.execute(
        {
            "command": _decompress_cmd("gzip", "doc.json.gz"),
            "files": {"doc.json.gz": {"foo": [1, 2, 3], "bar": {"a": 1}}},
        }
    )
    body = _ok(status, body)
    assert body["stdout"] == '{"foo": [1, 2, 3], "bar": {"a": 1}}\n'


def test_bz2_json(server):
    status, _, body = server.execute(
        {
            "command": _decompress_cmd("bz2", "doc.json.bz2"),
            "files": {"doc.json.bz2": {"k": [1]}},
        }
    )
    body = _ok(status, body)
    assert json.loads(body["stdout"]) == {"k": [1]}


def test_gzip_csv(server):
    status, _, body = server.execute(
        {
            "command": _decompress_cmd("gzip", "table.csv.gz"),
            "files": {"table.csv.gz": [{"id": 1}, {"name": "x"}]},
        }
    )
    body = _ok(status, body)
    assert body["stdout"] == "id,name\n1,\n,x\n"


def test_bz2_jsonl(server):
    rows = [{"id": 1}, {"id": 2}]
    status, _, body = server.execute(
        {
            "command": _decompress_cmd("bz2", "ev.jsonl.bz2"),
            "files": {"ev.jsonl.bz2": rows},
        }
    )
    body = _ok(status, body)
    out = body["stdout"]
    assert out.endswith("\n")
    assert [json.loads(line) for line in out[:-1].split("\n")] == rows


def test_gzip_file_is_actually_compressed(server):
    # gzip magic bytes 1f 8b
    status, _, body = server.execute(
        {
            "command": "od -An -tx1 -N2 doc.json.gz",
            "files": {"doc.json.gz": {"a": 1}},
        }
    )
    body = _ok(status, body)
    assert body["stdout"].split() == ["1f", "8b"]


def test_bz2_file_is_actually_compressed(server):
    status, _, body = server.execute(
        {
            "command": "head -c 3 doc.json.bz2",
            "files": {"doc.json.bz2": {"a": 1}},
        }
    )
    body = _ok(status, body)
    assert body["stdout"] == "BZh"


def test_gzip_raw_text(server):
    status, _, body = server.execute(
        {
            "command": _decompress_cmd("gzip", "notes.txt.gz"),
            "files": {"notes.txt.gz": "hello\nworld\n"},
        }
    )
    body = _ok(status, body)
    assert body["stdout"] == "hello\nworld\n"


@pytest.mark.parametrize("name", ["data.json.gz.bz2", "data.csv.bz2.gz", "x.gz.gz"])
def test_multiple_compression_extensions_rejected(server, name):
    status, hdrs, body = server.execute(
        {"command": "true", "files": {name: {"a": 1}}}
    )
    _assert_client_error(status, hdrs, body)


# ------------------------------------------------------------------ raw text unchanged


def test_plain_string_files_still_raw(server):
    status, _, body = server.execute(
        {"command": "cat a.txt noext", "files": {"a.txt": "one\n", "noext": "two"}}
    )
    body = _ok(status, body)
    assert body["stdout"] == "one\ntwo"
