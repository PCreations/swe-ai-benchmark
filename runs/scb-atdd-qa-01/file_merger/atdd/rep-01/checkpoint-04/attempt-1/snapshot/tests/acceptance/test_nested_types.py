"""Checkpoint 4: nested types (struct, array, map, json), type aliases, field-path keys."""
import json
import os

import pytest

from conftest import parse


def jsonl(*objs):
    return "".join(json.dumps(o) + "\n" for o in objs)


def schema(runner, cols, name="schema.json"):
    return runner.write(name, json.dumps(
        {"columns": [{"name": n, "type": t} for n, t in cols]}))


def struct(*fields):
    return {"struct": {"fields": [{"name": n, "type": t} for n, t in fields]}}


def array(t):
    return {"array": {"element": t}}


def mapof(t):
    return {"map": {"key": "string", "value": t}}


USER_T = struct(("id", "int"), ("name", "string"),
                ("prefs", mapof("string")))
ITEMS_T = array(struct(("sku", "string"), ("qty", "int")))


def tree(root):
    out = []
    for dp, _, fns in os.walk(root):
        for fn in fns:
            out.append(os.path.relpath(os.path.join(dp, fn), root).replace(os.sep, "/"))
    return sorted(out)


def read_rows(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return parse(f.read())


# ---------------------------------------------------------------- JSONL nested output

def test_jsonl_struct_canonical_json_field_order_and_nulls(runner):
    s = schema(runner, [("id", "int"), ("user", USER_T)])
    a = runner.write("a.jsonl", jsonl(
        {"id": 2, "user": {"prefs": {"z": "1", "a": "2"}, "name": "bob", "id": "7"}},
        {"id": 1, "user": {"name": "al"}},
    ))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [
        ["id", "user"],
        ["1", '{"id":null,"name":"al","prefs":null}'],
        ["2", '{"id":7,"name":"bob","prefs":{"a":"2","z":"1"}}'],
    ]


def test_jsonl_array_of_structs_preserves_order(runner):
    s = schema(runner, [("id", "int"), ("items", ITEMS_T)])
    a = runner.write("a.jsonl", jsonl(
        {"id": 1, "items": [{"qty": 3, "sku": "z"}, {"sku": "a", "qty": "1"}]},
        {"id": 2, "items": []},
    ))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [
        ["id", "items"],
        ["1", '[{"sku":"z","qty":3},{"sku":"a","qty":1}]'],
        ["2", "[]"],
    ]


def test_whole_nested_null_emits_null_literal(runner):
    s = schema(runner, [("id", "int"), ("user", USER_T), ("items", ITEMS_T)])
    a = runner.write("a.jsonl", jsonl({"id": 1, "user": None}, {"id": 2}))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--csv-null-literal", "NULL", a)
    assert parse(r.stdout) == [
        ["id", "user", "items"],
        ["1", "NULL", "NULL"],
        ["2", "NULL", "NULL"],
    ]


def test_nested_inner_nulls_are_json_null_not_literal(runner):
    s = schema(runner, [("id", "int"), ("xs", array("int"))])
    a = runner.write("a.jsonl", jsonl({"id": 1, "xs": [1, None, 3]}))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--csv-null-literal", "NULL", a)
    assert parse(r.stdout) == [["id", "xs"], ["1", "[1,null,3]"]]


def test_nested_temporal_normalization(runner):
    s = schema(runner, [("id", "int"),
                        ("ev", struct(("at", "timestamp"), ("d", "date"), ("ok", "bool")))])
    a = runner.write("a.jsonl", jsonl(
        {"id": 1, "ev": {"at": "2024-03-01T10:00:00+02:00", "d": "2024-03-01", "ok": "true"}},
    ))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout)[1] == [
        "1", '{"at":"2024-03-01T08:00:00Z","d":"2024-03-01","ok":true}']


def test_nested_string_escaping_minified_utf8(runner):
    s = schema(runner, [("id", "int"), ("m", mapof("string"))])
    a = runner.write("a.jsonl", jsonl({"id": 1, "m": {"k": 'say "hi"\n', "e": "é"}}))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout)[1] == ["1", '{"e":"é","k":"say \\"hi\\"\\n"}']


def test_map_of_arrays(runner):
    s = schema(runner, [("id", "int"), ("m", mapof(array("int")))])
    a = runner.write("a.jsonl", jsonl({"id": 1, "m": {"b": [2, 1], "a": []}}))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout)[1] == ["1", '{"a":[],"b":[2,1]}']


# ---------------------------------------------------------------- nested cast errors

def test_nested_cast_error_coerce_null(runner):
    s = schema(runner, [("id", "int"), ("items", ITEMS_T)])
    a = runner.write("a.jsonl", jsonl({"id": 1, "items": [{"sku": "a", "qty": "x"}]}))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "coerce-null", a)
    assert parse(r.stdout)[1] == ["1", '[{"sku":"a","qty":null}]']


def test_nested_cast_error_keep_string(runner):
    s = schema(runner, [("id", "int"), ("items", ITEMS_T)])
    a = runner.write("a.jsonl", jsonl({"id": 1, "items": [{"sku": "a", "qty": "x"}]}))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "keep-string", a)
    assert parse(r.stdout)[1] == ["1", '[{"sku":"a","qty":"x"}]']


def test_nested_cast_error_fail(runner, tmp_path):
    s = schema(runner, [("id", "int"), ("items", ITEMS_T)])
    a = runner.write("a.jsonl", jsonl({"id": 1, "items": [{"sku": "a", "qty": "x"}]}))
    out = tmp_path / "out.csv"
    r = runner.run("--output", str(out), "--key", "id", "--schema", s,
                   "--on-type-error", "fail", a)
    assert r.returncode != 0
    assert "qty" in r.stderr
    assert not out.exists()


def test_jsonl_object_for_flat_column_coerce_null(runner):
    s = schema(runner, [("id", "int"), ("v", "int")])
    a = runner.write("a.jsonl", jsonl({"id": 1, "v": {"a": 1}}, {"id": 2, "v": [1]}, {"id": 3, "v": 4}))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "coerce-null", a)
    assert parse(r.stdout) == [["id", "v"], ["1", ""], ["2", ""], ["3", "4"]]


def test_jsonl_object_for_flat_column_fail(runner):
    s = schema(runner, [("id", "int"), ("v", "int")])
    a = runner.write("a.jsonl", jsonl({"id": 1, "v": {"a": 1}}))
    r = runner.run("--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", a)
    assert r.returncode != 0
    assert r.stderr.strip() != ""


# ---------------------------------------------------------------- json type

def test_json_type_accepts_any_value(runner):
    s = schema(runner, [("id", "int"), ("payload", "json")])
    a = runner.write("a.jsonl", jsonl(
        {"id": 1, "payload": {"a": [1, 2], "b": None}},
        {"id": 2, "payload": [1, {"x": True}]},
        {"id": 3, "payload": 5},
        {"id": 4, "payload": None},
    ))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [
        ["id", "payload"],
        ["1", '{"a":[1,2],"b":null}'],
        ["2", '[1,{"x":true}]'],
        ["3", "5"],
        ["4", ""],
    ]


def test_json_type_from_tsv_cells(runner):
    s = schema(runner, [("id", "int"), ("payload", "JSON")])
    a = runner.write("a.tsv", 'id\tpayload\n2\t{"k": [1, 2]}\n1\t[ true , null ]\n3\t\n')
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [
        ["id", "payload"],
        ["1", "[true,null]"],
        ["2", '{"k":[1,2]}'],
        ["3", ""],
    ]


# ---------------------------------------------------------------- CSV cells

def test_csv_cell_json_cast_to_nested(runner):
    s = schema(runner, [("id", "int"), ("user", USER_T)])
    a = runner.write("a.csv",
                     'id,user\n'
                     '2,"{""name"": ""b"", ""id"": ""5""}"\n'
                     '1,\n')
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [
        ["id", "user"],
        ["1", ""],
        ["2", '{"id":5,"name":"b","prefs":null}'],
    ]


def test_csv_cell_invalid_json_coerce_null(runner):
    s = schema(runner, [("id", "int"), ("xs", array("int"))])
    a = runner.write("a.csv", 'id,xs\n1,"[1,2"\n2,"[3]"\n')
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "coerce-null", a)
    assert parse(r.stdout) == [["id", "xs"], ["1", ""], ["2", "[3]"]]


def test_csv_cell_invalid_json_fail(runner):
    s = schema(runner, [("id", "int"), ("xs", array("int"))])
    a = runner.write("a.csv", 'id,xs\n1,"[1,2"\n')
    r = runner.run("--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", a)
    assert r.returncode != 0
    assert r.stderr.strip() != ""


def test_csv_json_cells_without_schema_are_strings(runner):
    a = runner.write("a.csv", 'id,v\n5,"{""a"": 1}"\n')
    r = runner.run_ok("--output", "-", "--key", "id", a)
    assert parse(r.stdout) == [["id", "v"], ["5", '{"a": 1}']]


# ---------------------------------------------------------------- Parquet nested

def _write_nested_parquet(path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    user_t = pa.struct([("id", pa.int64()), ("name", pa.string()),
                        ("prefs", pa.map_(pa.string(), pa.string()))])
    items_t = pa.list_(pa.struct([("sku", pa.string()), ("qty", pa.int64())]))
    t = pa.table({
        "id": pa.array([2, 1], pa.int64()),
        "user": pa.array([
            {"id": 20, "name": "b", "prefs": [("z", "1"), ("a", "2")]},
            {"id": 10, "name": "a", "prefs": None},
        ], user_t),
        "items": pa.array([[{"sku": "s1", "qty": 1}], None], items_t),
    })
    pq.write_table(t, path)


def test_parquet_nested_with_schema(runner):
    p = str(runner.tmp / "n.parquet")
    _write_nested_parquet(p)
    s = schema(runner, [("id", "int"), ("user", USER_T), ("items", ITEMS_T)])
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, p)
    assert parse(r.stdout) == [
        ["id", "user", "items"],
        ["1", '{"id":10,"name":"a","prefs":null}', ""],
        ["2", '{"id":20,"name":"b","prefs":{"a":"2","z":"1"}}', '[{"sku":"s1","qty":1}]'],
    ]


def test_parquet_nested_without_schema_is_error_6(runner):
    p = str(runner.tmp / "n.parquet")
    _write_nested_parquet(p)
    r = runner.run("--output", "-", "--key", "id", p)
    assert r.returncode == 6, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert "nested structure requires provided --schema" in r.stderr


def test_jsonl_nested_without_schema_message(runner):
    a = runner.write("a.jsonl", jsonl({"id": 1, "u": {"a": 1}}))
    r = runner.run("--output", "-", "--key", "id", a)
    assert r.returncode == 6, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert "nested structure requires provided --schema" in r.stderr


# ---------------------------------------------------------------- type aliases

def test_builtin_aliases_case_insensitive(runner):
    s = schema(runner, [
        ("id", "INTEGER"), ("f", "Double"), ("b", "boolean"), ("t", "DateTime"),
        ("s", "varchar"), ("xs", "list<long>"),
    ])
    a = runner.write("a.jsonl", jsonl(
        {"id": "2", "f": 1, "b": 1, "t": "2024-01-01T00:00:00+01:00", "s": 5, "xs": ["1", 2]},
        {"id": 1, "f": 2.5, "b": "false", "t": "2024-01-01T00:00:00Z", "s": "x", "xs": []},
    ))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [
        ["id", "f", "b", "t", "s", "xs"],
        ["1", "2.5", "false", "2024-01-01T00:00:00Z", "x", "[]"],
        ["2", "1.0", "true", "2023-12-31T23:00:00Z", "5", "[1,2]"],
    ]


def test_aliases_inside_nested_types(runner):
    s = schema(runner, [("id", "number"),
                        ("u", struct(("n", "TEXT"), ("k", "Long")))])
    a = runner.write("a.jsonl", jsonl({"id": 1, "u": {"n": "a", "k": "3"}}))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout)[1][1] == '{"n":"a","k":3}'


def test_alias_file_transitive(runner):
    al = runner.write("aliases.json", json.dumps(
        {"aliases": {"SmallInt": "int", "tiny": "smallint", "uuid": "text", "myts": "timestamp"}}))
    s = schema(runner, [("id", "TINY"), ("u", "uuid"), ("t", "myts")])
    a = runner.write("a.csv", "id,u,t\n10,abc,2024-01-01T01:00:00+01:00\n9,def,2024-01-02T00:00:00Z\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--type-alias-file", al, a)
    assert parse(r.stdout) == [
        ["id", "u", "t"],
        ["9", "def", "2024-01-02T00:00:00Z"],
        ["10", "abc", "2024-01-01T00:00:00Z"],
    ]


def test_alias_cycle_is_error_2(runner):
    al = runner.write("aliases.json", json.dumps({"aliases": {"a": "b", "b": "a"}}))
    s = schema(runner, [("id", "int"), ("x", "a")])
    a = runner.write("a.csv", "id,x\n1,2\n")
    r = runner.run("--output", "-", "--key", "id", "--schema", s, "--type-alias-file", al, a)
    assert r.returncode == 2, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert r.stdout == ""


def test_unknown_type_is_error(runner):
    s = schema(runner, [("id", "int"), ("x", "wibble")])
    a = runner.write("a.csv", "id,x\n1,2\n")
    r1 = runner.run("--output", "-", "--key", "id", "--schema", s, a)
    r2 = runner.run("--output", "-", "--key", "id", "--schema", s, a)
    assert r1.returncode != 0
    assert (r1.returncode, r1.stderr) == (r2.returncode, r2.stderr)


# ---------------------------------------------------------------- field-path keys

def test_key_on_struct_leaf(runner):
    s = schema(runner, [("id", "int"), ("user", USER_T)])
    a = runner.write("a.jsonl", jsonl(
        {"id": 1, "user": {"id": 30, "name": "c"}},
        {"id": 2, "user": {"id": "4", "name": "a"}},
        {"id": 3, "user": {"id": 10, "name": "b"}},
    ))
    r = runner.run_ok("--output", "-", "--key", "user.id", "--schema", s, a)
    assert [row[0] for row in parse(r.stdout)[1:]] == ["2", "3", "1"]


def test_key_on_array_index_with_out_of_range_null(runner):
    s = schema(runner, [("id", "int"), ("items", ITEMS_T)])
    a = runner.write("a.jsonl", jsonl(
        {"id": 1, "items": [{"sku": "a", "qty": 5}]},
        {"id": 2, "items": []},
        {"id": 3, "items": [{"sku": "b", "qty": 2}, {"sku": "c", "qty": 9}]},
        {"id": 4},
    ))
    r = runner.run_ok("--output", "-", "--key", "items.0.qty,id", "--schema", s, a)
    assert [row[0] for row in parse(r.stdout)[1:]] == ["2", "4", "3", "1"]


def test_key_on_map_lookup_desc(runner):
    s = schema(runner, [("id", "int"), ("attrs", mapof("string"))])
    a = runner.write("a.jsonl", jsonl(
        {"id": 1, "attrs": {"country": "FR"}},
        {"id": 2, "attrs": {"other": "x"}},
        {"id": 3, "attrs": {"country": "US"}},
    ))
    r = runner.run_ok("--output", "-", "--key", 'attrs["country"]', "--schema", s, "--desc", a)
    assert [row[0] for row in parse(r.stdout)[1:]] == ["3", "1", "2"]


@pytest.mark.parametrize("key", ["user", "items", "user.prefs", "items.0"])
def test_key_on_non_primitive_is_error_3(runner, key):
    s = schema(runner, [("id", "int"), ("user", USER_T), ("items", ITEMS_T)])
    a = runner.write("a.jsonl", jsonl({"id": 1, "user": {"id": 1}, "items": []}))
    r = runner.run("--output", "-", "--key", key, "--schema", s, a)
    assert r.returncode == 3, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert f'key column "{key}" does not resolve to a primitive' in r.stderr


def test_key_on_json_column_is_error_3(runner):
    s = schema(runner, [("id", "int"), ("p", "json")])
    a = runner.write("a.jsonl", jsonl({"id": 1, "p": {"a": 1}}))
    r = runner.run("--output", "-", "--key", "p", "--schema", s, a)
    assert r.returncode == 3, f"stdout:{r.stdout}\nstderr:{r.stderr}"


def test_key_path_unknown_field_is_error_3(runner):
    s = schema(runner, [("id", "int"), ("user", USER_T)])
    a = runner.write("a.jsonl", jsonl({"id": 1, "user": {"id": 1}}))
    r = runner.run("--output", "-", "--key", "user.nope", "--schema", s, a)
    assert r.returncode == 3, f"stdout:{r.stdout}\nstderr:{r.stderr}"


def test_partition_by_map_value(runner, tmp_path):
    s = schema(runner, [("id", "int"), ("attrs", mapof("string"))])
    a = runner.write("a.jsonl", jsonl(
        {"id": 3, "attrs": {"country": "FR"}},
        {"id": 1, "attrs": {"country": "US"}},
        {"id": 2, "attrs": {"country": "FR"}},
    ))
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id", "--partition-by", 'attrs["country"]',
                  "--schema", s, a)
    files = tree(out)
    assert len(files) == 2
    by_val = {}
    for f in files:
        top = f.split("/")[0]
        assert f.endswith("/part-00000.csv")
        by_val[top.rsplit("=", 1)[1]] = read_rows(out / f)
    assert by_val["FR"] == [
        ["id", "attrs"],
        ["2", '{"country":"FR"}'],
        ["3", '{"country":"FR"}'],
    ]
    assert by_val["US"] == [["id", "attrs"], ["1", '{"country":"US"}']]


def test_partition_by_struct_is_error_3(runner, tmp_path):
    s = schema(runner, [("id", "int"), ("user", USER_T)])
    a = runner.write("a.jsonl", jsonl({"id": 1, "user": {"id": 1}}))
    r = runner.run("--output", str(tmp_path / "out"), "--key", "id",
                   "--partition-by", "user", "--schema", s, a)
    assert r.returncode == 3, f"stdout:{r.stdout}\nstderr:{r.stderr}"


def test_nested_cast_fail_message_and_exit_4(runner):
    s = schema(runner, [("id", "int"), ("items", ITEMS_T)])
    a = runner.write("a.jsonl", jsonl({"id": 1, "items": [{"sku": "a", "qty": "x"}]}))
    r = runner.run("--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail", a)
    assert r.returncode == 4, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert 'ERR 4 cannot cast "x" to int in field "items.0.qty"' in r.stderr
    assert "line=1" in r.stderr


def test_parquet_and_jsonl_nested_merged_sorted_by_leaf(runner):
    p = str(runner.tmp / "n.parquet")
    _write_nested_parquet(p)
    a = runner.write("a.jsonl", jsonl({"id": 3, "user": {"id": 15, "name": "j"}}))
    s = schema(runner, [("id", "int"), ("user", USER_T), ("items", ITEMS_T)])
    r = runner.run_ok("--output", "-", "--key", "user.id", "--schema", s, "--desc", p, a)
    assert [row[0] for row in parse(r.stdout)[1:]] == ["2", "3", "1"]
