import os

import pytest


def ok(res):
    assert res.returncode == 0, f"exit={res.returncode}\nstderr:\n{res.stderr}"
    return res


# ---------------------------------------------------------------- basics


def test_infer_union_header_sorted_and_rows_sorted(run, write_file):
    a = write_file("a.csv", "id,name\n3,carol\n1,alice\n")
    b = write_file("b.csv", "id,city\n2,paris\n")
    res = ok(run(["--key", "id"], [a, b]))
    assert res.rows == [
        ["city", "id", "name"],
        ["", "1", "alice"],
        ["paris", "2", ""],
        ["", "3", "carol"],
    ]


def test_output_uses_lf_line_endings_and_header_first(run, write_file):
    a = write_file("a.csv", "id,v\n2,b\n1,a\n")
    res = ok(run(["--key", "id"], [a]))
    assert res.text == "id,v\n1,a\n2,b\n"


def test_output_to_stdout(run, write_file):
    a = write_file("a.csv", "id,v\n2,b\n1,a\n")
    res = ok(run(["--key", "id"], [a], stdout=True))
    assert res.stdout == "id,v\n1,a\n2,b\n"


def test_inferred_int_sorts_numerically(run, write_file):
    a = write_file("a.csv", "id\n10\n9\n100\n")
    b = write_file("b.csv", "id\n-5\n20\n")
    res = ok(run(["--key", "id"], [a, b]))
    assert [r[0] for r in res.rows[1:]] == ["-5", "9", "10", "20", "100"]


def test_inferred_float_sorts_numerically(run, write_file):
    a = write_file("a.csv", "x\n10.5\n9.25\n")
    b = write_file("b.csv", "x\n100.5\n-1.5\n")
    res = ok(run(["--key", "x"], [a, b]))
    assert [r[0] for r in res.rows[1:]] == ["-1.5", "9.25", "10.5", "100.5"]


def test_string_key_sorts_lexicographically(run, write_file):
    a = write_file("a.csv", "name\nbob\nAlice\nalice\n")
    res = ok(run(["--key", "name"], [a]))
    assert [r[0] for r in res.rows[1:]] == ["Alice", "alice", "bob"]


def test_desc_order(run, write_file):
    a = write_file("a.csv", "id,v\n1,a\n3,c\n")
    b = write_file("b.csv", "id,v\n2,b\n10,z\n")
    res = ok(run(["--key", "id", "--desc"], [a, b]))
    assert [r[0] for r in res.rows[1:]] == ["10", "3", "2", "1"]


def test_composite_key_ascending(run, write_file):
    a = write_file("a.csv", "g,n,tag\nb,2,x1\na,10,x2\nb,1,x3\na,9,x4\n")
    res = ok(run(["--key", "g,n"], [a]))
    assert res.rows[1:] == [
        ["a", "9", "x4"],
        ["a", "10", "x2"],
        ["b", "1", "x3"],
        ["b", "2", "x1"],
    ]


def test_composite_key_desc_applies_to_all_keys(run, write_file):
    a = write_file("a.csv", "g,n,tag\nb,2,x1\na,10,x2\nb,1,x3\na,9,x4\n")
    res = ok(run(["--key", "g,n", "--desc"], [a]))
    assert res.rows[1:] == [
        ["b", "2", "x1"],
        ["b", "1", "x3"],
        ["a", "10", "x2"],
        ["a", "9", "x4"],
    ]


def test_stable_for_equal_keys_across_files(run, write_file):
    a = write_file("a.csv", "k,tag\n1,a1\n2,a2\n1,a3\n")
    b = write_file("b.csv", "k,tag\n1,b1\n2,b2\n")
    res = ok(run(["--key", "k"], [a, b]))
    assert res.rows[1:] == [
        ["1", "a1"], ["1", "a3"], ["1", "b1"], ["2", "a2"], ["2", "b2"],
    ]


def test_stable_for_equal_keys_desc(run, write_file):
    a = write_file("a.csv", "k,tag\n1,a1\n2,a2\n1,a3\n")
    b = write_file("b.csv", "k,tag\n1,b1\n2,b2\n")
    res = ok(run(["--key", "k", "--desc"], [a, b]))
    assert res.rows[1:] == [
        ["2", "a2"], ["2", "b2"], ["1", "a1"], ["1", "a3"], ["1", "b1"],
    ]


# ---------------------------------------------------------------- nulls


def test_nulls_first_ascending(run, write_file):
    a = write_file("a.csv", "k,tag\n2,a\n,b\n1,c\n")
    b = write_file("b.csv", "tag\nd\n")  # k missing -> null
    res = ok(run(["--key", "k", "--infer", "loose"], [a, b]))
    assert [r[1] for r in res.rows[1:]] == ["b", "d", "c", "a"]


def test_nulls_last_descending(run, write_file):
    a = write_file("a.csv", "k,tag\n2,a\n,b\n1,c\n")
    b = write_file("b.csv", "tag\nd\n")
    res = ok(run(["--key", "k", "--infer", "loose", "--desc"], [a, b]))
    assert [r[1] for r in res.rows[1:]] == ["a", "c", "b", "d"]


def test_null_literal_override_for_missing_columns(run, write_file):
    a = write_file("a.csv", "id,a\n1,x\n")
    b = write_file("b.csv", "id,b\n2,y\n")
    res = ok(run(["--key", "id", "--csv-null-literal", "NULL"], [a, b]))
    assert res.text == "a,b,id\nx,NULL,1\nNULL,y,2\n"


# ---------------------------------------------------------------- inference


def test_strict_conflicting_types_across_files_fall_back_to_string(run, write_file):
    a = write_file("a.csv", "k\n10\n9\n")
    b = write_file("b.csv", "k\nabc\n")
    res = ok(run(["--key", "k", "--infer", "strict"], [a, b]))
    assert [r[0] for r in res.rows[1:]] == ["10", "9", "abc"]


def test_default_infer_is_strict(run, write_file):
    a = write_file("a.csv", "k\n10\n9\n")
    b = write_file("b.csv", "k\nabc\n")
    res = ok(run(["--key", "k"], [a, b]))
    assert [r[0] for r in res.rows[1:]] == ["10", "9", "abc"]


def test_loose_numeric_with_empty_values(run, write_file):
    a = write_file("a.csv", "k,tag\n10,a\n,b\n")
    b = write_file("b.csv", "k,tag\n9,c\n100,d\n")
    res = ok(run(["--key", "k", "--infer", "loose"], [a, b]))
    assert [r[1] for r in res.rows[1:]] == ["b", "c", "a", "d"]


def test_loose_non_parsing_value_falls_back_to_string(run, write_file):
    a = write_file("a.csv", "k\n10\n9\n")
    b = write_file("b.csv", "k\nzzz\n")
    res = ok(run(["--key", "k", "--infer", "loose"], [a, b]))
    assert [r[0] for r in res.rows[1:]] == ["10", "9", "zzz"]


def test_inferred_date_column_sorts_chronologically(run, write_file):
    a = write_file("a.csv", "d\n2024-03-01\n2023-12-31\n")
    b = write_file("b.csv", "d\n2024-01-15\n")
    res = ok(run(["--key", "d"], [a, b]))
    assert [r[0] for r in res.rows[1:]] == ["2023-12-31", "2024-01-15", "2024-03-01"]


# ---------------------------------------------------------------- schema


def test_schema_column_order_extra_ignored_missing_filled(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "name", "type": "string"},
        {"name": "id", "type": "int"},
        {"name": "zip", "type": "string"},
    ]})
    a = write_file("a.csv", "id,name,extra\n2,bob,e1\n1,amy,e2\n")
    b = write_file("b.csv", "name,id,zip\ncid,3,75001\n")
    res = ok(run(["--key", "id", "--schema", schema], [a, b]))
    assert res.text == "name,id,zip\namy,1,\nbob,2,\ncid,3,75001\n"


def test_schema_int_type_sorts_numerically(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
    ]})
    a = write_file("a.csv", "id\n10\n9\n100\n")
    res = ok(run(["--key", "id", "--schema", schema], [a]))
    assert [r[0] for r in res.rows[1:]] == ["9", "10", "100"]


def test_schema_string_type_sorts_lexicographically(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "string"},
    ]})
    a = write_file("a.csv", "id\n10\n9\n100\n")
    res = ok(run(["--key", "id", "--schema", schema], [a]))
    assert [r[0] for r in res.rows[1:]] == ["10", "100", "9"]


def test_schema_timestamp_normalized_to_utc_z(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "ts", "type": "timestamp"},
    ]})
    a = write_file(
        "a.csv",
        "id,ts\n"
        "1,2024-07-01T14:00:00+02:00\n"
        "2,2024-07-01T12:00:00\n"
        "3,2024-07-01T12:00:00Z\n"
        "4,2024-06-30T23:30:00-01:00\n",
    )
    res = ok(run(["--key", "id", "--schema", schema], [a]))
    assert res.rows[1:] == [
        ["1", "2024-07-01T12:00:00Z"],
        ["2", "2024-07-01T12:00:00Z"],
        ["3", "2024-07-01T12:00:00Z"],
        ["4", "2024-07-01T00:30:00Z"],
    ]


def test_schema_timestamp_key_sorts_by_instant(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "ts", "type": "timestamp"},
        {"name": "tag", "type": "string"},
    ]})
    a = write_file(
        "a.csv",
        "ts,tag\n"
        "2024-07-01T10:00:00+05:00,a\n"  # 05:00Z
        "2024-07-01T06:00:00Z,b\n"  # 06:00Z
        "2024-07-01T01:00:00-03:00,c\n",  # 04:00Z
    )
    res = ok(run(["--key", "ts", "--schema", schema], [a]))
    assert [r[1] for r in res.rows[1:]] == ["c", "a", "b"]


def test_schema_composite_desc_key(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "ts", "type": "timestamp"},
    ]})
    a = write_file("a.csv", "id,ts\n1,2024-01-01T00:00:00Z\n2,2024-01-02T00:00:00Z\n")
    b = write_file("b.csv", "id,ts\n3,2024-01-01T00:00:00Z\n")
    res = ok(run(["--key", "ts,id", "--desc", "--schema", schema], [a, b]))
    assert [r[0] for r in res.rows[1:]] == ["2", "3", "1"]


def test_schema_date_kept_as_is(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "d", "type": "date"},
    ]})
    a = write_file("a.csv", "d\n2024-02-29\n2023-01-05\n")
    res = ok(run(["--key", "d", "--schema", schema], [a]))
    assert res.text == "d\n2023-01-05\n2024-02-29\n"


def test_cast_failure_default_coerce_null(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "n", "type": "int"},
        {"name": "d", "type": "date"},
    ]})
    a = write_file("a.csv", "id,n,d\n1,abc,2024-13-01\n2,5,2024-01-01\n")
    res = ok(run(["--key", "id", "--schema", schema], [a]))
    assert res.text == "id,n,d\n1,,\n2,5,2024-01-01\n"


def test_cast_failure_explicit_coerce_null_with_null_literal(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "n", "type": "float"},
    ]})
    a = write_file("a.csv", "id,n\n1,oops\n")
    res = ok(run(["--key", "id", "--schema", schema, "--on-type-error",
                  "coerce-null", "--csv-null-literal", "NA"], [a]))
    assert res.text == "id,n\n1,NA\n"


def test_cast_failure_keep_string(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "n", "type": "int"},
    ]})
    a = write_file("a.csv", "id,n\n1,abc\n2,7\n")
    res = ok(run(["--key", "id", "--schema", schema, "--on-type-error",
                  "keep-string"], [a]))
    assert res.text == "id,n\n1,abc\n2,7\n"


def test_cast_failure_fail_exits_nonzero(run, write_file, tmp_path):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "n", "type": "int"},
    ]})
    a = write_file("a.csv", "id,n\n1,abc\n2,7\n")
    control = run(["--key", "id", "--schema", schema, "--on-type-error", "keep-string"], [a])
    ok(control)
    res = run(["--key", "id", "--schema", schema, "--on-type-error", "fail"], [a])
    assert res.returncode != 0
    assert res.stderr.strip() != ""


def test_fail_mode_succeeds_when_all_cast(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "b", "type": "bool"},
    ]})
    a = write_file("a.csv", "id,b\n2,1\n1,0\n")
    res = run(["--key", "id", "--schema", schema, "--on-type-error", "fail"], [a])
    assert res.returncode == 0, res.stderr
    assert [r[0] for r in res.rows[1:]] == ["1", "2"]


def test_bool_accepts_standard_and_numeric_values(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "b", "type": "bool"},
    ]})
    a = write_file("a.csv", "id,b\n1,true\n2,false\n3,1\n4,0\n5,maybe\n")
    res = ok(run(["--key", "id", "--schema", schema], [a]))
    vals = [r[1] for r in res.rows[1:]]
    assert vals[0] != "" and vals[1] != "" and vals[0] != vals[1]
    assert vals[2] == vals[0]
    assert vals[3] == vals[1]
    assert vals[4] == ""


# ---------------------------------------------------------------- errors


def test_key_not_in_inferred_schema_is_error(run, write_file):
    a = write_file("a.csv", "id,v\n1,a\n")
    ok(run(["--key", "id"], [a]))
    res = run(["--key", "nope"], [a])
    assert res.returncode != 0


def test_key_not_in_provided_schema_is_error(run, write_file):
    schema = write_file("schema.json", {"columns": [
        {"name": "v", "type": "string"},
    ]})
    a = write_file("a.csv", "id,v\n1,a\n")
    ok(run(["--key", "v", "--schema", schema], [a]))
    res = run(["--key", "id", "--schema", schema], [a])
    assert res.returncode != 0


# ---------------------------------------------------------------- dialect


def test_output_quotes_fields_with_commas_and_quotes(run, write_file):
    a = write_file("a.csv", 'id,note\n2,"he said ""hi"""\n1,"a,b"\n')
    res = ok(run(["--key", "id"], [a]))
    assert res.text == 'id,note\n1,"a,b"\n2,"he said ""hi"""\n'


def test_custom_input_quotechar(run, write_file):
    a = write_file("a.csv", "id,note\n2,'x,y'\n1,plain\n")
    res = ok(run(["--key", "id", "--csv-quotechar", "'"], [a]))
    assert res.text == 'id,note\n1,plain\n2,"x,y"\n'


def test_custom_input_escapechar(run, write_file):
    a = write_file("a.csv", 'id,note\n1,"say \\"hi\\""\n')
    res = ok(run(["--key", "id", "--csv-escapechar", "\\"], [a]))
    assert res.text == 'id,note\n1,"say ""hi"""\n'


# ---------------------------------------------------------------- scale


def _lcg(seed):
    x = seed
    while True:
        x = (x * 1103515245 + 12345) % (2 ** 31)
        yield x


def test_large_input_with_small_memory_limit_and_temp_cleanup(run, write_file, tmp_path):
    gen = _lcg(42)
    n_files, n_rows = 3, 60000
    inputs = []
    expected = []
    pad = "p" * 60
    for f in range(n_files):
        lines = ["id,seq,pad"]
        for i in range(n_rows):
            k = next(gen) % 5000
            seq = f"{f}-{i}"
            lines.append(f"{k},{seq},{pad}")
            expected.append((k, f, i, seq))
        inputs.append(write_file(f"in{f}.csv", "\n".join(lines) + "\n"))
    expected.sort(key=lambda t: (t[0], t[1], t[2]))

    tmpdir = tmp_path / "spill"
    tmpdir.mkdir()
    res = ok(run(["--key", "id", "--memory-limit-mb", "16",
                  "--temp-dir", str(tmpdir)], inputs))
    rows = res.rows
    assert rows[0] == ["id", "pad", "seq"]
    body = rows[1:]
    assert len(body) == n_files * n_rows
    got = [(int(r[0]), r[2]) for r in body]
    assert got == [(k, seq) for k, _, _, seq in expected]
    assert all(r[1] == pad for r in body)
    assert list(tmpdir.iterdir()) == []
