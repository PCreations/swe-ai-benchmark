"""Acceptance tests for partitioned output (Hive-style field partitions and
row/byte based sharding).

Only the public CLI (`python merge_files.py ...`) is exercised.
"""
import csv
import io
import json
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "merge_files.py"
TIMEOUT = 50


def run(args, timeout=TIMEOUT):
    assert SCRIPT.is_file(), f"{SCRIPT} does not exist"
    return subprocess.run(
        [sys.executable, str(SCRIPT), *[str(a) for a in args]],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )


def run_ok(args, timeout=TIMEOUT):
    res = run(args, timeout=timeout)
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    return res


def write(path, text):
    path.write_bytes(text.encode("utf-8"))
    return path


def schema_file(tmp_path, columns, name="schema.json"):
    p = tmp_path / name
    p.write_text(json.dumps({"columns": [{"name": n, "type": t} for n, t in columns]}))
    return p


def read_csv(path):
    rows = list(csv.reader(io.StringIO(path.read_bytes().decode("utf-8"), newline="")))
    return rows[0], rows[1:]


def tree(root):
    """All files under root as sorted list of POSIX relative paths."""
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# --------------------------------------------------------------------------
# Row-count sharding (no field partitions)
# --------------------------------------------------------------------------


def test_max_rows_sharding_globally_sorted(tmp_path):
    a = write(tmp_path / "a.csv", "id,v\n5,e\n1,a\n7,g\n")
    b = write(tmp_path / "b.csv", "id,v\n3,c\n2,b\n6,f\n4,d\n")
    out = tmp_path / "out"
    res = run_ok(["--output", out, "--key", "id", "--max-rows-per-file", "3", a, b])
    assert res.stdout == b""
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    h0, r0 = read_csv(out / "part-00000.csv")
    h1, r1 = read_csv(out / "part-00001.csv")
    h2, r2 = read_csv(out / "part-00002.csv")
    assert h0 == h1 == h2 == ["id", "v"]
    assert r0 == [["1", "a"], ["2", "b"], ["3", "c"]]
    assert r1 == [["4", "d"], ["5", "e"], ["6", "f"]]
    assert r2 == [["7", "g"]]


def test_max_rows_exact_multiple_has_no_empty_trailing_file(tmp_path):
    a = write(tmp_path / "a.csv", "id\n4\n3\n2\n1\n")
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--max-rows-per-file", "2", a])
    assert tree(out) == ["part-00000.csv", "part-00001.csv"]
    assert read_csv(out / "part-00000.csv") == (["id"], [["1"], ["2"]])
    assert read_csv(out / "part-00001.csv") == (["id"], [["3"], ["4"]])


def test_max_rows_desc_order_across_files(tmp_path):
    a = write(tmp_path / "a.csv", "id\n1\n3\n5\n2\n4\n")
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--desc", "--max-rows-per-file", "2", a])
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert read_csv(out / "part-00000.csv")[1] == [["5"], ["4"]]
    assert read_csv(out / "part-00001.csv")[1] == [["3"], ["2"]]
    assert read_csv(out / "part-00002.csv")[1] == [["1"]]


def test_file_names_zero_padded_beyond_ten(tmp_path):
    a = write(tmp_path / "a.csv", "id\n" + "".join(f"{i}\n" for i in range(12)))
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--max-rows-per-file", "1", a])
    assert tree(out) == [f"part-{i:05d}.csv" for i in range(12)]
    for i in range(12):
        assert read_csv(out / f"part-{i:05d}.csv") == (["id"], [[str(i)]])


def test_sharding_null_literal_and_lf_line_endings(tmp_path):
    a = write(tmp_path / "a.csv", "id,v\n2,x\n1,y\n")
    b = write(tmp_path / "b.csv", "id\n3\n")
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--max-rows-per-file", "2",
            "--csv-null-literal", "NULL", a, b])
    assert (out / "part-00000.csv").read_bytes() == b"id,v\n1,y\n2,x\n"
    assert (out / "part-00001.csv").read_bytes() == b"id,v\n3,NULL\n"


# --------------------------------------------------------------------------
# Byte-size sharding
# --------------------------------------------------------------------------


def test_max_bytes_greedy_cutting(tmp_path):
    # header "id,v\n" = 5 bytes, each row "NN,x\n" = 5 bytes
    ids = [17, 11, 15, 12, 18, 13, 16, 14]
    a = write(tmp_path / "a.csv", "id,v\n" + "".join(f"{i},x\n" for i in ids))
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--max-bytes-per-file", "20", a])
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert (out / "part-00000.csv").read_bytes() == b"id,v\n11,x\n12,x\n13,x\n"
    assert (out / "part-00001.csv").read_bytes() == b"id,v\n14,x\n15,x\n16,x\n"
    assert (out / "part-00002.csv").read_bytes() == b"id,v\n17,x\n18,x\n"


def test_max_bytes_limit_not_exceeded_when_not_divisible(tmp_path):
    # limit 22: header(5)+3 rows(15)=20 fits, a 4th row would make 25 > 22
    a = write(tmp_path / "a.csv", "id,v\n" + "".join(f"{i},x\n" for i in range(10, 17)))
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--max-bytes-per-file", "22", a])
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    sizes = [(out / f).stat().st_size for f in tree(out)]
    assert sizes == [20, 20, 10]


def test_max_bytes_oversized_row_gets_own_file(tmp_path):
    big = "z" * 40
    a = write(tmp_path / "a.csv", f"id,v\n1,a\n2,{big}\n3,b\n4,c\n")
    out = tmp_path / "out"
    # header "id,v\n"=5, small rows 4 bytes each -> header+2 rows = 13
    run_ok(["--output", out, "--key", "id", "--max-bytes-per-file", "13", a])
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert (out / "part-00000.csv").read_bytes() == b"id,v\n1,a\n"
    assert (out / "part-00001.csv").read_bytes() == f"id,v\n2,{big}\n".encode()
    assert (out / "part-00002.csv").read_bytes() == b"id,v\n3,b\n4,c\n"


def test_max_bytes_counts_utf8_bytes(tmp_path):
    # "1,é\n" is 5 bytes in UTF-8 (4 characters)
    a = write(tmp_path / "a.csv", "id,v\n1,é\n2,é\n3,é\n")
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--max-bytes-per-file", "14", a])
    files = tree(out)
    assert files == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    for f in files:
        assert (out / f).stat().st_size <= 14


def test_rows_and_bytes_rows_limit_hits_first(tmp_path):
    a = write(tmp_path / "a.csv", "id,v\n" + "".join(f"{i},x\n" for i in range(10, 15)))
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--max-rows-per-file", "2",
            "--max-bytes-per-file", "1000", a])
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert [len(read_csv(out / f)[1]) for f in tree(out)] == [2, 2, 1]


def test_rows_and_bytes_bytes_limit_hits_first(tmp_path):
    a = write(tmp_path / "a.csv", "id,v\n" + "".join(f"{i},x\n" for i in range(10, 15)))
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--max-rows-per-file", "10",
            "--max-bytes-per-file", "15", a])
    assert tree(out) == ["part-00000.csv", "part-00001.csv", "part-00002.csv"]
    assert [len(read_csv(out / f)[1]) for f in tree(out)] == [2, 2, 1]
    assert (out / "part-00002.csv").read_bytes() == b"id,v\n14,x\n"


# --------------------------------------------------------------------------
# Field partitioning
# --------------------------------------------------------------------------


def test_partition_by_single_column(tmp_path):
    a = write(tmp_path / "a.csv", "id,country\n3,US\n1,FR\n4,FR\n")
    b = write(tmp_path / "b.csv", "id,country\n2,US\n5,DE\n")
    out = tmp_path / "out"
    res = run_ok(["--output", out, "--key", "id", "--partition-by", "country", a, b])
    assert res.stdout == b""
    assert tree(out) == [
        "country=DE/part-00000.csv",
        "country=FR/part-00000.csv",
        "country=US/part-00000.csv",
    ]
    # partition column stays in the resolved schema header
    assert read_csv(out / "country=FR/part-00000.csv") == (
        ["country", "id"], [["FR", "1"], ["FR", "4"]])
    assert read_csv(out / "country=US/part-00000.csv") == (
        ["country", "id"], [["US", "2"], ["US", "3"]])
    assert read_csv(out / "country=DE/part-00000.csv") == (
        ["country", "id"], [["DE", "5"]])


def test_partition_by_two_columns_nested(tmp_path):
    a = write(tmp_path / "a.csv",
              "id,country,dt\n4,US,2024-01-02\n1,US,2024-01-01\n2,FR,2024-01-01\n3,US,2024-01-01\n")
    s = schema_file(tmp_path, [("id", "int"), ("country", "string"), ("dt", "date")])
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--schema", s,
            "--partition-by", "country,dt", a])
    assert tree(out) == [
        "country=FR/dt=2024-01-01/part-00000.csv",
        "country=US/dt=2024-01-01/part-00000.csv",
        "country=US/dt=2024-01-02/part-00000.csv",
    ]
    h, r = read_csv(out / "country=US/dt=2024-01-01/part-00000.csv")
    assert h == ["id", "country", "dt"]
    assert r == [["1", "US", "2024-01-01"], ["3", "US", "2024-01-01"]]


def test_partition_sorted_within_partition_desc(tmp_path):
    a = write(tmp_path / "a.csv", "id,g\n1,a\n5,b\n3,a\n")
    b = write(tmp_path / "b.csv", "id,g\n4,a\n2,b\n6,b\n")
    s = schema_file(tmp_path, [("id", "int"), ("g", "string")])
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--desc", "--schema", s,
            "--partition-by", "g", a, b])
    assert tree(out) == ["g=a/part-00000.csv", "g=b/part-00000.csv"]
    assert read_csv(out / "g=a/part-00000.csv")[1] == [["4", "a"], ["3", "a"], ["1", "a"]]
    assert read_csv(out / "g=b/part-00000.csv")[1] == [["6", "b"], ["5", "b"], ["2", "b"]]


def test_partition_by_composite_key_sort_within_partition(tmp_path):
    a = write(tmp_path / "a.csv", "g,ts,id\nx,2,b\nx,1,z\ny,1,a\nx,2,a\n")
    s = schema_file(tmp_path, [("g", "string"), ("ts", "int"), ("id", "string")])
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "ts,id", "--schema", s, "--partition-by", "g", a])
    assert read_csv(out / "g=x/part-00000.csv")[1] == [
        ["x", "1", "z"], ["x", "2", "a"], ["x", "2", "b"]]
    assert read_csv(out / "g=y/part-00000.csv")[1] == [["y", "1", "a"]]


def test_partition_values_percent_encoded(tmp_path):
    a = write(tmp_path / "a.csv",
              "id,city\n1,New York\n2,a/b\n3,é\n4,x.y_z-1\n5,a%b\n6,a=b\n")
    s = schema_file(tmp_path, [("id", "int"), ("city", "string")])
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--schema", s, "--partition-by", "city", a])
    assert tree(out) == sorted([
        "city=New%20York/part-00000.csv",
        "city=a%2Fb/part-00000.csv",
        "city=%C3%A9/part-00000.csv",
        "city=x.y_z-1/part-00000.csv",
        "city=a%25b/part-00000.csv",
        "city=a%3Db/part-00000.csv",
    ])
    assert read_csv(out / "city=a%2Fb/part-00000.csv")[1] == [["2", "a/b"]]
    assert read_csv(out / "city=%C3%A9/part-00000.csv")[1] == [["3", "é"]]
    assert read_csv(out / "city=New%20York/part-00000.csv")[1] == [["1", "New York"]]


def test_null_partition_value_uses_null_segment(tmp_path):
    a = write(tmp_path / "a.csv", "id,country\n2,US\n1,US\n")
    b = write(tmp_path / "b.csv", "id\n3\n4\n")
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--partition-by", "country",
            "--csv-null-literal", "NA", a, b])
    assert tree(out) == ["country=US/part-00000.csv", "country=_null/part-00000.csv"]
    assert read_csv(out / "country=_null/part-00000.csv") == (
        ["country", "id"], [["NA", "3"], ["NA", "4"]])
    assert read_csv(out / "country=US/part-00000.csv")[1] == [["US", "1"], ["US", "2"]]


def test_partition_values_use_cast_types(tmp_path):
    a = write(tmp_path / "a.csv",
              "id,n,ts\n1,007,2024-07-01T14:00:00+02:00\n2,7,2024-07-01T12:00:00Z\n3,8,2024-07-01T12:00:00Z\n")
    s = schema_file(tmp_path, [("id", "int"), ("n", "int"), ("ts", "timestamp")])
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--schema", s, "--partition-by", "n,ts", a])
    assert tree(out) == [
        "n=7/ts=2024-07-01T12%3A00%3A00Z/part-00000.csv",
        "n=8/ts=2024-07-01T12%3A00%3A00Z/part-00000.csv",
    ]
    assert read_csv(out / "n=7/ts=2024-07-01T12%3A00%3A00Z/part-00000.csv")[1] == [
        ["1", "7", "2024-07-01T12:00:00Z"], ["2", "7", "2024-07-01T12:00:00Z"]]


def test_partition_with_max_rows_per_partition(tmp_path):
    a = write(tmp_path / "a.csv",
              "id,g\n" + "".join(f"{i},{'a' if i % 2 else 'b'}\n" for i in range(1, 10)))
    s = schema_file(tmp_path, [("id", "int"), ("g", "string")])
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--schema", s, "--partition-by", "g",
            "--max-rows-per-file", "2", a])
    assert tree(out) == [
        "g=a/part-00000.csv", "g=a/part-00001.csv", "g=a/part-00002.csv",
        "g=b/part-00000.csv", "g=b/part-00001.csv",
    ]
    assert read_csv(out / "g=a/part-00000.csv") == (["id", "g"], [["1", "a"], ["3", "a"]])
    assert read_csv(out / "g=a/part-00001.csv") == (["id", "g"], [["5", "a"], ["7", "a"]])
    assert read_csv(out / "g=a/part-00002.csv") == (["id", "g"], [["9", "a"]])
    assert read_csv(out / "g=b/part-00000.csv") == (["id", "g"], [["2", "b"], ["4", "b"]])
    assert read_csv(out / "g=b/part-00001.csv") == (["id", "g"], [["6", "b"], ["8", "b"]])


def test_partition_with_max_bytes_per_partition(tmp_path):
    # header "id,g\n" = 5 bytes; rows "NN,a\n" = 5 bytes; limit 15 -> 2 rows/file
    a = write(tmp_path / "a.csv",
              "id,g\n" + "".join(f"{i},{'a' if i < 15 else 'b'}\n" for i in range(10, 18)))
    s = schema_file(tmp_path, [("id", "int"), ("g", "string")])
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--schema", s, "--partition-by", "g",
            "--max-bytes-per-file", "15", a])
    assert tree(out) == [
        "g=a/part-00000.csv", "g=a/part-00001.csv", "g=a/part-00002.csv",
        "g=b/part-00000.csv", "g=b/part-00001.csv",
    ]
    assert (out / "g=a/part-00000.csv").read_bytes() == b"id,g\n10,a\n11,a\n"
    assert (out / "g=a/part-00002.csv").read_bytes() == b"id,g\n14,a\n"
    assert (out / "g=b/part-00000.csv").read_bytes() == b"id,g\n15,b\n16,b\n"
    assert (out / "g=b/part-00001.csv").read_bytes() == b"id,g\n17,b\n"


def test_partition_with_jsonl_input(tmp_path):
    a = tmp_path / "a.jsonl"
    a.write_text('{"id": 2, "k": "p"}\n{"id": 1, "k": "q"}\n{"id": 3, "k": "p"}\n')
    out = tmp_path / "out"
    run_ok(["--output", out, "--key", "id", "--partition-by", "k", a])
    assert tree(out) == ["k=p/part-00000.csv", "k=q/part-00000.csv"]
    assert read_csv(out / "k=p/part-00000.csv") == (["id", "k"], [["2", "p"], ["3", "p"]])


# --------------------------------------------------------------------------
# Output location, errors, atomicity
# --------------------------------------------------------------------------


def test_partitioning_to_stdout_is_error(tmp_path):
    a = write(tmp_path / "a.csv", "id,g\n1,a\n")
    for flags in (["--partition-by", "g"], ["--max-rows-per-file", "1"],
                  ["--max-bytes-per-file", "100"]):
        res = run(["--output", "-", "--key", "id", *flags, a])
        assert res.returncode != 0, flags
        assert res.stderr.strip() != b"", flags


def test_existing_empty_output_directory_is_used(tmp_path):
    a = write(tmp_path / "a.csv", "id,g\n2,a\n1,a\n")
    out = tmp_path / "out"
    out.mkdir()
    run_ok(["--output", out, "--key", "id", "--partition-by", "g", a])
    assert tree(out) == ["g=a/part-00000.csv"]
    # inferred schema orders columns lexicographically: header is g,id
    assert read_csv(out / "g=a/part-00000.csv") == (["g", "id"], [["a", "1"], ["a", "2"]])


def test_no_temp_artifacts_left_beside_output_after_success(tmp_path):
    inputs = tmp_path / "in"
    inputs.mkdir()
    a = write(inputs / "a.csv", "id,g\n2,a\n1,b\n3,a\n")
    parent = tmp_path / "dest"
    parent.mkdir()
    out = parent / "out"
    run_ok(["--output", out, "--key", "id", "--partition-by", "g",
            "--max-rows-per-file", "1", a])
    assert sorted(p.name for p in parent.iterdir()) == ["out"]
    assert tree(out) == ["g=a/part-00000.csv", "g=a/part-00001.csv", "g=b/part-00000.csv"]


def test_failure_leaves_no_partial_output(tmp_path):
    inputs = tmp_path / "in"
    inputs.mkdir()
    rows = "".join(f"{i},{'a' if i % 2 else 'b'},{i}\n" for i in range(1, 50))
    a = write(inputs / "a.csv", "id,g,n\n" + rows + "50,a,oops\n")
    s = schema_file(inputs, [("id", "int"), ("g", "string"), ("n", "int")])
    parent = tmp_path / "dest"
    parent.mkdir()
    out = parent / "out"
    res = run(["--output", out, "--key", "id", "--schema", s, "--on-type-error", "fail",
               "--partition-by", "g", "--max-rows-per-file", "5", a])
    assert res.returncode != 0
    assert res.stderr.strip() != b""
    leftovers = [p.name for p in parent.iterdir() if p.name != "out"]
    assert leftovers == []
    if out.exists():
        assert tree(out) == []


def test_no_partition_flags_still_writes_single_file(tmp_path):
    a = write(tmp_path / "a.csv", "id\n2\n1\n")
    out = tmp_path / "merged.csv"
    run_ok(["--output", out, "--key", "id", a])
    assert out.is_file()
    assert out.read_bytes() == b"id\n1\n2\n"


# --------------------------------------------------------------------------
# Large inputs with small memory limit
# --------------------------------------------------------------------------


def test_large_partitioned_sharded_with_small_memory_limit(tmp_path):
    rng = random.Random(4242)
    pad = "p" * 60
    expected = {}
    paths = []
    for f in range(3):
        p = tmp_path / f"in{f}.csv"
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write("id,g,seq,pad\n")
            for i in range(25000):
                k = rng.randint(0, 100000)
                g = "abc"[rng.randint(0, 2)]
                fh.write(f"{k},{g},{f}-{i},{pad}\n")
                expected.setdefault(g, []).append((k, f, i))
        paths.append(p)
    s = schema_file(tmp_path, [("id", "int"), ("g", "string"), ("seq", "string"),
                               ("pad", "string")])
    spill = tmp_path / "spill"
    spill.mkdir()
    out = tmp_path / "out"
    res = run(["--output", out, "--key", "id", "--schema", s, "--partition-by", "g",
               "--max-rows-per-file", "10000", "--memory-limit-mb", "16",
               "--temp-dir", spill, *paths], timeout=55)
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    for g, exp in expected.items():
        exp.sort(key=lambda t: t[0])  # stable
        d = out / f"g={g}"
        files = sorted(x.name for x in d.iterdir())
        n_files = (len(exp) + 9999) // 10000
        assert files == [f"part-{i:05d}.csv" for i in range(n_files)]
        got = []
        for name in files:
            h, r = read_csv(d / name)
            assert h == ["id", "g", "seq", "pad"]
            assert len(r) <= 10000
            got.extend(r)
        assert [(int(r[0]), r[2]) for r in got] == [(k, f"{f}-{i}") for k, f, i in exp]
    assert list(spill.iterdir()) == []
