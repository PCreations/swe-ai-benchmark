"""Additional nested-type checks: string type syntax, bracketed keys with
commas, whole-column keep-string, and the ERR 4 message format."""
import json

from test_nested_types import jsonl, merge, run, write


def _schema(tmp_path, cols):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"columns": cols}))
    return p


def _data(tmp_path):
    return write(tmp_path / "d.jsonl", jsonl([
        {"id": 2, "u": {"a": [1, "x"]}, "m": {"a,b": "2024-01-01T00:00:00+01:00"}},
        {"id": 1, "u": "oops", "m": {"a,b": "2023-01-01"}},
    ]))


def _cols():
    return [{"name": "id", "type": "int"},
            {"name": "u", "type": {"struct": {"fields": [{"name": "a", "type": "list<int>"}]}}},
            {"name": "m", "type": "Map<string, timestamp>"}]


def test_string_type_syntax_and_bracket_key_with_comma(tmp_path):
    s = _schema(tmp_path, _cols())
    header, rows = merge(["--key", 'm["a,b"],id', "--schema", s, _data(tmp_path)])
    assert rows == [
        ["1", "", '{"a,b":"2023-01-01T00:00:00Z"}'],
        ["2", '{"a":[1,null]}', '{"a,b":"2023-12-31T23:00:00Z"}'],
    ]


def test_keep_string_whole_column_keeps_original(tmp_path):
    s = _schema(tmp_path, _cols())
    header, rows = merge(["--key", "id", "--schema", s, "--on-type-error", "keep-string",
                          _data(tmp_path)])
    assert rows[0][1] == "oops"
    assert rows[1][1] == '{"a":[1,"x"]}'


def test_fail_message_names_nested_path(tmp_path):
    s = _schema(tmp_path, _cols())
    res = run(["--output", "-", "--key", "id", "--schema", s, "--on-type-error", "fail",
               _data(tmp_path)])
    assert res.returncode == 4
    assert b'cannot cast "x" to int in field "u.a.1"' in res.stderr
    assert res.stdout == b""
