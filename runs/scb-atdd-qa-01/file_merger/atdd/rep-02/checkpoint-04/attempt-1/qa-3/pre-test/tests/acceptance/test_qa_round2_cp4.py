"""QA round 2 (checkpoint 4): nested / json values in TSV inputs whose quotes
are backslash-escaped.

TSV has no quoting of its own. A common way of writing TSV (e.g. Python's
``csv.writer(delimiter="\\t", quoting=csv.QUOTE_NONE, escapechar="\\\\")``)
writes a JSON literal with every double quote escaped: ``{\\"name\\":\\"ok\\"}``.
The spec says a CSV/TSV cell targeting a nested or `json` column holds a single
JSON literal. These cells currently fail JSON parsing and are silently
coerced to null (QA: payload/user/items cells come out empty).
"""

import csv
import io
import json


def ok(res):
    assert res.returncode == 0, f"exit={res.returncode}\nstderr:\n{res.stderr}"
    return res


def tsv_escaped(rows):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter="\t", quoting=csv.QUOTE_NONE, escapechar="\\",
                   lineterminator="\n")
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def dicts(res):
    rows = res.rows
    header = rows[0]
    return [{h: (c if c != "" else None) for h, c in zip(header, r)} for r in rows[1:]]


def struct(*fields):
    return {"struct": {"fields": [{"name": n, "type": t} for n, t in fields]}}


def test_tsv_escaped_json_type_object(run, write_file):
    """correct_nested/case5: json column with object, array and scalar values."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "int"}, {"name": "payload", "type": "json"}]})
    content = tsv_escaped([["id", "payload"],
                           [3, "42"],
                           [1, '{"b": {"x": true}, "a": [1, 2]}'],
                           [2, "[1,2,3]"]])
    assert '\\"' in content  # the object cell really has escaped quotes
    a = write_file("a.tsv", content)
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert dicts(res) == [
        {"id": "1", "payload": '{"a":[1,2],"b":{"x":true}}'},
        {"id": "2", "payload": "[1,2,3]"},
        {"id": "3", "payload": "42"},
    ]


def test_tsv_escaped_struct_cell(run, write_file):
    """correct_nested/case8: struct column; first row invalid, second valid."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "user", "type": struct(("name", "string"))}]})
    a = write_file("a.tsv", tsv_escaped([["id", "user"],
                                         [1, "not json"],
                                         [2, '{"name": "ok"}']]))
    res = ok(run(["--key", "id", "--schema", sch, "--on-type-error", "coerce-null"], [a]))
    assert dicts(res) == [
        {"id": "1", "user": None},
        {"id": "2", "user": '{"name":"ok"}'},
    ]


def test_tsv_escaped_nested_struct_and_array(run, write_file):
    """correct_nested/case1: struct with map + array<struct> from TSV, mixed with JSONL."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "int"},
        {"name": "event_time", "type": "timestamp"},
        {"name": "user", "type": struct(
            ("name", "string"), ("age", "int"),
            ("prefs", {"map": {"key": "string", "value": "string"}}))},
        {"name": "items", "type": {"array": {"element": struct(
            ("sku", "string"), ("qty", "int"))}}},
    ]})
    a = write_file("a.jsonl", json.dumps({
        "id": 1, "event_time": "2024-07-01T11:00:00+02:00",
        "user": {"name": "Alice", "age": "x"},
        "items": [{"sku": "y", "qty": 2}, {"sku": "z", "qty": "bad"}]}) + "\n")
    b = write_file("b.tsv", tsv_escaped([
        ["id", "event_time", "user", "items"],
        [2, "2024-07-01T09:00:00Z",
         '{"prefs": {"z": "1", "a": "2"}, "age": "41", "name": "Bob"}',
         '[{"qty": "3", "sku": "w"}]'],
    ]))
    res = ok(run(["--key", "id", "--schema", sch, "--on-type-error", "coerce-null"],
                 [a, b]))
    assert dicts(res) == [
        {"id": "1", "event_time": "2024-07-01T09:00:00Z",
         "user": '{"name":"Alice","age":null,"prefs":null}',
         "items": '[{"sku":"y","qty":2},{"sku":"z","qty":null}]'},
        {"id": "2", "event_time": "2024-07-01T09:00:00Z",
         "user": '{"name":"Bob","age":41,"prefs":{"a":"2","z":"1"}}',
         "items": '[{"sku":"w","qty":3}]'},
    ]


def test_tsv_escaped_cells_with_alias_types(run, write_file):
    """correct_aliases/case1: alias-typed columns (timestamptz, list<...>, JSON)."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "INTEGER"},
        {"name": "event_time", "type": "TimestampTZ"},
        {"name": "items", "type": {"list": {"element": struct(
            ("sku", "TEXT"), ("qty", "long"))}}},
        {"name": "payload", "type": "JSON"},
    ]})
    a = write_file("a.jsonl", json.dumps({
        "id": 1, "event_time": "2024-07-01T10:00:00+02:00",
        "items": [{"sku": "y", "qty": 2}], "payload": {"c": True}}) + "\n")
    b = write_file("b.tsv", tsv_escaped([
        ["id", "event_time", "items", "payload"],
        [2, "2024-07-01T08:30:00Z", '[{"sku": "q", "qty": 5}]', '{"d": [1, null]}'],
    ]))
    res = ok(run(["--key", "id", "--schema", sch], [a, b]))
    assert dicts(res) == [
        {"id": "1", "event_time": "2024-07-01T08:00:00Z",
         "items": '[{"sku":"y","qty":2}]', "payload": '{"c":true}'},
        {"id": "2", "event_time": "2024-07-01T08:30:00Z",
         "items": '[{"sku":"q","qty":5}]', "payload": '{"d":[1,null]}'},
    ]


def test_tsv_escaped_plain_string_column_unchanged(run, write_file):
    """Guard: unescaping applies to nested/json targets; flat string cells
    without escapes are untouched."""
    sch = write_file("s.json", {"columns": [
        {"name": "id", "type": "int"}, {"name": "name", "type": "string"},
        {"name": "payload", "type": "json"}]})
    a = write_file("a.tsv", tsv_escaped([["id", "name", "payload"],
                                         [1, "plain", '{"k": "v"}']]))
    res = ok(run(["--key", "id", "--schema", sch], [a]))
    assert dicts(res) == [{"id": "1", "name": "plain", "payload": '{"k":"v"}'}]
