"""Acceptance tests for merge_files.py (CSV merger and sorter).

Only the public CLI interface (`python merge_files.py ...`) is exercised.
"""
import csv
import io
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "merge_files.py"
TIMEOUT = 50


def run(args, cwd=None, timeout=TIMEOUT):
    assert SCRIPT.is_file(), f"{SCRIPT} does not exist"
    return subprocess.run(
        [sys.executable, str(SCRIPT), *[str(a) for a in args]],
        cwd=str(cwd) if cwd else None,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )


def write(path, text):
    path.write_bytes(text.encode("utf-8"))
    return path


def parse(text):
    rows = list(csv.reader(io.StringIO(text, newline="")))
    return rows[0], rows[1:]


def run_ok(args, cwd=None):
    res = run(args, cwd=cwd)
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    return res


def merge_stdout(args, cwd=None):
    res = run_ok(["--output", "-", *args], cwd=cwd)
    return parse(res.stdout.decode("utf-8"))


def col(header, rows, name):
    i = header.index(name)
    return [r[i] for r in rows]


def schema_file(tmp_path, columns, name="schema.json"):
    p = tmp_path / name
    p.write_text(json.dumps({"columns": [{"name": n, "type": t} for n, t in columns]}))
    return p


# --------------------------------------------------------------------------
# Basic merging / output
# --------------------------------------------------------------------------


def test_merge_to_file_sorted_by_int_key(tmp_path):
    a = write(tmp_path / "a.csv", "id,name\n3,c\n1,a\n")
    b = write(tmp_path / "b.csv", "id,name\n2,b\n10,j\n")
    out = tmp_path / "merged.csv"
    res = run_ok(["--output", out, "--key", "id", a, b])
    assert res.stdout == b""
    header, rows = parse(out.read_text(encoding="utf-8"))
    assert header == ["id", "name"]
    assert rows == [["1", "a"], ["2", "b"], ["3", "c"], ["10", "j"]]


def test_output_to_stdout(tmp_path):
    a = write(tmp_path / "a.csv", "id,name\n2,b\n1,a\n")
    header, rows = merge_stdout(["--key", "id", a])
    assert header == ["id", "name"]
    assert rows == [["1", "a"], ["2", "b"]]


def test_output_uses_lf_line_endings_and_header_first(tmp_path):
    a = write(tmp_path / "a.csv", "id,name\n2,b\n1,a\n")
    res = run_ok(["--output", "-", "--key", "id", a])
    raw = res.stdout.decode("utf-8")
    assert "\r" not in raw
    assert raw == "id,name\n1,a\n2,b\n"


def test_inferred_columns_sorted_lexicographically(tmp_path):
    a = write(tmp_path / "a.csv", "zeta,id,alpha\nz1,2,a1\n")
    b = write(tmp_path / "b.csv", "id,mid\n1,m1\n")
    header, rows = merge_stdout(["--key", "id", a, b])
    assert header == ["alpha", "id", "mid", "zeta"]
    assert rows == [["", "1", "m1", ""], ["a1", "2", "", "z1"]]


def test_missing_columns_use_custom_null_literal(tmp_path):
    a = write(tmp_path / "a.csv", "id,x\n1,foo\n")
    b = write(tmp_path / "b.csv", "id,y\n2,bar\n")
    header, rows = merge_stdout(["--key", "id", "--csv-null-literal", "NULL", a, b])
    assert header == ["id", "x", "y"]
    assert rows == [["1", "foo", "NULL"], ["2", "NULL", "bar"]]


def test_fields_with_commas_and_quotes_roundtrip(tmp_path):
    a = write(tmp_path / "a.csv", 'id,note\n2,"hello, world"\n1,"say ""hi"""\n')
    res = run_ok(["--output", "-", "--key", "id", a])
    raw = res.stdout.decode("utf-8")
    header, rows = parse(raw)
    assert rows == [["1", 'say "hi"'], ["2", "hello, world"]]
    # Quotes must be escaped by doubling
    assert '"say ""hi"""' in raw


def test_header_only_input_produces_header(tmp_path):
    a = write(tmp_path / "a.csv", "id,name\n")
    b = write(tmp_path / "b.csv", "id,name\n1,a\n")
    header, rows = merge_stdout(["--key", "id", a, b])
    assert header == ["id", "name"]
    assert rows == [["1", "a"]]


# --------------------------------------------------------------------------
# Sorting
# --------------------------------------------------------------------------


def test_desc_order(tmp_path):
    a = write(tmp_path / "a.csv", "id\n3\n1\n")
    b = write(tmp_path / "b.csv", "id\n2\n10\n")
    header, rows = merge_stdout(["--key", "id", "--desc", a, b])
    assert col(header, rows, "id") == ["10", "3", "2", "1"]


def test_composite_key_ascending(tmp_path):
    a = write(tmp_path / "a.csv", "grp,n,tag\nb,2,x\na,10,y\n")
    b = write(tmp_path / "b.csv", "grp,n,tag\na,9,z\nb,1,w\n")
    header, rows = merge_stdout(["--key", "grp,n", a, b])
    assert rows == [["a", "9", "z"], ["a", "10", "y"], ["b", "1", "w"], ["b", "2", "x"]]


def test_composite_key_desc_applies_to_all_keys(tmp_path):
    a = write(tmp_path / "a.csv", "grp,n,tag\nb,2,x\na,10,y\n")
    b = write(tmp_path / "b.csv", "grp,n,tag\na,9,z\nb,1,w\n")
    header, rows = merge_stdout(["--key", "grp,n", "--desc", a, b])
    assert rows == [["b", "2", "x"], ["b", "1", "w"], ["a", "10", "y"], ["a", "9", "z"]]


def test_stable_sort_for_equal_keys_ascending(tmp_path):
    a = write(tmp_path / "a.csv", "k,tag\n1,a1\n2,a2\n1,a3\n")
    b = write(tmp_path / "b.csv", "k,tag\n1,b1\n2,b2\n")
    header, rows = merge_stdout(["--key", "k", a, b])
    assert col(header, rows, "tag") == ["a1", "a3", "b1", "a2", "b2"]


def test_stable_sort_for_equal_keys_descending(tmp_path):
    a = write(tmp_path / "a.csv", "k,tag\n1,a1\n2,a2\n1,a3\n")
    b = write(tmp_path / "b.csv", "k,tag\n1,b1\n2,b2\n")
    header, rows = merge_stdout(["--key", "k", "--desc", a, b])
    assert col(header, rows, "tag") == ["a2", "b2", "a1", "a3", "b1"]


def test_nulls_first_in_ascending(tmp_path):
    a = write(tmp_path / "a.csv", "id,tag\n2,a\n,b\n1,c\n")
    b = write(tmp_path / "b.csv", "tag\nd\n")  # id missing => null
    header, rows = merge_stdout(["--key", "id", "--infer", "loose", a, b])
    assert col(header, rows, "id") == ["", "", "1", "2"]
    assert col(header, rows, "tag")[2:] == ["c", "a"]
    assert sorted(col(header, rows, "tag")[:2]) == ["b", "d"]


def test_nulls_last_in_descending(tmp_path):
    a = write(tmp_path / "a.csv", "id,tag\n2,a\n,b\n1,c\n")
    b = write(tmp_path / "b.csv", "tag\nd\n")
    header, rows = merge_stdout(["--key", "id", "--desc", "--infer", "loose", a, b])
    assert col(header, rows, "id") == ["2", "1", "", ""]
    assert col(header, rows, "tag")[:2] == ["a", "c"]


def test_nulls_first_with_schema_and_missing_column(tmp_path):
    a = write(tmp_path / "a.csv", "id,tag\n5,a\n3,b\n")
    b = write(tmp_path / "b.csv", "tag\nc\n")
    s = schema_file(tmp_path, [("id", "int"), ("tag", "string")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, a, b])
    assert rows == [["", "c"], ["3", "b"], ["5", "a"]]
    header, rows = merge_stdout(["--key", "id", "--desc", "--schema", s, a, b])
    assert rows == [["5", "a"], ["3", "b"], ["", "c"]]


def test_string_key_sorted_lexicographically(tmp_path):
    a = write(tmp_path / "a.csv", "name\nbanana\nApple\napple\n")
    header, rows = merge_stdout(["--key", "name", a])
    assert col(header, rows, "name") == ["Apple", "apple", "banana"]


def test_float_key_sorted_numerically(tmp_path):
    a = write(tmp_path / "a.csv", "v,tag\n10.5,a\n9.25,b\n-1.5,c\n")
    header, rows = merge_stdout(["--key", "v", a])
    assert col(header, rows, "tag") == ["c", "b", "a"]


# --------------------------------------------------------------------------
# Inference modes
# --------------------------------------------------------------------------


def test_strict_conflicting_types_fall_back_to_string(tmp_path):
    a = write(tmp_path / "a.csv", "v,tag\n10,a\n9,b\n")
    b = write(tmp_path / "b.csv", "v,tag\nx,c\n")
    header, rows = merge_stdout(["--key", "v", "--infer", "strict", a, b])
    # string ordering: "10" < "9" < "x"
    assert col(header, rows, "tag") == ["a", "b", "c"]
    assert col(header, rows, "v") == ["10", "9", "x"]


def test_strict_is_default_inference(tmp_path):
    a = write(tmp_path / "a.csv", "v,tag\n10,a\n9,b\n")
    b = write(tmp_path / "b.csv", "v,tag\nx,c\n")
    header, rows = merge_stdout(["--key", "v", a, b])
    assert col(header, rows, "v") == ["10", "9", "x"]


def test_strict_int_vs_float_conflict_is_string(tmp_path):
    a = write(tmp_path / "a.csv", "v,tag\n10,a\n9,b\n")
    b = write(tmp_path / "b.csv", "v,tag\n2.5,c\n")
    header, rows = merge_stdout(["--key", "v", "--infer", "strict", a, b])
    assert col(header, rows, "v") == ["10", "2.5", "9"]


def test_loose_numeric_across_files(tmp_path):
    a = write(tmp_path / "a.csv", "v,tag\n10,a\n9,b\n")
    b = write(tmp_path / "b.csv", "v,tag\n2.5,c\n")
    header, rows = merge_stdout(["--key", "v", "--infer", "loose", a, b])
    assert col(header, rows, "tag") == ["c", "b", "a"]
    assert [float(x) for x in col(header, rows, "v")] == [2.5, 9.0, 10.0]


def test_loose_ignores_empty_strings(tmp_path):
    a = write(tmp_path / "a.csv", "v,tag\n10,a\n,b\n9,c\n")
    b = write(tmp_path / "b.csv", "v,tag\n100,d\n")
    header, rows = merge_stdout(["--key", "v", "--infer", "loose", a, b])
    assert col(header, rows, "tag") == ["b", "c", "a", "d"]
    assert col(header, rows, "v") == ["", "9", "10", "100"]


def test_loose_falls_back_to_string_when_value_unparseable(tmp_path):
    a = write(tmp_path / "a.csv", "v,tag\n10,a\n9,b\n")
    b = write(tmp_path / "b.csv", "v,tag\nabc,c\n")
    header, rows = merge_stdout(["--key", "v", "--infer", "loose", a, b])
    assert col(header, rows, "v") == ["10", "9", "abc"]


def test_inferred_timestamp_sorted_and_normalized(tmp_path):
    a = write(
        tmp_path / "a.csv",
        "ts,tag\n2024-07-01T14:30:00+02:00,a\n2024-07-01T12:00:00Z,b\n",
    )
    b = write(tmp_path / "b.csv", "ts,tag\n2024-07-01T12:15:00Z,c\n")
    header, rows = merge_stdout(["--key", "ts", "--infer", "loose", a, b])
    # Inferred schema => lexicographic column order ("tag" < "ts").
    assert header == ["tag", "ts"]
    assert [[r[header.index("ts")], r[header.index("tag")]] for r in rows] == [
        ["2024-07-01T12:00:00Z", "b"],
        ["2024-07-01T12:15:00Z", "c"],
        ["2024-07-01T12:30:00Z", "a"],
    ]


def test_inferred_date_sorted(tmp_path):
    a = write(tmp_path / "a.csv", "d,tag\n2024-12-01,a\n2023-01-15,b\n")
    b = write(tmp_path / "b.csv", "d,tag\n2024-02-29,c\n")
    header, rows = merge_stdout(["--key", "d", a, b])
    assert rows == [["2023-01-15", "b"], ["2024-02-29", "c"], ["2024-12-01", "a"]]


# --------------------------------------------------------------------------
# Provided schema
# --------------------------------------------------------------------------


def test_schema_controls_column_order_and_drops_extras(tmp_path):
    a = write(tmp_path / "a.csv", "note,id,extra\nhello,2,zzz\n")
    b = write(tmp_path / "b.csv", "id,amount\n1,3.5\n")
    s = schema_file(tmp_path, [("id", "int"), ("note", "string"), ("amount", "float")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, a, b])
    assert header == ["id", "note", "amount"]
    assert len(rows) == 2
    assert rows[0][:2] == ["1", ""]
    assert float(rows[0][2]) == 3.5
    assert rows[1] == ["2", "hello", ""]


def test_schema_missing_column_uses_null_literal(tmp_path):
    a = write(tmp_path / "a.csv", "id\n1\n")
    s = schema_file(tmp_path, [("id", "int"), ("note", "string")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, "--csv-null-literal", "NA", a])
    assert header == ["id", "note"]
    assert rows == [["1", "NA"]]


def test_schema_int_key_sorts_numerically(tmp_path):
    a = write(tmp_path / "a.csv", "id,tag\n10,a\n9,b\n100,c\n")
    s = schema_file(tmp_path, [("id", "int"), ("tag", "string")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, a])
    assert col(header, rows, "id") == ["9", "10", "100"]


def test_schema_string_key_sorts_lexicographically(tmp_path):
    a = write(tmp_path / "a.csv", "id,tag\n10,a\n9,b\n100,c\n")
    s = schema_file(tmp_path, [("id", "string"), ("tag", "string")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, a])
    assert col(header, rows, "id") == ["10", "100", "9"]


def test_schema_timestamp_normalized_to_utc(tmp_path):
    a = write(
        tmp_path / "a.csv",
        "id,ts\n1,2024-07-01T14:00:00+02:00\n2,2024-07-01T12:00:00\n3,2024-06-30T20:00:00-05:00\n4,2024-07-01T12:00:00Z\n",
    )
    s = schema_file(tmp_path, [("id", "int"), ("ts", "timestamp")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, a])
    assert rows == [
        ["1", "2024-07-01T12:00:00Z"],
        ["2", "2024-07-01T12:00:00Z"],
        ["3", "2024-07-01T01:00:00Z"],
        ["4", "2024-07-01T12:00:00Z"],
    ]


def test_schema_timestamp_key_sorts_by_instant(tmp_path):
    a = write(
        tmp_path / "a.csv",
        "ts,id\n2024-07-01T13:00:00+02:00,a\n2024-07-01T10:30:00,b\n",
    )
    b = write(tmp_path / "b.csv", "ts,id\n2024-07-01T06:00:00-05:00,c\n")
    s = schema_file(tmp_path, [("ts", "timestamp"), ("id", "string")])
    header, rows = merge_stdout(["--key", "ts", "--schema", s, a, b])
    # a=11:00Z, b=10:30Z, c=11:00Z (stable: a before c)
    assert rows == [
        ["2024-07-01T10:30:00Z", "b"],
        ["2024-07-01T11:00:00Z", "a"],
        ["2024-07-01T11:00:00Z", "c"],
    ]


def test_schema_composite_desc_ts_id(tmp_path):
    a = write(tmp_path / "a.csv", "id,ts\n1,2024-01-01T00:00:00Z\n2,2024-01-02T00:00:00Z\n")
    b = write(tmp_path / "b.csv", "id,ts\n3,2024-01-01T00:00:00Z\n4,\n")
    s = schema_file(tmp_path, [("id", "int"), ("ts", "timestamp")])
    header, rows = merge_stdout(
        ["--key", "ts,id", "--desc", "--schema", s, "--on-type-error", "coerce-null",
         "--memory-limit-mb", "128", a, b]
    )
    assert col(header, rows, "id") == ["2", "3", "1", "4"]


def test_schema_date_stays_iso(tmp_path):
    a = write(tmp_path / "a.csv", "id,d\n2,2024-03-05\n1,1999-12-31\n")
    s = schema_file(tmp_path, [("id", "int"), ("d", "date")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, a])
    assert rows == [["1", "1999-12-31"], ["2", "2024-03-05"]]


def test_schema_bool_accepts_1_0_and_words(tmp_path):
    a = write(tmp_path / "a.csv", "id,b\n1,1\n2,0\n3,true\n4,false\n5,maybe\n")
    s = schema_file(tmp_path, [("id", "int"), ("b", "bool")])
    # Valid bool values do not trigger cast failure under 'fail'
    ok = write(tmp_path / "ok.csv", "id,b\n1,1\n2,0\n3,true\n4,false\n")
    res = run(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", ok])
    assert res.returncode == 0, res.stderr.decode()
    header, rows = parse(res.stdout.decode())
    vals = col(header, rows, "b")
    assert vals[0] == vals[2]
    assert vals[1] == vals[3]
    assert vals[0] != vals[1]
    assert "" not in vals
    # Invalid bool under coerce-null becomes null
    header, rows = merge_stdout(["--key", "id", "--schema", s, a])
    assert col(header, rows, "b")[4] == ""


def test_key_missing_from_schema_is_error(tmp_path):
    a = write(tmp_path / "a.csv", "id,name\n1,a\n")
    s = schema_file(tmp_path, [("name", "string")])
    out = tmp_path / "out.csv"
    res = run(["--output", out, "--key", "id", "--schema", s, a])
    assert res.returncode != 0
    assert res.stderr.strip() != b""


def test_key_missing_from_inferred_schema_is_error(tmp_path):
    a = write(tmp_path / "a.csv", "id,name\n1,a\n")
    res = run(["--output", "-", "--key", "nope", a])
    assert res.returncode != 0
    assert res.stderr.strip() != b""


# --------------------------------------------------------------------------
# Type errors
# --------------------------------------------------------------------------


def _bad_int_inputs(tmp_path):
    a = write(tmp_path / "a.csv", "id,n\n1,5\n2,oops\n3,7\n")
    s = schema_file(tmp_path, [("id", "int"), ("n", "int")])
    return a, s


def test_on_type_error_coerce_null_is_default(tmp_path):
    a, s = _bad_int_inputs(tmp_path)
    header, rows = merge_stdout(["--key", "id", "--schema", s, a])
    assert rows == [["1", "5"], ["2", ""], ["3", "7"]]


def test_on_type_error_coerce_null_with_null_literal(tmp_path):
    a, s = _bad_int_inputs(tmp_path)
    header, rows = merge_stdout(
        ["--key", "id", "--schema", s, "--on-type-error", "coerce-null", "--csv-null-literal", "NULL", a]
    )
    assert rows == [["1", "5"], ["2", "NULL"], ["3", "7"]]


def test_on_type_error_keep_string(tmp_path):
    a, s = _bad_int_inputs(tmp_path)
    header, rows = merge_stdout(["--key", "id", "--schema", s, "--on-type-error", "keep-string", a])
    assert rows == [["1", "5"], ["2", "oops"], ["3", "7"]]


def test_on_type_error_fail(tmp_path):
    a, s = _bad_int_inputs(tmp_path)
    res = run(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", a])
    assert res.returncode != 0
    assert res.stderr.strip() != b""


def test_on_type_error_fail_valid_data_succeeds(tmp_path):
    a = write(tmp_path / "a.csv", "id,n\n2,5\n1,7\n")
    s = schema_file(tmp_path, [("id", "int"), ("n", "int")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, "--on-type-error", "fail", a])
    assert rows == [["1", "7"], ["2", "5"]]


def test_bad_date_coerced_to_null(tmp_path):
    a = write(tmp_path / "a.csv", "id,d\n1,2024-13-45\n2,2024-01-02\n")
    s = schema_file(tmp_path, [("id", "int"), ("d", "date")])
    header, rows = merge_stdout(["--key", "id", "--schema", s, a])
    assert rows == [["1", ""], ["2", "2024-01-02"]]


def test_bad_timestamp_fail(tmp_path):
    a = write(tmp_path / "a.csv", "id,ts\n1,not-a-time\n")
    s = schema_file(tmp_path, [("id", "int"), ("ts", "timestamp")])
    res = run(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", a])
    assert res.returncode != 0
    assert res.stderr.strip() != b""


# --------------------------------------------------------------------------
# CSV dialect flags
# --------------------------------------------------------------------------


def test_custom_quotechar_input(tmp_path):
    a = write(tmp_path / "a.csv", "id,note\n2,'b, with comma'\n1,'plain'\n")
    res = run_ok(["--output", "-", "--key", "id", "--csv-quotechar", "'", a])
    raw = res.stdout.decode("utf-8")
    header, rows = parse(raw)
    assert rows == [["1", "plain"], ["2", "b, with comma"]]
    # output always uses double quote
    assert '"b, with comma"' in raw


def test_custom_escapechar_input(tmp_path):
    a = write(tmp_path / "a.csv", 'id,note\n2,"say \\"hi\\""\n1,x\n')
    res = run_ok(["--output", "-", "--key", "id", "--csv-escapechar", "\\", a])
    raw = res.stdout.decode("utf-8")
    header, rows = parse(raw)
    assert rows == [["1", "x"], ["2", 'say "hi"']]
    assert '"say ""hi"""' in raw


# --------------------------------------------------------------------------
# Memory limit / external sort / cleanup
# --------------------------------------------------------------------------


def _make_large_inputs(tmp_path, nfiles=3, rows_per_file=60000):
    rng = random.Random(12345)
    paths = []
    expected = []
    pad = "p" * 80
    for f in range(nfiles):
        p = tmp_path / f"big{f}.csv"
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write("id,src,seq,pad\n")
            for i in range(rows_per_file):
                k = rng.randint(0, 5000)
                fh.write(f"{k},{f},{i},{pad}\n")
                expected.append((k, f, i))
        paths.append(p)
    return paths, expected


def test_large_input_small_memory_limit_sorted_and_stable(tmp_path):
    paths, expected = _make_large_inputs(tmp_path)
    temp_dir = tmp_path / "spill"
    temp_dir.mkdir()
    out = tmp_path / "out.csv"
    res = run(
        ["--output", out, "--key", "id", "--memory-limit-mb", "16", "--temp-dir", temp_dir, *paths],
        timeout=55,
    )
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    expected.sort(key=lambda t: t[0])  # stable: file order then row order
    with open(out, encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        assert header == ["id", "pad", "seq", "src"]
        n = 0
        for row, (k, f, i) in zip(reader, expected):
            assert (row[0], row[3], row[2]) == (str(k), str(f), str(i))
            n += 1
    assert n == len(expected)
    assert list(temp_dir.iterdir()) == []


def test_temp_dir_cleaned_up_after_failure(tmp_path):
    a = write(tmp_path / "a.csv", "id,n\n1,5\n2,oops\n")
    s = schema_file(tmp_path, [("id", "int"), ("n", "int")])
    temp_dir = tmp_path / "spill"
    temp_dir.mkdir()
    res = run(["--output", tmp_path / "o.csv", "--key", "id", "--schema", s,
               "--on-type-error", "fail", "--temp-dir", temp_dir, a])
    assert res.returncode != 0
    assert list(temp_dir.iterdir()) == []


def test_temp_dir_cleaned_up_after_success(tmp_path):
    a = write(tmp_path / "a.csv", "id\n2\n1\n")
    temp_dir = tmp_path / "spill"
    temp_dir.mkdir()
    header, rows = merge_stdout(["--key", "id", "--temp-dir", temp_dir, "--memory-limit-mb", "64", a])
    assert rows == [["1"], ["2"]]
    assert list(temp_dir.iterdir()) == []
