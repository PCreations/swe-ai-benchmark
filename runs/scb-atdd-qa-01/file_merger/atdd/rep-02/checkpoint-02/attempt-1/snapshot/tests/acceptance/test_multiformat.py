"""Acceptance tests for checkpoint 2: heterogeneous inputs (CSV/TSV/JSONL/Parquet)."""

import gzip
import json
from pathlib import Path

import pytest

DATA = Path(__file__).resolve().parent / "data"


def ok(res):
    assert res.returncode == 0, f"exit={res.returncode}\nstderr:\n{res.stderr}"
    return res


def err(res, code):
    assert res.returncode == code, (
        f"expected exit {code}, got {res.returncode}\nstderr:\n{res.stderr}")
    assert res.stderr.strip() != ""
    return res


def data(name):
    return str(DATA / name)


@pytest.fixture
def write_gz(tmp_path):
    def _w(name, content):
        p = tmp_path / name
        p.write_bytes(gzip.compress(content.encode("utf-8"), mtime=0))
        return str(p)
    return _w


def jsonl(*objs):
    return "".join(json.dumps(o) + "\n" for o in objs)


# ------------------------------------------------------------------ TSV


def test_tsv_basic_merge_with_csv(run, write_file):
    a = write_file("a.tsv", "id\tname\n3\tcarol\n1\talice\n")
    b = write_file("b.csv", "id,city\n2,paris\n")
    res = ok(run(["--key", "id"], [a, b]))
    assert res.rows == [
        ["city", "id", "name"],
        ["", "1", "alice"],
        ["paris", "2", ""],
        ["", "3", "carol"],
    ]


def test_tsv_has_no_quoting(run, write_file):
    a = write_file("a.tsv", 'id\tv\n1\t"quoted"\n2\ta,b\n')
    res = ok(run(["--key", "id"], [a]))
    assert res.text == 'id,v\n1,"""quoted"""\n2,"a,b"\n'


def test_tsv_extra_tab_in_row_is_error_5(run, write_file):
    a = write_file("a.tsv", "id\tv\n1\tx\ty\n")
    err(run(["--key", "id"], [a]), 5)


def test_forced_tsv_format_on_unknown_extension(run, write_file):
    a = write_file("a.txt", "id\tv\n2\tb\n1\ta\n")
    res = ok(run(["--key", "id", "--input-format", "tsv"], [a]))
    assert res.text == "id,v\n1,a\n2,b\n"


# ---------------------------------------------------------------- JSONL


def test_jsonl_basic_typed_values(run, write_file):
    a = write_file("a.jsonl", jsonl(
        {"id": 2, "name": "bob", "ok": True},
        {"id": 10, "name": "carl", "ok": False},
        {"id": 1, "name": "al", "ok": None},
    ))
    res = ok(run(["--key", "id"], [a]))
    assert res.rows == [
        ["id", "name", "ok"],
        ["1", "al", ""],
        ["2", "bob", "true"],
        ["10", "carl", "false"],
    ]


def test_ndjson_extension_and_blank_lines_ignored(run, write_file):
    a = write_file("a.ndjson", '{"id": 2}\n\n   \n{"id": 1}\n')
    res = ok(run(["--key", "id"], [a]))
    assert res.text == "id\n1\n2\n"


def test_jsonl_missing_keys_and_null_use_null_literal(run, write_file):
    a = write_file("a.jsonl", jsonl({"id": 1, "x": "a"}, {"id": 2, "x": None}, {"id": 3}))
    res = ok(run(["--key", "id", "--csv-null-literal", "NULL"], [a]))
    assert res.text == "id,x\n1,a\n2,NULL\n3,NULL\n"


def test_jsonl_keys_are_case_sensitive(run, write_file):
    a = write_file("a.jsonl", jsonl({"id": 1, "Name": "A", "name": "b"}))
    res = ok(run(["--key", "id"], [a]))
    assert res.rows == [["Name", "id", "name"], ["A", "1", "b"]]


def test_jsonl_numbers_int_vs_float(run, write_file):
    a = write_file("a.jsonl", jsonl({"n": 10}, {"n": 2.5}, {"n": -3}))
    res = ok(run(["--key", "n"], [a]))
    vals = [r[0] for r in res.rows[1:]]
    assert [float(v) for v in vals] == [-3.0, 2.5, 10.0]


def test_jsonl_int_column_sorts_numerically(run, write_file):
    a = write_file("a.jsonl", jsonl({"n": 100}, {"n": 9}, {"n": 20}))
    res = ok(run(["--key", "n"], [a]))
    assert res.text == "n\n9\n20\n100\n"


@pytest.mark.parametrize("value", [{"a": 1}, [1, 2]])
def test_jsonl_nested_value_is_error_6(run, write_file, value):
    a = write_file("a.jsonl", jsonl({"id": 1, "v": "x"}, {"id": 2, "v": value}))
    err(run(["--key", "id"], [a]), 6)


def test_jsonl_with_provided_schema_casts_and_fills(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "amount", "type": "float"},
        {"name": "missing", "type": "string"},
    ]})
    a = write_file("a.jsonl", jsonl(
        {"id": "2", "amount": 1.5, "extra": "zzz"},
        {"id": 1, "amount": "2.5"},
    ))
    res = ok(run(["--key", "id", "--schema", schema], [a]))
    assert res.text == "id,amount,missing\n1,2.5,\n2,1.5,\n"


def test_jsonl_cast_failure_fail_mode(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"}, {"name": "v", "type": "int"}]})
    a = write_file("a.jsonl", jsonl({"id": 1, "v": "abc"}))
    res = run(["--key", "id", "--schema", schema, "--on-type-error", "fail"], [a])
    assert res.returncode != 0
    assert res.stderr.strip() != ""


def test_jsonl_cast_failure_coerce_null(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"}, {"name": "v", "type": "int"}]})
    a = write_file("a.jsonl", jsonl({"id": 1, "v": "abc"}, {"id": 2, "v": 7}))
    res = ok(run(["--key", "id", "--schema", schema], [a]))
    assert res.text == "id,v\n1,\n2,7\n"


# ----------------------------------------------------------------- gzip


def test_gzip_csv_auto_detected(run, write_gz):
    a = write_gz("a.csv.gz", "id,v\n2,b\n1,a\n")
    res = ok(run(["--key", "id"], [a]))
    assert res.text == "id,v\n1,a\n2,b\n"


def test_gzip_jsonl_and_tsv_auto_detected(run, write_gz):
    a = write_gz("events.jsonl.gz", jsonl({"id": 3, "v": "c"}, {"id": 1, "v": "a"}))
    b = write_gz("more.tsv.gz", "id\tv\n2\tb\n")
    res = ok(run(["--key", "id"], [a, b]))
    assert res.text == "id,v\n1,a\n2,b\n3,c\n"


def test_forced_tsv_and_gzip(run, write_gz):
    a = write_gz("d1.tsv.gz", "created_at\tid\n2024-01-01\t1\n2024-01-03\t2\n")
    b = write_gz("d2.tsv.gz", "created_at\tid\n2024-01-02\t3\n2024-01-03\t4\n")
    res = ok(run(["--key", "created_at,id", "--desc", "--input-format", "tsv",
                  "--compression", "gzip"], [a, b], stdout=True))
    assert res.stdout == (
        "created_at,id\n2024-01-03,4\n2024-01-03,2\n2024-01-02,3\n2024-01-01,1\n")


def test_forced_gzip_on_plain_file_is_error_5(run, write_file):
    a = write_file("a.csv", "id\n1\n")
    err(run(["--key", "id", "--compression", "gzip"], [a]), 5)


def test_gz_extension_with_non_gzip_content_is_error_5(run, write_file):
    a = write_file("a.csv.gz", "id\n1\n")
    err(run(["--key", "id"], [a]), 5)


def test_compression_none_reads_plain_file(run, write_file):
    a = write_file("a.csv", "id\n2\n1\n")
    res = ok(run(["--key", "id", "--compression", "none"], [a]))
    assert res.text == "id\n1\n2\n"


# --------------------------------------------------------- format detection


def test_ambiguous_extension_non_parquet_is_error_2(run, write_file):
    a = write_file("a.txt", "id,v\n1,a\n")
    err(run(["--key", "id"], [a]), 2)


def test_forced_csv_format_on_unknown_extension(run, write_file):
    a = write_file("a.txt", "id,v\n2,b\n1,a\n")
    res = ok(run(["--key", "id", "--input-format", "csv"], [a]))
    assert res.text == "id,v\n1,a\n2,b\n"


def test_parquet_detected_by_magic_bytes(run):
    res = ok(run(["--key", "id"], [data("flat_noext.bin")]))
    assert res.rows[0] == ["active", "id", "name", "score"]
    assert [r[1] for r in res.rows[1:]] == ["1", "2", "3"]


# -------------------------------------------------------------- Parquet


def test_parquet_flat_typed_values_and_nulls(run):
    res = ok(run(["--key", "id"], [data("flat.parquet")]))
    assert res.rows == [
        ["active", "id", "name", "score"],
        ["false", "1", "alice", ""],
        ["", "2", "", "-2.25"],
        ["true", "3", "carol", "1.5"],
    ]


def test_parquet_null_literal(run):
    res = ok(run(["--key", "id", "--csv-null-literal", "NA"], [data("flat.parquet")]))
    assert res.rows[2] == ["NA", "2", "NA", "-2.25"]


def test_parquet_date_and_timestamp(run):
    res = ok(run(["--key", "id"], [data("temporal.parquet")]))
    assert res.rows == [
        ["d", "id", "ts"],
        ["2023-12-31", "1", "2023-06-07T08:09:10Z"],
        ["2024-03-05", "2", "2024-01-02T03:04:05Z"],
    ]


def test_parquet_sort_by_score_desc(run):
    res = ok(run(["--key", "score", "--desc"], [data("flat.parquet")]))
    assert [r[1] for r in res.rows[1:]] == ["3", "2", "1"]


@pytest.mark.parametrize("name", ["nested_struct.parquet", "nested_list.parquet"])
def test_parquet_nested_is_error_6(run, name):
    err(run(["--key", "id"], [data(name)]), 6)


def test_parquet_many_row_groups_low_memory(run, tmp_path):
    tdir = tmp_path / "tmp"
    tdir.mkdir()
    res = ok(run(["--key", "id", "--memory-limit-mb", "64", "--temp-dir", str(tdir),
                  "--parquet-row-group-bytes", "65536"], [data("many_groups.parquet")]))
    rows = res.rows
    assert rows[0] == ["id", "payload"]
    assert len(rows) == 30001
    assert [int(r[0]) for r in rows[1:]] == list(range(30000))
    i = (5 * pow(7919, -1, 30000)) % 30000
    assert rows[6] == ["5", f"row-{i:06d}-" + "x" * 40]
    assert list(tdir.iterdir()) == []


def test_parquet_with_provided_schema(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "name", "type": "string"},
        {"name": "id", "type": "int"},
        {"name": "extra", "type": "string"},
    ]})
    res = ok(run(["--key", "id", "--desc", "--schema", schema], [data("flat.parquet")]))
    assert res.text == "name,id,extra\ncarol,3,\n,2,\nalice,1,\n"


# ------------------------------------------------------------ mixed inputs


def test_mixed_csv_jsonl_parquet_union_columns(run, write_file, write_gz):
    a = write_file("users.csv", "id,name\n5,eve\n")
    b = write_gz("events.jsonl.gz", jsonl({"id": 4, "name": "dan", "extra": "e"}))
    res = ok(run(["--key", "id"], [a, b, data("flat.parquet")]))
    assert res.rows == [
        ["active", "extra", "id", "name", "score"],
        ["false", "", "1", "alice", ""],
        ["", "", "2", "", "-2.25"],
        ["true", "", "3", "carol", "1.5"],
        ["", "e", "4", "dan", ""],
        ["", "", "5", "eve", ""],
    ]


def test_mixed_composite_key_sort(run, write_file):
    a = write_file("a.csv", "ts,id,src\n2024-01-02,2,csv\n2024-01-01,9,csv\n")
    b = write_file("b.jsonl", jsonl(
        {"ts": "2024-01-02", "id": 1, "src": "jl"},
        {"ts": "2024-01-01", "id": 10, "src": "jl"},
    ))
    res = ok(run(["--key", "ts,id", "--schema-strategy", "consensus"], [a, b]))
    assert res.rows == [
        ["id", "src", "ts"],
        ["9", "csv", "2024-01-01"],
        ["10", "jl", "2024-01-01"],
        ["1", "jl", "2024-01-02"],
        ["2", "csv", "2024-01-02"],
    ]


def test_stable_equal_keys_across_mixed_sources(run, write_file):
    a = write_file("a.csv", "k,tag\n1,c1\n2,c2\n1,c3\n")
    b = write_file("b.jsonl", jsonl({"k": 1, "tag": "j1"}, {"k": 2, "tag": "j2"}))
    res = ok(run(["--key", "k"], [a, b, data("stable.parquet")]))
    assert res.rows[1:] == [
        ["1", "c1"], ["1", "c3"], ["1", "j1"], ["1", "p1"], ["1", "p3"],
        ["2", "c2"], ["2", "j2"], ["2", "p2"],
    ]


def test_stable_equal_keys_across_mixed_sources_desc(run, write_file):
    a = write_file("a.csv", "k,tag\n1,c1\n2,c2\n1,c3\n")
    b = write_file("b.jsonl", jsonl({"k": 1, "tag": "j1"}, {"k": 2, "tag": "j2"}))
    res = ok(run(["--key", "k", "--desc"], [a, b, data("stable.parquet")]))
    assert res.rows[1:] == [
        ["2", "c2"], ["2", "j2"], ["2", "p2"],
        ["1", "c1"], ["1", "c3"], ["1", "j1"], ["1", "p1"], ["1", "p3"],
    ]


def test_key_missing_from_resolved_schema_is_error_3(run, write_file):
    a = write_file("a.jsonl", jsonl({"id": 1}))
    err(run(["--key", "nope"], [a]), 3)


def test_key_missing_from_provided_schema_is_error_3(run, write_file):
    schema = write_file("schema.json", {"columns": [{"name": "v", "type": "string"}]})
    a = write_file("a.csv", "id,v\n1,a\n")
    err(run(["--key", "id", "--schema", schema], [a]), 3)


def test_mixed_inputs_output_atomic_file(run, write_file, tmp_path):
    out = tmp_path / "res" / "merged.csv"
    out.parent.mkdir()
    a = write_file("a.jsonl", jsonl({"id": 2}, {"id": 1}))
    res = ok(run(["--key", "id"], [a, data("stable.parquet")], output=str(out)))
    assert out.read_text() == "id,k,tag\n,1,p1\n,2,p2\n,1,p3\n1,,\n2,,\n"
    assert sorted(p.name for p in out.parent.iterdir()) == ["merged.csv"]


# ------------------------------------------------------- schema strategies


def test_union_strategy_widens_int_and_float(run, write_file):
    a = write_file("a.csv", "x,src\n10,a\n2,b\n")
    b = write_file("b.jsonl", jsonl({"x": 9.5, "src": "c"}))
    res = ok(run(["--key", "x", "--schema-strategy", "union"], [a, b]))
    # inferred column order is lexicographic: src, x
    assert res.rows[0] == ["src", "x"]
    assert [r[0] for r in res.rows[1:]] == ["b", "c", "a"]
    assert [float(r[1]) for r in res.rows[1:]] == [2.0, 9.5, 10.0]


def test_union_strategy_falls_back_to_string(run, write_file):
    a = write_file("a.csv", "x,src\n10,a\n")
    b = write_file("b.jsonl", jsonl({"x": 9, "src": "b"}))
    c = write_file("c.csv", "x,src\nabc,c\n")
    res = ok(run(["--key", "x", "--schema-strategy", "union"], [a, b, c]))
    assert res.rows == [["src", "x"], ["a", "10"], ["b", "9"], ["c", "abc"]]


def test_consensus_strategy_majority_type_wins(run, write_file):
    a = write_file("a.csv", "x,src\n10,a\n")
    b = write_file("b.jsonl", jsonl({"x": 9, "src": "b"}))
    c = write_file("c.csv", "x,src\nabc,c\n")
    res = ok(run(["--key", "x", "--schema-strategy", "consensus"], [a, b, c]))
    # int chosen: "abc" fails to cast -> null (sorted first), numeric order after
    assert res.rows == [["src", "x"], ["c", ""], ["b", "9"], ["a", "10"]]


def test_consensus_strategy_with_fail_mode_errors(run, write_file):
    a = write_file("a.csv", "x,src\n10,a\n")
    b = write_file("b.jsonl", jsonl({"x": 9, "src": "b"}))
    c = write_file("c.csv", "x,src\nabc,c\n")
    res = run(["--key", "x", "--schema-strategy", "consensus",
               "--on-type-error", "fail"], [a, b, c])
    assert res.returncode != 0
    assert res.stderr.strip() != ""
    assert "unrecognized arguments" not in res.stderr
    assert "invalid choice" not in res.stderr


def test_authoritative_prefers_typed_parquet_string(run, write_file):
    a = write_file("a.csv", "code,src\n100,csv\n")
    res = ok(run(["--key", "code", "--schema-strategy", "authoritative"],
                 [a, data("string_codes.parquet")]))
    # Parquet declares 'code' as string -> lexicographic order
    assert res.rows[1:] == [["10", "pq1"], ["100", "csv"], ["9", "pq2"]]


def test_authoritative_is_default_and_prefers_jsonl_types(run, write_file):
    a = write_file("a.csv", "x,src\nabc,a\n")
    b = write_file("b.jsonl", jsonl({"x": 10, "src": "b"}, {"x": 9, "src": "c"}))
    res = ok(run(["--key", "x"], [a, b]))
    assert res.rows == [["src", "x"], ["a", ""], ["c", "9"], ["b", "10"]]


def test_provided_schema_overrides_strategy(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "x", "type": "string"}, {"name": "src", "type": "string"}]})
    a = write_file("a.csv", "x,src\n10,a\n")
    b = write_file("b.jsonl", jsonl({"x": 9, "src": "b"}))
    res = ok(run(["--key", "x", "--schema", schema, "--schema-strategy", "consensus"], [a, b]))
    assert res.text == "x,src\n10,a\n9,b\n"


# ------------------------------------------------------------ output dialect


def test_output_dialect_for_typed_sources(run, write_file):
    # --csv-quotechar governs CSV *input* parsing (checkpoint 1,
    # test_custom_input_quotechar); output stays RFC-4180 with '"'.
    a = write_file("a.jsonl", jsonl({"id": 1, "v": "a,b"}, {"id": 2, "v": None}))
    res = ok(run(["--key", "id", "--csv-quotechar", "'", "--csv-null-literal", "N/A"], [a]))
    assert res.text == 'id,v\n1,"a,b"\n2,N/A\n'
