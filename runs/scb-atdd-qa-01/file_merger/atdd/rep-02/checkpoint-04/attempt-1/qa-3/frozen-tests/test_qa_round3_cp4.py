"""QA round 3 (checkpoint 4): nested / json cells in CSV/TSV inputs written by
generic Python tooling.

Hypothesis derived from the QA report (consistent across all 4 failures):
in correct_nested/case5 the object value came out null while ``[1,2,3]`` and
``42`` survived. When dict/list values are handed to ``csv.writer`` /
``csv.DictWriter`` (or pandas ``to_csv``), Python writes ``str(value)``:
``{'a': [1, 2], 'b': {'x': True}}``. Lists of ints and scalars happen to be
valid JSON this way; objects (single quotes, True/False/None) are not. QA
expects such cells to be read as the nested literal they denote.

The last test covers a CSV-quoted TSV cell spanning several lines (a JSON
literal pretty-printed with ``indent``), which currently corrupts the rows.
"""

import csv
import io
import json


def ok(res):
    assert res.returncode == 0, f"exit={res.returncode}\nstderr:\n{res.stderr}"
    return res


def table(rows, delimiter):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    for r in rows:
        w.writerow(r)  # dict / list values are written as str(value)
    return buf.getvalue()


def dicts(res):
    rows = res.rows
    header = rows[0]
    return [{h: (c if c != "" else None) for h, c in zip(header, r)} for r in rows[1:]]


def struct(*fields):
    return {"struct": {"fields": [{"name": n, "type": t} for n, t in fields]}}


def test_python_literal_json_type_tsv(run, write_file):
    """correct_nested/case5: json column, object written as a Python literal."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "int"}, {"name": "payload", "type": "json"}]})
    a = write_file("a.tsv", table([["id", "payload"],
                                   [3, 42],
                                   [1, {"b": {"x": True}, "a": [1, 2]}],
                                   [2, [1, 2, 3]]], "\t"))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert dicts(res) == [
        {"id": "1", "payload": '{"a":[1,2],"b":{"x":true}}'},
        {"id": "2", "payload": "[1,2,3]"},
        {"id": "3", "payload": "42"},
    ]


def test_python_literal_json_type_csv(run, write_file):
    """Same as case5 with a comma-separated file."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "int"}, {"name": "payload", "type": "json"}]})
    a = write_file("a.csv", table([["id", "payload"],
                                   [1, {"b": {"x": True}, "a": [1, None]}],
                                   [2, [1, 2, 3]]], ","))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert dicts(res) == [
        {"id": "1", "payload": '{"a":[1,null],"b":{"x":true}}'},
        {"id": "2", "payload": "[1,2,3]"},
    ]


def test_python_literal_struct_cell(run, write_file):
    """correct_nested/case8: struct column; first row invalid, second valid."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "user", "type": struct(("name", "string"))}]})
    a = write_file("a.tsv", table([["id", "user"],
                                   [1, "not json"],
                                   [2, {"name": "ok"}]], "\t"))
    res = ok(run(["--key", "id", "--schema", sch, "--on-type-error", "coerce-null"], [a]))
    assert dicts(res) == [
        {"id": "1", "user": None},
        {"id": "2", "user": '{"name":"ok"}'},
    ]


def test_python_literal_nested_struct_and_array_mixed_with_jsonl(run, write_file):
    """correct_nested/case1: struct with map + array<struct>, JSONL + TSV inputs."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "event_time", "type": "timestamp"},
        {"name": "user", "type": struct(
            ("name", "string"), ("age", "int"),
            ("prefs", {"map": {"key": "string", "value": "string"}}))},
        {"name": "items", "type": {"array": {"element": struct(
            ("sku", "string"), ("qty", "int"))}}},
    ]})
    j = write_file("a.jsonl", json.dumps({
        "id": 1, "event_time": "2024-07-01T09:00:00Z",
        "user": {"name": "Alice"},
        "items": [{"sku": "y", "qty": 2}, {"sku": "z", "qty": "bad"}]}) + "\n")
    t = write_file("b.tsv", table([
        ["id", "event_time", "user", "items"],
        [2, "2024-07-01T11:00:00+02:00",
         {"name": "Bob", "age": 41, "prefs": {"theme": "dark", "lang": "fr"}},
         [{"qty": 1, "sku": "x"}, None]],
    ], "\t"))
    res = ok(run(["--key", "id", "--schema", sch, "--on-type-error", "coerce-null"], [j, t]))
    assert dicts(res) == [
        {"id": "1", "event_time": "2024-07-01T09:00:00Z",
         "user": '{"name":"Alice","age":null,"prefs":null}',
         "items": '[{"sku":"y","qty":2},{"sku":"z","qty":null}]'},
        {"id": "2", "event_time": "2024-07-01T09:00:00Z",
         "user": '{"name":"Bob","age":41,"prefs":{"lang":"fr","theme":"dark"}}',
         "items": '[{"sku":"x","qty":1},null]'},
    ]


def test_python_literal_cells_with_alias_types(run, write_file):
    """correct_aliases/case1: aliased types (datetime, list<...>, json)."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "Integer"},
        {"name": "event_time", "type": "DATETIME"},
        {"name": "items", "type": {"list": {"element": struct(
            ("sku", "Text"), ("qty", "long"))}}},
        {"name": "payload", "type": "JSON"},
    ]})
    j = write_file("a.jsonl", json.dumps({
        "id": 1, "event_time": "2024-07-01T08:00:00Z",
        "items": [{"sku": "y", "qty": 2}], "payload": {"c": True}}) + "\n")
    c = write_file("b.csv", table([
        ["id", "event_time", "items", "payload"],
        [2, "2024-07-01T10:30:00+02:00", [{"sku": "w", "qty": 5}],
         {"d": False, "a": None}],
    ], ","))
    res = ok(run(["--key", "id", "--schema", sch], [j, c]))
    assert dicts(res) == [
        {"id": "1", "event_time": "2024-07-01T08:00:00Z",
         "items": '[{"sku":"y","qty":2}]', "payload": '{"c":true}'},
        {"id": "2", "event_time": "2024-07-01T08:30:00Z",
         "items": '[{"sku":"w","qty":5}]', "payload": '{"a":null,"d":false}'},
    ]


def test_python_literal_does_not_affect_plain_string_column(run, write_file):
    """A string-typed column keeps the cell text verbatim."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "int"}, {"name": "note", "type": "string"}]})
    a = write_file("a.tsv", table([["id", "note"], [1, {"k": True}]], "\t"))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert dicts(res) == [{"id": "1", "note": "{'k': True}"}]


def test_tsv_quoted_multiline_json_cell(run, write_file):
    """A CSV-quoted TSV cell spanning lines (pretty-printed JSON) is one cell."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "int"}, {"name": "payload", "type": "json"}]})
    a = write_file("a.tsv", table([["id", "payload"],
                                   [2, json.dumps({"b": [1, 2], "a": "x"}, indent=2)],
                                   [1, "[1,2,3]"]], "\t"))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert dicts(res) == [
        {"id": "1", "payload": "[1,2,3]"},
        {"id": "2", "payload": '{"a":"x","b":[1,2]}'},
    ]
