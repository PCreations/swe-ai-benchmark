import json
import os

from conftest import parse_csv


def ok(res):
    assert res.returncode == 0, f"rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    return res.stdout


# ---------- basic merging / inference ----------

def test_inferred_schema_sorted_columns_and_int_sort(write, merge):
    a = write("a.csv", "id,name\n10,ten\n2,two\n")
    b = write("b.csv", "name,id\nnine,9\none,1\n")
    out = ok(merge(["--output", "-", "--key", "id", a, b]))
    assert out == "id,name\n1,one\n2,two\n9,nine\n10,ten\n"


def test_output_to_file(write, merge, tmp_path):
    a = write("a.csv", "id,v\n3,c\n1,a\n2,b\n")
    dest = tmp_path / "out.csv"
    ok(merge(["--output", dest, "--key", "id", a]))
    assert dest.read_text(encoding="utf-8") == "id,v\n1,a\n2,b\n3,c\n"


def test_union_of_headers_missing_filled_with_empty(write, merge):
    a = write("a.csv", "id,name\n1,x\n")
    b = write("b.csv", "id,score\n2,5\n")
    out = ok(merge(["--output", "-", "--key", "id", a, b]))
    assert parse_csv(out) == [["id", "name", "score"], ["1", "x", ""], ["2", "", "5"]]


def test_null_literal_for_missing(write, merge):
    a = write("a.csv", "id,name\n1,x\n")
    b = write("b.csv", "id,score\n2,5\n")
    out = ok(merge(["--output", "-", "--key", "id", "--csv-null-literal", "NULL", a, b]))
    assert parse_csv(out) == [["id", "name", "score"], ["1", "x", "NULL"], ["2", "NULL", "5"]]


def test_strict_conflict_falls_back_to_string(write, merge):
    a = write("a.csv", "k\n10\n9\n")
    b = write("b.csv", "k\nabc\n")
    out = ok(merge(["--output", "-", "--key", "k", a, b]))
    # string sort: "10" < "9" < "abc"
    assert out == "k\n10\n9\nabc\n"


def test_loose_ignores_empty_and_sorts_numerically_nulls_first(write, merge):
    a = write("a.csv", "k,t\n10,a\n,b\n")
    b = write("b.csv", "k,t\n9,c\n100,d\n")
    out = ok(merge(["--output", "-", "--key", "k", "--infer", "loose", a, b]))
    assert out == "k,t\n,b\n9,c\n10,a\n100,d\n"


# ---------- sorting ----------

def test_desc(write, merge):
    a = write("a.csv", "id,v\n1,a\n3,c\n")
    b = write("b.csv", "id,v\n2,b\n")
    out = ok(merge(["--output", "-", "--key", "id", "--desc", a, b]))
    assert out == "id,v\n3,c\n2,b\n1,a\n"


def test_stable_for_equal_keys_across_files(write, merge):
    a = write("a.csv", "id,v\n1,a1\n2,a2\n1,a3\n")
    b = write("b.csv", "id,v\n1,b1\n2,b2\n")
    out = ok(merge(["--output", "-", "--key", "id", a, b]))
    assert out == "id,v\n1,a1\n1,a3\n1,b1\n2,a2\n2,b2\n"


def test_stable_for_equal_keys_desc(write, merge):
    a = write("a.csv", "id,v\n1,a1\n2,a2\n1,a3\n")
    b = write("b.csv", "id,v\n1,b1\n2,b2\n")
    out = ok(merge(["--output", "-", "--key", "id", "--desc", a, b]))
    assert out == "id,v\n2,a2\n2,b2\n1,a1\n1,a3\n1,b1\n"


def test_composite_key(write, merge):
    a = write("a.csv", "g,n,v\nb,2,x\na,10,y\nb,1,z\na,9,w\n")
    out = ok(merge(["--output", "-", "--key", "g,n", a]))
    assert out == "g,n,v\na,9,w\na,10,y\nb,1,z\nb,2,x\n"


def test_composite_key_desc(write, merge):
    a = write("a.csv", "g,n,v\nb,2,x\na,10,y\nb,1,z\na,9,w\n")
    out = ok(merge(["--output", "-", "--key", "g,n", "--desc", a]))
    assert out == "g,n,v\nb,2,x\nb,1,z\na,10,y\na,9,w\n"


def test_nulls_first_ascending(write, merge, tmp_path):
    a = write("a.csv", "id,v\n2,b\n,n\n1,a\n")
    schema = tmp_path / "s.json"
    schema.write_text(json.dumps({"columns": [{"name": "id", "type": "int"}, {"name": "v", "type": "string"}]}))
    out = ok(merge(["--output", "-", "--key", "id", "--schema", schema, a]))
    assert out == "id,v\n,n\n1,a\n2,b\n"


def test_nulls_last_descending(write, merge, tmp_path):
    a = write("a.csv", "id,v\n2,b\n,n\n1,a\n")
    schema = tmp_path / "s.json"
    schema.write_text(json.dumps({"columns": [{"name": "id", "type": "int"}, {"name": "v", "type": "string"}]}))
    out = ok(merge(["--output", "-", "--key", "id", "--desc", "--schema", schema, a]))
    assert out == "id,v\n2,b\n1,a\n,n\n"


def test_key_not_in_schema_is_error(write, merge):
    a = write("a.csv", "id,v\n1,a\n")
    ok(merge(["--output", "-", "--key", "id", a]))  # control: valid key works
    res = merge(["--output", "-", "--key", "missing", a])
    assert res.returncode != 0
    assert res.stderr.strip() != ""


def test_key_not_in_provided_schema_is_error(write, merge, tmp_path):
    a = write("a.csv", "id,v\n1,a\n")
    schema = tmp_path / "s.json"
    schema.write_text(json.dumps({"columns": [{"name": "v", "type": "string"}]}))
    ok(merge(["--output", "-", "--key", "v", "--schema", schema, a]))  # control
    res = merge(["--output", "-", "--key", "id", "--schema", schema, a])
    assert res.returncode != 0


# ---------- schema ----------

def _schema(tmp_path, cols):
    p = tmp_path / "schema.json"
    p.write_text(json.dumps({"columns": [{"name": n, "type": t} for n, t in cols]}))
    return p


def test_schema_order_extra_ignored_missing_filled(write, merge, tmp_path):
    a = write("a.csv", "z,id,extra\nzz,2,e\n")
    b = write("b.csv", "id\n1\n")
    s = _schema(tmp_path, [("id", "int"), ("z", "string"), ("note", "string")])
    out = ok(merge(["--output", "-", "--key", "id", "--schema", s, a, b]))
    assert out == "id,z,note\n1,,\n2,zz,\n"


def test_schema_float_sort(write, merge, tmp_path):
    a = write("a.csv", "x\n10.5\n-1.25\n2\n")
    s = _schema(tmp_path, [("x", "float")])
    rows = parse_csv(ok(merge(["--output", "-", "--key", "x", "--schema", s, a])))
    assert rows[0] == ["x"]
    assert [float(r[0]) for r in rows[1:]] == [-1.25, 2.0, 10.5]


def test_schema_date_sort(write, merge, tmp_path):
    a = write("a.csv", "d,v\n2024-03-01,c\n2023-12-31,a\n2024-01-15,b\n")
    s = _schema(tmp_path, [("d", "date"), ("v", "string")])
    out = ok(merge(["--output", "-", "--key", "d", "--schema", s, a]))
    assert out == "d,v\n2023-12-31,a\n2024-01-15,b\n2024-03-01,c\n"


def test_timestamp_normalized_to_utc_and_sorted(write, merge, tmp_path):
    a = write("a.csv", "ts,v\n2024-07-01T14:00:00+02:00,a\n2024-07-01T11:00:00,b\n2024-07-01T13:00:00Z,c\n")
    s = _schema(tmp_path, [("ts", "timestamp"), ("v", "string")])
    out = ok(merge(["--output", "-", "--key", "ts", "--schema", s, a]))
    assert out == (
        "ts,v\n"
        "2024-07-01T11:00:00Z,b\n"
        "2024-07-01T12:00:00Z,a\n"
        "2024-07-01T13:00:00Z,c\n"
    )


def test_bool_cast_failure_coerced_to_null(write, merge, tmp_path):
    a = write("a.csv", "id,b\n1,maybe\n")
    s = _schema(tmp_path, [("id", "int"), ("b", "bool")])
    out = ok(merge(["--output", "-", "--key", "id", "--schema", s, a]))
    assert out == "id,b\n1,\n"


# ---------- type errors ----------

def test_type_error_default_coerce_null(write, merge, tmp_path):
    a = write("a.csv", "id,n\n1,abc\n2,5\n")
    s = _schema(tmp_path, [("id", "int"), ("n", "int")])
    out = ok(merge(["--output", "-", "--key", "id", "--schema", s, a]))
    assert out == "id,n\n1,\n2,5\n"


def test_type_error_coerce_null_with_null_literal(write, merge, tmp_path):
    a = write("a.csv", "id,n\n1,abc\n2,5\n")
    s = _schema(tmp_path, [("id", "int"), ("n", "int")])
    out = ok(merge(["--output", "-", "--key", "id", "--schema", s,
                    "--on-type-error", "coerce-null", "--csv-null-literal", "NA", a]))
    assert out == "id,n\n1,NA\n2,5\n"


def test_type_error_fail(write, merge, tmp_path):
    a = write("a.csv", "id,n\n1,abc\n2,5\n")
    s = _schema(tmp_path, [("id", "int"), ("n", "int")])
    good = write("good.csv", "id,n\n1,4\n2,5\n")
    ok(merge(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", good]))  # control
    res = merge(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", a])
    assert res.returncode != 0
    assert res.stderr.strip() != ""


def test_type_error_keep_string(write, merge, tmp_path):
    a = write("a.csv", "id,n\n1,abc\n2,5\n")
    s = _schema(tmp_path, [("id", "int"), ("n", "int")])
    out = ok(merge(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "keep-string", a]))
    assert out == "id,n\n1,abc\n2,5\n"


# ---------- dialect ----------

def test_output_quotes_fields_with_commas_and_quotes(write, merge):
    a = write("a.csv", 'id,t\n2,"a,b"\n1,"say ""hi"""\n')
    out = ok(merge(["--output", "-", "--key", "id", a]))
    assert out == 'id,t\n1,"say ""hi"""\n2,"a,b"\n'


def test_custom_quotechar(write, merge):
    a = write("a.csv", "id,t\n2,'a,b'\n1,plain\n")
    out = ok(merge(["--output", "-", "--key", "id", "--csv-quotechar", "'", a]))
    assert out == 'id,t\n1,plain\n2,"a,b"\n'


def test_custom_escapechar(write, merge):
    a = write("a.csv", 'id,t\n1,"say \\"hi\\""\n')
    out = ok(merge(["--output", "-", "--key", "id", "--csv-escapechar", "\\", a]))
    assert out == 'id,t\n1,"say ""hi"""\n'


# ---------- memory / external sort ----------

def test_large_input_small_memory_limit_and_temp_cleanup(merge, tmp_path):
    n_files, rows_per = 3, 120_000
    files = []
    for f in range(n_files):
        p = tmp_path / f"in{f}.csv"
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write("id,payload,src\n")
            for i in range(rows_per):
                key = (i * 7919 + f * 104729) % 50_000  # deterministic, with duplicates
                fh.write(f"{key},{'x' * 40}{i},{f}-{i}\n")
        files.append(p)
    temp_dir = tmp_path / "tmpwork"
    temp_dir.mkdir()
    dest = tmp_path / "out.csv"
    res = merge(["--output", dest, "--key", "id", "--memory-limit-mb", "16",
                 "--temp-dir", temp_dir, *files], timeout=58)
    assert res.returncode == 0, res.stderr

    # expected: stable sort by int key, in input order
    expected_keys = []
    for f in range(n_files):
        for i in range(rows_per):
            expected_keys.append(((i * 7919 + f * 104729) % 50_000, f, i))
    expected_keys.sort(key=lambda t: t[0])

    with open(dest, encoding="utf-8") as fh:
        header = fh.readline()
        assert header == "id,payload,src\n"
        count = 0
        for line, (k, f, i) in zip(fh, expected_keys):
            assert line == f"{k},{'x' * 40}{i},{f}-{i}\n"
            count += 1
    assert count == len(expected_keys)
    assert os.listdir(temp_dir) == []
