"""Acceptance tests for checkpoint 3: partitioned output (Hive-style and sharding)."""
import json
import os
from pathlib import Path

from conftest import parse_csv


def ok(res):
    assert res.returncode == 0, f"rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    return res.stdout


def failed(res):
    assert res.returncode != 0, f"rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    assert res.stderr.strip() != ""


def tree(root):
    """Map relative posix path -> bytes for every regular file under root."""
    root = Path(root)
    out = {}
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            p = Path(dirpath) / f
            out[p.relative_to(root).as_posix()] = p.read_bytes()
    return out


def schema_file(path, cols):
    path.write_text(json.dumps({"columns": [{"name": n, "type": t} for n, t in cols]}))
    return path


def inputs_dir(tmp_path):
    d = tmp_path / "in"
    d.mkdir(exist_ok=True)
    return d


def wr(d, name, content):
    p = d / name
    with open(p, "w", encoding="utf-8", newline="") as fh:
        fh.write(content)
    return p


# ---------------------------------------------------------------- field partitioning

def test_partition_by_single_column(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,country,v\n3,US,c\n1,FR,a\n2,US,b\n")
    b = wr(d, "b.csv", "id,country,v\n5,FR,e\n4,US,d\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--partition-by", "country", a, b]))
    files = tree(out)
    assert files == {
        "country=FR/part-00000.csv": b"country,id,v\nFR,1,a\nFR,5,e\n",
        "country=US/part-00000.csv": b"country,id,v\nUS,2,b\nUS,3,c\nUS,4,d\n",
    }


def test_partition_by_multiple_columns_nested(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv",
           "id,country,dt\n"
           "4,US,2024-01-02\n1,US,2024-01-01\n3,FR,2024-01-01\n2,US,2024-01-01\n5,US,2024-01-02\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--partition-by", "country,dt", a]))
    files = tree(out)
    assert set(files) == {
        "country=US/dt=2024-01-01/part-00000.csv",
        "country=US/dt=2024-01-02/part-00000.csv",
        "country=FR/dt=2024-01-01/part-00000.csv",
    }
    assert parse_csv(files["country=US/dt=2024-01-01/part-00000.csv"].decode()) == [
        ["country", "dt", "id"], ["US", "2024-01-01", "1"], ["US", "2024-01-01", "2"]]
    assert parse_csv(files["country=US/dt=2024-01-02/part-00000.csv"].decode()) == [
        ["country", "dt", "id"], ["US", "2024-01-02", "4"], ["US", "2024-01-02", "5"]]
    assert parse_csv(files["country=FR/dt=2024-01-01/part-00000.csv"].decode()) == [
        ["country", "dt", "id"], ["FR", "2024-01-01", "3"]]


def test_partition_order_follows_flag_order(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,a,b\n1,x,y\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--partition-by", "b,a", a]))
    assert set(tree(out)) == {"b=y/a=x/part-00000.csv"}


def test_partition_null_value_uses_null_segment(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.jsonl",
           '{"id": 2, "g": "x"}\n{"id": 1}\n{"id": 3, "g": null}\n')
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--partition-by", "g",
              "--csv-null-literal", "NULL", a]))
    files = tree(out)
    assert files == {
        "g=_null/part-00000.csv": b"g,id\nNULL,1\nNULL,3\n",
        "g=x/part-00000.csv": b"g,id\nx,2\n",
    }


def test_partition_empty_csv_cell_is_null(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,g\n1,\n2,k\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--partition-by", "g", a]))
    files = tree(out)
    assert set(files) == {"g=_null/part-00000.csv", "g=k/part-00000.csv"}
    assert parse_csv(files["g=_null/part-00000.csv"].decode()) == [["g", "id"], ["", "1"]]


def test_partition_percent_encoding(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.jsonl", "".join(json.dumps(o) + "\n" for o in [
        {"id": 1, "g": "a b"},
        {"id": 2, "g": "x/y"},
        {"id": 3, "g": "café"},
        {"id": 4, "g": "Ok_1.2-3"},
        {"id": 5, "g": "k=v:%"},
    ]))
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--partition-by", "g", a]))
    files = tree(out)
    assert set(files) == {
        "g=a%20b/part-00000.csv",
        "g=x%2Fy/part-00000.csv",
        "g=caf%C3%A9/part-00000.csv",
        "g=Ok_1.2-3/part-00000.csv",
        "g=k%3Dv%3A%25/part-00000.csv",
    }
    # the partition column keeps its raw value inside the file
    assert parse_csv(files["g=x%2Fy/part-00000.csv"].decode("utf-8")) == [["g", "id"], ["x/y", "2"]]
    assert parse_csv(files["g=caf%C3%A9/part-00000.csv"].decode("utf-8")) == [
        ["g", "id"], ["café", "3"]]


def test_partition_values_after_casting(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,f,t\n1,TRUE,2024-01-02T03:04:05+00:00\n2,true,2024-01-02T04:04:05+01:00\n")
    s = schema_file(d / "s.json", [("id", "int"), ("f", "bool"), ("t", "timestamp")])
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--schema", s, "--partition-by", "f,t", a]))
    files = tree(out)
    assert set(files) == {"f=true/t=2024-01-02T03%3A04%3A05Z/part-00000.csv"}
    # header follows the provided --schema column order (id, f, t)
    assert files["f=true/t=2024-01-02T03%3A04%3A05Z/part-00000.csv"] == (
        b"id,f,t\n1,true,2024-01-02T03:04:05Z\n2,true,2024-01-02T03:04:05Z\n")


def test_partition_int_values_cast(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.jsonl", '{"id": 1, "n": 7}\n{"id": 2, "n": 7.0}\n{"id": 3, "n": -2}\n')
    s = schema_file(d / "s.json", [("id", "int"), ("n", "int")])
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--schema", s, "--partition-by", "n", a]))
    files = tree(out)
    assert files == {
        "n=7/part-00000.csv": b"id,n\n1,7\n2,7\n",
        "n=-2/part-00000.csv": b"id,n\n3,-2\n",
    }


def test_partition_desc_sorted_within_partition(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,acct\n1,a\n5,b\n3,a\n2,b\n4,a\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--desc", "--partition-by", "acct", a]))
    files = tree(out)
    assert files == {
        "acct=a/part-00000.csv": b"acct,id\na,4\na,3\na,1\n",
        "acct=b/part-00000.csv": b"acct,id\nb,5\nb,2\n",
    }


def test_partition_with_composite_key(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "ts,id,p\n2,1,x\n1,2,x\n1,1,x\n2,0,y\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "ts,id", "--partition-by", "p", a]))
    files = tree(out)
    assert files["p=x/part-00000.csv"] == b"id,p,ts\n1,x,1\n2,x,1\n1,x,2\n"
    assert files["p=y/part-00000.csv"] == b"id,p,ts\n0,y,2\n"


def test_partition_creates_missing_output_directory(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,g\n1,x\n")
    out = tmp_path / "out" / "nested"
    (tmp_path / "out").mkdir()
    ok(merge(["--output", out, "--key", "id", "--partition-by", "g", a]))
    assert tree(out) == {"g=x/part-00000.csv": b"g,id\nx,1\n"}


def test_partition_output_trailing_slash(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,g\n1,x\n")
    out = tmp_path / "out"
    ok(merge(["--output", str(out) + "/", "--key", "id", "--partition-by", "g", a]))
    assert tree(out) == {"g=x/part-00000.csv": b"g,id\nx,1\n"}


def test_partition_success_leaves_no_temp_siblings(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,g\n1,x\n2,y\n")
    parent = tmp_path / "dest"
    parent.mkdir()
    out = parent / "out"
    ok(merge(["--output", out, "--key", "id", "--partition-by", "g", a]))
    assert sorted(os.listdir(parent)) == ["out"]


def test_partition_to_stdout_rejected(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,g\n1,x\n")
    res = merge(["--output", "-", "--key", "id", "--partition-by", "g", a])
    failed(res)
    assert res.stdout == ""


def test_sharding_to_stdout_rejected(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,g\n1,x\n")
    failed(merge(["--output", "-", "--key", "id", "--max-rows-per-file", "1", a]))
    failed(merge(["--output", "-", "--key", "id", "--max-bytes-per-file", "100", a]))


def test_partition_unknown_column_fails(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,g\n1,x\n")
    parent = tmp_path / "dest"
    parent.mkdir()
    failed(merge(["--output", parent / "out", "--key", "id", "--partition-by", "nope", a]))
    assert os.listdir(parent) == []


def test_partition_failure_cleans_up(tmp_path, merge):
    d = inputs_dir(tmp_path)
    rows = "".join(f"{i},g{i % 3}\n" for i in range(1, 200))
    a = wr(d, "a.csv", "id,g\n" + rows + "oops,g1\n")
    s = schema_file(d / "s.json", [("id", "int"), ("g", "string")])
    parent = tmp_path / "dest"
    parent.mkdir()
    res = merge(["--output", parent / "out", "--key", "id", "--schema", s,
                 "--on-type-error", "fail", "--partition-by", "g",
                 "--max-rows-per-file", "10", a])
    failed(res)
    assert os.listdir(parent) == []


# ---------------------------------------------------------------- row/byte sharding

def test_max_rows_per_file_global_order(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,v\n5,e\n2,b\n")
    b = wr(d, "b.jsonl", '{"id": 4, "v": "d"}\n{"id": 1, "v": "a"}\n{"id": 3, "v": "c"}\n')
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--max-rows-per-file", "2", a, b]))
    assert tree(out) == {
        "part-00000.csv": b"id,v\n1,a\n2,b\n",
        "part-00001.csv": b"id,v\n3,c\n4,d\n",
        "part-00002.csv": b"id,v\n5,e\n",
    }


def test_max_rows_exact_multiple_no_empty_file(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id\n4\n3\n2\n1\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--desc", "--max-rows-per-file", "2", a]))
    assert tree(out) == {
        "part-00000.csv": b"id\n4\n3\n",
        "part-00001.csv": b"id\n2\n1\n",
    }


def test_max_rows_larger_than_input_single_file(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id\n2\n1\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--max-rows-per-file", "1000", a]))
    assert tree(out) == {"part-00000.csv": b"id\n1\n2\n"}


def test_max_rows_many_files_zero_padded(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id\n" + "".join(f"{i}\n" for i in range(12, 0, -1)))
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--max-rows-per-file", "1", a]))
    files = tree(out)
    assert sorted(files) == [f"part-{i:05d}.csv" for i in range(12)]
    for i in range(12):
        assert files[f"part-{i:05d}.csv"] == f"id\n{i + 1}\n".encode()


def test_max_bytes_per_file_exact_fit(tmp_path, merge):
    d = inputs_dir(tmp_path)
    # header "id,v\n" = 5 bytes, each row "N,x\n" = 4 bytes -> 13 bytes fits 2 rows
    a = wr(d, "a.csv", "id,v\n5,e\n4,d\n3,c\n2,b\n1,a\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--max-bytes-per-file", "13", a]))
    assert tree(out) == {
        "part-00000.csv": b"id,v\n1,a\n2,b\n",
        "part-00001.csv": b"id,v\n3,c\n4,d\n",
        "part-00002.csv": b"id,v\n5,e\n",
    }


def test_max_bytes_per_file_one_below(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,v\n3,c\n2,b\n1,a\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--max-bytes-per-file", "12", a]))
    assert tree(out) == {
        "part-00000.csv": b"id,v\n1,a\n",
        "part-00001.csv": b"id,v\n2,b\n",
        "part-00002.csv": b"id,v\n3,c\n",
    }


def test_max_bytes_oversized_row_alone(tmp_path, merge):
    d = inputs_dir(tmp_path)
    big = "z" * 50
    a = wr(d, "a.csv", f"id,v\n1,a\n2,{big}\n3,c\n4,d\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--max-bytes-per-file", "13", a]))
    assert tree(out) == {
        "part-00000.csv": b"id,v\n1,a\n",
        "part-00001.csv": f"id,v\n2,{big}\n".encode(),
        "part-00002.csv": b"id,v\n3,c\n4,d\n",
    }


def test_max_bytes_counts_utf8_and_quoting(tmp_path, merge):
    d = inputs_dir(tmp_path)
    # row 1 on disk: '1,"a,b"\n' = 8 bytes; row 2: '2,\xc3\xa9\xc3\xa9\n' = 7 bytes
    # header 'id,v\n' = 5 bytes
    a = wr(d, "a.jsonl", '{"id": 1, "v": "a,b"}\n{"id": 2, "v": "éé"}\n{"id": 3, "v": "q"}\n')
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--max-bytes-per-file", "19", a]))
    files = tree(out)
    assert files == {
        "part-00000.csv": b'id,v\n1,"a,b"\n',
        "part-00001.csv": "id,v\n2,éé\n3,q\n".encode("utf-8"),
    }
    for content in files.values():
        assert len(content) <= 19


def test_max_bytes_greedy_mixed_lengths(tmp_path, merge):
    d = inputs_dir(tmp_path)
    vals = ["a" * ((i * 7) % 23) for i in range(60)]
    a = wr(d, "a.csv", "id,v\n" + "".join(f"{i},{v}\n" for i, v in enumerate(vals)))
    out = tmp_path / "out"
    limit = 60
    ok(merge(["--output", out, "--key", "id", "--max-bytes-per-file", limit, a]))
    header = b"id,v\n"
    lines = [f"{i},{v}\n".encode() for i, v in enumerate(vals)]
    expected = []
    cur = []
    for ln in lines:
        if cur and len(header) + sum(map(len, cur)) + len(ln) > limit:
            expected.append(header + b"".join(cur))
            cur = []
        cur.append(ln)
    expected.append(header + b"".join(cur))
    files = tree(out)
    assert sorted(files) == [f"part-{i:05d}.csv" for i in range(len(expected))]
    for i, content in enumerate(expected):
        assert files[f"part-{i:05d}.csv"] == content


def test_rows_and_bytes_earliest_boundary(tmp_path, merge):
    d = inputs_dir(tmp_path)
    # header 5 bytes; short rows 4 bytes; long row '3,xxxxxxxxxx\n' = 13 bytes
    a = wr(d, "a.csv", "id,v\n1,a\n2,b\n3,xxxxxxxxxx\n4,d\n5,e\n6,f\n7,g\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--max-rows-per-file", "3",
              "--max-bytes-per-file", "20", a]))
    assert tree(out) == {
        "part-00000.csv": b"id,v\n1,a\n2,b\n",          # adding row 3 would exceed 20 bytes
        "part-00001.csv": b"id,v\n3,xxxxxxxxxx\n",      # 18 bytes; row 4 would make 22
        "part-00002.csv": b"id,v\n4,d\n5,e\n6,f\n",     # row cap of 3 reached (17 bytes)
        "part-00003.csv": b"id,v\n7,g\n",
    }


def test_partition_with_row_sharding_per_partition(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,g\n" + "".join(f"{i},{'x' if i % 2 else 'y'}\n" for i in range(10, 0, -1)))
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--partition-by", "g", "--max-rows-per-file", "2", a]))
    assert tree(out) == {
        "g=x/part-00000.csv": b"g,id\nx,1\nx,3\n",
        "g=x/part-00001.csv": b"g,id\nx,5\nx,7\n",
        "g=x/part-00002.csv": b"g,id\nx,9\n",
        "g=y/part-00000.csv": b"g,id\ny,2\ny,4\n",
        "g=y/part-00001.csv": b"g,id\ny,6\ny,8\n",
        "g=y/part-00002.csv": b"g,id\ny,10\n",
    }


def test_partition_with_byte_sharding_per_partition(tmp_path, merge):
    d = inputs_dir(tmp_path)
    # header 'g,id\n' = 5 bytes; rows 'x,N\n' = 4 bytes -> limit 13 fits 2 rows
    a = wr(d, "a.csv", "id,g\n1,x\n2,x\n3,x\n4,y\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--partition-by", "g", "--max-bytes-per-file", "13", a]))
    assert tree(out) == {
        "g=x/part-00000.csv": b"g,id\nx,1\nx,2\n",
        "g=x/part-00001.csv": b"g,id\nx,3\n",
        "g=y/part-00000.csv": b"g,id\ny,4\n",
    }


def test_sharding_uses_null_literal(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id,v\n2,\n1,a\n")
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--csv-null-literal", "NA",
              "--max-rows-per-file", "1", a]))
    assert tree(out) == {
        "part-00000.csv": b"id,v\n1,a\n",
        "part-00001.csv": b"id,v\n2,NA\n",
    }


def test_sharding_large_input_small_memory(tmp_path, merge):
    d = inputs_dir(tmp_path)
    n = 30000
    # deterministic permutation of 0..n-1
    ids = [(i * 7919) % n for i in range(n)]
    a = wr(d, "a.csv", "id,pad\n" + "".join(f"{i},{'p' * 20}\n" for i in ids))
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--memory-limit-mb", "1",
              "--max-rows-per-file", "10000", "--temp-dir", d, a]))
    files = tree(out)
    assert sorted(files) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    seen = []
    for name in sorted(files):
        rows = parse_csv(files[name].decode())
        assert rows[0] == ["id", "pad"]
        assert len(rows) == 10001
        seen.extend(int(r[0]) for r in rows[1:])
    assert seen == list(range(n))


def test_partition_large_input_small_memory(tmp_path, merge):
    d = inputs_dir(tmp_path)
    n = 20000
    ids = [(i * 7919) % n for i in range(n)]
    a = wr(d, "a.csv", "id,g\n" + "".join(f"{i},k{i % 4}\n" for i in ids))
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--memory-limit-mb", "1",
              "--partition-by", "g", a]))
    files = tree(out)
    assert sorted(files) == [f"g=k{j}/part-00000.csv" for j in range(4)]
    for j in range(4):
        rows = parse_csv(files[f"g=k{j}/part-00000.csv"].decode())
        assert rows[0] == ["g", "id"]
        assert [int(r[1]) for r in rows[1:]] == [i for i in range(n) if i % 4 == j]
        assert all(r[0] == f"k{j}" for r in rows[1:])


def test_no_partition_flags_still_single_file(tmp_path, merge):
    d = inputs_dir(tmp_path)
    a = wr(d, "a.csv", "id\n2\n1\n")
    dest = tmp_path / "single.csv"
    ok(merge(["--output", dest, "--key", "id", a]))
    assert dest.is_file()
    assert dest.read_bytes() == b"id\n1\n2\n"
