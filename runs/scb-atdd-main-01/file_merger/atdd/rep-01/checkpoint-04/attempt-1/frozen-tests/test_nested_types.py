"""Acceptance tests for nested types (struct / array / map / json), type
aliases and nested field paths in --key / --partition-by.

Only the public CLI (`python merge_files.py ...`) is exercised.
"""
import csv
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from parquet_writer import BYTE_ARRAY, INT64, UTF8, write_parquet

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


def parse(text):
    rows = list(csv.reader(io.StringIO(text, newline="")))
    return rows[0], rows[1:]


def merge(args):
    res = run(["--output", "-", *args])
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    return parse(res.stdout.decode("utf-8"))


def assert_error(res, code):
    assert res.returncode == code, (res.returncode, res.stderr.decode("utf-8", "replace"))
    assert res.stderr.strip() != b""
    assert res.stdout == b""


def write(path, text):
    path.write_bytes(text.encode("utf-8"))
    return path


def jsonl(objs):
    return "".join(json.dumps(o) + "\n" for o in objs)


def schema(tmp_path, columns, name="schema.json"):
    p = tmp_path / name
    p.write_text(json.dumps({"columns": [{"name": n, "type": t} for n, t in columns]}))
    return p


def struct(*fields):
    return {"struct": {"fields": [{"name": n, "type": t} for n, t in fields]}}


def array(elem):
    return {"array": {"element": elem}}


def map_(value):
    return {"map": {"key": "string", "value": value}}


def col(header, rows, name):
    i = header.index(name)
    return [r[i] for r in rows]


USER = struct(("name", "string"), ("age", "int"), ("prefs", map_("string")))
ITEMS = array(struct(("sku", "string"), ("qty", "int")))


def tree(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# --------------------------------------------------------------------------
# Canonical JSON output for nested columns
# --------------------------------------------------------------------------


def test_jsonl_struct_canonical_json(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": 2, "user": {"prefs": {"z": "1", "a": "2"}, "age": "30", "name": "bob"}},
        {"id": 1, "user": {"name": "al"}},
    ]))
    header, rows = merge(["--key", "id", "--schema", s, b])
    assert header == ["id", "user"]
    assert rows == [
        ["1", '{"name":"al","age":null,"prefs":null}'],
        ["2", '{"name":"bob","age":30,"prefs":{"a":"2","z":"1"}}'],
    ]


def test_array_of_structs_preserves_order_and_casts(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("items", ITEMS)])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": 1, "items": [{"qty": "3", "sku": "b"}, {"sku": "a", "qty": 1}, None]},
        {"id": 2, "items": []},
    ]))
    header, rows = merge(["--key", "id", "--schema", s, b])
    assert rows == [
        ["1", '[{"sku":"b","qty":3},{"sku":"a","qty":1},null]'],
        ["2", "[]"],
    ]


def test_whole_null_nested_column_uses_null_literal(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("user", USER), ("items", ITEMS)])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": 1, "user": None},
        {"id": 2},
    ]))
    res = run(["--output", "-", "--key", "id", "--schema", s,
               "--csv-null-literal", "NA", b])
    assert res.returncode == 0, res.stderr.decode()
    assert res.stdout == b"id,user,items\n1,NA,NA\n2,NA,NA\n"


def test_nested_temporal_normalization(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("ev", struct(("at", "timestamp"), ("d", "date"),
                                                       ("ok", "bool")))])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": 1, "ev": {"at": "2024-01-01T10:00:00+02:00", "d": "2024-02-03", "ok": True}},
    ]))
    header, rows = merge(["--key", "id", "--schema", s, b])
    assert rows == [["1", '{"at":"2024-01-01T08:00:00Z","d":"2024-02-03","ok":true}']]


def test_nested_string_escaping(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("m", map_("string"))])
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 1, "m": {"k": 'say "hi" \\ ok'}}]))
    header, rows = merge(["--key", "id", "--schema", s, b])
    assert rows == [["1", '{"k":"say \\"hi\\" \\\\ ok"}']]
    assert json.loads(rows[0][1]) == {"k": 'say "hi" \\ ok'}


def test_map_of_arrays(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("m", map_(array("int")))])
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 1, "m": {"b": [3, "4"], "a": []}}]))
    header, rows = merge(["--key", "id", "--schema", s, b])
    assert rows == [["1", '{"a":[],"b":[3,4]}']]


# --------------------------------------------------------------------------
# Cast failures inside nested values
# --------------------------------------------------------------------------


def _bad_age(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("user", struct(("name", "string"), ("age", "int")))])
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 1, "user": {"name": "x", "age": "abc"}}]))
    return s, b


def test_nested_cast_failure_coerce_null(tmp_path):
    s, b = _bad_age(tmp_path)
    header, rows = merge(["--key", "id", "--schema", s, "--on-type-error", "coerce-null", b])
    assert rows == [["1", '{"name":"x","age":null}']]


def test_nested_cast_failure_keep_string(tmp_path):
    s, b = _bad_age(tmp_path)
    header, rows = merge(["--key", "id", "--schema", s, "--on-type-error", "keep-string", b])
    assert rows == [["1", '{"name":"x","age":"abc"}']]


def test_nested_cast_failure_fail(tmp_path):
    s, b = _bad_age(tmp_path)
    res = run(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", b])
    assert_error(res, 4)
    assert b"user.age" in res.stderr


def test_array_element_cast_failure_coerce_null(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("xs", array("int"))])
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 1, "xs": [1, "no", 3]}]))
    header, rows = merge(["--key", "id", "--schema", s, "--on-type-error", "coerce-null", b])
    assert rows == [["1", "[1,null,3]"]]


def test_flat_type_with_object_input_coerce_null(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("v", "int")])
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 1, "v": {"a": 1}}, {"id": 2, "v": 7}]))
    res = run(["--output", "-", "--key", "id", "--schema", s,
               "--on-type-error", "coerce-null", b])
    assert res.returncode == 0, res.stderr.decode()
    assert res.stdout == b"id,v\n1,\n2,7\n"


def test_flat_type_with_array_input_fail(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("v", "int")])
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 1, "v": [1, 2]}]))
    res = run(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", b])
    assert_error(res, 4)


# --------------------------------------------------------------------------
# json type
# --------------------------------------------------------------------------


def test_json_type_accepts_any_value_minified(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("payload", "json")])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": 3, "payload": 5},
        {"id": 1, "payload": {"a": 1, "b": [1, 2, {"c": None}]}},
        {"id": 2, "payload": [True, False]},
        {"id": 4, "payload": None},
    ]))
    header, rows = merge(["--key", "id", "--schema", s, b])
    assert rows == [
        ["1", '{"a":1,"b":[1,2,{"c":null}]}'],
        ["2", "[true,false]"],
        ["3", "5"],
        ["4", ""],
    ]


def test_json_type_from_tsv(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("payload", "JSON")])
    t = write(tmp_path / "d.tsv",
              'id\tpayload\n2\t{"a": 1, "b": [1, 2]}\n1\t[ 1 , 2 ]\n3\t\n')
    header, rows = merge(["--key", "id", "--schema", s, t])
    assert rows == [["1", "[1,2]"], ["2", '{"a":1,"b":[1,2]}'], ["3", ""]]


# --------------------------------------------------------------------------
# CSV / TSV cells holding JSON
# --------------------------------------------------------------------------


def test_csv_cell_json_cast_to_struct(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("user", struct(("name", "string"), ("age", "int")))])
    c = write(tmp_path / "a.csv",
              'id,user\n2,"{""age"": ""41"", ""name"": ""zed""}"\n1,\n')
    header, rows = merge(["--key", "id", "--schema", s, c])
    assert rows == [["1", ""], ["2", '{"name":"zed","age":41}']]


def test_csv_cell_invalid_json_coerce_null(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("xs", array("int"))])
    c = write(tmp_path / "a.csv", "id,xs\n1,[1 2\n2,[2]\n")
    header, rows = merge(["--key", "id", "--schema", s, "--on-type-error", "coerce-null", c])
    assert rows == [["1", ""], ["2", "[2]"]]


def test_csv_cell_invalid_json_fail(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("xs", array("int"))])
    c = write(tmp_path / "a.csv", "id,xs\n1,[1 2\n")
    res = run(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", c])
    assert res.returncode in (4, 5), res.stderr.decode()
    assert res.stderr.strip() != b""
    assert res.stdout == b""


def test_csv_json_cell_without_schema_is_string(tmp_path):
    c = write(tmp_path / "a.csv", 'id,data\n2,"{""a"": 1}"\n1,[1]\n')
    header, rows = merge(["--key", "id", c])
    assert col(header, rows, "id") == ["1", "2"]
    assert col(header, rows, "data") == ["[1]", '{"a": 1}']


def test_jsonl_and_csv_nested_merge(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("xs", array("int"))])
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 2, "xs": [2, 2]}]))
    c = write(tmp_path / "a.csv", 'id,xs\n1,"[1, 1]"\n3,[]\n')
    res = run(["--output", "-", "--key", "id", "--schema", s, b, c])
    assert res.returncode == 0, res.stderr.decode()
    assert res.stdout == b'id,xs\n1,"[1,1]"\n2,"[2,2]"\n3,[]\n'


# --------------------------------------------------------------------------
# Without --schema nested input still rejected
# --------------------------------------------------------------------------


def test_nested_jsonl_without_schema_error_6(tmp_path):
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 1, "user": {"id": 1}}]))
    assert_error(run(["--output", "-", "--key", "user.id", b]), 6)


# --------------------------------------------------------------------------
# Field paths in --key
# --------------------------------------------------------------------------


def test_key_on_struct_leaf(tmp_path):
    s = schema(tmp_path, [("user", struct(("id", "int"), ("name", "string")))])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"user": {"id": 10, "name": "ten"}},
        {"user": {"id": 9, "name": "nine"}},
        {"user": None},
        {"user": {"id": 100, "name": "hundred"}},
    ]))
    header, rows = merge(["--key", "user.id", "--schema", s, b])
    assert header == ["user"]
    assert [json.loads(r[0])["name"] if r[0] else None for r in rows] == \
        [None, "nine", "ten", "hundred"]


def test_key_on_struct_leaf_desc_with_secondary(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("user", struct(("g", "string")))])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": 1, "user": {"g": "a"}}, {"id": 2, "user": {"g": "b"}},
        {"id": 3, "user": {"g": "a"}},
    ]))
    header, rows = merge(["--key", "user.g,id", "--desc", "--schema", s, b])
    assert col(header, rows, "id") == ["2", "3", "1"]


def test_key_on_array_index(tmp_path):
    s = schema(tmp_path, [("id", "string"), ("items", ITEMS)])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": "a", "items": [{"sku": "x", "qty": 10}]},
        {"id": "b", "items": []},
        {"id": "c", "items": [{"sku": "y", "qty": 2}, {"sku": "z", "qty": 99}]},
        {"id": "d", "items": [None]},
        {"id": "e", "items": [{"sku": "w", "qty": "9"}]},
    ]))
    header, rows = merge(["--key", "items.0.qty,id", "--schema", s, b])
    # null fragments (out of range / null element) sort first ascending
    assert col(header, rows, "id") == ["b", "d", "c", "e", "a"]


def test_key_on_map_lookup(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("attrs", map_("int"))])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": 1, "attrs": {"rank": 20}},
        {"id": 2, "attrs": {"rank": 3, "x": 1}},
        {"id": 3, "attrs": {"other": 1}},
    ]))
    header, rows = merge(["--key", 'attrs["rank"]', "--schema", s, b])
    assert col(header, rows, "id") == ["3", "2", "1"]


@pytest.mark.parametrize("key", ["user", "user.prefs", "items", "items.0"])
def test_key_on_non_primitive_is_error_3(tmp_path, key):
    s = schema(tmp_path, [("id", "int"), ("user", USER), ("items", ITEMS)])
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 1}]))
    assert_error(run(["--output", "-", "--key", key, "--schema", s, b]), 3)


def test_key_on_unknown_nested_field_is_error_3(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 1}]))
    assert_error(run(["--output", "-", "--key", "user.nope", "--schema", s, b]), 3)


def test_key_non_primitive_message(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("user", USER)])
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 1}]))
    res = run(["--output", "-", "--key", "user", "--schema", s, b])
    assert_error(res, 3)
    assert b"primitive" in res.stderr


# --------------------------------------------------------------------------
# Field paths in --partition-by
# --------------------------------------------------------------------------


def test_partition_by_map_value(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("attrs", map_("string"))])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": 3, "attrs": {"country": "US"}},
        {"id": 1, "attrs": {"country": "FR", "z": "q"}},
        {"id": 2, "attrs": {}},
        {"id": 4, "attrs": {"country": "US"}},
    ]))
    out = tmp_path / "out"
    res = run(["--output", out, "--key", "id", "--partition-by", 'attrs["country"]',
               "--schema", s, b])
    assert res.returncode == 0, res.stderr.decode()
    files = tree(out)
    assert len(files) == 3
    by_value = {}
    for f in files:
        top = f.split("/")[0]
        by_value[top.rsplit("=", 1)[1]] = parse((out / f).read_text(encoding="utf-8"))
    assert set(by_value) == {"US", "FR", "_null"}
    assert by_value["US"] == (["id", "attrs"], [["3", '{"country":"US"}'],
                                                ["4", '{"country":"US"}']])
    assert by_value["FR"][1] == [["1", '{"country":"FR","z":"q"}']]
    assert by_value["_null"][1] == [["2", "{}"]]


def test_partition_by_struct_leaf(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("user", struct(("region", "string")))])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": 2, "user": {"region": "eu"}},
        {"id": 1, "user": {"region": "us"}},
        {"id": 3, "user": {"region": "eu"}},
    ]))
    out = tmp_path / "out"
    res = run(["--output", out, "--key", "id", "--partition-by", "user.region",
               "--schema", s, b])
    assert res.returncode == 0, res.stderr.decode()
    files = tree(out)
    assert len(files) == 2
    vals = {}
    for f in files:
        vals[f.split("/")[0].rsplit("=", 1)[1]] = col(*parse((out / f).read_text()), "id")
    assert vals == {"eu": ["2", "3"], "us": ["1"]}


def test_partition_by_non_primitive_is_error_3(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("items", ITEMS)])
    b = write(tmp_path / "b.jsonl", jsonl([{"id": 1}]))
    out = tmp_path / "out"
    res = run(["--output", out, "--key", "id", "--partition-by", "items", "--schema", s, b])
    assert res.returncode == 3, res.stderr.decode()
    assert res.stderr.strip() != b""


# --------------------------------------------------------------------------
# Type aliases
# --------------------------------------------------------------------------


def test_builtin_aliases_case_insensitive(tmp_path):
    s = schema(tmp_path, [
        ("id", "INTEGER"), ("n", "Long"), ("t", "TEXT"), ("v", "varchar"),
        ("b", "Boolean"), ("ts", "DateTime"), ("tz", "timestamptz"),
        ("nested", struct(("x", "integer"), ("y", "BOOLEAN"))),
    ])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": "10", "n": 5, "t": "a", "v": "b", "b": True,
         "ts": "2024-01-01T01:00:00+01:00", "tz": "2024-01-01T00:00:00Z",
         "nested": {"x": "4", "y": False}},
        {"id": 9},
    ]))
    header, rows = merge(["--key", "id", "--schema", s, b])
    assert header == ["id", "n", "t", "v", "b", "ts", "tz", "nested"]
    assert rows[0] == ["9", "", "", "", "", "", "", ""]
    assert rows[1] == ["10", "5", "a", "b", "true", "2024-01-01T00:00:00Z",
                       "2024-01-01T00:00:00Z", '{"x":4,"y":false}']


def test_float_aliases(tmp_path):
    s = schema(tmp_path, [("id", "double"), ("x", "NUMBER")])
    c = write(tmp_path / "a.csv", "id,x\n10.5,1\n9.25,2\n")
    header, rows = merge(["--key", "id", "--schema", s, c])
    assert col(header, rows, "x") == ["2", "1"]


def test_alias_file_transitive(tmp_path):
    aliases = tmp_path / "aliases.json"
    aliases.write_text(json.dumps({"aliases": {
        "smallint": "int", "tiny": "SmallInt", "uuid": "string", "myts": "timestamp"}}))
    s = schema(tmp_path, [("id", "TINY"), ("u", "uuid"),
                          ("e", struct(("at", "myts")))])
    b = write(tmp_path / "b.jsonl", jsonl([
        {"id": "10", "u": "x", "e": {"at": "2024-05-05T12:00:00+02:00"}},
        {"id": 9, "u": "y"},
    ]))
    header, rows = merge(["--key", "id", "--schema", s, "--type-alias-file", aliases, b])
    assert rows == [["9", "y", ""], ["10", "x", '{"at":"2024-05-05T10:00:00Z"}']]


def test_alias_file_cycle_is_error_2(tmp_path):
    aliases = tmp_path / "aliases.json"
    aliases.write_text(json.dumps({"aliases": {"a": "b", "b": "A"}}))
    s = schema(tmp_path, [("id", "int"), ("x", "a")])
    c = write(tmp_path / "a.csv", "id,x\n1,2\n")
    res = run(["--output", "-", "--key", "id", "--schema", s, "--type-alias-file", aliases, c])
    assert_error(res, 2)


def test_unknown_type_errors_deterministically(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("x", struct(("y", "nosuchtype")))])
    c = write(tmp_path / "a.csv", "id,x\n1,\n")
    r1 = run(["--output", "-", "--key", "id", "--schema", s, c])
    r2 = run(["--output", "-", "--key", "id", "--schema", s, c])
    assert r1.returncode != 0
    assert r1.stdout == b""
    assert (r1.returncode, r1.stderr) == (r2.returncode, r2.stderr)


def test_duplicate_struct_field_names_rejected(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("x", struct(("y", "int"), ("y", "string")))])
    c = write(tmp_path / "a.csv", "id,x\n1,\n")
    res = run(["--output", "-", "--key", "id", "--schema", s, c])
    assert res.returncode != 0
    assert res.stdout == b""


def test_map_with_non_string_key_rejected(tmp_path):
    s = schema(tmp_path, [("id", "int"), ("m", {"map": {"key": "int", "value": "int"}})])
    c = write(tmp_path / "a.csv", "id,m\n1,\n")
    res = run(["--output", "-", "--key", "id", "--schema", s, c])
    assert res.returncode != 0
    assert res.stdout == b""


# --------------------------------------------------------------------------
# Parquet nested struct with schema
# --------------------------------------------------------------------------


def test_parquet_struct_with_schema(tmp_path):
    p = write_parquet(
        tmp_path / "n.parquet",
        [{"name": "id", "type": INT64},
         {"name": "info", "children": [{"name": "x", "type": INT64},
                                       {"name": "s", "type": BYTE_ARRAY, "converted": UTF8}]}],
        [[{"id": 1, "info": {"x": 50, "s": "a"}},
          {"id": 2, "info": {"x": 7, "s": None}},
          {"id": 3, "info": None}]],
    )
    s = schema(tmp_path, [("id", "int"), ("info", struct(("x", "int"), ("s", "string")))])
    header, rows = merge(["--key", "info.x", "--schema", s, p])
    assert header == ["id", "info"]
    assert rows == [
        ["3", ""],
        ["2", '{"x":7,"s":null}'],
        ["1", '{"x":50,"s":"a"}'],
    ]
