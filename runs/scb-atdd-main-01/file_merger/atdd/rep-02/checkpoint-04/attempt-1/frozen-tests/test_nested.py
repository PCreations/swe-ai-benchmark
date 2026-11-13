"""Acceptance tests for checkpoint 4: nested types (struct / array / map / json)."""
import datetime as dt
import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from conftest import parse_csv


def ok(res):
    assert res.returncode == 0, f"rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    return res.stdout


def fails_with(res, code):
    assert res.returncode == code, f"rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    assert res.stderr.strip() != ""


def failed(res):
    assert res.returncode != 0, f"rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}"
    assert res.stderr.strip() != ""


def jsonl(*objs):
    return "".join(json.dumps(o, ensure_ascii=False) + "\n" for o in objs)


def schema(tmp_path, cols, name="schema.json"):
    p = tmp_path / name
    p.write_text(json.dumps({"columns": [{"name": n, "type": t} for n, t in cols]}),
                 encoding="utf-8")
    return p


def aliases(tmp_path, mapping, name="aliases.json"):
    p = tmp_path / name
    p.write_text(json.dumps({"aliases": mapping}), encoding="utf-8")
    return p


def struct(*fields):
    return {"struct": {"fields": [{"name": n, "type": t} for n, t in fields]}}


def array(t):
    return {"array": {"element": t}}


def mapof(t):
    return {"map": {"key": "string", "value": t}}


def rows_of(out):
    return parse_csv(out)


def tree(root):
    root = Path(root)
    out = {}
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            p = Path(dirpath) / f
            out[p.relative_to(root).as_posix()] = p.read_bytes()
    return out


USER = struct(("name", "string"), ("age", "int"), ("prefs", mapof("string")))
ITEMS = array(struct(("sku", "string"), ("qty", "int")))


# ---------------------------------------------------------------- canonical output

def test_jsonl_struct_canonical_json_schema_order(write, merge, tmp_path):
    a = write("e.jsonl", jsonl(
        {"id": 2, "user": {"prefs": {"z": "1", "a": "2"}, "age": 30, "name": "bob"}},
        {"id": 1, "user": {"age": 5, "name": "al", "prefs": {}}},
    ))
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, a])))
    assert rows == [
        ["id", "user"],
        ["1", '{"name":"al","age":5,"prefs":{}}'],
        ["2", '{"name":"bob","age":30,"prefs":{"a":"2","z":"1"}}'],
    ]


def test_missing_struct_fields_emitted_as_null(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "user": {"name": "x"}}))
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, a])))
    assert rows[1] == ["1", '{"name":"x","age":null,"prefs":null}']


def test_whole_null_nested_uses_csv_null_literal(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "user": None}, {"id": 2}, {"id": 3, "user": {}}))
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    out = ok(merge(["--output", "-", "--key", "id", "--schema", s,
                    "--csv-null-literal", "NULL", a]))
    rows = rows_of(out)
    assert rows[1] == ["1", "NULL"]
    assert rows[2] == ["2", "NULL"]
    assert rows[3] == ["3", '{"name":null,"age":null,"prefs":null}']


def test_array_of_struct_preserves_order(write, merge, tmp_path):
    a = write("e.jsonl", jsonl(
        {"id": 1, "items": [{"qty": 3, "sku": "b"}, {"sku": "a", "qty": 1}, None]},
        {"id": 2, "items": []},
    ))
    s = schema(tmp_path, [("id", "int"), ("items", ITEMS)])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, a])))
    assert rows[1] == ["1", '[{"sku":"b","qty":3},{"sku":"a","qty":1},null]']
    assert rows[2] == ["2", "[]"]


def test_nested_temporal_normalization(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "ev": {
        "at": "2024-03-01T12:30:00+02:00", "day": "2024-03-01",
        "hist": ["2024-01-01T00:00:00Z", "2024-01-01T05:00:00-01:00"]}}))
    s = schema(tmp_path, [("id", "int"), ("ev", struct(
        ("at", "timestamp"), ("day", "date"), ("hist", array("timestamp"))))])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, a])))
    assert rows[1] == ["1", '{"at":"2024-03-01T10:30:00Z","day":"2024-03-01",'
                            '"hist":["2024-01-01T00:00:00Z","2024-01-01T06:00:00Z"]}']


def test_nested_utf8_and_escaping(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "tags": ["café", 'say "hi"', "a\\b", "x,y"]}))
    s = schema(tmp_path, [("id", "int"), ("tags", array("string"))])
    out = ok(merge(["--output", "-", "--key", "id", "--schema", s, a]))
    rows = rows_of(out)
    assert rows[1] == ["1", '["café","say \\"hi\\"","a\\\\b","x,y"]']


def test_map_of_arrays_sorted_keys(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "m": {"b": [2, 1], "a": [], "C": None}}))
    s = schema(tmp_path, [("id", "int"), ("m", mapof(array("int")))])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, a])))
    assert rows[1] == ["1", '{"C":null,"a":[],"b":[2,1]}']


# ---------------------------------------------------------------- json type

def test_json_type_accepts_any_value(write, merge, tmp_path):
    a = write("e.jsonl", jsonl(
        {"id": 1, "blob": {"a": [1, {"b": None}]}},
        {"id": 2, "blob": [1, "two", True]},
        {"id": 3, "blob": 5},
        {"id": 4, "blob": "hi"},
        {"id": 5, "blob": None},
    ))
    s = schema(tmp_path, [("id", "int"), ("blob", "json")])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, a])))
    assert rows == [
        ["id", "blob"],
        ["1", '{"a":[1,{"b":null}]}'],
        ["2", '[1,"two",true]'],
        ["3", "5"],
        ["4", '"hi"'],
        ["5", ""],
    ]


def test_json_type_from_tsv_cells_minified(write, merge, tmp_path):
    a = write("a.tsv", 'id\tblob\n2\t{ "k" : [1, 2] }\n1\t[ ]\n3\t\n')
    s = schema(tmp_path, [("id", "int"), ("blob", "JSON")])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, a])))
    assert rows == [["id", "blob"], ["1", "[]"], ["2", '{"k":[1,2]}'], ["3", ""]]


# ---------------------------------------------------------------- CSV / TSV nested cells

def test_csv_cell_with_json_literal_cast_to_struct(write, merge, tmp_path):
    a = write("a.csv",
              'id,user\n'
              '2,"{""age"": 7, ""name"": ""z"", ""prefs"": {""k"": ""v""}}"\n'
              '1,\n')
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, a])))
    assert rows == [["id", "user"], ["1", ""],
                    ["2", '{"name":"z","age":7,"prefs":{"k":"v"}}']]


def test_csv_invalid_json_cell_coerce_null(write, merge, tmp_path):
    a = write("a.csv", 'id,tags\n1,"[1, 2"\n2,"[3]"\n')
    s = schema(tmp_path, [("id", "int"), ("tags", array("int"))])
    out = ok(merge(["--output", "-", "--key", "id", "--schema", s,
                    "--on-type-error", "coerce-null", a]))
    assert rows_of(out) == [["id", "tags"], ["1", ""], ["2", "[3]"]]


def test_csv_invalid_json_cell_fail(write, merge, tmp_path):
    a = write("a.csv", 'id,tags\n1,"[1, 2"\n')
    s = schema(tmp_path, [("id", "int"), ("tags", array("int"))])
    failed(merge(["--output", "-", "--key", "id", "--schema", s,
                  "--on-type-error", "fail", a]))


def test_csv_json_without_schema_is_plain_string(write, merge):
    a = write("a.csv", 'id,blob\n1,"{""a"": 1}"\n')
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", a])))
    assert rows == [["blob", "id"], ['{"a": 1}', "1"]]


# ---------------------------------------------------------------- cast failures inside nested

def _bad_age_input(write):
    return write("e.jsonl", jsonl({"id": 1, "user": {"name": "n", "age": "abc"}},
                                  {"id": 2, "user": {"name": "m", "age": 4}}))


def test_nested_cast_failure_coerce_null(write, merge, tmp_path):
    a = _bad_age_input(write)
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s,
                             "--on-type-error", "coerce-null", a])))
    assert rows[1] == ["1", '{"name":"n","age":null,"prefs":null}']
    assert rows[2] == ["2", '{"name":"m","age":4,"prefs":null}']


def test_nested_cast_failure_keep_string(write, merge, tmp_path):
    a = _bad_age_input(write)
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s,
                             "--on-type-error", "keep-string", a])))
    assert rows[1] == ["1", '{"name":"n","age":"abc","prefs":null}']


def test_nested_cast_failure_fail_is_error_4(write, merge, tmp_path):
    a = _bad_age_input(write)
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    res = merge(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", a])
    fails_with(res, 4)
    assert "abc" in res.stderr
    assert "user.age" in res.stderr


def test_array_element_cast_failure_coerce_null(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "xs": [1, "nope", 3]}))
    s = schema(tmp_path, [("id", "int"), ("xs", array("int"))])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s,
                             "--on-type-error", "coerce-null", a])))
    assert rows[1] == ["1", "[1,null,3]"]


def test_flat_type_given_object_coerce_null(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "v": {"x": 1}}, {"id": 2, "v": "ok"}))
    s = schema(tmp_path, [("id", "int"), ("v", "string")])
    out = ok(merge(["--output", "-", "--key", "id", "--schema", s,
                    "--on-type-error", "coerce-null", a]))
    assert rows_of(out) == [["id", "v"], ["1", ""], ["2", "ok"]]


def test_flat_type_given_array_fail(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "v": [1]}))
    s = schema(tmp_path, [("id", "int"), ("v", "int")])
    failed(merge(["--output", "-", "--key", "id", "--schema", s,
                  "--on-type-error", "fail", a]))


# ---------------------------------------------------------------- no schema -> error 6

def test_nested_jsonl_without_schema_still_error_6(write, merge):
    a = write("e.jsonl", jsonl({"id": 1, "user": {"name": "x"}}))
    res = merge(["--output", "-", "--key", "id", a])
    fails_with(res, 6)
    assert "schema" in res.stderr


# ---------------------------------------------------------------- keys on field paths

def test_key_on_struct_leaf_typed_order(write, merge, tmp_path):
    a = write("e.jsonl", jsonl(
        {"user": {"id": 10, "n": "c"}}, {"user": {"id": 9, "n": "b"}},
        {"user": {"id": None, "n": "a"}}, {"user": {"id": 100, "n": "d"}},
    ))
    s = schema(tmp_path, [("user", struct(("id", "int"), ("n", "string")))])
    rows = rows_of(ok(merge(["--output", "-", "--key", "user.id", "--schema", s, a])))
    assert [r[0] for r in rows[1:]] == [
        '{"id":null,"n":"a"}', '{"id":9,"n":"b"}', '{"id":10,"n":"c"}', '{"id":100,"n":"d"}']


def test_key_on_struct_leaf_desc(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"u": {"id": 2}}, {"u": {"id": 10}}, {"u": {"id": 1}}))
    s = schema(tmp_path, [("u", struct(("id", "int"),))])
    rows = rows_of(ok(merge(["--output", "-", "--key", "u.id", "--desc", "--schema", s, a])))
    assert [r[0] for r in rows[1:]] == ['{"id":10}', '{"id":2}', '{"id":1}']


def test_key_on_array_index_out_of_range_is_null(write, merge, tmp_path):
    a = write("e.jsonl", jsonl(
        {"id": 1, "items": [{"sku": "z", "qty": 1}, {"sku": "b", "qty": 2}]},
        {"id": 2, "items": [{"sku": "a", "qty": 3}]},
        {"id": 3, "items": [{"sku": "c", "qty": 4}, {"sku": "a", "qty": 5}]},
        {"id": 4, "items": None},
    ))
    s = schema(tmp_path, [("id", "int"), ("items", ITEMS)])
    rows = rows_of(ok(merge(["--output", "-", "--key", "items.1.sku,id", "--schema", s, a])))
    # nulls (out of range / null array) sort first, then "a" < "b"
    assert [r[0] for r in rows[1:]] == ["2", "4", "3", "1"]


def test_key_on_map_lookup(write, merge, tmp_path):
    a = write("e.jsonl", jsonl(
        {"id": 1, "attrs": {"country": "US"}},
        {"id": 2, "attrs": {"country": "FR", "x": "1"}},
        {"id": 3, "attrs": {"other": "DE"}},
        {"id": 4, "attrs": {"country": "AU"}},
    ))
    s = schema(tmp_path, [("id", "int"), ("attrs", mapof("string"))])
    rows = rows_of(ok(merge(["--output", "-", "--key", 'attrs["country"]', "--schema", s, a])))
    assert [r[0] for r in rows[1:]] == ["3", "4", "2", "1"]


def test_composite_key_nested_and_flat(write, merge, tmp_path):
    a = write("e.jsonl", jsonl(
        {"u": {"id": 1}, "t": "2024-01-02T00:00:00Z", "v": "b"},
        {"u": {"id": 1}, "t": "2024-01-01T00:00:00Z", "v": "a"},
        {"u": {"id": 0}, "t": "2024-01-03T00:00:00Z", "v": "c"},
    ))
    s = schema(tmp_path, [("u", struct(("id", "int"),)), ("t", "timestamp"), ("v", "string")])
    rows = rows_of(ok(merge(["--output", "-", "--key", "u.id,t", "--schema", s, a])))
    assert [r[2] for r in rows[1:]] == ["c", "a", "b"]


def test_key_on_struct_is_error_3(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "user": {"name": "x", "age": 1}}))
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    ok(merge(["--output", "-", "--key", "user.age", "--schema", s, a]))  # control
    res = merge(["--output", "-", "--key", "user", "--schema", s, a])
    fails_with(res, 3)
    assert "user" in res.stderr


def test_key_on_array_or_map_is_error_3(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "user": {"name": "x"}, "items": []}))
    s = schema(tmp_path, [("id", "int"), ("user", USER), ("items", ITEMS)])
    fails_with(merge(["--output", "-", "--key", "items", "--schema", s, a]), 3)
    fails_with(merge(["--output", "-", "--key", "user.prefs", "--schema", s, a]), 3)
    fails_with(merge(["--output", "-", "--key", "items.0", "--schema", s, a]), 3)


def test_key_on_json_column_is_error_3(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "blob": 5}))
    s = schema(tmp_path, [("id", "int"), ("blob", "json")])
    fails_with(merge(["--output", "-", "--key", "blob", "--schema", s, a]), 3)


def test_key_path_unknown_field_is_error_3(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "user": {"name": "x"}}))
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    fails_with(merge(["--output", "-", "--key", "user.nope", "--schema", s, a]), 3)


def test_partition_by_nested_struct_leaf(tmp_path, merge):
    d = tmp_path / "in"
    d.mkdir()
    a = d / "e.jsonl"
    a.write_text(jsonl(
        {"id": 3, "u": {"c": "US"}}, {"id": 1, "u": {"c": "FR"}},
        {"id": 2, "u": {"c": "US"}}, {"id": 4, "u": {"c": None}},
    ), encoding="utf-8")
    s = schema(tmp_path, [("id", "int"), ("u", struct(("c", "string"),))])
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--partition-by", "u.c", "--schema", s, a]))
    files = tree(out)
    assert len(files) == 3
    by_last = {}
    for rel, data in files.items():
        parts = rel.split("/")
        assert len(parts) == 2 and parts[1] == "part-00000.csv"
        by_last[parts[0].rsplit("=", 1)[1]] = parse_csv(data.decode())
    assert set(by_last) == {"US", "FR", "_null"}
    assert by_last["US"] == [["id", "u"], ["2", '{"c":"US"}'], ["3", '{"c":"US"}']]
    assert by_last["FR"] == [["id", "u"], ["1", '{"c":"FR"}']]
    assert by_last["_null"] == [["id", "u"], ["4", '{"c":null}']]


def test_partition_by_map_value(tmp_path, merge):
    d = tmp_path / "in"
    d.mkdir()
    a = d / "e.jsonl"
    a.write_text(jsonl(
        {"id": 2, "attrs": {"country": "US"}}, {"id": 1, "attrs": {"country": "US"}},
        {"id": 3, "attrs": {"country": "FR"}},
    ), encoding="utf-8")
    s = schema(tmp_path, [("id", "int"), ("attrs", mapof("string"))])
    out = tmp_path / "out"
    ok(merge(["--output", out, "--key", "id", "--partition-by", 'attrs["country"]',
              "--schema", s, a]))
    files = tree(out)
    assert len(files) == 2
    by_last = {}
    for rel, data in files.items():
        parts = rel.split("/")
        assert len(parts) == 2 and parts[1] == "part-00000.csv"
        by_last[parts[0].rsplit("=", 1)[1]] = [r[0] for r in parse_csv(data.decode())[1:]]
    assert by_last == {"US": ["1", "2"], "FR": ["3"]}


def test_partition_by_struct_is_error_3(tmp_path, merge):
    d = tmp_path / "in"
    d.mkdir()
    a = d / "e.jsonl"
    a.write_text(jsonl({"id": 1, "u": {"c": "US"}}), encoding="utf-8")
    s = schema(tmp_path, [("id", "int"), ("u", struct(("c", "string"),))])
    fails_with(merge(["--output", tmp_path / "out", "--key", "id", "--partition-by", "u",
                      "--schema", s, a]), 3)


# ---------------------------------------------------------------- Parquet nested

def test_parquet_nested_with_schema(tmp_path, merge):
    p = tmp_path / "n.parquet"
    pq.write_table(pa.table({
        "id": pa.array([2, 1], pa.int64()),
        "info": pa.array([{"a": 5, "when": dt.datetime(2024, 1, 1, 8, 0, 0)},
                          {"a": None, "when": None}],
                         pa.struct([("a", pa.int64()), ("when", pa.timestamp("us", tz="UTC"))])),
        "tags": pa.array([["x", "y"], None], pa.list_(pa.string())),
        "m": pa.array([[("k2", 2), ("k1", 1)], []], pa.map_(pa.string(), pa.int64())),
    }), p)
    s = schema(tmp_path, [
        ("id", "int"),
        ("info", struct(("when", "timestamp"), ("a", "int"))),
        ("tags", array("string")),
        ("m", mapof("int")),
    ])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, p])))
    assert rows == [
        ["id", "info", "tags", "m"],
        ["1", '{"when":null,"a":null}', "", "{}"],
        ["2", '{"when":"2024-01-01T08:00:00Z","a":5}', '["x","y"]', '{"k1":1,"k2":2}'],
    ]


def test_parquet_nested_key_on_leaf(tmp_path, merge):
    p = tmp_path / "n.parquet"
    pq.write_table(pa.table({
        "u": pa.array([{"id": 10}, {"id": 2}, {"id": 7}], pa.struct([("id", pa.int64())])),
    }), p)
    s = schema(tmp_path, [("u", struct(("id", "int"),))])
    rows = rows_of(ok(merge(["--output", "-", "--key", "u.id", "--schema", s, p])))
    assert [r[0] for r in rows[1:]] == ['{"id":2}', '{"id":7}', '{"id":10}']


def test_parquet_and_jsonl_nested_merged(tmp_path, merge):
    p = tmp_path / "n.parquet"
    pq.write_table(pa.table({
        "id": pa.array([3, 1], pa.int64()),
        "xs": pa.array([[1, 2], [3]], pa.list_(pa.int64())),
    }), p)
    j = tmp_path / "n.jsonl"
    j.write_text(jsonl({"id": 2, "xs": [9]}), encoding="utf-8")
    s = schema(tmp_path, [("id", "int"), ("xs", array("int"))])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, p, j])))
    assert rows == [["id", "xs"], ["1", "[3]"], ["2", "[9]"], ["3", "[1,2]"]]


def test_parquet_nested_without_schema_still_error_6(tmp_path, merge):
    p = tmp_path / "n.parquet"
    pq.write_table(pa.table({
        "id": pa.array([1], pa.int64()),
        "m": pa.array([[("a", 1)]], pa.map_(pa.string(), pa.int64())),
    }), p)
    fails_with(merge(["--output", "-", "--key", "id", p]), 6)


# ---------------------------------------------------------------- type aliases

def test_builtin_aliases_case_insensitive(write, merge, tmp_path):
    a = write("e.jsonl", jsonl(
        {"id": 10, "f": 1.5, "b": True, "t": "2024-01-01T01:00:00+01:00", "s": "x", "v": "y"},
        {"id": 9, "f": 2, "b": False, "t": "2024-01-01T00:00:00Z", "s": "p", "v": "q"},
    ))
    s = schema(tmp_path, [("id", "INTEGER"), ("f", "Double"), ("b", "boolean"),
                          ("t", "DateTime"), ("s", "TEXT"), ("v", "varchar")])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, a])))
    assert rows[0] == ["id", "f", "b", "t", "s", "v"]
    assert rows[1][0] == "9" and rows[2][0] == "10"  # typed int ordering
    assert rows[1][2:] == ["false", "2024-01-01T00:00:00Z", "p", "q"]
    assert rows[2][2:] == ["true", "2024-01-01T00:00:00Z", "x", "y"]
    assert float(rows[2][1]) == 1.5


def test_more_builtin_aliases(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 2, "n": 3.25, "t": "2024-05-05T00:00:00Z"},
                               {"id": 11, "n": 1.0, "t": "2024-05-05T00:00:00Z"}))
    s = schema(tmp_path, [("id", "long"), ("n", "number"), ("t", "timestamptz")])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, a])))
    assert [r[0] for r in rows[1:]] == ["2", "11"]
    assert rows[1][2] == "2024-05-05T00:00:00Z"


def test_list_alias_and_array_string_form(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "xs": [3, 1], "ys": ["a"]}))
    s = schema(tmp_path, [("id", "int"), ("xs", "list<int>"), ("ys", "ARRAY<String>")])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s, a])))
    assert rows[1] == ["1", "[3,1]", '["a"]']


def test_aliases_inside_nested_types(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "u": {"n": 5, "ok": True, "xs": [1]}}))
    s = schema(tmp_path, [("id", "int"), ("u", struct(
        ("n", "LONG"), ("ok", "boolean"), ("xs", {"array": {"element": "integer"}})))])
    rows = rows_of(ok(merge(["--output", "-", "--key", "u.n", "--schema", s, a])))
    assert rows[1] == ["1", '{"n":5,"ok":true,"xs":[1]}']


def test_alias_file_transitive(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 10, "u": "abc", "m": "2024-01-01T00:00:00+00:00"},
                               {"id": 9, "u": "def", "m": "2024-01-01T00:00:00Z"}))
    al = aliases(tmp_path, {"SmallInt": "tiny", "tiny": "integer", "uuid": "string",
                            "myts": "timestamp"})
    s = schema(tmp_path, [("id", "smallint"), ("u", "UUID"), ("m", "myts")])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s,
                             "--type-alias-file", al, a])))
    assert rows == [["id", "u", "m"], ["9", "def", "2024-01-01T00:00:00Z"],
                    ["10", "abc", "2024-01-01T00:00:00Z"]]


def test_alias_file_used_in_nested(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "u": {"q": 2}}))
    al = aliases(tmp_path, {"smallint": "int"})
    s = schema(tmp_path, [("id", "int"), ("u", struct(("q", "smallint"),))])
    rows = rows_of(ok(merge(["--output", "-", "--key", "id", "--schema", s,
                             "--type-alias-file", al, a])))
    assert rows[1] == ["1", '{"q":2}']


def test_alias_cycle_is_error_2(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1}))
    al = aliases(tmp_path, {"a": "b", "b": "a"})
    s = schema(tmp_path, [("id", "a")])
    fails_with(merge(["--output", "-", "--key", "id", "--schema", s,
                      "--type-alias-file", al, a]), 2)


def test_unknown_type_errors(write, merge, tmp_path):
    a = write("e.jsonl", jsonl({"id": 1, "x": 1}))
    s = schema(tmp_path, [("id", "int"), ("x", struct(("y", "wibble"),))])
    r1 = merge(["--output", "-", "--key", "id", "--schema", s, a])
    r2 = merge(["--output", "-", "--key", "id", "--schema", s, a])
    failed(r1)
    assert (r1.returncode, r1.stderr) == (r2.returncode, r2.stderr)
    assert r1.stdout == ""
