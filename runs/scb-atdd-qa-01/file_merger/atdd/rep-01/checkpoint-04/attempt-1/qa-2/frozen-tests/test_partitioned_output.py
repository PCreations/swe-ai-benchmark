"""Acceptance tests for partitioned output (Hive-style field partitions and sharding)."""
import os

from conftest import parse


def tree(root):
    """Return sorted list of relative file paths (posix style) under root."""
    out = []
    for dp, dns, fns in os.walk(root):
        for fn in fns:
            rel = os.path.relpath(os.path.join(dp, fn), root)
            out.append(rel.replace(os.sep, "/"))
    return sorted(out)


def read(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def rows_of(path):
    return parse(read(path))


# ---------------------------------------------------------------- field partitioning

def test_partition_by_single_column_layout_and_contents(runner, tmp_path):
    a = runner.write("a.csv", "id,country,v\n3,FR,c\n1,US,a\n2,FR,b\n")
    b = runner.write("b.csv", "id,country,v\n5,US,e\n4,FR,d\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "country", a, b)
    assert tree(out) == ["country=FR/part-00000.csv", "country=US/part-00000.csv"]
    assert rows_of(out / "country=FR" / "part-00000.csv") == [
        ["country", "id", "v"],
        ["FR", "2", "b"],
        ["FR", "3", "c"],
        ["FR", "4", "d"],
    ]
    assert rows_of(out / "country=US" / "part-00000.csv") == [
        ["country", "id", "v"],
        ["US", "1", "a"],
        ["US", "5", "e"],
    ]


def test_partition_by_multiple_columns_nested_dirs(runner, tmp_path):
    a = runner.write(
        "a.csv",
        "id,country,dt\n"
        "4,FR,2024-01-02\n"
        "1,FR,2024-01-01\n"
        "3,US,2024-01-01\n"
        "2,FR,2024-01-01\n",
    )
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "country,dt", a)
    assert tree(out) == [
        "country=FR/dt=2024-01-01/part-00000.csv",
        "country=FR/dt=2024-01-02/part-00000.csv",
        "country=US/dt=2024-01-01/part-00000.csv",
    ]
    assert rows_of(out / "country=FR" / "dt=2024-01-01" / "part-00000.csv") == [
        ["country", "dt", "id"],
        ["FR", "2024-01-01", "1"],
        ["FR", "2024-01-01", "2"],
    ]
    assert rows_of(out / "country=US" / "dt=2024-01-01" / "part-00000.csv") == [
        ["country", "dt", "id"],
        ["US", "2024-01-01", "3"],
    ]


def test_partition_column_order_follows_flag_order(runner, tmp_path):
    a = runner.write("a.csv", "id,country,dt\n1,FR,2024-01-01\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "dt,country", a)
    assert tree(out) == ["dt=2024-01-01/country=FR/part-00000.csv"]


def test_partition_value_percent_encoding(runner, tmp_path):
    a = runner.write(
        "a.csv",
        "id,p\n"
        "1,a b\n"
        "2,x/y\n"
        "3,café\n"
        "4,A-z_0.9\n"
        "5,k=v%\n",
    )
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "p", a)
    assert tree(out) == sorted([
        "p=a%20b/part-00000.csv",
        "p=x%2Fy/part-00000.csv",
        "p=caf%C3%A9/part-00000.csv",
        "p=A-z_0.9/part-00000.csv",
        "p=k%3Dv%25/part-00000.csv",
    ])
    # Content keeps the original (unencoded) value.
    assert rows_of(out / "p=x%2Fy" / "part-00000.csv") == [["id", "p"], ["2", "x/y"]]
    assert rows_of(out / "p=caf%C3%A9" / "part-00000.csv") == [["id", "p"], ["3", "café"]]


def test_null_partition_values_use_null_literal_dir(runner, tmp_path):
    a = runner.write("a.csv", "id,g\n1,x\n2,\n")
    b = runner.write("b.csv", "id\n3\n")  # column g missing -> null
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "g", a, b)
    assert tree(out) == ["g=_null/part-00000.csv", "g=x/part-00000.csv"]
    assert rows_of(out / "g=_null" / "part-00000.csv") == [["g", "id"], ["", "2"], ["", "3"]]


def test_partition_values_use_cast_representation(runner, tmp_path):
    # int column: "007" and "7" are the same typed value -> one partition "7"
    a = runner.write("a.csv", "id,n\n1,007\n2,7\n3,12\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "n", a)
    assert tree(out) == ["n=12/part-00000.csv", "n=7/part-00000.csv"]
    assert rows_of(out / "n=7" / "part-00000.csv") == [["id", "n"], ["1", "7"], ["2", "7"]]


def test_partition_timestamp_value_cast_and_encoded(runner, tmp_path):
    a = runner.write("a.csv", "id,ts\n1,2024-01-02 03:04:05+00:00\n2,2024-01-02T03:04:05Z\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "ts", a)
    assert tree(out) == ["ts=2024-01-02T03%3A04%3A05Z/part-00000.csv"]
    assert len(rows_of(out / "ts=2024-01-02T03%3A04%3A05Z" / "part-00000.csv")) == 3


def test_partition_desc_sorted_within_partition(runner, tmp_path):
    a = runner.write("a.csv", "id,acc\n1,a\n5,a\n3,b\n2,a\n4,b\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--desc", "--partition-by", "acc", a)
    assert [r[1] for r in rows_of(out / "acc=a" / "part-00000.csv")[1:]] == ["5", "2", "1"]
    assert [r[1] for r in rows_of(out / "acc=b" / "part-00000.csv")[1:]] == ["4", "3"]


def test_partition_null_literal_in_contents(runner, tmp_path):
    a = runner.write("a.csv", "id,g,x\n1,a,foo\n")
    b = runner.write("b.csv", "id,g\n2,a\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "g",
                  "--csv-null-literal", "NULL", a, b)
    assert rows_of(out / "g=a" / "part-00000.csv") == [
        ["g", "id", "x"], ["a", "1", "foo"], ["a", "2", "NULL"]]


def test_partition_with_multiple_input_formats(runner, tmp_path):
    a = runner.write("a.csv", "id,g\n2,a\n")
    b = runner.write("b.jsonl", '{"id": 1, "g": "a"}\n{"id": 3, "g": "b"}\n')
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "g", a, b)
    assert rows_of(out / "g=a" / "part-00000.csv") == [["g", "id"], ["a", "1"], ["a", "2"]]
    assert rows_of(out / "g=b" / "part-00000.csv") == [["g", "id"], ["b", "3"]]


def test_partition_lf_line_endings_and_quoting(runner, tmp_path):
    a = runner.write("a.csv", 'id,g,t\n2,a,"x,y"\n1,a,"say ""hi"""\n')
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "g", a)
    text = read(out / "g=a" / "part-00000.csv")
    assert text == 'g,id,t\na,1,"say ""hi"""\na,2,"x,y"\n'


# ---------------------------------------------------------------- sharding (no field partitions)

def test_max_rows_per_file_global_sort(runner, tmp_path):
    a = runner.write("a.csv", "id,v\n5,e\n1,a\n3,c\n")
    b = runner.write("b.csv", "id,v\n2,b\n4,d\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--max-rows-per-file", "2", a, b)
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert rows_of(out / "part-00000.csv") == [["id", "v"], ["1", "a"], ["2", "b"]]
    assert rows_of(out / "part-00001.csv") == [["id", "v"], ["3", "c"], ["4", "d"]]
    assert rows_of(out / "part-00002.csv") == [["id", "v"], ["5", "e"]]


def test_max_rows_per_file_desc(runner, tmp_path):
    a = runner.write("a.csv", "id\n1\n2\n3\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--desc", "--max-rows-per-file", "2", a)
    assert rows_of(out / "part-00000.csv") == [["id"], ["3"], ["2"]]
    assert rows_of(out / "part-00001.csv") == [["id"], ["1"]]


def test_max_rows_exact_multiple_has_no_empty_trailing_file(runner, tmp_path):
    a = runner.write("a.csv", "id\n1\n2\n3\n4\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--max-rows-per-file", "2", a)
    assert tree(out) == ["part-00000.csv", "part-00001.csv"]


def test_max_rows_large_count_naming_width(runner, tmp_path):
    lines = "".join(f"{i}\n" for i in range(12))
    a = runner.write("a.csv", "id\n" + lines)
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--max-rows-per-file", "1", a)
    assert tree(out) == [f"part-{i:05d}.csv" for i in range(12)]
    assert rows_of(out / "part-00011.csv") == [["id"], ["11"]]


def test_max_bytes_per_file_greedy_cut(runner, tmp_path):
    # header "id,v\n" = 5 bytes; each row "N,aaaa\n" = 7 bytes
    a = runner.write("a.csv", "id,v\n" + "".join(f"{i},aaaa\n" for i in range(1, 6)))
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--max-bytes-per-file", "20", a)
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert read(out / "part-00000.csv") == "id,v\n1,aaaa\n2,aaaa\n"
    assert read(out / "part-00001.csv") == "id,v\n3,aaaa\n4,aaaa\n"
    assert read(out / "part-00002.csv") == "id,v\n5,aaaa\n"
    for f in tree(out):
        assert os.path.getsize(out / f) <= 20


def test_max_bytes_boundary_inclusive(runner, tmp_path):
    # 5 + 7 + 7 = 19 bytes exactly -> fits under limit 19
    a = runner.write("a.csv", "id,v\n" + "".join(f"{i},aaaa\n" for i in range(1, 5)))
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--max-bytes-per-file", "19", a)
    assert tree(out) == ["part-00000.csv", "part-00001.csv"]
    assert os.path.getsize(out / "part-00000.csv") == 19


def test_max_bytes_oversized_row_alone(runner, tmp_path):
    big = "x" * 100
    a = runner.write("a.csv", f"id,v\n1,a\n2,{big}\n3,b\n4,c\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--max-bytes-per-file", "20", a)
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert read(out / "part-00000.csv") == "id,v\n1,a\n"
    assert read(out / "part-00001.csv") == f"id,v\n2,{big}\n"
    assert read(out / "part-00002.csv") == "id,v\n3,b\n4,c\n"


def test_max_bytes_counts_multibyte_utf8(runner, tmp_path):
    # header "id,v\n" = 5 bytes; "1,éé\n" = 7 bytes on disk (6 chars)
    a = runner.write("a.csv", "id,v\n1,éé\n2,éé\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--max-bytes-per-file", "17", a)
    # 5+7+7 = 19 > 17, so one row per file
    assert tree(out) == ["part-00000.csv", "part-00001.csv"]
    for f in tree(out):
        assert os.path.getsize(out / f) <= 17


def test_both_limits_rows_hit_first(runner, tmp_path):
    a = runner.write("a.csv", "id,v\n" + "".join(f"{i},aaaa\n" for i in range(1, 6)))
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id",
                  "--max-rows-per-file", "1", "--max-bytes-per-file", "1000", a)
    assert tree(out) == [f"part-{i:05d}.csv" for i in range(5)]


def test_both_limits_bytes_hit_first(runner, tmp_path):
    a = runner.write("a.csv", "id,v\n" + "".join(f"{i},aaaa\n" for i in range(1, 6)))
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id",
                  "--max-rows-per-file", "3", "--max-bytes-per-file", "20", a)
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert [len(rows_of(out / f)) - 1 for f in tree(out)] == [2, 2, 1]


def test_both_limits_mixed(runner, tmp_path):
    # rows: 1..4 short (7 bytes "N,aaaa\n"), limit rows 3, bytes 30
    # file0: 5+7+7+7 = 26 (3 rows, rows limit) ; file1: row 4
    a = runner.write("a.csv", "id,v\n" + "".join(f"{i},aaaa\n" for i in range(1, 5)))
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id",
                  "--max-rows-per-file", "3", "--max-bytes-per-file", "30", a)
    assert [len(rows_of(out / f)) - 1 for f in tree(out)] == [3, 1]


# ---------------------------------------------------------------- field partitions + sharding

def test_partition_with_max_rows_per_partition(runner, tmp_path):
    a = runner.write("a.csv", "id,g\n1,a\n2,b\n3,a\n4,a\n5,b\n6,a\n7,a\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "g",
                  "--max-rows-per-file", "2", a)
    assert tree(out) == [
        "g=a/part-00000.csv", "g=a/part-00001.csv", "g=a/part-00002.csv",
        "g=b/part-00000.csv",
    ]
    assert rows_of(out / "g=a" / "part-00000.csv") == [["g", "id"], ["a", "1"], ["a", "3"]]
    assert rows_of(out / "g=a" / "part-00001.csv") == [["g", "id"], ["a", "4"], ["a", "6"]]
    assert rows_of(out / "g=a" / "part-00002.csv") == [["g", "id"], ["a", "7"]]
    assert rows_of(out / "g=b" / "part-00000.csv") == [["g", "id"], ["b", "2"], ["b", "5"]]


def test_partition_with_max_bytes_per_partition(runner, tmp_path):
    # header "g,id\n" = 5 bytes; rows "a,N\n" = 4 bytes; limit 13 -> 2 rows/file
    a = runner.write("a.csv", "id,g\n1,a\n2,a\n3,a\n4,b\n")
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "g",
                  "--max-bytes-per-file", "13", a)
    assert tree(out) == ["g=a/part-00000.csv", "g=a/part-00001.csv", "g=b/part-00000.csv"]
    assert read(out / "g=a" / "part-00000.csv") == "g,id\na,1\na,2\n"
    assert read(out / "g=a" / "part-00001.csv") == "g,id\na,3\n"
    assert read(out / "g=b" / "part-00000.csv") == "g,id\nb,4\n"


# ---------------------------------------------------------------- output location semantics

def test_partition_creates_nested_output_dir(runner, tmp_path):
    a = runner.write("a.csv", "id,g\n1,a\n")
    out = tmp_path / "deep" / "nested" / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "g", a)
    assert tree(out) == ["g=a/part-00000.csv"]


def test_partition_output_relative_path_with_trailing_slash(runner, tmp_path):
    a = runner.write("a.csv", "id\n2\n1\n")
    runner.run_ok("--output", "out/", "--key", "id", "--max-rows-per-file", "5", a)
    assert tree(tmp_path / "out") == ["part-00000.csv"]
    assert rows_of(tmp_path / "out" / "part-00000.csv") == [["id"], ["1"], ["2"]]


def test_no_temp_artifacts_left_after_success(runner, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    a = runner.write("a.csv", "id,g\n1,a\n2,b\n")
    out = work / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "g", a)
    assert sorted(os.listdir(work)) == ["out"]


def test_partition_flags_reject_stdout(runner):
    a = runner.write("a.csv", "id,g\n1,a\n")
    r = runner.run("--output", "-", "--key", "id", "--partition-by", "g", a)
    assert r.returncode != 0
    assert r.stdout == ""
    assert r.stderr.strip() != ""


def test_sharding_flags_reject_stdout(runner):
    a = runner.write("a.csv", "id\n1\n")
    r = runner.run("--output", "-", "--key", "id", "--max-rows-per-file", "1", a)
    assert r.returncode != 0
    assert r.stdout == ""
    r = runner.run("--output", "-", "--key", "id", "--max-bytes-per-file", "100", a)
    assert r.returncode != 0
    assert r.stdout == ""


def test_failure_leaves_no_output_or_temp_dirs(runner, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    rows = "".join(f"{i},a\n" for i in range(1, 50)) + "x,a\n"
    a = runner.write("a.csv", "id,g\n" + rows)
    sch = runner.write("schema.json",
                       '{"columns": [{"name": "id", "type": "int"}, {"name": "g", "type": "string"}]}')
    out = work / "out"
    r = runner.run("--output", str(out), "--key", "id", "--partition-by", "g",
                   "--schema", sch, "--on-type-error", "fail", a)
    assert r.returncode != 0, r.stderr
    assert os.listdir(work) == []


def test_partition_by_unknown_column_fails_without_output(runner, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    a = runner.write("a.csv", "id,g\n1,a\n")
    out = work / "out"
    r = runner.run("--output", str(out), "--key", "id", "--partition-by", "nope", a)
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert os.listdir(work) == []


def test_no_partition_flags_still_writes_single_file(runner, tmp_path):
    a = runner.write("a.csv", "id,g\n2,a\n1,b\n")
    out = tmp_path / "single.csv"
    runner.run_ok("--output", str(out), "--key", "id", a)
    assert out.is_file()
    assert read(out) == "g,id\nb,1\na,2\n"


# ---------------------------------------------------------------- external merge

def test_partition_and_shard_with_small_memory_limit(runner, tmp_path):
    n = 30000
    # Deterministic shuffled ids
    ids = [(i * 7919) % n for i in range(n)]
    body = "".join(f"{i},g{i % 3},payload-{i:06d}\n" for i in ids)
    a = runner.write("a.csv", "id,g,p\n" + body)
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", "g",
                  "--max-rows-per-file", "4000", "--memory-limit-mb", "1", a)
    files = tree(out)
    for g in range(3):
        parts = [f for f in files if f.startswith(f"g=g{g}/")]
        assert parts == [f"g=g{g}/part-{k:05d}.csv" for k in range(3)]
        got = []
        for f in parts:
            rows = rows_of(out / f)
            assert rows[0] == ["g", "id", "p"]
            assert len(rows) - 1 <= 4000
            got.extend(int(r[1]) for r in rows[1:])
        assert got == [i for i in range(n) if i % 3 == g]


def test_global_shard_with_small_memory_limit(runner, tmp_path):
    n = 30000
    ids = [(i * 7919) % n for i in range(n)]
    body = "".join(f"{i},payload-{i:06d}\n" for i in ids)
    a = runner.write("a.csv", "id,p\n" + body)
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--max-bytes-per-file", "100000",
                  "--memory-limit-mb", "1", a)
    got = []
    for f in tree(out):
        assert os.path.getsize(out / f) <= 100000
        rows = rows_of(out / f)
        assert rows[0] == ["id", "p"]
        got.extend(int(r[0]) for r in rows[1:])
    assert got == list(range(n))
    assert tree(out) == [f"part-{k:05d}.csv" for k in range(len(tree(out)))]
