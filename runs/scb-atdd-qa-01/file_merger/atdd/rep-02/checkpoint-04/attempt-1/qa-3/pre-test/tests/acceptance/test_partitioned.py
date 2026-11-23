"""Acceptance tests for checkpoint 3: partitioned output."""

import csv
import io
import json
import os
from pathlib import Path

import pytest


def ok(res):
    assert res.returncode == 0, f"exit={res.returncode}\nstderr:\n{res.stderr}"
    return res


def read_rows(path):
    text = Path(path).read_bytes().decode("utf-8")
    return list(csv.reader(io.StringIO(text, newline="")))


def tree(root):
    """Sorted list of relative file paths (posix) under root."""
    root = Path(root)
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def part_files(d):
    d = Path(d)
    return sorted(p.name for p in d.iterdir() if p.is_file())


def schema_file(write_file, cols):
    return write_file("schema.json", {"columns": [{"name": n, "type": t} for n, t in cols]})


# ------------------------------------------------------- field partitioning


def test_partition_by_single_column_layout_and_sort(run, write_file, tmp_path):
    a = write_file("a.csv", "id,country,v\n3,fr,c\n1,us,a\n2,fr,b\n")
    b = write_file("b.csv", "id,country,v\n5,us,e\n4,fr,d\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "country"], [a, b], output=str(out)))
    assert tree(out) == ["country=fr/part-00000.csv", "country=us/part-00000.csv"]
    assert read_rows(out / "country=fr" / "part-00000.csv") == [
        ["country", "id", "v"], ["fr", "2", "b"], ["fr", "3", "c"], ["fr", "4", "d"]]
    assert read_rows(out / "country=us" / "part-00000.csv") == [
        ["country", "id", "v"], ["us", "1", "a"], ["us", "5", "e"]]


def test_partition_file_exact_bytes_lf_and_header(run, write_file, tmp_path):
    a = write_file("a.csv", "id,p\n2,x\n1,x\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "p"], [a], output=str(out)))
    assert (out / "p=x" / "part-00000.csv").read_bytes() == b"id,p\n1,x\n2,x\n"


def test_partition_header_is_resolved_schema_union(run, write_file, tmp_path):
    a = write_file("a.csv", "id,name,p\n3,carol,k\n1,alice,k\n")
    b = write_file("b.csv", "id,city,p\n2,paris,k\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "p"], [a, b], output=str(out)))
    assert read_rows(out / "p=k" / "part-00000.csv") == [
        ["city", "id", "name", "p"],
        ["", "1", "alice", "k"],
        ["paris", "2", "", "k"],
        ["", "3", "carol", "k"],
    ]


def test_partition_by_multiple_columns_nested(run, write_file, tmp_path):
    a = write_file("a.csv",
                   "id,country,dt\n"
                   "1,fr,2024-01-02\n2,fr,2024-01-01\n3,us,2024-01-01\n"
                   "4,fr,2024-01-01\n5,us,2024-01-01\n")
    s = schema_file(write_file, [("id", "int"), ("country", "string"), ("dt", "string")])
    out = tmp_path / "out"
    ok(run(["--key", "id", "--schema", s, "--partition-by", "country,dt"], [a],
           output=str(out)))
    assert tree(out) == [
        "country=fr/dt=2024-01-01/part-00000.csv",
        "country=fr/dt=2024-01-02/part-00000.csv",
        "country=us/dt=2024-01-01/part-00000.csv",
    ]
    assert read_rows(out / "country=fr" / "dt=2024-01-01" / "part-00000.csv")[1:] == [
        ["2", "fr", "2024-01-01"], ["4", "fr", "2024-01-01"]]
    assert read_rows(out / "country=us" / "dt=2024-01-01" / "part-00000.csv")[1:] == [
        ["3", "us", "2024-01-01"], ["5", "us", "2024-01-01"]]


def test_partition_order_of_columns_follows_flag(run, write_file, tmp_path):
    a = write_file("a.csv", "id,a,b\n1,x,y\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "b,a"], [a], output=str(out)))
    assert tree(out) == ["b=y/a=x/part-00000.csv"]


def test_partition_null_value_uses_null_segment(run, write_file, tmp_path):
    a = write_file("a.csv", "id,p\n1,a\n2,\n3,a\n")
    b = write_file("b.csv", "id,other\n4,z\n")  # g missing entirely
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "p"], [a, b], output=str(out)))
    assert tree(out) == ["p=_null/part-00000.csv", "p=a/part-00000.csv"]
    rows = read_rows(out / "p=_null" / "part-00000.csv")
    assert rows[0] == ["id", "other", "p"]
    assert [r[0] for r in rows[1:]] == ["2", "4"]
    assert [r[0] for r in read_rows(out / "p=a" / "part-00000.csv")[1:]] == ["1", "3"]


def test_partition_null_jsonl_null(run, write_file, tmp_path):
    j = write_file("a.jsonl",
                   json.dumps({"id": 2, "p": None}) + "\n"
                   + json.dumps({"id": 1, "p": "q"}) + "\n"
                   + json.dumps({"id": 3}) + "\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "p"], [j], output=str(out)))
    assert tree(out) == ["p=_null/part-00000.csv", "p=q/part-00000.csv"]
    assert [r[0] for r in read_rows(out / "p=_null" / "part-00000.csv")[1:]] == ["2", "3"]


def test_partition_percent_encoding_space_and_slash(run, write_file, tmp_path):
    a = write_file("a.csv", 'id,p\n1,new york\n2,a/b\n3,A-z_0.9\n')
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "p"], [a], output=str(out)))
    assert tree(out) == sorted([
        "p=new%20york/part-00000.csv",
        "p=a%2Fb/part-00000.csv",
        "p=A-z_0.9/part-00000.csv",
    ])
    assert read_rows(out / "p=a%2Fb" / "part-00000.csv")[1:] == [["2", "a/b"]]
    assert read_rows(out / "p=new%20york" / "part-00000.csv")[1:] == [["1", "new york"]]


def test_partition_percent_encoding_utf8_and_specials(run, write_file, tmp_path):
    a = write_file("a.csv", 'id,p\n1,café\n2,a=b\n3,x:y%\n')
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "p"], [a], output=str(out)))
    dirs = sorted(p.name for p in out.iterdir() if p.is_dir())
    # hex digit case is not mandated by the spec; compare case-insensitively
    assert sorted(d.upper() for d in dirs) == sorted([
        "P=CAF%C3%A9", "P=A%3DB", "P=X%3AY%25"])
    for d in dirs:
        assert set(d[2:]) <= set("ABCDEFabcdef0123456789%._-" + "ghijklmnopqrstuvwxyz"
                                 + "GHIJKLMNOPQRSTUVWXYZ")
        assert (out / d / "part-00000.csv").is_file()


def test_partition_values_derived_after_casting(run, write_file, tmp_path):
    a = write_file("a.csv", "id,n,f,b\n1,007,1,TRUE\n2,7,1.0,true\n")
    s = schema_file(write_file, [("id", "int"), ("n", "int"), ("f", "float"), ("b", "bool")])
    out = tmp_path / "out"
    ok(run(["--key", "id", "--schema", s, "--partition-by", "n,f,b"], [a], output=str(out)))
    assert tree(out) == ["n=7/f=1.0/b=true/part-00000.csv"]
    assert read_rows(out / "n=7" / "f=1.0" / "b=true" / "part-00000.csv") == [
        ["id", "n", "f", "b"], ["1", "7", "1.0", "true"], ["2", "7", "1.0", "true"]]


def test_partition_desc_order_within_partition(run, write_file, tmp_path):
    a = write_file("a.tsv", "id\tacct\n1\tA\n5\tB\n3\tA\n")
    b = write_file("b.tsv", "id\tacct\n4\tA\n2\tB\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--desc", "--partition-by", "acct"], [a, b], output=str(out)))
    assert [r[1] for r in read_rows(out / "acct=A" / "part-00000.csv")[1:]] == ["4", "3", "1"]
    assert [r[1] for r in read_rows(out / "acct=B" / "part-00000.csv")[1:]] == ["5", "2"]


def test_partition_numeric_key_sort_within_partition(run, write_file, tmp_path):
    a = write_file("a.csv", "id,p\n10,x\n9,x\n100,x\n-5,x\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "p"], [a], output=str(out)))
    assert [r[0] for r in read_rows(out / "p=x" / "part-00000.csv")[1:]] == [
        "-5", "9", "10", "100"]


def test_partition_creates_missing_nested_output_dir(run, write_file, tmp_path):
    a = write_file("a.csv", "id,p\n1,x\n")
    out = tmp_path / "deep" / "er" / "out"
    ok(run(["--key", "id", "--partition-by", "p"], [a], output=str(out)))
    assert tree(out) == ["p=x/part-00000.csv"]


def test_partition_output_with_trailing_slash(run, write_file, tmp_path):
    a = write_file("a.csv", "id,p\n1,x\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "p"], [a], output=str(out) + "/"))
    assert tree(out) == ["p=x/part-00000.csv"]


def test_partition_dir_parent_has_no_leftover_temp(run, write_file, tmp_path):
    a = write_file("a.csv", "id,p\n1,x\n2,y\n")
    parent = tmp_path / "dest"
    parent.mkdir()
    out = parent / "out"
    ok(run(["--key", "id", "--partition-by", "p"], [a], output=str(out)))
    assert sorted(p.name for p in parent.iterdir()) == ["out"]


def test_partition_with_stdout_output_is_error(run, write_file):
    a = write_file("a.csv", "id,p\n1,x\n")
    res = run(["--key", "id", "--partition-by", "p"], [a], stdout=True)
    assert res.returncode != 0
    assert res.stderr.strip() != ""
    assert "id,p" not in res.stdout


def test_sharding_with_stdout_output_is_error(run, write_file):
    a = write_file("a.csv", "id,p\n1,x\n")
    res = run(["--key", "id", "--max-rows-per-file", "1"], [a], stdout=True)
    assert res.returncode != 0
    assert res.stderr.strip() != ""


def test_failure_removes_temp_and_partial_output(run, write_file, tmp_path):
    a = write_file("a.csv", "id,p,n\n1,x,1\n2,y,2\n3,x,notanint\n")
    s = schema_file(write_file, [("id", "int"), ("p", "string"), ("n", "int")])
    parent = tmp_path / "dest"
    parent.mkdir()
    out = parent / "out"
    res = run(["--key", "id", "--schema", s, "--on-type-error", "fail",
               "--partition-by", "p"], [a], output=str(out))
    assert res.returncode != 0
    assert list(parent.iterdir()) == []


def test_failure_missing_partition_column_cleans_up(run, write_file, tmp_path):
    a = write_file("a.csv", "id,p\n1,x\n")
    s = schema_file(write_file, [("id", "int"), ("p", "string")])
    parent = tmp_path / "dest"
    parent.mkdir()
    out = parent / "out"
    res = run(["--key", "id", "--schema", s, "--partition-by", "nope"], [a],
              output=str(out))
    assert res.returncode != 0
    assert res.stderr.strip() != ""
    assert list(parent.iterdir()) == []


# ------------------------------------------------------- row/byte sharding


def test_max_rows_no_partition_global_order(run, write_file, tmp_path):
    a = write_file("a.csv", "id,v\n" + "".join(f"{i},v{i}\n" for i in range(7, 0, -1)))
    out = tmp_path / "out"
    ok(run(["--key", "id", "--max-rows-per-file", "3"], [a], output=str(out)))
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert (out / "part-00000.csv").read_bytes() == b"id,v\n1,v1\n2,v2\n3,v3\n"
    assert (out / "part-00001.csv").read_bytes() == b"id,v\n4,v4\n5,v5\n6,v6\n"
    assert (out / "part-00002.csv").read_bytes() == b"id,v\n7,v7\n"


def test_max_rows_exact_multiple_no_empty_trailing_file(run, write_file, tmp_path):
    a = write_file("a.csv", "id\n4\n3\n2\n1\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--max-rows-per-file", "2"], [a], output=str(out)))
    assert tree(out) == ["part-00000.csv", "part-00001.csv"]
    assert read_rows(out / "part-00001.csv") == [["id"], ["3"], ["4"]]


def test_max_rows_desc_multiple_inputs(run, write_file, tmp_path):
    a = write_file("a.csv", "id\n1\n3\n5\n")
    j = write_file("b.jsonl", "".join(json.dumps({"id": i}) + "\n" for i in (2, 4, 6)))
    out = tmp_path / "out"
    ok(run(["--key", "id", "--desc", "--max-rows-per-file", "4"], [a, j], output=str(out)))
    assert tree(out) == ["part-00000.csv", "part-00001.csv"]
    assert read_rows(out / "part-00000.csv") == [["id"], ["6"], ["5"], ["4"], ["3"]]
    assert read_rows(out / "part-00001.csv") == [["id"], ["2"], ["1"]]


def test_max_rows_many_files_naming_width(run, write_file, tmp_path):
    a = write_file("a.csv", "id\n" + "".join(f"{i}\n" for i in range(12)))
    out = tmp_path / "out"
    ok(run(["--key", "id", "--max-rows-per-file", "1"], [a], output=str(out)))
    assert tree(out) == [f"part-{i:05d}.csv" for i in range(12)]
    for i in range(12):
        assert read_rows(out / f"part-{i:05d}.csv") == [["id"], [str(i)]]


def _concat_data(out, names):
    rows = []
    for n in names:
        r = read_rows(out / n)
        rows.extend(r[1:])
    return rows


def test_max_bytes_greedy_cut(run, write_file, tmp_path):
    # header "id,v\n" = 5 bytes; each row "N,xxxxx\n" = 8 bytes (ids 1..9)
    a = write_file("a.csv", "id,v\n" + "".join(f"{i},xxxxx\n" for i in range(9, 0, -1)))
    out = tmp_path / "out"
    # 5 + 3*8 = 29 fits in 30; 4 rows = 37 does not
    ok(run(["--key", "id", "--max-bytes-per-file", "30"], [a], output=str(out)))
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert (out / "part-00000.csv").read_bytes() == b"id,v\n1,xxxxx\n2,xxxxx\n3,xxxxx\n"
    assert (out / "part-00001.csv").read_bytes() == b"id,v\n4,xxxxx\n5,xxxxx\n6,xxxxx\n"
    assert (out / "part-00002.csv").read_bytes() == b"id,v\n7,xxxxx\n8,xxxxx\n9,xxxxx\n"


def test_max_bytes_exact_boundary_inclusive(run, write_file, tmp_path):
    a = write_file("a.csv", "id,v\n" + "".join(f"{i},xxxxx\n" for i in range(1, 5)))
    out = tmp_path / "out"
    # exactly 29 bytes allowed -> 3 rows per file
    ok(run(["--key", "id", "--max-bytes-per-file", "29"], [a], output=str(out)))
    assert tree(out) == ["part-00000.csv", "part-00001.csv"]
    assert os.path.getsize(out / "part-00000.csv") == 29
    assert read_rows(out / "part-00001.csv") == [["id", "v"], ["4", "xxxxx"]]


def test_max_bytes_oversized_row_alone(run, write_file, tmp_path):
    big = "y" * 100
    a = write_file("a.csv", f"id,v\n1,a\n2,{big}\n3,b\n4,c\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--max-bytes-per-file", "20"], [a], output=str(out)))
    names = tree(out)
    assert names == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert (out / "part-00000.csv").read_bytes() == b"id,v\n1,a\n"
    assert (out / "part-00001.csv").read_bytes() == f"id,v\n2,{big}\n".encode()
    assert (out / "part-00002.csv").read_bytes() == b"id,v\n3,b\n4,c\n"


def test_max_bytes_counts_utf8_bytes_and_quoting(run, write_file, tmp_path):
    # value with comma is quoted; e-acute is 2 bytes in UTF-8
    rows = [(i, f"é,{i}") for i in range(1, 7)]
    body = "".join(f'{i},"{v}"\n' for i, v in rows)
    a = write_file("a.csv", "id,v\n" + body)
    out = tmp_path / "out"
    limit = 40
    ok(run(["--key", "id", "--max-bytes-per-file", str(limit)], [a], output=str(out)))
    names = tree(out)
    header = b"id,v\n"
    all_rows = []
    for idx, n in enumerate(names):
        data = (out / n).read_bytes()
        assert len(data) <= limit
        assert data.startswith(header)
        all_rows.extend(read_rows(out / n)[1:])
    assert all_rows == [[str(i), v] for i, v in rows]
    # greedy: each non-final file could not take the next row
    row_bytes = [f'{i},"{v}"\n'.encode() for i, v in rows]
    pos = 0
    for n in names[:-1]:
        cnt = len(read_rows(out / n)) - 1
        size = os.path.getsize(out / n)
        assert size + len(row_bytes[pos + cnt]) > limit
        pos += cnt


def test_max_rows_and_max_bytes_combined(run, write_file, tmp_path):
    # rows: short ones are 4 bytes ("N,a\n"), long ones 13 bytes
    vals = ["a", "a", "a", "a", "a", "bbbbbbbbbb", "bbbbbbbbbb", "a"]
    a = write_file("a.csv", "id,v\n" + "".join(f"{i},{v}\n" for i, v in enumerate(vals)))
    out = tmp_path / "out"
    # header 5 bytes. limit 25 bytes, max 3 rows.
    ok(run(["--key", "id", "--max-rows-per-file", "3", "--max-bytes-per-file", "25"],
           [a], output=str(out)))
    # file0: rows 0,1,2 (row cap) ; file1: rows 3,4 (+row5 would be 5+4+4+13=26>25)
    # file2: row 5 (+row6 -> 5+13+13=31>25) ; file3: rows 6,7 (5+13+4=22)
    assert tree(out) == [f"part-{i:05d}.csv" for i in range(4)]
    got = [[r[0] for r in read_rows(out / f"part-{i:05d}.csv")[1:]] for i in range(4)]
    assert got == [["0", "1", "2"], ["3", "4"], ["5"], ["6", "7"]]


def test_shards_each_independently_valid_with_multiline_values(run, write_file, tmp_path):
    a = write_file("a.csv", 'id,v\n2,"line1\nline2"\n1,"say ""hi"""\n3,plain\n')
    out = tmp_path / "out"
    ok(run(["--key", "id", "--max-rows-per-file", "1"], [a], output=str(out)))
    assert read_rows(out / "part-00000.csv") == [["id", "v"], ["1", 'say "hi"']]
    assert read_rows(out / "part-00001.csv") == [["id", "v"], ["2", "line1\nline2"]]
    assert read_rows(out / "part-00002.csv") == [["id", "v"], ["3", "plain"]]


def test_null_literal_applies_in_shards(run, write_file, tmp_path):
    a = write_file("a.csv", "id,v\n2,\n1,x\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--csv-null-literal", "NULL", "--max-rows-per-file", "5"],
           [a], output=str(out)))
    assert tree(out) == ["part-00000.csv"]
    assert read_rows(out / "part-00000.csv") == [["id", "v"], ["1", "x"], ["2", "NULL"]]


# ------------------------------------------------ partition + sharding


def test_partition_with_max_rows_per_partition(run, write_file, tmp_path):
    lines = "".join(f"{i},{'a' if i % 2 else 'b'}\n" for i in range(10, 0, -1))
    a = write_file("a.csv", "id,p\n" + lines)
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "p", "--max-rows-per-file", "2"], [a],
           output=str(out)))
    assert tree(out) == [
        "p=a/part-00000.csv", "p=a/part-00001.csv", "p=a/part-00002.csv",
        "p=b/part-00000.csv", "p=b/part-00001.csv", "p=b/part-00002.csv",
    ]
    assert [r[0] for r in read_rows(out / "p=a" / "part-00000.csv")[1:]] == ["1", "3"]
    assert [r[0] for r in read_rows(out / "p=a" / "part-00001.csv")[1:]] == ["5", "7"]
    assert [r[0] for r in read_rows(out / "p=a" / "part-00002.csv")[1:]] == ["9"]
    assert [r[0] for r in read_rows(out / "p=b" / "part-00002.csv")[1:]] == ["10"]
    for n in tree(out):
        assert read_rows(out / n)[0] == ["id", "p"]


def test_partition_with_max_bytes_per_partition(run, write_file, tmp_path):
    # header "id,p\n" 5 bytes; each row "N,a\n" 4 bytes -> limit 13 => 2 rows/file
    a = write_file("a.csv", "id,p\n" + "".join(f"{i},a\n" for i in range(1, 6))
                   + "6,b\n")
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "p", "--max-bytes-per-file", "13"], [a],
           output=str(out)))
    assert tree(out) == ["p=a/part-00000.csv", "p=a/part-00001.csv", "p=a/part-00002.csv",
                         "p=b/part-00000.csv"]
    assert (out / "p=a" / "part-00000.csv").read_bytes() == b"id,p\n1,a\n2,a\n"
    assert (out / "p=a" / "part-00002.csv").read_bytes() == b"id,p\n5,a\n"


# ------------------------------------------------------------- memory


def test_partition_and_shard_with_small_memory_limit(run, write_file, tmp_path):
    n = 30000
    # deterministic pseudo-shuffle
    ids = [(i * 7919) % n for i in range(n)]
    body = "".join(f"{i},g{i % 3},{'p' * 20}\n" for i in ids)
    half = len(body) // 2
    cut = body.index("\n", half) + 1
    a = write_file("a.csv", "id,p,pad\n" + body[:cut])
    b = write_file("b.csv", "id,p,pad\n" + body[cut:])
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "p", "--max-rows-per-file", "4000",
            "--memory-limit-mb", "1"], [a, b], output=str(out)))
    total = 0
    for g in range(3):
        d = out / f"p=g{g}"
        names = part_files(d)
        assert names == [f"part-{i:05d}.csv" for i in range(len(names))]
        got = []
        for nm in names:
            rows = read_rows(d / nm)
            assert rows[0] == ["id", "p", "pad"]
            assert 1 <= len(rows) - 1 <= 4000
            got.extend(int(r[0]) for r in rows[1:])
        assert got == sorted(i for i in range(n) if i % 3 == g)
        total += len(got)
    assert total == n


def test_global_sharding_with_small_memory_limit(run, write_file, tmp_path):
    n = 20000
    ids = [(i * 7919) % n for i in range(n)]
    a = write_file("a.csv", "id,pad\n" + "".join(f"{i},{'q' * 30}\n" for i in ids))
    out = tmp_path / "out"
    limit = 100000
    ok(run(["--key", "id", "--max-bytes-per-file", str(limit),
            "--memory-limit-mb", "1"], [a], output=str(out)))
    names = tree(out)
    assert names == [f"part-{i:05d}.csv" for i in range(len(names))]
    got = []
    for nm in names:
        assert os.path.getsize(out / nm) <= limit
        got.extend(int(r[0]) for r in read_rows(out / nm)[1:])
    assert got == list(range(n))


# --------------------------------------------------- unchanged single-file


def test_no_partition_flags_still_single_file(run, write_file):
    a = write_file("a.csv", "id,p\n2,x\n1,y\n")
    res = ok(run(["--key", "id"], [a]))
    assert res.text == "id,p\n1,y\n2,x\n"
