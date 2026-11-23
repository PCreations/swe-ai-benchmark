"""Checkpoint 2: heterogeneous inputs (CSV, TSV, JSONL, Parquet), gzip, schema reconciliation.

Parquet fixtures live in data/ and are produced by data/gen_parquet_fixtures.py.
"""
import gzip
import json
import os
import shutil
from pathlib import Path

import pytest

from conftest import parse

DATA = Path(__file__).resolve().parent / "data"


def fixture(runner, name, dest=None):
    target = runner.tmp / (dest or name)
    shutil.copyfile(DATA / name, target)
    return str(target)


def write_gz(runner, name, text):
    p = runner.tmp / name
    with open(p, "wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as g:
            g.write(text.encode("utf-8"))
    return str(p)


def jsonl(*objs):
    return "".join(json.dumps(o) + "\n" for o in objs)


def schema_file(runner, cols):
    return runner.write("schema.json", json.dumps(
        {"columns": [{"name": n, "type": t} for n, t in cols]}))


# ---------------------------------------------------------------- JSONL

def test_jsonl_basic_typed_values(runner):
    a = runner.write("a.jsonl", jsonl(
        {"id": 2, "name": "b", "ok": True},
        {"id": 1, "name": "a", "ok": False},
    ))
    r = runner.run_ok("--output", "-", "--key", "id", a)
    assert parse(r.stdout) == [["id", "name", "ok"], ["1", "a", "false"], ["2", "b", "true"]]


def test_ndjson_extension_detected(runner):
    a = runner.write("a.ndjson", jsonl({"id": 10}, {"id": 9}))
    r = runner.run_ok("--output", "-", "--key", "id", a)
    assert parse(r.stdout) == [["id"], ["9"], ["10"]]


def test_jsonl_null_and_missing_keys_emit_null_literal(runner):
    a = runner.write("a.jsonl", jsonl(
        {"id": 1, "x": None},
        {"id": 2, "y": "yy"},
    ))
    r = runner.run_ok("--output", "-", "--key", "id", "--csv-null-literal", "NA", a)
    assert parse(r.stdout) == [["id", "x", "y"], ["1", "NA", "NA"], ["2", "NA", "yy"]]


def test_jsonl_blank_lines_ignored(runner):
    a = runner.write("a.jsonl", '{"id": 2}\n\n   \n{"id": 1}\n\n')
    r = runner.run_ok("--output", "-", "--key", "id", a)
    assert parse(r.stdout) == [["id"], ["1"], ["2"]]


def test_jsonl_keys_case_sensitive(runner):
    a = runner.write("a.jsonl", jsonl({"id": 1, "Name": "A", "name": "a"}))
    r = runner.run_ok("--output", "-", "--key", "id", a)
    assert parse(r.stdout) == [["Name", "id", "name"], ["A", "1", "a"]]


def test_jsonl_integer_numbers_sort_numerically(runner):
    a = runner.write("a.jsonl", jsonl({"id": 100}, {"id": 9}, {"id": 10}))
    r = runner.run_ok("--output", "-", "--key", "id", a)
    assert [row[0] for row in parse(r.stdout)[1:]] == ["9", "10", "100"]


@pytest.mark.parametrize("nested", [[1, 2], {"a": 1}, []])
def test_jsonl_nested_value_is_error_6(runner, nested):
    a = runner.write("a.jsonl", jsonl({"id": 1, "v": "ok"}, {"id": 2, "v": nested}))
    r = runner.run("--output", str(runner.tmp / "out.csv"), "--key", "id", a)
    assert r.returncode == 6, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert r.stderr.strip() != ""
    assert not (runner.tmp / "out.csv").exists()


def test_jsonl_with_schema_casts_values(runner):
    s = schema_file(runner, [("id", "int"), ("label", "string"), ("d", "date")])
    a = runner.write("a.jsonl", jsonl(
        {"id": "10", "label": 5, "d": "2024-02-01", "extra": 1},
        {"id": 9, "label": "nine"},
    ))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [
        ["id", "label", "d"],
        ["9", "nine", ""],
        ["10", "5", "2024-02-01"],
    ]


def test_jsonl_type_error_keep_string(runner):
    s = schema_file(runner, [("id", "int"), ("n", "int")])
    a = runner.write("a.jsonl", jsonl({"id": 1, "n": "oops"}, {"id": 2, "n": 7}))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "keep-string", a)
    assert parse(r.stdout) == [["id", "n"], ["1", "oops"], ["2", "7"]]


def test_jsonl_type_error_coerce_null(runner):
    s = schema_file(runner, [("id", "int"), ("n", "int")])
    a = runner.write("a.jsonl", jsonl({"id": 1, "n": "oops"}, {"id": 2, "n": 7}))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [["id", "n"], ["1", ""], ["2", "7"]]


def test_jsonl_type_error_fail(runner):
    s = schema_file(runner, [("id", "int"), ("n", "int")])
    a = runner.write("a.jsonl", jsonl({"id": 1, "n": "oops"}))
    r = runner.run("--output", "-", "--key", "id", "--schema", s,
                   "--on-type-error", "fail", a)
    assert r.returncode != 0
    assert r.stderr.strip() != ""


def test_jsonl_invalid_json_line_is_error(runner):
    a = runner.write("a.jsonl", '{"id": 1}\n{not json\n')
    r = runner.run("--output", "-", "--key", "id", a)
    assert r.returncode != 0
    assert r.stderr.strip() != ""


# ---------------------------------------------------------------- TSV

def test_tsv_basic(runner):
    a = runner.write("a.tsv", "id\tname\n2\tb\n1\ta, x\n")
    r = runner.run_ok("--output", "-", "--key", "id", a)
    assert r.stdout == 'id,name\n1,"a, x"\n2,b\n'


def test_tsv_has_no_quoting(runner):
    # id 5 (not 1): a lone "1" would be inferred as bool per the inference priority
    a = runner.write("a.tsv", 'id\ttxt\n5\t"quoted"\n')
    r = runner.run_ok("--output", "-", "--key", "id", a)
    assert parse(r.stdout) == [["id", "txt"], ["5", '"quoted"']]


def test_tsv_empty_cell_is_null(runner):
    a = runner.write("a.tsv", "id\tv\n1\t\n2\tz\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--csv-null-literal", "NULL", a)
    assert parse(r.stdout) == [["id", "v"], ["1", "NULL"], ["2", "z"]]


def test_tsv_extra_tab_in_row_is_error_5(runner):
    a = runner.write("a.tsv", "id\tv\n1\ta\tb\n")
    r = runner.run("--output", "-", "--key", "id", a)
    assert r.returncode == 5, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert r.stderr.strip() != ""


# ---------------------------------------------------------------- Parquet

def test_parquet_typed_values(runner):
    p = fixture(runner, "users.parquet")
    r = runner.run_ok("--output", "-", "--key", "id", p)
    assert parse(r.stdout) == [
        ["active", "d", "id", "name", "score"],
        ["false", "2024-01-01", "1", "a", "-2.25"],
        ["true", "2024-01-03", "3", "c", "1.5"],
    ]


def test_parquet_nulls_emit_null_literal(runner):
    p = fixture(runner, "nulls.parquet")
    r = runner.run_ok("--output", "-", "--key", "id", "--csv-null-literal", "NULL", p)
    assert parse(r.stdout) == [["id", "v"], ["1", "x"], ["2", "NULL"]]


def test_parquet_timestamp_rendered_utc(runner):
    p = fixture(runner, "ts.parquet")
    r = runner.run_ok("--output", "-", "--key", "ts", p)
    assert parse(r.stdout) == [
        ["id", "ts"],
        ["1", "2024-07-01T09:30:00Z"],
        ["2", "2024-07-01T12:00:00Z"],
    ]


@pytest.mark.parametrize("name", ["nested_list.parquet", "nested_struct.parquet"])
def test_parquet_nested_is_error_6(runner, name):
    p = fixture(runner, name)
    r = runner.run("--output", "-", "--key", "id", p)
    assert r.returncode == 6, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert r.stderr.strip() != ""


def test_parquet_detected_by_magic_bytes_with_ambiguous_extension(runner):
    p = fixture(runner, "users_magic.dat")
    r = runner.run_ok("--output", "-", "--key", "id", p)
    rows = parse(r.stdout)
    assert rows[0] == ["active", "d", "id", "name", "score"]
    assert [row[2] for row in rows[1:]] == ["1", "3"]


def test_parquet_many_row_groups_low_memory(runner, tmp_path):
    p = fixture(runner, "big.parquet")
    work = tmp_path / "work"
    work.mkdir()
    out = tmp_path / "out.csv"
    runner.run_ok("--output", str(out), "--key", "id", "--memory-limit-mb", "64",
                  "--parquet-row-group-bytes", "4096", "--temp-dir", str(work), p)
    with open(out, encoding="utf-8") as f:
        assert f.readline() == "id,seq\n"
        n = 0
        for i, line in enumerate(f):
            assert int(line.split(",")[0]) == i
            n += 1
    assert n == 30000
    assert os.listdir(work) == []


# ---------------------------------------------------------------- detection / gzip

def test_gzip_csv_and_jsonl_auto_detected(runner):
    a = write_gz(runner, "a.csv.gz", "id,v\n3,c\n1,a\n")
    b = write_gz(runner, "b.jsonl.gz", jsonl({"id": 2, "v": "b"}))
    r = runner.run_ok("--output", "-", "--key", "id", a, b)
    assert parse(r.stdout) == [["id", "v"], ["1", "a"], ["2", "b"], ["3", "c"]]


def test_gzip_tsv_auto_detected(runner):
    a = write_gz(runner, "a.tsv.gz", "id\tv\n2\tb\n1\ta\n")
    r = runner.run_ok("--output", "-", "--key", "id", a)
    assert parse(r.stdout) == [["id", "v"], ["1", "a"], ["2", "b"]]


def test_forced_tsv_and_gzip_desc(runner):
    s = schema_file(runner, [("created_at", "date"), ("id", "int"), ("v", "string")])
    a = write_gz(runner, "a.tsv.gz", "id\tcreated_at\tv\n1\t2024-01-01\tx\n2\t2024-01-02\ty\n")
    b = write_gz(runner, "b.tsv.gz", "v\tid\tcreated_at\nz\t3\t2024-01-01\n")
    r = runner.run_ok("--output", "-", "--key", "created_at,id", "--desc", "--schema", s,
                      "--input-format", "tsv", "--compression", "gzip", a, b)
    assert parse(r.stdout) == [
        ["created_at", "id", "v"],
        ["2024-01-02", "2", "y"],
        ["2024-01-01", "3", "z"],
        ["2024-01-01", "1", "x"],
    ]


def test_forced_gzip_on_file_without_gz_suffix(runner):
    a = write_gz(runner, "a.csv", "id\n2\n1\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--compression", "gzip", a)
    assert parse(r.stdout) == [["id"], ["1"], ["2"]]


def test_compression_none_reads_plain_file_with_gz_suffix(runner):
    a = runner.write("a.csv.gz", "id\n2\n1\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--compression", "none", a)
    assert parse(r.stdout) == [["id"], ["1"], ["2"]]


def test_forced_gzip_on_plain_file_is_error_5(runner):
    a = runner.write("a.csv", "id\n2\n1\n")
    r = runner.run("--output", "-", "--key", "id", "--compression", "gzip", a)
    assert r.returncode == 5, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert r.stderr.strip() != ""


def test_gz_suffix_with_plain_content_is_error_5(runner):
    a = runner.write("a.csv.gz", "id\n2\n1\n")
    r = runner.run("--output", "-", "--key", "id", a)
    assert r.returncode == 5, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert r.stderr.strip() != ""


def test_ambiguous_extension_non_parquet_is_error_2(runner):
    a = runner.write("a.txt", "id\n1\n")
    r = runner.run("--output", "-", "--key", "id", a)
    assert r.returncode == 2, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert r.stderr.strip() != ""


def test_input_format_override_for_unknown_extension(runner):
    a = runner.write("a.txt", "id,v\n2,b\n1,a\n")
    b = runner.write("b.log", jsonl({"id": 3, "v": "c"}))
    r1 = runner.run_ok("--output", "-", "--key", "id", "--input-format", "csv", a)
    assert parse(r1.stdout) == [["id", "v"], ["1", "a"], ["2", "b"]]
    r2 = runner.run_ok("--output", "-", "--key", "id", "--input-format", "jsonl", b)
    assert parse(r2.stdout) == [["id", "v"], ["3", "c"]]


def test_invalid_input_format_choice_rejected(runner):
    a = runner.write("a.csv", "id\n1\n")
    r = runner.run("--output", "-", "--key", "id", "--input-format", "xml", a)
    assert r.returncode != 0


# ---------------------------------------------------------------- mixed sources

def test_mixed_csv_jsonl_parquet_union_columns_and_numeric_sort(runner):
    a = runner.write("a.csv", "id,name\n10,j\n9,i\n")
    b = runner.write("b.jsonl", jsonl({"id": 2, "name": "b", "extra": "e"}))
    p = fixture(runner, "users.parquet")
    r = runner.run_ok("--output", "-", "--key", "id", a, b, p)
    rows = parse(r.stdout)
    assert rows[0] == ["active", "d", "extra", "id", "name", "score"]
    assert rows[1:] == [
        ["false", "2024-01-01", "", "1", "a", "-2.25"],
        ["", "", "e", "2", "b", ""],
        ["true", "2024-01-03", "", "3", "c", "1.5"],
        ["", "", "", "9", "i", ""],
        ["", "", "", "10", "j", ""],
    ]


def test_mixed_sources_stable_for_equal_keys(runner):
    a = runner.write("a.csv", "k,v\n1,c1\n2,c2\n1,c3\n")
    b = runner.write("b.jsonl", jsonl({"k": 1, "v": "j1"}, {"k": 2, "v": "j2"}))
    c = runner.write("c.tsv", "k\tv\n1\tt1\n")
    r = runner.run_ok("--output", "-", "--key", "k", a, b, c)
    assert [row[1] for row in parse(r.stdout)[1:]] == ["c1", "c3", "j1", "t1", "c2", "j2"]
    r = runner.run_ok("--output", "-", "--key", "k", "--desc", c, b, a)
    assert [row[1] for row in parse(r.stdout)[1:]] == ["j2", "c2", "t1", "j1", "c1", "c3"]


def test_mixed_composite_key(runner):
    a = runner.write("a.csv", "ts,id,v\n2024-01-02,2,a\n2024-01-01,5,b\n")
    b = runner.write("b.jsonl", jsonl({"ts": "2024-01-01", "id": 3, "v": "c"},
                                      {"ts": "2024-01-02", "id": 1, "v": "d"}))
    s = schema_file(runner, [("ts", "date"), ("id", "int"), ("v", "string")])
    r = runner.run_ok("--output", "-", "--key", "ts,id", "--schema", s, a, b)
    assert [row[2] for row in parse(r.stdout)[1:]] == ["c", "b", "d", "a"]


def test_key_missing_from_resolved_schema_is_error_3(runner):
    a = runner.write("a.jsonl", jsonl({"id": 1}))
    r = runner.run("--output", "-", "--key", "nope", a)
    assert r.returncode == 3, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert r.stderr.strip() != ""


def test_key_missing_from_provided_schema_is_error_3(runner):
    s = schema_file(runner, [("id", "int")])
    a = runner.write("a.csv", "id,other\n1,x\n")
    r = runner.run("--output", "-", "--key", "other", "--schema", s, a)
    assert r.returncode == 3, f"stdout:{r.stdout}\nstderr:{r.stderr}"


def test_provided_schema_with_mixed_sources(runner):
    s = schema_file(runner, [("score", "float"), ("id", "int"), ("name", "string")])
    a = runner.write("a.tsv", "id\tname\tzzz\n2\tb\tignored\n")
    p = fixture(runner, "users.parquet")
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--csv-null-literal", "-", a, p)
    assert parse(r.stdout) == [
        ["score", "id", "name"],
        ["-2.25", "1", "a"],
        ["-", "2", "b"],
        ["1.5", "3", "c"],
    ]


# ---------------------------------------------------------------- schema strategies

def test_authoritative_prefers_typed_parquet_string_over_csv_int(runner):
    # CSV 'code' looks like int, but Parquet declares it as string.
    a = runner.write("a.csv", "code,src\n9,csv\n")
    p = fixture(runner, "codes.parquet")
    r = runner.run_ok("--output", "-", "--key", "code",
                      "--schema-strategy", "authoritative", a, p)
    # string column: leading zero preserved and lexicographic order
    assert parse(r.stdout) == [["code", "src"], ["007", "pq1"], ["10", "pq2"], ["9", "csv"]]


def test_default_strategy_is_authoritative(runner):
    a = runner.write("a.csv", "code,src\n9,csv\n")
    p = fixture(runner, "codes.parquet")
    r = runner.run_ok("--output", "-", "--key", "code", a, p)
    assert parse(r.stdout) == [["code", "src"], ["007", "pq1"], ["10", "pq2"], ["9", "csv"]]


def test_consensus_picks_majority_type(runner):
    a = runner.write("a.csv", "v,tag\n10,a\n")
    b = runner.write("b.jsonl", jsonl({"v": 9, "tag": "b"}))
    c = runner.write("c.jsonl", jsonl({"v": "x", "tag": "c"}))
    r = runner.run_ok("--output", "-", "--key", "v", "--schema-strategy", "consensus", a, b, c)
    # int wins 2 vs 1: 'x' cannot cast -> null (sorts first), then numeric order
    assert parse(r.stdout) == [["tag", "v"], ["c", ""], ["b", "9"], ["a", "10"]]


def test_union_falls_back_to_string_for_int_and_text(runner):
    a = runner.write("a.csv", "v,tag\n10,a\n")
    b = runner.write("b.jsonl", jsonl({"v": 9, "tag": "b"}))
    c = runner.write("c.jsonl", jsonl({"v": "x", "tag": "c"}))
    r = runner.run_ok("--output", "-", "--key", "v", "--schema-strategy", "union", a, b, c)
    assert parse(r.stdout) == [["tag", "v"], ["a", "10"], ["b", "9"], ["c", "x"]]


def test_union_widens_int_and_float_to_float(runner):
    a = runner.write("a.jsonl", jsonl({"v": 10, "tag": "a"}))
    b = runner.write("b.jsonl", jsonl({"v": 2.5, "tag": "b"}))
    r = runner.run_ok("--output", "-", "--key", "v", "--schema-strategy", "union", a, b)
    rows = parse(r.stdout)
    assert rows[0] == ["tag", "v"]
    assert [row[0] for row in rows[1:]] == ["b", "a"]
    assert rows[1][1] == "2.5"
    assert float(rows[2][1]) == 10.0


def test_invalid_schema_strategy_rejected(runner):
    a = runner.write("a.csv", "id\n1\n")
    r = runner.run("--output", "-", "--key", "id", "--schema-strategy", "magic", a)
    assert r.returncode != 0


# ---------------------------------------------------------------- scale

def test_large_gzip_jsonl_low_memory(runner, tmp_path):
    n = 40000
    lines = "".join(
        json.dumps({"id": (i * 7919) % n, "p": "x" * 20}) + "\n" for i in range(n))
    a = write_gz(runner, "big.jsonl.gz", lines)
    work = tmp_path / "work"
    work.mkdir()
    out = tmp_path / "out.csv"
    runner.run_ok("--output", str(out), "--key", "id", "--memory-limit-mb", "64",
                  "--temp-dir", str(work), a)
    with open(out, encoding="utf-8") as f:
        assert f.readline() == "id,p\n"
        count = 0
        for i, line in enumerate(f):
            assert line == f"{i},{'x' * 20}\n"
            count += 1
    assert count == n
    assert os.listdir(work) == []
