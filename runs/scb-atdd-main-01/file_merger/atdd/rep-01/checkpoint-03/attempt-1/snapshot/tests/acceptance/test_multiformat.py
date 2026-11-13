"""Acceptance tests for multi-format inputs (CSV, TSV, JSONL, Parquet).

Only the public CLI (`python merge_files.py ...`) is exercised. Parquet
fixtures are produced with a tiny pure-Python writer (parquet_writer.py) so
the tests do not depend on any Parquet library.
"""
import csv
import gzip
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from parquet_writer import (BOOLEAN, BYTE_ARRAY, DOUBLE, INT64, TIMESTAMP_MILLIS,
                            UTF8, write_parquet)

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "merge_files.py"
TIMEOUT = 50


def run(args, timeout=TIMEOUT):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *[str(a) for a in args]],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )


def parse(text):
    rows = list(csv.reader(io.StringIO(text, newline="")))
    return rows[0], rows[1:]


def merge_stdout(args):
    res = run(["--output", "-", *args])
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    return parse(res.stdout.decode("utf-8"))


def col(header, rows, name):
    i = header.index(name)
    return [r[i] for r in rows]


def write_text(path, text):
    path.write_bytes(text.encode("utf-8"))
    return path


def write_gz(path, text):
    path.write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))
    return path


def jsonl(objs, blank_between=False):
    lines = []
    for o in objs:
        lines.append(json.dumps(o))
        if blank_between:
            lines.append("   ")
    return "\n".join(lines) + "\n"


def schema_file(tmp_path, columns, name="schema.json"):
    p = tmp_path / name
    p.write_text(json.dumps({"columns": [{"name": n, "type": t} for n, t in columns]}))
    return p


def s_col(name):
    return {"name": name, "type": BYTE_ARRAY, "converted": UTF8}


def i_col(name):
    return {"name": name, "type": INT64}


def f_col(name):
    return {"name": name, "type": DOUBLE}


def assert_error(res, code):
    assert res.returncode == code, (res.returncode, res.stderr.decode("utf-8", "replace"))
    assert res.stderr.strip() != b""


# --------------------------------------------------------------------------
# JSON Lines
# --------------------------------------------------------------------------


def test_jsonl_merged_with_csv_union_columns_sorted(tmp_path):
    a = write_text(tmp_path / "a.csv", "id,name\n3,c\n1,a\n")
    b = write_text(tmp_path / "b.jsonl", jsonl([{"id": 2, "score": 7}, {"id": 4, "name": "d"}]))
    header, rows = merge_stdout(["--key", "id", a, b])
    assert header == ["id", "name", "score"]
    assert rows == [["1", "a", ""], ["2", "", "7"], ["3", "c", ""], ["4", "d", ""]]


def test_jsonl_blank_and_whitespace_lines_ignored(tmp_path):
    b = write_text(tmp_path / "b.jsonl",
                   "\n" + jsonl([{"id": 2}, {"id": 1}], blank_between=True) + "\n\t\n")
    header, rows = merge_stdout(["--key", "id", b])
    assert header == ["id"]
    assert rows == [["1"], ["2"]]


def test_ndjson_extension_detected(tmp_path):
    b = write_text(tmp_path / "events.ndjson", jsonl([{"k": "b"}, {"k": "a"}]))
    header, rows = merge_stdout(["--key", "k", b])
    assert rows == [["a"], ["b"]]


def test_jsonl_null_and_missing_use_null_literal(tmp_path):
    b = write_text(tmp_path / "b.jsonl",
                   jsonl([{"id": 1, "x": None, "y": "v"}, {"id": 2, "x": "w"}]))
    header, rows = merge_stdout(["--key", "id", "--csv-null-literal", "NULL", b])
    assert header == ["id", "x", "y"]
    assert rows == [["1", "NULL", "v"], ["2", "w", "NULL"]]


def test_jsonl_keys_are_case_sensitive(tmp_path):
    b = write_text(tmp_path / "b.jsonl", jsonl([{"id": 1, "Name": "A", "name": "a"}]))
    header, rows = merge_stdout(["--key", "id", b])
    assert header == ["Name", "id", "name"]
    assert rows == [["A", "1", "a"]]


def test_jsonl_integer_numbers_sort_numerically(tmp_path):
    b = write_text(tmp_path / "b.jsonl",
                   jsonl([{"n": 10, "t": "a"}, {"n": 9, "t": "b"}, {"n": 100, "t": "c"}]))
    header, rows = merge_stdout(["--key", "n", b])
    assert col(header, rows, "n") == ["9", "10", "100"]
    assert col(header, rows, "t") == ["b", "a", "c"]


def test_jsonl_float_numbers_sort_numerically(tmp_path):
    b = write_text(tmp_path / "b.jsonl",
                   jsonl([{"v": 10.5, "t": "a"}, {"v": 9.25, "t": "b"}, {"v": -1.5, "t": "c"}]))
    header, rows = merge_stdout(["--key", "v", b])
    assert col(header, rows, "t") == ["c", "b", "a"]
    assert [float(x) for x in col(header, rows, "v")] == [-1.5, 9.25, 10.5]


def test_jsonl_nested_object_is_error_6(tmp_path):
    b = write_text(tmp_path / "b.jsonl", jsonl([{"id": 1, "info": {"a": 1}}]))
    assert_error(run(["--output", "-", "--key", "id", b]), 6)


def test_jsonl_array_value_is_error_6(tmp_path):
    b = write_text(tmp_path / "b.jsonl", jsonl([{"id": 1}, {"id": 2, "tags": [1, 2]}]))
    assert_error(run(["--output", "-", "--key", "id", b]), 6)


def test_jsonl_gz_auto_detected(tmp_path):
    b = write_gz(tmp_path / "events.jsonl.gz", jsonl([{"id": 2, "e": "y"}, {"id": 1, "e": "x"}]))
    header, rows = merge_stdout(["--key", "id", b])
    assert header == ["e", "id"]
    assert rows == [["x", "1"], ["y", "2"]]


def test_jsonl_with_schema_casts_and_fills(tmp_path):
    b = write_text(tmp_path / "b.jsonl", jsonl([
        {"id": "7", "f": 3, "extra": "zzz"},
        {"id": 2, "f": 1.5, "s": "hi"},
    ]))
    s = schema_file(tmp_path, [("id", "int"), ("s", "string"), ("f", "float")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, "--csv-null-literal", "NA", b])
    assert header == ["id", "s", "f"]
    assert [r[:2] for r in rows] == [["2", "hi"], ["7", "NA"]]
    assert [float(r[2]) for r in rows] == [1.5, 3.0]


def test_jsonl_bool_values_cast_to_bool(tmp_path):
    b = write_text(tmp_path / "b.jsonl", jsonl([
        {"id": 1, "b": True}, {"id": 2, "b": False}, {"id": 3, "b": "true"}, {"id": 4, "b": None},
    ]))
    s = schema_file(tmp_path, [("id", "int"), ("b", "bool")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, "--on-type-error", "fail", b])
    vals = col(header, rows, "b")
    assert vals[0] == vals[2] != ""
    assert vals[1] not in ("", vals[0])
    assert vals[3] == ""


def test_jsonl_cast_failure_fail_policy(tmp_path):
    b = write_text(tmp_path / "b.jsonl", jsonl([{"id": 1, "n": 5}, {"id": 2, "n": "oops"}]))
    s = schema_file(tmp_path, [("id", "int"), ("n", "int")])
    res = run(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", b])
    assert res.returncode != 0
    assert res.stderr.strip() != b""


def test_jsonl_cast_failure_coerce_and_keep(tmp_path):
    b = write_text(tmp_path / "b.jsonl", jsonl([{"id": 1, "n": 5}, {"id": 2, "n": "oops"}]))
    s = schema_file(tmp_path, [("id", "int"), ("n", "int")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, b])
    assert rows == [["1", "5"], ["2", ""]]
    header, rows = merge_stdout(["--key", "id", "--schema", s, "--on-type-error", "keep-string", b])
    assert rows == [["1", "5"], ["2", "oops"]]


# --------------------------------------------------------------------------
# TSV
# --------------------------------------------------------------------------


def test_tsv_basic_merge_with_csv(tmp_path):
    a = write_text(tmp_path / "a.tsv", "id\tnote\n3\thello, world\n1\tplain\n")
    b = write_text(tmp_path / "b.csv", "id,note\n2,x\n")
    res = run(["--output", "-", "--key", "id", a, b])
    assert res.returncode == 0, res.stderr.decode()
    raw = res.stdout.decode("utf-8")
    header, rows = parse(raw)
    assert header == ["id", "note"]
    assert rows == [["1", "plain"], ["2", "x"], ["3", "hello, world"]]
    assert '"hello, world"' in raw


def test_tsv_has_no_quoting(tmp_path):
    a = write_text(tmp_path / "a.tsv", 'id\tnote\n1\t"quoted"\n2\ta"b\n')
    res = run(["--output", "-", "--key", "id", a])
    assert res.returncode == 0, res.stderr.decode()
    header, rows = parse(res.stdout.decode("utf-8"))
    assert rows == [["1", '"quoted"'], ["2", 'a"b']]


def test_tsv_empty_cell_is_null(tmp_path):
    a = write_text(tmp_path / "a.tsv", "id\tnote\n1\t\n2\tx\n")
    header, rows = merge_stdout(["--key", "id", "--csv-null-literal", "NULL", a])
    assert rows == [["1", "NULL"], ["2", "x"]]


def test_tsv_forced_input_format_on_other_extension(tmp_path):
    a = write_text(tmp_path / "a.txt", "id\tv\n2\tb\n1\ta\n")
    header, rows = merge_stdout(["--key", "id", "--input-format", "tsv", a])
    assert header == ["id", "v"]
    assert rows == [["1", "a"], ["2", "b"]]


def test_tsv_gz_forced_format_and_compression_desc(tmp_path):
    a = write_gz(tmp_path / "a.tsv.gz", "created_at\tid\n2024-01-01\t1\n2024-01-02\t2\n")
    b = write_gz(tmp_path / "b.tsv.gz", "created_at\tid\n2024-01-01\t3\n")
    s = schema_file(tmp_path, [("id", "int"), ("created_at", "date")])
    header, rows = merge_stdout(["--key", "created_at,id", "--desc", "--schema", s,
                                 "--input-format", "tsv", "--compression", "gzip", a, b])
    assert header == ["id", "created_at"]
    assert rows == [["2", "2024-01-02"], ["3", "2024-01-01"], ["1", "2024-01-01"]]


def test_tsv_extra_tab_in_row_is_error_5(tmp_path):
    a = write_text(tmp_path / "a.tsv", "id\tnote\n1\tfoo\tbar\n")
    assert_error(run(["--output", "-", "--key", "id", a]), 5)


# --------------------------------------------------------------------------
# Format / compression detection
# --------------------------------------------------------------------------


def test_csv_gz_auto_detected(tmp_path):
    a = write_gz(tmp_path / "a.csv.gz", "id,name\n2,b\n1,a\n")
    header, rows = merge_stdout(["--key", "id", a])
    assert rows == [["1", "a"], ["2", "b"]]


def test_forced_csv_format_on_unknown_extension(tmp_path):
    a = write_text(tmp_path / "a.dat", "id,name\n2,b\n1,a\n")
    header, rows = merge_stdout(["--key", "id", "--input-format", "csv", a])
    assert rows == [["1", "a"], ["2", "b"]]


def test_forced_jsonl_format_on_unknown_extension(tmp_path):
    a = write_text(tmp_path / "a.log", jsonl([{"id": 2}, {"id": 1}]))
    header, rows = merge_stdout(["--key", "id", "--input-format", "jsonl", a])
    assert rows == [["1"], ["2"]]


def test_unknown_extension_not_parquet_is_error_2(tmp_path):
    a = write_text(tmp_path / "a.dat", "id,name\n1,a\n")
    assert_error(run(["--output", "-", "--key", "id", a]), 2)


def test_forced_gzip_on_plain_file_is_error_5(tmp_path):
    a = write_text(tmp_path / "a.csv", "id,name\n1,a\n")
    assert_error(run(["--output", "-", "--key", "id", "--compression", "gzip", a]), 5)


def test_compression_none_reads_plain_file(tmp_path):
    a = write_text(tmp_path / "a.csv", "id,name\n2,b\n1,a\n")
    header, rows = merge_stdout(["--key", "id", "--compression", "none", a])
    assert rows == [["1", "a"], ["2", "b"]]


def test_parquet_detected_by_magic_bytes_on_ambiguous_extension(tmp_path):
    p = write_parquet(tmp_path / "data.bin", [i_col("id"), s_col("name")],
                      [[{"id": 2, "name": "b"}, {"id": 1, "name": "a"}]])
    header, rows = merge_stdout(["--key", "id", p])
    assert header == ["id", "name"]
    assert rows == [["1", "a"], ["2", "b"]]


# --------------------------------------------------------------------------
# Parquet
# --------------------------------------------------------------------------


def test_parquet_basic_typed_values(tmp_path):
    p = write_parquet(
        tmp_path / "m.parquet",
        [i_col("id"), s_col("name"), f_col("score"), {"name": "ok", "type": BOOLEAN}],
        [[
            {"id": 10, "name": "ten", "score": 2.5, "ok": True},
            {"id": 9, "name": "nine", "score": None, "ok": False},
            {"id": 100, "name": None, "score": 1.0, "ok": None},
        ]],
    )
    header, rows = merge_stdout(["--key", "id", "--csv-null-literal", "NULL", p])
    assert header == ["id", "name", "ok", "score"]
    assert col(header, rows, "id") == ["9", "10", "100"]
    assert col(header, rows, "name") == ["nine", "ten", "NULL"]
    oks = col(header, rows, "ok")
    assert oks[2] == "NULL" and oks[0] != oks[1] and "NULL" not in oks[:2]
    scores = col(header, rows, "score")
    assert scores[0] == "NULL"
    assert [float(x) for x in scores[1:]] == [2.5, 1.0]


def test_parquet_multiple_row_groups_low_memory(tmp_path):
    groups = []
    expected = []
    n = 0
    for g in range(4):
        rows = []
        for i in range(5000):
            k = (n * 7919) % 1000
            rows.append({"k": k, "seq": n, "pad": "p" * 40})
            expected.append((k, n))
            n += 1
        groups.append(rows)
    p = write_parquet(tmp_path / "big.parquet", [i_col("k"), i_col("seq"), s_col("pad")], groups)
    spill = tmp_path / "spill"
    spill.mkdir()
    out = tmp_path / "out.csv"
    res = run(["--output", out, "--key", "k", "--memory-limit-mb", "64",
               "--parquet-row-group-bytes", "65536", "--temp-dir", spill, p], timeout=55)
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    expected.sort(key=lambda t: t[0])
    header, rows = parse(out.read_text(encoding="utf-8"))
    assert header == ["k", "pad", "seq"]
    assert [(int(r[0]), int(r[2])) for r in rows] == expected
    assert list(spill.iterdir()) == []


def test_parquet_nested_schema_is_error_6(tmp_path):
    p = write_parquet(
        tmp_path / "n.parquet",
        [i_col("id"), {"name": "info", "children": [i_col("x")]}],
        [[{"id": 1, "info": {"x": 5}}]],
    )
    assert_error(run(["--output", "-", "--key", "id", p]), 6)


def test_parquet_timestamp_column_sorted_with_csv(tmp_path):
    # 2024-07-01T12:00:00Z and 2024-07-01T12:30:00Z in epoch milliseconds
    t1200 = 1719835200000
    p = write_parquet(
        tmp_path / "t.parquet",
        [{"name": "ts", "type": INT64, "converted": TIMESTAMP_MILLIS}, s_col("tag")],
        [[{"ts": t1200 + 30 * 60 * 1000, "tag": "p1"}, {"ts": t1200, "tag": "p2"}]],
    )
    s = schema_file(tmp_path, [("ts", "timestamp"), ("tag", "string")])
    a = write_text(tmp_path / "a.csv", "ts,tag\n2024-07-01T14:15:00+02:00,c1\n")
    header, rows = merge_stdout(["--key", "ts", "--schema", s, p, a])
    assert rows == [
        ["2024-07-01T12:00:00Z", "p2"],
        ["2024-07-01T12:15:00Z", "c1"],
        ["2024-07-01T12:30:00Z", "p1"],
    ]


# --------------------------------------------------------------------------
# Mixed sources: sorting, stability, keys
# --------------------------------------------------------------------------


def test_mixed_csv_jsonl_parquet_composite_key(tmp_path):
    a = write_text(tmp_path / "users.csv", "ts,id,src\n2024-01-02,2,csv\n2024-01-01,5,csv\n")
    b = write_gz(tmp_path / "events.jsonl.gz", jsonl([
        {"ts": "2024-01-01", "id": 3, "src": "jsonl"},
        {"ts": "2024-01-02", "id": 1, "src": "jsonl"},
    ]))
    p = write_parquet(tmp_path / "metrics.parquet", [s_col("ts"), i_col("id"), s_col("src")],
                      [[{"ts": "2024-01-01", "id": 4, "src": "parquet"}]])
    header, rows = merge_stdout(["--key", "ts,id", "--schema-strategy", "consensus", a, b, p])
    assert header == ["id", "src", "ts"]
    assert rows == [
        ["3", "jsonl", "2024-01-01"],
        ["4", "parquet", "2024-01-01"],
        ["5", "csv", "2024-01-01"],
        ["1", "jsonl", "2024-01-02"],
        ["2", "csv", "2024-01-02"],
    ]


def test_stable_sort_across_mixed_sources(tmp_path):
    a = write_text(tmp_path / "a.csv", "k,tag\n1,a1\n2,a2\n1,a3\n")
    b = write_text(tmp_path / "b.jsonl", jsonl([{"k": 1, "tag": "b1"}, {"k": 2, "tag": "b2"}]))
    p = write_parquet(tmp_path / "c.parquet", [i_col("k"), s_col("tag")],
                      [[{"k": 2, "tag": "c1"}], [{"k": 1, "tag": "c2"}]])
    header, rows = merge_stdout(["--key", "k", a, b, p])
    assert col(header, rows, "tag") == ["a1", "a3", "b1", "c2", "a2", "b2", "c1"]
    header, rows = merge_stdout(["--key", "k", "--desc", a, b, p])
    assert col(header, rows, "tag") == ["a2", "b2", "c1", "a1", "a3", "b1", "c2"]


def test_no_deduplication_across_sources(tmp_path):
    a = write_text(tmp_path / "a.csv", "id,v\n1,x\n")
    b = write_text(tmp_path / "b.jsonl", jsonl([{"id": 1, "v": "x"}]))
    p = write_parquet(tmp_path / "c.parquet", [i_col("id"), s_col("v")], [[{"id": 1, "v": "x"}]])
    header, rows = merge_stdout(["--key", "id", a, b, p])
    assert rows == [["1", "x"]] * 3


def test_key_missing_from_schema_is_error_3(tmp_path):
    a = write_text(tmp_path / "a.csv", "id,name\n1,a\n")
    b = write_text(tmp_path / "b.jsonl", jsonl([{"id": 2, "name": "b"}]))
    assert_error(run(["--output", "-", "--key", "nope", a, b]), 3)
    s = schema_file(tmp_path, [("name", "string")])
    assert_error(run(["--output", "-", "--key", "id", "--schema", s, a, b]), 3)


def test_schema_with_parquet_extra_columns_ignored(tmp_path):
    p = write_parquet(tmp_path / "c.parquet", [i_col("id"), s_col("drop_me"), s_col("v")],
                      [[{"id": 2, "drop_me": "z", "v": "b"}, {"id": 1, "drop_me": "z", "v": None}]])
    s = schema_file(tmp_path, [("v", "string"), ("id", "int"), ("missing", "int")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, "--csv-null-literal", "-", p])
    assert header == ["v", "id", "missing"]
    assert rows == [["-", "1", "-"], ["b", "2", "-"]]


# --------------------------------------------------------------------------
# Schema strategies
# --------------------------------------------------------------------------


def test_schema_strategy_union_int_and_float_becomes_float(tmp_path):
    a = write_text(tmp_path / "a.jsonl", jsonl([{"v": 3, "t": "a"}, {"v": 1, "t": "b"}]))
    b = write_text(tmp_path / "b.jsonl", jsonl([{"v": 2.5, "t": "c"}]))
    header, rows = merge_stdout(["--key", "v", "--schema-strategy", "union", a, b])
    assert col(header, rows, "t") == ["b", "c", "a"]
    assert [float(x) for x in col(header, rows, "v")] == [1.0, 2.5, 3.0]


def test_schema_strategy_consensus_majority_type_wins(tmp_path):
    a = write_text(tmp_path / "a.csv", "v,t\n10,a\n9,b\n")
    b = write_text(tmp_path / "b.jsonl", jsonl([{"v": 100, "t": "c"}]))
    c = write_text(tmp_path / "c.csv", "v,t\nx,d\n")
    header, rows = merge_stdout(["--key", "v", "--schema-strategy", "consensus", a, b, c])
    # int is the majority type: "x" fails to cast and is coerced to null (sorted first).
    assert col(header, rows, "t") == ["d", "b", "a", "c"]
    assert col(header, rows, "v") == ["", "9", "10", "100"]


def test_schema_strategy_authoritative_prefers_typed_source(tmp_path):
    p = write_parquet(tmp_path / "a.parquet", [i_col("v"), s_col("t")],
                      [[{"v": 20, "t": "a"}, {"v": 5, "t": "b"}]])
    c = write_text(tmp_path / "c.csv", "v,t\n3,c\n2.5,d\n")
    for extra in ([], ["--schema-strategy", "authoritative"]):
        header, rows = merge_stdout(["--key", "v", *extra, p, c])
        # Parquet's int64 wins over the CSV-inferred float; "2.5" cannot be an int.
        assert col(header, rows, "t") == ["d", "c", "b", "a"]
        assert col(header, rows, "v") == ["", "3", "5", "20"]


# --------------------------------------------------------------------------
# Output atomicity
# --------------------------------------------------------------------------


def test_failed_run_leaves_existing_output_untouched(tmp_path):
    out = write_text(tmp_path / "out.csv", "previous\n")
    b = write_text(tmp_path / "b.jsonl", jsonl([{"id": 1}, {"id": 2, "x": {"y": 1}}]))
    res = run(["--output", out, "--key", "id", b])
    assert res.returncode == 6
    assert out.read_text(encoding="utf-8") == "previous\n"


def test_output_file_written_for_mixed_inputs(tmp_path):
    a = write_text(tmp_path / "a.tsv", "id\tv\n2\tb\n")
    b = write_text(tmp_path / "b.jsonl", jsonl([{"id": 1, "v": "a"}]))
    out = tmp_path / "merged.csv"
    res = run(["--output", out, "--key", "id", a, b])
    assert res.returncode == 0, res.stderr.decode()
    assert res.stdout == b""
    assert out.read_text(encoding="utf-8") == "id,v\n1,a\n2,b\n"
