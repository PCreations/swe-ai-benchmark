"""Acceptance tests for checkpoint 2: heterogeneous inputs (CSV, TSV, JSONL, Parquet)."""
import gzip
import json
from pathlib import Path

from conftest import parse_csv

DATA = Path(__file__).resolve().parent / "data"


def ok(res):
    assert res.returncode == 0, f"rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    return res.stdout


def fails_with(res, code):
    assert res.returncode == code, f"rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    assert res.stderr.strip() != ""


def jsonl(*objs):
    return "".join(json.dumps(o) + "\n" for o in objs)


def write_gz(tmp_path, name, text):
    p = tmp_path / name
    p.write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))
    return p


def schema_file(tmp_path, cols):
    p = tmp_path / "schema.json"
    p.write_text(json.dumps({"columns": [{"name": n, "type": t} for n, t in cols]}))
    return p


# ---------------------------------------------------------------- JSONL

def test_jsonl_basic_sorted(write, merge):
    a = write("e.jsonl", jsonl({"id": 3, "name": "c"}, {"id": 1, "name": "a"}, {"id": 10, "name": "j"}))
    out = ok(merge(["--output", "-", "--key", "id", a]))
    assert out == "id,name\n1,a\n3,c\n10,j\n"


def test_ndjson_extension(write, merge):
    a = write("e.ndjson", jsonl({"id": 2, "v": "b"}, {"id": 1, "v": "a"}))
    out = ok(merge(["--output", "-", "--key", "id", a]))
    assert out == "id,v\n1,a\n2,b\n"


def test_jsonl_blank_lines_ignored(write, merge):
    a = write("e.jsonl", '{"id": 2, "v": "b"}\n\n   \n{"id": 1, "v": "a"}\n\t\n')
    out = ok(merge(["--output", "-", "--key", "id", a]))
    assert out == "id,v\n1,a\n2,b\n"


def test_jsonl_null_and_missing_keys_use_null_literal(write, merge):
    a = write("e.jsonl", jsonl({"id": 2, "a": None, "b": "x"}, {"id": 1, "a": "y"}))
    out = ok(merge(["--output", "-", "--key", "id", "--csv-null-literal", "NULL", a]))
    assert out == "a,b,id\ny,NULL,1\nNULL,x,2\n"


def test_jsonl_keys_case_sensitive(write, merge):
    a = write("e.jsonl", jsonl({"id": 1, "Name": "upper", "name": "lower"}))
    out = ok(merge(["--output", "-", "--key", "id", a]))
    assert out == "Name,id,name\nupper,1,lower\n"


def test_jsonl_bool_values(write, merge):
    a = write("e.jsonl", jsonl({"id": 2, "f": True}, {"id": 1, "f": False}))
    out = ok(merge(["--output", "-", "--key", "id", a]))
    assert out == "f,id\nfalse,1\ntrue,2\n"


def test_jsonl_float_numbers_sort_numerically(write, merge):
    a = write("e.jsonl", jsonl({"x": 10.5, "v": "c"}, {"x": -1.25, "v": "a"}, {"x": 2.75, "v": "b"}))
    rows = parse_csv(ok(merge(["--output", "-", "--key", "x", a])))
    assert rows[0] == ["v", "x"]
    assert [r[0] for r in rows[1:]] == ["a", "b", "c"]
    assert [float(r[1]) for r in rows[1:]] == [-1.25, 2.75, 10.5]


def test_jsonl_nested_object_is_error_6(write, merge):
    good = write("good.jsonl", jsonl({"id": 1, "v": "x"}))
    ok(merge(["--output", "-", "--key", "id", good]))  # control
    a = write("e.jsonl", jsonl({"id": 1, "v": {"inner": 1}}))
    fails_with(merge(["--output", "-", "--key", "id", a]), 6)


def test_jsonl_nested_array_is_error_6(write, merge):
    a = write("e.jsonl", jsonl({"id": 1, "v": [1, 2]}))
    fails_with(merge(["--output", "-", "--key", "id", a]), 6)


def test_jsonl_and_csv_merged(write, merge):
    a = write("a.csv", "id,name\n10,ten\n2,two\n")
    b = write("b.jsonl", jsonl({"id": 9, "name": "nine"}, {"name": "one", "id": 1}))
    out = ok(merge(["--output", "-", "--key", "id", a, b]))
    assert out == "id,name\n1,one\n2,two\n9,nine\n10,ten\n"


def test_jsonl_with_schema_casts_and_fills(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 2, "n": 5, "extra": "zz"}, {"id": 1, "n": 7}))
    s = schema_file(tmp_path, [("id", "int"), ("n", "string"), ("note", "string")])
    out = ok(merge(["--output", "-", "--key", "id", "--schema", s, a]))
    assert out == "id,n,note\n1,7,\n2,5,\n"


def test_jsonl_type_error_modes(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "n": "abc"}, {"id": 2, "n": 5}))
    s = schema_file(tmp_path, [("id", "int"), ("n", "int")])
    base = ["--output", "-", "--key", "id", "--schema", s]
    assert ok(merge(base + [a])) == "id,n\n1,\n2,5\n"
    assert ok(merge(base + ["--on-type-error", "keep-string", a])) == "id,n\n1,abc\n2,5\n"
    res = merge(base + ["--on-type-error", "fail", a])
    assert res.returncode != 0
    assert res.stderr.strip() != ""


# ---------------------------------------------------------------- TSV

def test_tsv_basic(write, merge):
    a = write("a.tsv", "id\tname\n3\tc\n1\ta\n2\t\n")
    out = ok(merge(["--output", "-", "--key", "id", a]))
    assert out == "id,name\n1,a\n2,\n3,c\n"


def test_tsv_has_no_quoting(write, merge):
    a = write("a.tsv", 'id\tt\n1\t"a,b"\n')
    out = ok(merge(["--output", "-", "--key", "id", a]))
    # the quotes are literal characters of the value
    assert parse_csv(out) == [["id", "t"], ["1", '"a,b"']]


def test_tsv_extra_tab_in_field_is_error_5(write, merge):
    good = write("good.tsv", "id\tname\n1\tx\n")
    ok(merge(["--output", "-", "--key", "id", good]))  # control
    a = write("a.tsv", "id\tname\n1\tx\ty\n")
    fails_with(merge(["--output", "-", "--key", "id", a]), 5)


def test_tsv_and_csv_merged(write, merge):
    a = write("a.csv", "id,v\n1,a\n3,c\n")
    b = write("b.tsv", "v\tid\nb\t2\n")
    out = ok(merge(["--output", "-", "--key", "id", a, b]))
    assert out == "id,v\n1,a\n2,b\n3,c\n"


# ---------------------------------------------------------------- format / compression

def test_gzip_auto_detected_for_csv_tsv_jsonl(merge, tmp_path):
    a = write_gz(tmp_path, "a.csv.gz", "id,v\n4,d\n1,a\n")
    b = write_gz(tmp_path, "b.tsv.gz", "id\tv\n3\tc\n")
    c = write_gz(tmp_path, "c.jsonl.gz", jsonl({"id": 2, "v": "b"}))
    out = ok(merge(["--output", "-", "--key", "id", a, b, c]))
    assert out == "id,v\n1,a\n2,b\n3,c\n4,d\n"


def test_forced_input_format_and_gzip(merge, tmp_path):
    a = write_gz(tmp_path, "data1.txt", "created_at\tid\n2024-01-02\t1\n2024-01-01\t2\n")
    b = write_gz(tmp_path, "data2.tsv.gz", "created_at\tid\n2024-01-03\t3\n")
    out = ok(merge(["--output", "-", "--key", "created_at,id", "--desc",
                    "--input-format", "tsv", "--compression", "gzip", a, b]))
    assert out == "created_at,id\n2024-01-03,3\n2024-01-02,1\n2024-01-01,2\n"


def test_forced_input_format_jsonl_on_unknown_extension(write, merge):
    a = write("events.log", jsonl({"id": 2, "v": "b"}, {"id": 1, "v": "a"}))
    out = ok(merge(["--output", "-", "--key", "id", "--input-format", "jsonl", a]))
    assert out == "id,v\n1,a\n2,b\n"


def test_forced_input_format_csv_on_unknown_extension(write, merge):
    a = write("data.txt", "id,v\n2,b\n1,a\n")
    out = ok(merge(["--output", "-", "--key", "id", "--input-format", "csv", a]))
    assert out == "id,v\n1,a\n2,b\n"


def test_compression_none_explicit(write, merge):
    a = write("a.csv", "id,v\n2,b\n1,a\n")
    out = ok(merge(["--output", "-", "--key", "id", "--compression", "none", a]))
    assert out == "id,v\n1,a\n2,b\n"


def test_unknown_extension_not_parquet_is_error_2(write, merge):
    a = write("data.txt", "id,v\n1,a\n")
    fails_with(merge(["--output", "-", "--key", "id", a]), 2)


def test_unknown_extension_with_parquet_magic_is_parquet(merge):
    out = ok(merge(["--output", "-", "--key", "id", DATA / "metrics_blob.dat"]))
    rows = parse_csv(out)
    assert rows[0] == ["id", "label", "score"]
    assert [r[:2] for r in rows[1:]] == [["1", "a"], ["2", ""], ["3", "c"], ["4", "d"], ["5", "e"]]


def test_forced_gzip_on_plain_file_is_error_5(write, merge):
    a = write("a.csv", "id,v\n1,a\n")
    fails_with(merge(["--output", "-", "--key", "id", "--compression", "gzip", a]), 5)


def test_gz_suffix_but_not_gzip_is_error_5(write, merge):
    a = write("a.csv.gz", "id,v\n1,a\n")
    fails_with(merge(["--output", "-", "--key", "id", a]), 5)


# ---------------------------------------------------------------- Parquet

def test_parquet_multiple_row_groups_with_nulls(merge):
    rows = parse_csv(ok(merge(["--output", "-", "--key", "id", "--csv-null-literal", "NA",
                               DATA / "metrics.parquet"])))
    assert rows[0] == ["id", "label", "score"]
    body = rows[1:]
    assert [r[0] for r in body] == ["1", "2", "3", "4", "5"]
    assert [r[1] for r in body] == ["a", "NA", "c", "d", "e"]
    assert [r[2] for r in body][3] == "NA"
    assert [float(r[2]) for i, r in enumerate(body) if i != 3] == [1.5, 2.25, 0.5, 3.0]


def test_parquet_sorted_by_float_desc(merge):
    rows = parse_csv(ok(merge(["--output", "-", "--key", "score", "--desc",
                               DATA / "metrics.parquet"])))
    # nulls last in descending order
    assert [r[0] for r in rows[1:]] == ["5", "2", "1", "3", "4"]


def test_parquet_typed_values_formatted(merge):
    out = ok(merge(["--output", "-", "--key", "id", DATA / "typed.parquet"]))
    assert out == (
        "day,flag,id,ts\n"
        "2023-12-31,false,1,2024-07-01T11:00:00Z\n"
        "2024-01-15,true,2,2024-07-01T12:00:00Z\n"
    )


def test_parquet_nested_struct_is_error_6(merge):
    fails_with(merge(["--output", "-", "--key", "id", DATA / "nested_struct.parquet"]), 6)


def test_parquet_nested_list_is_error_6(merge):
    fails_with(merge(["--output", "-", "--key", "id", DATA / "nested_list.parquet"]), 6)


def test_parquet_with_schema(merge, tmp_path):
    s = schema_file(tmp_path, [("label", "string"), ("id", "int"), ("missing", "string")])
    out = ok(merge(["--output", "-", "--key", "label", "--schema", s, DATA / "metrics.parquet"]))
    # null label sorts first ascending
    assert out == "label,id,missing\n,2,\na,1,\nc,3,\nd,4,\ne,5,\n"


# ---------------------------------------------------------------- mixed sources

def _mixed_inputs(write):
    a = write("a.csv", "g,id,src\na,1,c1\nb,1,c2\n")
    b = write("e.jsonl", jsonl({"g": "a", "id": 1, "src": "j1"}, {"g": "b", "id": 0, "src": "j2"}))
    return [a, b, DATA / "composite.parquet"]


def test_mixed_composite_key_stable(write, merge):
    files = _mixed_inputs(write)
    out = ok(merge(["--output", "-", "--key", "g,id", "--schema-strategy", "consensus", *files]))
    assert out == "g,id,src\na,1,c1\na,1,j1\na,1,p3\na,2,p2\nb,0,j2\nb,1,c2\nb,1,p1\n"


def test_mixed_composite_key_desc_stable(write, merge):
    files = _mixed_inputs(write)
    out = ok(merge(["--output", "-", "--key", "g,id", "--desc", *files]))
    assert out == "g,id,src\nb,1,c2\nb,1,p1\nb,0,j2\na,2,p2\na,1,c1\na,1,j1\na,1,p3\n"


def test_key_missing_from_resolved_schema_is_error_3(write, merge):
    a = write("e.jsonl", jsonl({"id": 1}))
    fails_with(merge(["--output", "-", "--key", "nope", a]), 3)


def test_mixed_output_to_file(write, merge, tmp_path):
    files = _mixed_inputs(write)
    dest = tmp_path / "merged.csv"
    res = merge(["--output", dest, "--key", "g,id", *files])
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert dest.read_text(encoding="utf-8") == (
        "g,id,src\na,1,c1\na,1,j1\na,1,p3\na,2,p2\nb,0,j2\nb,1,c2\nb,1,p1\n")


def test_failed_run_leaves_existing_output_untouched(write, merge, tmp_path):
    good = write("good.jsonl", jsonl({"id": 1}))
    bad = write("bad.jsonl", jsonl({"id": 2, "v": {"x": 1}}))
    dest = tmp_path / "out.csv"
    dest.write_text("old\n")
    res = merge(["--output", dest, "--key", "id", good, bad])
    assert res.returncode == 6
    assert dest.read_text() == "old\n"


# ---------------------------------------------------------------- schema strategies

def test_union_strategy_int_and_float_becomes_float(write, merge):
    a = write("a.csv", "x,v\n10,big\n")
    b = write("b.jsonl", jsonl({"x": 2.5, "v": "small"}))
    rows = parse_csv(ok(merge(["--output", "-", "--key", "x", "--schema-strategy", "union", a, b])))
    assert rows[0] == ["v", "x"]
    assert [r[0] for r in rows[1:]] == ["small", "big"]
    assert [float(r[1]) for r in rows[1:]] == [2.5, 10.0]


def test_union_strategy_int_and_string_becomes_string(write, merge):
    a = write("a.csv", "x,v\n1,c1\n")
    b = write("b.jsonl", jsonl({"x": 2, "v": "j"}))
    c = write("c.csv", "x,v\nabc,c2\n")
    out = ok(merge(["--output", "-", "--key", "v", "--schema-strategy", "union", a, b, c]))
    assert out == "v,x\nc1,1\nc2,abc\nj,2\n"


def test_consensus_strategy_majority_type_wins(write, merge):
    a = write("a.csv", "x,v\n1,c1\n")
    b = write("b.jsonl", jsonl({"x": 2, "v": "j"}))
    c = write("c.csv", "x,v\nabc,c2\n")
    out = ok(merge(["--output", "-", "--key", "v", "--schema-strategy", "consensus", a, b, c]))
    # int is the majority type; "abc" fails the cast and is coerced to null
    assert out == "v,x\nc1,1\nc2,\nj,2\n"
    out = ok(merge(["--output", "-", "--key", "v", "--schema-strategy", "consensus",
                    "--on-type-error", "keep-string", a, b, c]))
    assert out == "v,x\nc1,1\nc2,abc\nj,2\n"


def test_authoritative_strategy_prefers_typed_source(write, merge):
    a = write("a.csv", "k,v\nabc,c\n")
    b = write("b.jsonl", jsonl({"k": 5, "v": "j"}))
    for extra in (["--schema-strategy", "authoritative"], []):
        out = ok(merge(["--output", "-", "--key", "v", *extra, a, b]))
        assert out == "k,v\n,c\n5,j\n"


def test_authoritative_parquet_type_numeric_sort(write, merge):
    a = write("a.csv", "id,label,score\n10,z,\n")
    rows = parse_csv(ok(merge(["--output", "-", "--key", "id", DATA / "metrics.parquet", a])))
    assert [r[0] for r in rows[1:]] == ["1", "2", "3", "4", "5", "10"]


# ---------------------------------------------------------------- memory

def test_large_parquet_and_jsonl_low_memory(merge, tmp_path):
    n_p, n_j = 150_000, 50_000
    j = tmp_path / "big.jsonl"
    with open(j, "w", encoding="utf-8") as fh:
        for i in range(n_j):
            fh.write(json.dumps({"id": (i * 104729) % 50_000, "src": f"j-{i}"}) + "\n")
    expected = [((i * 7919) % 50_000, f"p-{i}") for i in range(n_p)]
    expected += [((i * 104729) % 50_000, f"j-{i}") for i in range(n_j)]
    expected.sort(key=lambda t: t[0])
    temp_dir = tmp_path / "work"
    temp_dir.mkdir()
    dest = tmp_path / "out.csv"
    res = merge(["--output", dest, "--key", "id", "--memory-limit-mb", "64",
                 "--temp-dir", temp_dir, "--parquet-row-group-bytes", "65536",
                 DATA / "big.parquet", j], timeout=58)
    assert res.returncode == 0, res.stderr
    with open(dest, encoding="utf-8") as fh:
        assert fh.readline() == "id,src\n"
        count = 0
        for line, (k, s) in zip(fh, expected):
            assert line == f"{k},{s}\n"
            count += 1
    assert count == len(expected)
    assert list(temp_dir.iterdir()) == []
