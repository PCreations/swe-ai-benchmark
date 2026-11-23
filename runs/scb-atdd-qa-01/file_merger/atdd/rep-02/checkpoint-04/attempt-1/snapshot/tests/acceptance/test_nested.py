"""Acceptance tests for checkpoint 4: nested types (struct / array / map / json)."""

import csv
import io
import json
from pathlib import Path

import pytest


def ok(res):
    assert res.returncode == 0, f"exit={res.returncode}\nstderr:\n{res.stderr}"
    return res


def err(res, code):
    assert res.returncode == code, (
        f"expected exit {code}, got {res.returncode}\nstderr:\n{res.stderr}")
    assert res.stderr.strip() != ""
    return res


def jsonl(*objs):
    return "".join(json.dumps(o) + "\n" for o in objs)


def read_rows(path):
    text = Path(path).read_bytes().decode("utf-8")
    return list(csv.reader(io.StringIO(text, newline="")))


def all_part_files(root):
    return sorted(p for p in Path(root).rglob("*.csv") if p.is_file())


def schema(write_file, cols, name="schema.json"):
    return write_file(name, {"columns": [{"name": n, "type": t} for n, t in cols]})


def struct(*fields):
    return {"struct": {"fields": [{"name": n, "type": t} for n, t in fields]}}


def array(t):
    return {"array": {"element": t}}


def mapof(t):
    return {"map": {"key": "string", "value": t}}


USER = struct(("id", "int"), ("name", "string"), ("prefs", mapof("string")))
ITEMS = array(struct(("sku", "string"), ("qty", "int")))


# ------------------------------------------------------- canonical encoding


def test_jsonl_struct_canonical_json_schema_order(run, write_file):
    sch = schema(write_file, [("id", "int"), ("user", USER)])
    a = write_file("a.jsonl", jsonl(
        {"id": 2, "user": {"prefs": {"z": "1", "a": "2"}, "name": "bob", "id": 20}},
        {"id": 1, "user": {"name": "al", "id": 10}},
    ))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert res.rows == [
        ["id", "user"],
        ["1", '{"id":10,"name":"al","prefs":null}'],
        ["2", '{"id":20,"name":"bob","prefs":{"a":"2","z":"1"}}'],
    ]


def test_exact_csv_bytes_nested_cell_is_quoted(run, write_file):
    sch = schema(write_file, [("id", "int"), ("user", struct(("n", "string")))])
    a = write_file("a.jsonl", jsonl({"id": 1, "user": {"n": "x"}}))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert res.text == 'id,user\n1,"{""n"":""x""}"\n'


def test_array_of_struct_cast_recursively(run, write_file):
    sch = schema(write_file, [("id", "int"), ("items", ITEMS)])
    a = write_file("a.jsonl", jsonl(
        {"id": 1, "items": [{"qty": "3", "sku": "b"}, {"sku": "a", "qty": 1}, {"sku": "c"}]},
        {"id": 2, "items": []},
    ))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert res.rows[1:] == [
        ["1", '[{"sku":"b","qty":3},{"sku":"a","qty":1},{"sku":"c","qty":null}]'],
        ["2", "[]"],
    ]


def test_map_values_cast_and_keys_sorted(run, write_file):
    sch = schema(write_file, [("id", "int"), ("m", mapof("int"))])
    a = write_file("a.jsonl", jsonl({"id": 1, "m": {"b": "2", "a": 1, "C": 3}}))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert res.rows[1] == ["1", '{"C":3,"a":1,"b":2}']


def test_temporal_inside_nested_normalized(run, write_file):
    sch = schema(write_file, [
        ("id", "int"),
        ("ev", struct(("at", "timestamp"), ("day", "date"), ("ok", "bool"))),
    ])
    a = write_file("a.jsonl", jsonl(
        {"id": 1, "ev": {"at": "2024-01-02T03:04:05+02:00", "day": "2024-03-05", "ok": "true"}},
    ))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert res.rows[1] == ["1", '{"at":"2024-01-02T01:04:05Z","day":"2024-03-05","ok":true}']


def test_whole_null_column_uses_null_literal_inner_null_is_json(run, write_file):
    sch = schema(write_file, [("id", "int"), ("user", USER)])
    a = write_file("a.jsonl", jsonl(
        {"id": 1, "user": None},
        {"id": 2},
        {"id": 3, "user": {"id": None, "name": None, "prefs": None}},
    ))
    res = ok(run(["--key", "id", "--schema", sch, "--csv-null-literal", "NULL"], [a]))
    assert res.rows[1:] == [
        ["1", "NULL"],
        ["2", "NULL"],
        ["3", '{"id":null,"name":null,"prefs":null}'],
    ]


def test_json_string_escaping_and_utf8(run, write_file):
    sch = schema(write_file, [("id", "int"), ("s", struct(("t", "string")))])
    a = write_file("a.jsonl", jsonl({"id": 1, "s": {"t": 'hé "q"\n'}}))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    cell = res.rows[1][1]
    assert cell == '{"t":"hé \\"q\\"\\n"}'
    assert json.loads(cell) == {"t": 'hé "q"\n'}


def test_nested_array_of_arrays(run, write_file):
    sch = schema(write_file, [("id", "int"), ("g", array(array("int")))])
    a = write_file("a.jsonl", jsonl({"id": 1, "g": [[3, "2"], [], None, [1]]}))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert res.rows[1] == ["1", "[[3,2],[],null,[1]]"]


# ------------------------------------------------------------ cast failures


def test_nested_cast_failure_coerce_null(run, write_file):
    sch = schema(write_file, [("id", "int"), ("items", ITEMS)])
    a = write_file("a.jsonl", jsonl({"id": 1, "items": [{"sku": "a", "qty": "x"}]}))
    res = ok(run(["--key", "id", "--schema", sch, "--on-type-error", "coerce-null"], [a]))
    assert res.rows[1] == ["1", '[{"sku":"a","qty":null}]']


def test_nested_cast_failure_keep_string(run, write_file):
    sch = schema(write_file, [("id", "int"), ("items", ITEMS)])
    a = write_file("a.jsonl", jsonl({"id": 1, "items": [{"sku": "a", "qty": "x"}]}))
    res = ok(run(["--key", "id", "--schema", sch, "--on-type-error", "keep-string"], [a]))
    assert res.rows[1] == ["1", '[{"sku":"a","qty":"x"}]']


def test_nested_cast_failure_fail_is_error_4(run, write_file):
    sch = schema(write_file, [("id", "int"), ("items", ITEMS)])
    a = write_file("a.jsonl", jsonl({"id": 1, "items": [{"sku": "a", "qty": "x"}]}))
    res = err(run(["--key", "id", "--schema", sch, "--on-type-error", "fail"], [a]), 4)
    assert "cannot cast" in res.stderr
    assert "qty" in res.stderr


def test_jsonl_object_for_flat_type_coerce_null(run, write_file):
    sch = schema(write_file, [("id", "int"), ("v", "string")])
    a = write_file("a.jsonl", jsonl({"id": 1, "v": {"a": 1}}, {"id": 2, "v": "ok"}))
    res = ok(run(["--key", "id", "--schema", sch, "--on-type-error", "coerce-null"], [a]))
    assert res.rows == [["id", "v"], ["1", ""], ["2", "ok"]]


def test_jsonl_scalar_for_struct_type_coerce_null(run, write_file):
    sch = schema(write_file, [("id", "int"), ("user", USER)])
    a = write_file("a.jsonl", jsonl({"id": 1, "user": 5}))
    res = ok(run(["--key", "id", "--schema", sch, "--on-type-error", "coerce-null"], [a]))
    assert res.rows == [["id", "user"], ["1", ""]]


# ------------------------------------------------------------ CSV / TSV cells


def test_csv_cell_json_literal_for_nested(run, write_file):
    sch = schema(write_file, [("id", "int"), ("items", ITEMS)])
    a = write_file("a.csv", 'id,items\n2,"[{""sku"":""z"",""qty"":""5""}]"\n1,\n')
    res = ok(run(["--key", "id", "--schema", sch, "--csv-null-literal", "NULL"], [a]))
    assert res.rows == [["id", "items"], ["1", "NULL"], ["2", '[{"sku":"z","qty":5}]']]


def test_csv_invalid_json_cell_coerce_null(run, write_file):
    sch = schema(write_file, [("id", "int"), ("items", ITEMS)])
    a = write_file("a.csv", 'id,items\n1,not json\n2,[]\n')
    res = ok(run(["--key", "id", "--schema", sch, "--on-type-error", "coerce-null"], [a]))
    assert res.rows == [["id", "items"], ["1", ""], ["2", "[]"]]


def test_csv_invalid_json_cell_fail_mode_errors(run, write_file):
    sch = schema(write_file, [("id", "int"), ("items", ITEMS)])
    a = write_file("a.csv", 'id,items\n1,not json\n')
    res = run(["--key", "id", "--schema", sch, "--on-type-error", "fail"], [a])
    assert res.returncode in (4, 5), res.stderr
    assert res.stderr.strip() != ""


def test_tsv_json_type_column_sorted_by_primitive(run, write_file):
    sch = schema(write_file, [("id", "int"), ("payload", "json")])
    a = write_file("a.tsv", 'id\tpayload\n3\t{"b": [1, 2]}\n1\t[1, {"a": null}]\n')
    b = write_file("b.tsv", 'id\tpayload\n2\t42\n4\t\n')
    res = ok(run(["--key", "id", "--schema", sch, "--csv-null-literal", "NULL"], [a, b]))
    assert res.rows == [
        ["id", "payload"],
        ["1", '[1,{"a":null}]'],
        ["2", "42"],
        ["3", '{"b":[1,2]}'],
        ["4", "NULL"],
    ]


def test_jsonl_json_type_accepts_any_value(run, write_file):
    sch = schema(write_file, [("id", "int"), ("p", "JSON")])
    a = write_file("a.jsonl", jsonl(
        {"id": 1, "p": {"x": {"y": [True, None]}}},
        {"id": 2, "p": [1, "two"]},
        {"id": 3, "p": 7},
    ))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert res.rows[1:] == [
        ["1", '{"x":{"y":[true,null]}}'],
        ["2", '[1,"two"]'],
        ["3", "7"],
    ]


def test_without_schema_csv_json_cell_is_plain_string(run, write_file):
    a = write_file("a.csv", 'id,v\n1,"{""a"": 1}"\n')
    res = ok(run(["--key", "id"], [a]))
    assert res.rows == [["id", "v"], ["1", '{"a": 1}']]


# ------------------------------------------------------------ keys


def test_key_on_nested_struct_leaf(run, write_file):
    sch = schema(write_file, [("name", "string"), ("user", struct(("id", "int")))])
    a = write_file("a.jsonl", jsonl(
        {"name": "c", "user": {"id": 10}},
        {"name": "a", "user": {"id": 9}},
        {"name": "b", "user": {"id": "100"}},
    ))
    res = ok(run(["--key", "user.id", "--schema", sch], [a]))
    assert [r[0] for r in res.rows[1:]] == ["a", "c", "b"]
    res = ok(run(["--key", "user.id", "--desc", "--schema", sch], [a]))
    assert [r[0] for r in res.rows[1:]] == ["b", "c", "a"]


def test_key_composite_nested_and_flat(run, write_file):
    sch = schema(write_file, [("tag", "string"), ("ts", "timestamp"),
                              ("user", struct(("id", "int")))])
    a = write_file("a.jsonl", jsonl(
        {"tag": "x", "ts": "2024-01-02T00:00:00Z", "user": {"id": 2}},
        {"tag": "y", "ts": "2024-01-01T00:00:00Z", "user": {"id": 2}},
        {"tag": "z", "ts": "2024-01-05T00:00:00Z", "user": {"id": 1}},
    ))
    res = ok(run(["--key", "user.id,ts", "--schema", sch], [a]))
    assert [r[0] for r in res.rows[1:]] == ["z", "y", "x"]


def test_key_array_index_with_out_of_range_null(run, write_file):
    sch = schema(write_file, [("name", "string"), ("items", ITEMS)])
    a = write_file("a.jsonl", jsonl(
        {"name": "five", "items": [{"sku": "a", "qty": 5}]},
        {"name": "empty", "items": []},
        {"name": "two", "items": [{"sku": "b", "qty": 2}, {"sku": "c", "qty": 99}]},
        {"name": "nullel", "items": [None]},
    ))
    res = ok(run(["--key", "items.0.qty", "--schema", sch], [a]))
    # nulls sort first ascending (stable among themselves)
    assert [r[0] for r in res.rows[1:]] == ["empty", "nullel", "two", "five"]


def test_key_second_array_index(run, write_file):
    sch = schema(write_file, [("name", "string"), ("items", ITEMS)])
    a = write_file("a.jsonl", jsonl(
        {"name": "p", "items": [{"sku": "z", "qty": 1}, {"sku": "b", "qty": 1}]},
        {"name": "q", "items": [{"sku": "a", "qty": 1}, {"sku": "a", "qty": 1}]},
    ))
    res = ok(run(["--key", "items.1.sku", "--schema", sch], [a]))
    assert [r[0] for r in res.rows[1:]] == ["q", "p"]


def test_key_map_lookup_bracketed(run, write_file):
    sch = schema(write_file, [("name", "string"), ("attrs", mapof("string"))])
    a = write_file("a.jsonl", jsonl(
        {"name": "us", "attrs": {"country": "us"}},
        {"name": "none", "attrs": {"other": "x"}},
        {"name": "fr", "attrs": {"country": "fr", "zz": "a"}},
    ))
    res = ok(run(["--key", 'attrs["country"]', "--schema", sch], [a]))
    assert [r[0] for r in res.rows[1:]] == ["none", "fr", "us"]


def test_key_map_value_typed_ordering(run, write_file):
    sch = schema(write_file, [("name", "string"), ("m", mapof("int"))])
    a = write_file("a.jsonl", jsonl(
        {"name": "a", "m": {"n": 100}},
        {"name": "b", "m": {"n": "9"}},
        {"name": "c", "m": {"n": 20}},
    ))
    res = ok(run(["--key", 'm["n"]', "--schema", sch], [a]))
    assert [r[0] for r in res.rows[1:]] == ["b", "c", "a"]


@pytest.mark.parametrize("key", ["user", "items", "items.0", "user.prefs"])
def test_key_non_primitive_is_error_3(run, write_file, key):
    sch = schema(write_file, [("id", "int"), ("user", USER), ("items", ITEMS)])
    a = write_file("a.jsonl", jsonl({"id": 1}))
    res = err(run(["--key", key, "--schema", sch], [a]), 3)
    assert f'key column "{key}" does not resolve to a primitive' in res.stderr


def test_key_unknown_nested_field_is_error_3(run, write_file):
    sch = schema(write_file, [("id", "int"), ("user", USER)])
    a = write_file("a.jsonl", jsonl({"id": 1}))
    err(run(["--key", "user.nope", "--schema", sch], [a]), 3)


def test_key_on_json_whole_column_is_error_3(run, write_file):
    sch = schema(write_file, [("id", "int"), ("p", "json")])
    a = write_file("a.jsonl", jsonl({"id": 1, "p": 1}))
    err(run(["--key", "p", "--schema", sch], [a]), 3)


# ------------------------------------------------------------ partitioning


def test_partition_by_map_value(run, write_file, tmp_path):
    sch = schema(write_file, [("id", "int"), ("attrs", mapof("string"))])
    a = write_file("a.jsonl", jsonl(
        {"id": 3, "attrs": {"country": "fr"}},
        {"id": 1, "attrs": {"country": "us"}},
        {"id": 2, "attrs": {"country": "fr"}},
    ))
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", 'attrs["country"]', "--schema", sch],
           [a], output=str(out)))
    files = all_part_files(out)
    assert len(files) == 2
    contents = sorted(read_rows(f) for f in files)
    assert contents == sorted([
        [["id", "attrs"], ["2", '{"country":"fr"}'], ["3", '{"country":"fr"}']],
        [["id", "attrs"], ["1", '{"country":"us"}']],
    ])
    dirs = sorted(f.parent.name for f in files)
    assert dirs[0].endswith("=fr") and dirs[1].endswith("=us")


def test_partition_by_struct_leaf(run, write_file, tmp_path):
    sch = schema(write_file, [("id", "int"), ("user", struct(("g", "string")))])
    a = write_file("a.jsonl", jsonl(
        {"id": 2, "user": {"g": "b"}},
        {"id": 1, "user": {"g": "a"}},
        {"id": 3, "user": {"g": "a"}},
    ))
    out = tmp_path / "out"
    ok(run(["--key", "id", "--partition-by", "user.g", "--schema", sch],
           [a], output=str(out)))
    files = all_part_files(out)
    assert len(files) == 2
    by_dir = {f.parent.name: read_rows(f) for f in files}
    assert sorted(by_dir) == ["user.g=a", "user.g=b"]
    assert by_dir["user.g=a"] == [["id", "user"], ["1", '{"g":"a"}'], ["3", '{"g":"a"}']]
    assert by_dir["user.g=b"] == [["id", "user"], ["2", '{"g":"b"}']]


def test_partition_by_non_primitive_is_error_3(run, write_file, tmp_path):
    sch = schema(write_file, [("id", "int"), ("user", USER)])
    a = write_file("a.jsonl", jsonl({"id": 1}))
    res = err(run(["--key", "id", "--partition-by", "user", "--schema", sch], [a],
                  output=str(tmp_path / "out")), 3)
    assert "does not resolve to a primitive" in res.stderr


# ------------------------------------------------------------ aliases


def test_builtin_aliases_case_insensitive(run, write_file):
    sch = schema(write_file, [
        ("id", "INTEGER"), ("f", "Double"), ("b", "BOOLEAN"), ("t", "Text"),
        ("ts", "datetime"), ("l", "long"), ("v", "varchar"), ("n", "number"),
    ])
    a = write_file("a.jsonl", jsonl(
        {"id": "10", "f": "2.5", "b": "true", "t": 1, "ts": "2024-01-02T03:04:05Z",
         "l": "7", "v": "x", "n": "1.5"},
        {"id": "9", "f": 1.5, "b": False, "t": "a", "ts": "2024-01-01T00:00:00Z",
         "l": 8, "v": "y", "n": 0.5},
    ))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert res.rows[0] == ["id", "f", "b", "t", "ts", "l", "v", "n"]
    assert [r[0] for r in res.rows[1:]] == ["9", "10"]
    assert res.rows[1][2] == "false" and res.rows[2][2] == "true"
    assert res.rows[2][4] == "2024-01-02T03:04:05Z"
    assert float(res.rows[2][1]) == 2.5


def test_list_alias_and_alias_inside_nested(run, write_file):
    sch = schema(write_file, [
        ("id", "int"),
        ("xs", "list<integer>"),
        ("s", {"struct": {"fields": [{"name": "k", "type": "BIGINT_ALIAS"}]}}),
    ])
    aliases = write_file("aliases.json", {"aliases": {"bigint_alias": "long"}})
    a = write_file("a.jsonl", jsonl({"id": 1, "xs": ["3", 1], "s": {"k": "4"}}))
    res = ok(run(["--key", "id", "--schema", sch, "--type-alias-file", aliases], [a]))
    assert res.rows == [["id", "xs", "s"], ["1", "[3,1]", '{"k":4}']]


def test_alias_file_transitive(run, write_file):
    sch = schema(write_file, [("code", "MyInt"), ("u", "uuid")])
    aliases = write_file("aliases.json", {"aliases": {
        "myint": "smallint", "smallint": "integer", "uuid": "string"}})
    a = write_file("a.csv", "code,u\n100,x\n9,y\n20,z\n")
    res = ok(run(["--key", "code", "--schema", sch, "--type-alias-file", aliases], [a]))
    assert res.rows == [["code", "u"], ["9", "y"], ["20", "z"], ["100", "x"]]


def test_alias_file_cycle_is_error_2(run, write_file):
    sch = schema(write_file, [("code", "a1")])
    aliases = write_file("aliases.json", {"aliases": {"a1": "a2", "a2": "A1"}})
    a = write_file("a.csv", "code\n1\n")
    res = err(run(["--key", "code", "--schema", sch, "--type-alias-file", aliases], [a]), 2)
    assert "unrecognized arguments" not in res.stderr
    # a non-cyclic alias file with the same flag must be accepted
    good = write_file("good.json", {"aliases": {"a1": "a2", "a2": "int"}})
    ok(run(["--key", "code", "--schema", sch, "--type-alias-file", good], [a]))


def test_unknown_type_errors_deterministically(run, write_file):
    sch = schema(write_file, [("code", "nosuchtype")])
    a = write_file("a.csv", "code\n1\n")
    r1 = run(["--key", "code", "--schema", sch], [a])
    r2 = run(["--key", "code", "--schema", sch], [a])
    assert r1.returncode != 0
    assert r1.stderr.strip() != ""
    assert (r1.returncode, r1.stderr) == (r2.returncode, r2.stderr)


# ------------------------------------------------------------ Parquet nested


@pytest.fixture
def nested_parquet(tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    p = tmp_path / "nested.parquet"
    t = pa.table({
        "id": pa.array([2, 1], pa.int64()),
        "user": pa.array(
            [{"name": "bob", "id": 20}, {"name": "al", "id": 10}],
            pa.struct([("name", pa.string()), ("id", pa.int64())])),
        "tags": pa.array([["x", "y"], []], pa.list_(pa.string())),
        "attrs": pa.array([[("z", "1"), ("a", "2")], None],
                          pa.map_(pa.string(), pa.string())),
    })
    pq.write_table(t, str(p))
    return str(p)


def test_parquet_nested_with_schema(run, write_file, nested_parquet):
    sch = schema(write_file, [
        ("id", "int"),
        ("user", struct(("id", "int"), ("name", "string"))),
        ("tags", array("string")),
        ("attrs", mapof("string")),
    ])
    res = ok(run(["--key", "user.id", "--schema", sch], [nested_parquet]))
    assert res.rows == [
        ["id", "user", "tags", "attrs"],
        ["1", '{"id":10,"name":"al"}', "[]", ""],
        ["2", '{"id":20,"name":"bob"}', '["x","y"]', '{"a":"2","z":"1"}'],
    ]


def test_parquet_nested_without_schema_is_error_6(run, nested_parquet):
    res = err(run(["--key", "id"], [nested_parquet]), 6)
    assert "nested structure requires provided --schema" in res.stderr


def test_mixed_parquet_and_jsonl_nested(run, write_file, nested_parquet):
    sch = schema(write_file, [
        ("id", "int"),
        ("user", struct(("id", "int"), ("name", "string"))),
    ])
    a = write_file("a.jsonl", jsonl({"id": 3, "user": {"id": 15, "name": "jo"}}))
    res = ok(run(["--key", "user.id", "--desc", "--schema", sch], [a, nested_parquet]))
    assert res.rows == [
        ["id", "user"],
        ["2", '{"id":20,"name":"bob"}'],
        ["3", '{"id":15,"name":"jo"}'],
        ["1", '{"id":10,"name":"al"}'],
    ]


def test_jsonl_nested_without_schema_message(run, write_file):
    a = write_file("a.jsonl", jsonl({"id": 1, "v": {"a": 1}}))
    res = err(run(["--key", "id"], [a]), 6)
    assert "nested structure requires provided --schema" in res.stderr


def test_nested_cast_fail_message_format(run, write_file):
    sch = schema(write_file, [("id", "int"), ("items", ITEMS)])
    a = write_file("a.jsonl", jsonl({"id": 1, "items": [{"sku": "a", "qty": 2}]},
                                    {"id": 2, "items": [{"sku": "a", "qty": "x"}]}))
    res = err(run(["--key", "id", "--schema", sch, "--on-type-error", "fail"], [a]), 4)
    assert 'ERR 4 cannot cast "x" to int in field "items.0.qty"' in res.stderr
    assert "line=2" in res.stderr


def test_csv_invalid_json_cell_keep_string(run, write_file):
    sch = schema(write_file, [("id", "int"), ("items", ITEMS)])
    a = write_file("a.csv", "id,items\n1,not json\n")
    res = ok(run(["--key", "id", "--schema", sch, "--on-type-error", "keep-string"], [a]))
    assert res.rows == [["id", "items"], ["1", "not json"]]
