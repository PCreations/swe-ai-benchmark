"""QA round 1 (checkpoint 4): nested types regressions.

Reproductions for:
- correct_nested/case8 (and related case5/case1): a nested column whose value
  arrives as a JSON *text* string (JSONL string value / CSV cell) must be parsed
  and cast to the declared nested type instead of being nulled.
- correct_partition_nested/partition_by_map_value: partitioning by a map lookup
  path must write partition directories named after the field path as given,
  i.e. ``attrs["region"]=east``.
"""
import json
import os

from conftest import parse


def jsonl(*objs):
    return "".join(json.dumps(o) + "\n" for o in objs)


def write_schema(runner, cols):
    return runner.write("schema.json", json.dumps(
        {"columns": [{"name": n, "type": t} for n, t in cols]}))


USER_NAME_T = {"struct": {"fields": [{"name": "name", "type": "string"}]}}


def test_jsonl_struct_given_as_json_text_is_parsed(runner):
    s = write_schema(runner, [("id", "int"), ("user", USER_NAME_T)])
    a = runner.write("a.jsonl", jsonl(
        {"id": 1, "user": "not json"},
        {"id": 2, "user": '{"name":"ok"}'},
    ))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "coerce-null", a)
    assert parse(r.stdout) == [
        ["id", "user"],
        ["1", ""],
        ["2", '{"name":"ok"}'],
    ]


def test_jsonl_array_given_as_json_text_is_parsed(runner):
    items_t = {"array": {"element": {"struct": {"fields": [
        {"name": "sku", "type": "string"}, {"name": "qty", "type": "int"}]}}}}
    s = write_schema(runner, [("id", "int"), ("items", items_t)])
    a = runner.write("a.jsonl", jsonl(
        {"id": 1, "items": '[{"qty":"2","sku":"y"}]'},
    ))
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [
        ["id", "items"],
        ["1", '[{"sku":"y","qty":2}]'],
    ]


def _read(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return parse(f.read())


def test_partition_by_map_value_directory_uses_path_text(runner, tmp_path):
    s = write_schema(runner, [
        ("id", "int"), ("name", "string"),
        ("attrs", {"map": {"key": "string", "value": "string"}}),
    ])
    a = runner.write("a.jsonl", jsonl(
        {"id": 2, "name": "Bob", "attrs": {"tier": "gold", "region": "east"}},
        {"id": 3, "name": "Cy", "attrs": {"region": "west"}},
        {"id": 1, "name": "Alice", "attrs": {"region": "east", "tier": "silver"}},
    ))
    out = tmp_path / "out"
    runner.run_ok("--output", str(out), "--key", "id",
                  "--partition-by", 'attrs["region"]', "--schema", s, a)
    east = out / 'attrs["region"]=east' / "part-00000.csv"
    west = out / 'attrs["region"]=west' / "part-00000.csv"
    assert os.path.isfile(east), sorted(os.listdir(out))
    assert _read(east) == [
        ["id", "name", "attrs"],
        ["1", "Alice", '{"region":"east","tier":"silver"}'],
        ["2", "Bob", '{"region":"east","tier":"gold"}'],
    ]
    assert _read(west) == [
        ["id", "name", "attrs"],
        ["3", "Cy", '{"region":"west"}'],
    ]


def test_tsv_json_cells_written_with_csv_style_quoting(runner):
    # A TSV produced by a CSV-style writer quotes cells containing '"' and
    # doubles inner quotes; nested/json targets must still get the JSON value.
    s = write_schema(runner, [("id", "int"), ("payload", "json"), ("user", USER_NAME_T)])
    a = runner.write("a.tsv",
                     'id\tpayload\tuser\n'
                     '1\t"{""a"":[1,2],""b"":{""x"":true}}"\t"{""name"":""ok""}"\n'
                     '2\t[1,2,3]\t\n'
                     '3\t42\t\n')
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [
        ["id", "payload", "user"],
        ["1", '{"a":[1,2],"b":{"x":true}}', '{"name":"ok"}'],
        ["2", "[1,2,3]", ""],
        ["3", "42", ""],
    ]
