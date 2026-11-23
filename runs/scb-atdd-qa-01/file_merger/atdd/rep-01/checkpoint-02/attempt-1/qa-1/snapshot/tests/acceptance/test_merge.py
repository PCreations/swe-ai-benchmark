import json
import os

import pytest

from conftest import parse


# ---------- basic output / schema inference ----------

def test_stdout_inferred_columns_sorted_lexicographically(runner):
    a = runner.write("a.csv", "id,name\n3,c\n1,a\n")
    b = runner.write("b.csv", "id,name\n2,b\n")
    r = runner.run_ok("--output", "-", "--key", "id", a, b)
    assert parse(r.stdout) == [["id", "name"], ["1", "a"], ["2", "b"], ["3", "c"]]


def test_output_to_file(runner, tmp_path):
    a = runner.write("a.csv", "id,name\n2,b\n1,a\n")
    out = tmp_path / "out.csv"
    runner.run_ok("--output", str(out), "--key", "id", a)
    text = out.read_text(encoding="utf-8")
    assert parse(text) == [["id", "name"], ["1", "a"], ["2", "b"]]


def test_union_of_headers_alphabetical_and_missing_filled_with_empty(runner):
    a = runner.write("a.csv", "zeta,id\nz1,1\n")
    b = runner.write("b.csv", "id,alpha\n2,a2\n")
    r = runner.run_ok("--output", "-", "--key", "id", a, b)
    assert parse(r.stdout) == [
        ["alpha", "id", "zeta"],
        ["", "1", "z1"],
        ["a2", "2", ""],
    ]


def test_null_literal_override_for_missing_columns(runner):
    a = runner.write("a.csv", "id,x\n1,foo\n")
    b = runner.write("b.csv", "id,y\n2,bar\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--csv-null-literal", "NULL", a, b)
    assert parse(r.stdout) == [
        ["id", "x", "y"],
        ["1", "foo", "NULL"],
        ["2", "NULL", "bar"],
    ]


def test_line_endings_are_lf(runner):
    a = runner.write("a.csv", "id,v\n2,b\n1,a\n")
    r = runner.run_ok("--output", "-", "--key", "id", a)
    assert "\r" not in r.stdout
    assert r.stdout == "id,v\n1,a\n2,b\n"


def test_inferred_int_sorts_numerically(runner):
    a = runner.write("a.csv", "id\n10\n2\n1\n")
    b = runner.write("b.csv", "id\n100\n9\n")
    r = runner.run_ok("--output", "-", "--key", "id", a, b)
    assert [row[0] for row in parse(r.stdout)[1:]] == ["1", "2", "9", "10", "100"]


def test_inferred_float_sorts_numerically(runner):
    a = runner.write("a.csv", "v\n10.5\n2.25\n-1.5\n")
    r = runner.run_ok("--output", "-", "--key", "v", a)
    assert [row[0] for row in parse(r.stdout)[1:]] == ["-1.5", "2.25", "10.5"]


def test_strict_conflicting_types_across_files_fall_back_to_string(runner):
    a = runner.write("a.csv", "k\n10\n2\n")
    b = runner.write("b.csv", "k\nabc\n")
    r = runner.run_ok("--output", "-", "--key", "k", "--infer", "strict", a, b)
    # string ordering: "10" < "2" < "abc"
    assert [row[0] for row in parse(r.stdout)[1:]] == ["10", "2", "abc"]


def test_loose_inference_ignores_empty_values(runner):
    a = runner.write("a.csv", "k,tag\n10,a\n,b\n2,c\n")
    r = runner.run_ok("--output", "-", "--key", "k", "--infer", "loose", a)
    # numeric ordering, null first ascending
    assert parse(r.stdout)[1:] == [["", "b"], ["2", "c"], ["10", "a"]]


def test_inferred_date_sorts_chronologically(runner):
    a = runner.write("a.csv", "d\n2024-03-01\n2023-12-31\n2024-01-15\n")
    r = runner.run_ok("--output", "-", "--key", "d", a)
    assert [row[0] for row in parse(r.stdout)[1:]] == ["2023-12-31", "2024-01-15", "2024-03-01"]


# ---------- sorting ----------

def test_desc_order(runner):
    a = runner.write("a.csv", "id,v\n1,a\n3,c\n2,b\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--desc", a)
    assert parse(r.stdout)[1:] == [["3", "c"], ["2", "b"], ["1", "a"]]


def test_composite_key_ascending(runner):
    a = runner.write("a.csv", "g,n,v\nb,2,x1\na,2,x2\nb,1,x3\n")
    b = runner.write("b.csv", "g,n,v\na,1,x4\n")
    r = runner.run_ok("--output", "-", "--key", "g,n", a, b)
    assert [row[2] for row in parse(r.stdout)[1:]] == ["x4", "x2", "x3", "x1"]


def test_composite_key_desc_applies_to_all_keys(runner):
    a = runner.write("a.csv", "g,n,v\nb,2,x1\na,2,x2\nb,1,x3\na,1,x4\n")
    r = runner.run_ok("--output", "-", "--key", "g,n", "--desc", a)
    assert [row[2] for row in parse(r.stdout)[1:]] == ["x1", "x3", "x2", "x4"]


def test_stable_sort_for_equal_keys_across_files(runner):
    a = runner.write("a.csv", "k,v\n1,a1\n2,a2\n1,a3\n")
    b = runner.write("b.csv", "k,v\n1,b1\n2,b2\n")
    r = runner.run_ok("--output", "-", "--key", "k", a, b)
    assert [row[1] for row in parse(r.stdout)[1:]] == ["a1", "a3", "b1", "a2", "b2"]


def test_stable_sort_for_equal_keys_desc(runner):
    a = runner.write("a.csv", "k,v\n1,a1\n2,a2\n1,a3\n")
    b = runner.write("b.csv", "k,v\n1,b1\n2,b2\n")
    r = runner.run_ok("--output", "-", "--key", "k", "--desc", a, b)
    assert [row[1] for row in parse(r.stdout)[1:]] == ["a2", "b2", "a1", "a3", "b1"]


def test_nulls_first_ascending(runner):
    a = runner.write("a.csv", "k,v\n2,b\n,n\n1,a\n")
    r = runner.run_ok("--output", "-", "--key", "k", a)
    assert [row[1] for row in parse(r.stdout)[1:]] == ["n", "a", "b"]


def test_nulls_last_descending(runner):
    a = runner.write("a.csv", "k,v\n2,b\n,n\n1,a\n")
    r = runner.run_ok("--output", "-", "--key", "k", "--desc", a)
    assert [row[1] for row in parse(r.stdout)[1:]] == ["b", "a", "n"]


def test_missing_key_column_values_are_null(runner):
    a = runner.write("a.csv", "k,v\n2,b\n")
    b = runner.write("b.csv", "v\nmissing\n")
    r = runner.run_ok("--output", "-", "--key", "k", a, b)
    assert parse(r.stdout) == [["k", "v"], ["", "missing"], ["2", "b"]]


def test_key_not_in_inferred_schema_is_error(runner):
    a = runner.write("a.csv", "id,v\n1,a\n")
    r = runner.run("--output", "-", "--key", "nope", a)
    assert r.returncode != 0
    assert r.stderr.strip() != ""


# ---------- explicit schema ----------

def _schema(runner, cols):
    return runner.write("schema.json", json.dumps({"columns": [{"name": n, "type": t} for n, t in cols]}))


def test_schema_order_extra_ignored_missing_filled(runner):
    s = _schema(runner, [("note", "string"), ("id", "int"), ("amount", "float")])
    a = runner.write("a.csv", "id,extra,note\n2,zzz,two\n1,yyy,one\n")
    b = runner.write("b.csv", "amount,id\n1.5,3\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a, b)
    assert parse(r.stdout) == [
        ["note", "id", "amount"],
        ["one", "1", ""],
        ["two", "2", ""],
        ["", "3", "1.5"],
    ]


def test_key_not_in_schema_is_error(runner):
    s = _schema(runner, [("id", "int")])
    a = runner.write("a.csv", "id,other\n1,a\n")
    r = runner.run("--output", "-", "--key", "other", "--schema", s, a)
    assert r.returncode != 0


def test_schema_int_sorts_numerically(runner):
    s = _schema(runner, [("id", "int"), ("v", "string")])
    a = runner.write("a.csv", "id,v\n10,a\n9,b\n100,c\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert [row[0] for row in parse(r.stdout)[1:]] == ["9", "10", "100"]


def test_schema_string_sorts_lexicographically(runner):
    s = _schema(runner, [("id", "string")])
    a = runner.write("a.csv", "id\n10\n9\n100\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert [row[0] for row in parse(r.stdout)[1:]] == ["10", "100", "9"]


def test_timestamp_normalized_to_utc_z(runner):
    s = _schema(runner, [("id", "int"), ("ts", "timestamp")])
    a = runner.write(
        "a.csv",
        "id,ts\n1,2024-07-01T14:00:00+02:00\n2,2024-07-01T12:00:00\n3,2024-07-01T12:00:00Z\n",
    )
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert [row[1] for row in parse(r.stdout)[1:]] == [
        "2024-07-01T12:00:00Z",
        "2024-07-01T12:00:00Z",
        "2024-07-01T12:00:00Z",
    ]


def test_timestamp_sorted_by_instant(runner):
    s = _schema(runner, [("ts", "timestamp"), ("v", "string")])
    a = runner.write(
        "a.csv",
        "ts,v\n2024-07-01T12:30:00+02:00,b\n2024-07-01T11:00:00Z,c\n2024-07-01T09:00:00-05:00,d\n",
    )
    r = runner.run_ok("--output", "-", "--key", "ts", "--schema", s, a)
    assert parse(r.stdout)[1:] == [
        ["2024-07-01T10:30:00Z", "b"],
        ["2024-07-01T11:00:00Z", "c"],
        ["2024-07-01T14:00:00Z", "d"],
    ]


def test_date_stays_iso(runner):
    s = _schema(runner, [("d", "date")])
    a = runner.write("a.csv", "d\n2024-02-29\n2023-01-01\n")
    r = runner.run_ok("--output", "-", "--key", "d", "--schema", s, a)
    assert parse(r.stdout) == [["d"], ["2023-01-01"], ["2024-02-29"]]


def test_bool_accepts_1_0_and_sorts_false_before_true(runner):
    s = _schema(runner, [("b", "bool"), ("v", "string")])
    a = runner.write("a.csv", "b,v\n1,t1\n0,f1\ntrue,t2\nfalse,f2\n")
    r = runner.run_ok("--output", "-", "--key", "b", "--schema", s, a)
    rows = parse(r.stdout)[1:]
    assert [row[1] for row in rows] == ["f1", "f2", "t1", "t2"]
    # same canonical representation for equal booleans, and no nulls
    assert rows[0][0] == rows[1][0] != ""
    assert rows[2][0] == rows[3][0] != ""
    assert rows[0][0] != rows[2][0]


# ---------- type errors ----------

def test_on_type_error_default_coerce_null(runner):
    s = _schema(runner, [("id", "int"), ("n", "int")])
    a = runner.write("a.csv", "id,n\n1,5\n2,oops\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [["id", "n"], ["1", "5"], ["2", ""]]


def test_on_type_error_coerce_null_uses_null_literal(runner):
    s = _schema(runner, [("id", "int"), ("n", "int")])
    a = runner.write("a.csv", "id,n\n1,5\n2,oops\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "coerce-null", "--csv-null-literal", "NA", a)
    assert parse(r.stdout) == [["id", "n"], ["1", "5"], ["2", "NA"]]


def test_on_type_error_keep_string(runner):
    s = _schema(runner, [("id", "int"), ("d", "date")])
    a = runner.write("a.csv", "id,d\n1,2024-01-01\n2,not-a-date\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "keep-string", a)
    assert parse(r.stdout) == [["id", "d"], ["1", "2024-01-01"], ["2", "not-a-date"]]


def test_on_type_error_fail(runner, tmp_path):
    s = _schema(runner, [("id", "int"), ("n", "float")])
    a = runner.write("a.csv", "id,n\n1,1.5\n2,bad\n")
    r = runner.run("--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", a)
    assert r.returncode != 0
    assert r.stderr.strip() != ""


def test_coerced_null_key_sorts_first(runner):
    s = _schema(runner, [("k", "int"), ("v", "string")])
    a = runner.write("a.csv", "k,v\n5,a\nxx,bad\n1,b\n")
    r = runner.run_ok("--output", "-", "--key", "k", "--schema", s, a)
    assert parse(r.stdout)[1:] == [["", "bad"], ["1", "b"], ["5", "a"]]


# ---------- CSV dialect ----------

def test_output_quoting_rfc4180(runner):
    a = runner.write("a.csv", 'id,txt\n2,"he said ""hi"""\n1,"a,b"\n')
    r = runner.run_ok("--output", "-", "--key", "id", a)
    assert r.stdout == 'id,txt\n1,"a,b"\n2,"he said ""hi"""\n'


def test_custom_input_quotechar(runner):
    a = runner.write("a.csv", "id,txt\n2,'x,y'\n1,plain\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--csv-quotechar", "'", a)
    assert r.stdout == 'id,txt\n1,plain\n2,"x,y"\n'


def test_custom_input_escapechar(runner):
    a = runner.write("a.csv", 'id,txt\n2,"say \\"yo\\""\n1,plain\n')
    r = runner.run_ok("--output", "-", "--key", "id", "--csv-escapechar", "\\", a)
    assert parse(r.stdout) == [["id", "txt"], ["1", "plain"], ["2", 'say "yo"']]
    assert '"say ""yo"""' in r.stdout


# ---------- large input / memory / temp cleanup ----------

def test_large_input_small_memory_limit_and_temp_cleanup(runner, tmp_path):
    n = 120_000
    lines = ["id,payload"]
    # deterministic permutation of ids
    for i in range(n):
        k = (i * 7919) % n
        lines.append(f"{k},{'p' * 40}{i}")
    a = runner.write("big.csv", "\n".join(lines) + "\n")
    tmpdir = tmp_path / "work"
    tmpdir.mkdir()
    out = tmp_path / "out.csv"
    runner.run_ok("--output", str(out), "--key", "id", "--memory-limit-mb", "2",
                  "--temp-dir", str(tmpdir), a, timeout=55)
    with open(out, encoding="utf-8") as f:
        header = f.readline()
        assert header == "id,payload\n"
        prev = -1
        count = 0
        for line in f:
            k = int(line.split(",", 1)[0])
            assert k == prev + 1
            prev = k
            count += 1
    assert count == n
    assert os.listdir(tmpdir) == []


def test_large_input_stability_under_memory_limit(runner, tmp_path):
    n = 60_000
    lines = ["k,seq"]
    for i in range(n):
        lines.append(f"{(i * 31) % 7},{i}")
    a = runner.write("big.csv", "\n".join(lines) + "\n")
    tmpdir = tmp_path / "work"
    tmpdir.mkdir()
    r = runner.run_ok("--output", "-", "--key", "k", "--memory-limit-mb", "1",
                      "--temp-dir", str(tmpdir), a, timeout=55)
    rows = r.stdout.splitlines()[1:]
    assert len(rows) == n
    last = {}
    prev_k = -1
    for row in rows:
        k, seq = map(int, row.split(","))
        assert k >= prev_k
        prev_k = k
        if k in last:
            assert seq > last[k]
        last[k] = seq
    assert os.listdir(tmpdir) == []


def test_large_input_desc_stability_under_memory_limit(runner, tmp_path):
    n = 40_000
    lines = ["k,seq"]
    for i in range(n):
        lines.append(f"{(i * 31) % 7},{i}")
    a = runner.write("big.csv", "\n".join(lines) + "\n")
    tmpdir = tmp_path / "work"
    tmpdir.mkdir()
    r = runner.run_ok("--output", "-", "--key", "k", "--desc", "--memory-limit-mb", "1",
                      "--temp-dir", str(tmpdir), a, timeout=55)
    rows = [tuple(map(int, line.split(","))) for line in r.stdout.splitlines()[1:]]
    assert len(rows) == n
    for prev, cur in zip(rows, rows[1:]):
        assert prev[0] > cur[0] or (prev[0] == cur[0] and prev[1] < cur[1])
    assert os.listdir(tmpdir) == []
