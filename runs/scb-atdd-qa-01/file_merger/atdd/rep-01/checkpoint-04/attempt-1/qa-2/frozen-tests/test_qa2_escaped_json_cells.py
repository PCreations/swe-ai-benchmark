"""QA round 2 (checkpoint 4): JSON cells in CSV/TSV written with backslash-escaped quotes.

QA failures correct_nested/case1, case5, case8 and correct_aliases/case1 all show
nested / json columns (and, for aliases/case1, the whole row) coming out null
for rows read from delimited files, while JSONL rows are fine.

Reproduction: delimited writers commonly emit JSON cells as
``"{\\"a\\":1}"`` (backslash-escaped quotes instead of doubled quotes). The
spec requires a CSV/TSV cell targeting a nested/json column to hold one JSON
literal; such a cell holds a valid JSON literal once its escaping is undone,
and must be parsed and cast, not nulled (nor shift the following fields).
"""
import json

from conftest import parse


def write_schema(runner, cols, name="schema.json"):
    return runner.write(name, json.dumps(
        {"columns": [{"name": n, "type": t} for n, t in cols]}))


def jsonl(*objs):
    return "".join(json.dumps(o) + "\n" for o in objs)


USER_NAME_T = {"struct": {"fields": [{"name": "name", "type": "string"}]}}


# correct_nested/case5 shape
def test_csv_json_column_with_backslash_escaped_object(runner):
    s = write_schema(runner, [("id", "int"), ("payload", "json")])
    a = runner.write("a.csv",
                     'id,payload\n'
                     '1,"{\\"a\\":[1,2],\\"b\\":{\\"x\\":true}}"\n'
                     '2,"[1,2,3]"\n'
                     '3,42\n')
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "coerce-null", a)
    assert parse(r.stdout) == [
        ["id", "payload"],
        ["1", '{"a":[1,2],"b":{"x":true}}'],
        ["2", "[1,2,3]"],
        ["3", "42"],
    ]


# correct_nested/case8 shape
def test_csv_struct_cell_with_backslash_escaped_quotes(runner):
    s = write_schema(runner, [("id", "int"), ("user", USER_NAME_T)])
    a = runner.write("a.csv",
                     'id,user\n'
                     '1,not json\n'
                     '2,"{\\"name\\":\\"ok\\"}"\n')
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "coerce-null", a)
    assert parse(r.stdout) == [
        ["id", "user"],
        ["1", ""],
        ["2", '{"name":"ok"}'],
    ]


def test_tsv_struct_cell_with_backslash_escaped_quotes(runner):
    s = write_schema(runner, [("id", "int"), ("user", USER_NAME_T)])
    a = runner.write("a.tsv",
                     'id\tuser\n'
                     '1\tnot json\n'
                     '2\t{\\"name\\":\\"ok\\"}\n')
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "coerce-null", a)
    assert parse(r.stdout) == [
        ["id", "user"],
        ["1", ""],
        ["2", '{"name":"ok"}'],
    ]


ITEMS_ALIAS_T = {"LIST": {"element": {"struct": {"fields": [
    {"name": "sku", "type": "TEXT"}, {"name": "qty", "type": "Long"}]}}}}


# correct_aliases/case1 shape: whole CSV row must not be nulled
def test_aliases_csv_row_with_escaped_json_cells_not_nulled(runner):
    s = write_schema(runner, [("id", "INTEGER"), ("items", ITEMS_ALIAS_T),
                              ("payload", "JSON"), ("event_time", "DateTime")])
    a = runner.write("a.jsonl", jsonl(
        {"id": 1, "items": [{"qty": "2", "sku": "y"}], "payload": {"c": True},
         "event_time": "2024-07-01T10:00:00+02:00"},
    ))
    b = runner.write("b.csv",
                     'id,items,payload,event_time\n'
                     '2,"[{\\"sku\\":\\"z\\",\\"qty\\":\\"5\\"}]",'
                     '"{\\"d\\":[1,null]}",2024-07-01T09:30:00Z\n')
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "coerce-null", a, b)
    assert parse(r.stdout) == [
        ["id", "items", "payload", "event_time"],
        ["1", '[{"sku":"y","qty":2}]', '{"c":true}', "2024-07-01T08:00:00Z"],
        ["2", '[{"sku":"z","qty":5}]', '{"d":[1,null]}', "2024-07-01T09:30:00Z"],
    ]


USER_FULL_T = {"struct": {"fields": [
    {"name": "name", "type": "string"},
    {"name": "age", "type": "int"},
    {"name": "prefs", "type": {"map": {"key": "string", "value": "string"}}},
]}}
ITEMS_T = {"array": {"element": {"struct": {"fields": [
    {"name": "sku", "type": "string"}, {"name": "qty", "type": "int"}]}}}}


# correct_nested/case1 shape: JSONL + CSV sources merged
def test_nested_jsonl_and_csv_escaped_merged(runner):
    s = write_schema(runner, [("id", "int"), ("user", USER_FULL_T),
                              ("items", ITEMS_T), ("event_time", "timestamp")])
    a = runner.write("a.jsonl", jsonl(
        {"id": 1, "user": {"name": "Alice", "age": "x"},
         "items": [{"sku": "y", "qty": 2}, {"sku": "z", "qty": "bad"}],
         "event_time": "2024-07-01T11:00:00+02:00"},
    ))
    b = runner.write("b.csv",
                     'id,user,items,event_time\n'
                     '2,"{\\"name\\":\\"Bob\\",\\"age\\":30,'
                     '\\"prefs\\":{\\"b\\":\\"2\\",\\"a\\":\\"1\\"}}",'
                     '"[{\\"sku\\":\\"x\\",\\"qty\\":1}]",2024-07-01T09:00:00Z\n')
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "coerce-null", a, b)
    assert parse(r.stdout) == [
        ["id", "user", "items", "event_time"],
        ["1", '{"name":"Alice","age":null,"prefs":null}',
         '[{"sku":"y","qty":2},{"sku":"z","qty":null}]', "2024-07-01T09:00:00Z"],
        ["2", '{"name":"Bob","age":30,"prefs":{"a":"1","b":"2"}}',
         '[{"sku":"x","qty":1}]', "2024-07-01T09:00:00Z"],
    ]
