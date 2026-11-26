"""Acceptance tests for cfgpipe checkpoint 23: list and map parsing
(trimmed comma form, JSON form, element-wise list `choices`, per-occurrence
`arg` parsing, `--legacy-lists`).

Driven only through `python cfgpipe.py`.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_complete_errors import jerr, terr
from test_watch_secondary import (  # noqa: F401  (fixture re-exported)
    fake,
    key_of,
    lines,
    primary,
    split_output,
)

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"
TIMEOUT = 30
P = "CFGPIPE_AT23_"
JSON = ["--error-format", "json"]
LEGACY = ["--legacy-lists"]


def _env(env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    base.update({(k if k.startswith(P) else P + k): v for k, v in (env or {}).items()})
    return base


def run(tmp_path, schema, flags=(), args=(), env=None):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema))
    return subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(path), *args],
        cwd=str(tmp_path), env=_env(env), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    return json.loads(proc.stdout)


def L(**extra):
    return {"l": {"type": "list", "env": P + "L", **extra}}


def M(**extra):
    return {"m": {"type": "map", "env": P + "M", **extra}}


def list_of(tmp_path, raw, flags=()):
    return ok(run(tmp_path, L(), flags=flags, env={"L": raw}))["l"]


def map_of(tmp_path, raw, flags=()):
    return ok(run(tmp_path, M(), flags=flags, env={"M": raw}))["m"]


def parse_err(proc, typ, source="env"):
    err = jerr(proc, "PARSE", {"path", "source", "type", "value"})
    assert err["type"] == typ and err["source"] == source, err
    return err


# ================================================================ spec example


EX = {
    "tags": {"type": "list", "env": P + "TAGS", "arg": "tag",
             "choices": ["auth", "logging", "a,b"]},
    "labels": {"type": "map", "env": P + "LABELS", "arg": "label"},
}
EX_ENV = {"TAGS": " auth , logging,", "LABELS": "tier: gold, region :eu"}


def ex(tmp_path, flags=(), args=(), **changes):
    env = dict(EX_ENV)
    env.update(changes)
    return run(tmp_path, EX, flags=flags, args=args, env=env)


def test_example_resolved(tmp_path):
    proc = ex(tmp_path)
    assert ok(proc) == {"tags": ["auth", "logging"],
                        "labels": {"region": "eu", "tier": "gold"}}
    assert json.loads(proc.stdout) == {"tags": ["auth", "logging"],
                                       "labels": {"region": "eu", "tier": "gold"}}


def test_example_env_format(tmp_path):
    proc = ex(tmp_path, flags=["--format", "env"])
    assert proc.returncode == 0, proc.stderr
    assert "LABELS=region:eu,tier:gold\n" in proc.stdout
    assert "TAGS=auth,logging\n" in proc.stdout


def test_example_json_list_with_comma_element(tmp_path):
    assert ok(ex(tmp_path, TAGS='["a,b", "auth"]'))["tags"] == ["a,b", "auth"]


def test_example_choices_violation_element(tmp_path):
    proc = ex(tmp_path, flags=JSON, TAGS="auth,metrics,debug")
    err = jerr(proc, "CONSTRAINT",
               {"path", "source", "constraint", "type", "value", "element"})
    assert err["path"] == "tags" and err["source"] == "env"
    assert err["constraint"] == "choices" and err["type"] == "list"
    assert err["element"] == "metrics"
    assert err["value"] == "auth,metrics,debug"


def test_example_choices_violation_text_contains_element(tmp_path):
    proc = ex(tmp_path, TAGS="auth,metrics,debug")
    terr(proc, "CONSTRAINT", "tags", "env", "choices", "list", "metrics")
    assert proc.stdout.strip() == ""


@pytest.mark.parametrize("raw", ['["auth", 1]', "[auth]"])
def test_example_json_list_parse_failure(tmp_path, raw):
    err = parse_err(ex(tmp_path, flags=JSON, TAGS=raw), "list")
    assert err["path"] == "tags" and err["value"] == raw


def test_example_json_map_value_kept(tmp_path):
    assert ok(ex(tmp_path, LABELS='{"note": "a, b"}'))["labels"] == {"note": "a, b"}


@pytest.mark.parametrize("raw", [":x", "tier"])
def test_example_map_parse_failure(tmp_path, raw):
    err = parse_err(ex(tmp_path, flags=JSON, LABELS=raw), "map")
    assert err["path"] == "labels" and err["value"] == raw


def test_example_repeated_list_args(tmp_path):
    proc = ex(tmp_path, args=["--tag", '["a,b"]', "--tag", " auth "])
    assert ok(proc)["tags"] == ["a,b", "auth"]


def test_example_repeated_map_args(tmp_path):
    proc = ex(tmp_path, args=["--label", "a:1,b:2", "--label", '{"a":"9"}'])
    assert ok(proc)["labels"] == {"a": "9", "b": "2"}


def test_example_repeated_arg_parse_failure(tmp_path):
    proc = ex(tmp_path, flags=JSON, args=["--tag", "auth", "--tag", "[1]"])
    err = parse_err(proc, "list", source="arg")
    assert err["path"] == "tags" and err["value"] == "auth,[1]"


def test_example_legacy_lists_whole_value_choices(tmp_path):
    proc = ex(tmp_path, flags=JSON + LEGACY)
    err = jerr(proc, "CONSTRAINT", {"path", "source", "constraint", "type", "value"})
    assert err["path"] == "tags" and err["constraint"] == "choices"
    assert err["value"] == " auth , logging,"


# ================================================================ list: comma form


@pytest.mark.parametrize("raw, expected", [
    (" a , b c ,, d ", ["a", "b c", "d"]),
    ("", []),
    ("   ", []),
    (",, ,", []),
    ("\ta\t,\r\nb\n", ["a", "b"]),
    ("x,x", ["x", "x"]),
    ("a , ,b", ["a", "b"]),
    ("single", ["single"]),
    ("a]", ["a]"]),
    ("{a", ["{a"]),
    ("x[1]", ["x[1]"]),
])
def test_list_comma_form(tmp_path, raw, expected):
    assert list_of(tmp_path, raw) == expected


def test_list_inner_whitespace_kept(tmp_path):
    assert list_of(tmp_path, "a  b ,  c\td ") == ["a  b", "c\td"]


def test_list_default_trimmed(tmp_path):
    schema = {"l": {"type": "list", "default": " x , , y "}}
    assert ok(run(tmp_path, schema)) == {"l": ["x", "y"]}


def test_list_file_source(tmp_path):
    f = tmp_path / "tags.txt"
    f.write_text(" a ,, b \n")
    schema = {"l": {"type": "list", "file": str(f)}}
    assert ok(run(tmp_path, schema)) == {"l": ["a", "b"]}


def test_list_interpolated_default_parsed_after_expansion(tmp_path):
    schema = {
        "x": {"type": "string", "default": " p , q "},
        "l": {"type": "list", "default": "${x},,r"},
    }
    assert ok(run(tmp_path, schema))["l"] == ["p", "q", "r"]


def test_list_interpolated_default_json_form(tmp_path):
    schema = {
        "x": {"type": "string", "default": "a,b"},
        "l": {"type": "list", "default": '["${x}", " c"]'},
    }
    assert ok(run(tmp_path, schema))["l"] == ["a,b", " c"]


# ================================================================ list: JSON form


@pytest.mark.parametrize("raw, expected", [
    ('["a,b", " c"]', ["a,b", " c"]),
    ("[]", []),
    ('  [ "x" ]  ', ["x"]),
    ('\n["x"]\t', ["x"]),
    ('["", "", " "]', ["", "", " "]),
    ('["a", "a"]', ["a", "a"]),
    ('["\\u00e9", "q\\"t"]', ["\u00e9", 'q"t']),
    ('["x:1"]', ["x:1"]),
])
def test_list_json_form(tmp_path, raw, expected):
    assert list_of(tmp_path, raw) == expected


@pytest.mark.parametrize("raw", [
    "[",
    "[auth]",
    '["a",]',
    '["a"] x',
    '["a"]["b"]',
    '["a", 1]',
    '["a", null]',
    '["a", true]',
    '["a", ["b"]]',
    '["a", {"b": "c"}]',
    "[1]",
    " [x , y",
])
def test_list_json_form_invalid(tmp_path, raw):
    err = parse_err(run(tmp_path, L(), flags=JSON, env={"L": raw}), "list")
    assert err["path"] == "l" and err["value"] == raw


def test_list_starting_with_brace_is_comma_form(tmp_path):
    assert list_of(tmp_path, '{"a": "b"}') == ['{"a": "b"}']


def test_list_json_form_representation_in_env_format(tmp_path):
    proc = run(tmp_path, L(), flags=["--format", "env"], env={"L": '["a,b", " c"]'})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "L=a,b, c\n"


def test_list_json_form_from_default(tmp_path):
    schema = {"l": {"type": "list", "default": '["a, b"]'}}
    assert ok(run(tmp_path, schema)) == {"l": ["a, b"]}


def test_list_json_form_from_arg(tmp_path):
    schema = {"l": {"type": "list", "arg": "l"}}
    assert ok(run(tmp_path, schema, args=['--l=["x,y"]'])) == {"l": ["x,y"]}


def test_list_json_parse_failure_default_source(tmp_path):
    schema = {"l": {"type": "list", "default": "[oops"}}
    err = parse_err(run(tmp_path, schema, flags=JSON), "list", source="default")
    assert err["value"] == "[oops"


# ================================================================ map: comma form


@pytest.mark.parametrize("raw, expected", [
    (" a : 1 ,, b: ", {"a": "1", "b": ""}),
    ("", {}),
    ("  ", {}),
    (", ,", {}),
    ("a:1,a:2", {"a": "2"}),
    ("a:1, a :3,b:2", {"a": "3", "b": "2"}),
    ("url: http://x:8080/p ", {"url": "http://x:8080/p"}),
    ("k : a b ", {"k": "a b"}),
    ("\tk\n:\r v \n", {"k": "v"}),
    ('[a:1', {"[a": "1"}),
])
def test_map_comma_form(tmp_path, raw, expected):
    assert map_of(tmp_path, raw) == expected


@pytest.mark.parametrize("raw", [":x", " : x", "tier", "a:1,tier", "a:1, :2", "a:1,b"])
def test_map_comma_form_invalid(tmp_path, raw):
    err = parse_err(run(tmp_path, M(), flags=JSON, env={"M": raw}), "map")
    assert err["path"] == "m" and err["value"] == raw


def test_map_env_format_sorted_trimmed(tmp_path):
    proc = run(tmp_path, M(), flags=["--format", "env"], env={"M": " z : 1 , a:2 "})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "M=a:2,z:1\n"


# ================================================================ map: JSON form


@pytest.mark.parametrize("raw, expected", [
    ('{"note": "a, b"}', {"note": "a, b"}),
    ("{}", {}),
    ('  { "k" : " v " }  ', {"k": " v "}),
    ('{" k ": ""}', {" k ": ""}),
    ('{"a": "1", "a": "2"}', {"a": "2"}),
    ('{"a:b": "c:d"}', {"a:b": "c:d"}),
])
def test_map_json_form(tmp_path, raw, expected):
    assert map_of(tmp_path, raw) == expected


@pytest.mark.parametrize("raw", [
    "{",
    "{a:1}",
    '{"a": 1}',
    '{"a": null}',
    '{"a": true}',
    '{"a": ["b"]}',
    '{"a": {"b": "c"}}',
    '{"": "x"}',
    '{"a": "1"} x',
    '{"a": "1",}',
])
def test_map_json_form_invalid(tmp_path, raw):
    err = parse_err(run(tmp_path, M(), flags=JSON, env={"M": raw}), "map")
    assert err["path"] == "m" and err["value"] == raw


def test_map_starting_with_bracket_is_comma_form(tmp_path):
    assert map_of(tmp_path, '["a":"b"]') == {'["a"': '"b"]'}


def test_map_starting_with_bracket_without_colon_fails(tmp_path):
    parse_err(run(tmp_path, M(), flags=JSON, env={"M": '["a"]'}), "map")


def test_map_json_representation_in_env_format(tmp_path):
    proc = run(tmp_path, M(), flags=["--format", "env"],
               env={"M": '{"b": "x, y", "a": " 1"}'})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "M=a: 1,b:x, y\n"


# ================================================================ choices of a list


def test_list_choices_every_element(tmp_path):
    schema = L(choices=["a", "b"])
    assert ok(run(tmp_path, schema, env={"L": "b,a,b"})) == {"l": ["b", "a", "b"]}


def test_list_choices_empty_list_always_satisfies(tmp_path):
    schema = L(choices=["a"])
    assert ok(run(tmp_path, schema, env={"L": " , "})) == {"l": []}
    assert ok(run(tmp_path, schema, env={"L": "[]"})) == {"l": []}


def test_list_choices_taken_exactly_as_written(tmp_path):
    schema = L(choices=[" a", "a,b", ""])
    assert ok(run(tmp_path, schema, env={"L": '[" a", "a,b", ""]'})) == \
        {"l": [" a", "a,b", ""]}


def test_list_choice_not_trimmed(tmp_path):
    schema = L(choices=[" a"])
    err = jerr(run(tmp_path, schema, flags=JSON, env={"L": " a "}), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value", "element"})
    assert err["element"] == "a" and err["value"] == " a "


def test_list_choices_first_offending_element(tmp_path):
    schema = L(choices=["a"])
    err = jerr(run(tmp_path, schema, flags=JSON, env={"L": "a,y,x"}), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value", "element"})
    assert err["element"] == "y"


def test_list_choices_whole_value_no_longer_matches(tmp_path):
    schema = L(choices=["a,b"])
    err = jerr(run(tmp_path, schema, flags=JSON, env={"L": "a,b"}), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value", "element"})
    assert err["element"] == "a"


def test_list_choices_violation_from_default(tmp_path):
    schema = {"l": {"type": "list", "default": "a,z", "choices": ["a"]}}
    err = jerr(run(tmp_path, schema, flags=JSON), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value", "element"})
    assert err["source"] == "default" and err["element"] == "z"
    assert err["value"] == "a,z"


def test_list_choices_any_string_valid(tmp_path):
    schema = {"l": {"type": "list", "default": "[\"[\"]",
                    "choices": ["[", "{", ",", " ", ""]}}
    assert ok(run(tmp_path, schema)) == {"l": ["["]}


def test_list_choices_with_arg_occurrences(tmp_path):
    schema = {"l": {"type": "list", "arg": "t", "choices": ["a", "b"]}}
    assert ok(run(tmp_path, schema, args=["--t", "a", "--t", " b "])) == {"l": ["a", "b"]}
    err = jerr(run(tmp_path, schema, flags=JSON, args=["--t", "a", "--t", "c"]),
               "CONSTRAINT", {"path", "source", "constraint", "type", "value", "element"})
    assert err["source"] == "arg" and err["element"] == "c"


# ================================================================ choices of a map


def test_map_choices_parsed_with_new_rules(tmp_path):
    schema = M(choices=[" b : 2 , a : 1 ", '{"z": "x, y"}'])
    assert ok(run(tmp_path, schema, env={"M": "a:1,b:2"})) == {"m": {"a": "1", "b": "2"}}
    assert ok(run(tmp_path, schema, env={"M": '{"z":"x, y"}'})) == {"m": {"z": "x, y"}}


def test_map_choices_compared_as_whole(tmp_path):
    schema = M(choices=["a:1,b:2"])
    err = jerr(run(tmp_path, schema, flags=JSON, env={"M": "a:1"}), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == "choices" and err["type"] == "map"


def test_map_choice_failing_to_parse_is_schema_error(tmp_path):
    schema = {"m": {"type": "map", "default": "a:1", "choices": ["a:1", ":x"]}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field", "value"})
    assert err["path"] == "m" and err["field"] == "choices"


# ================================================================ repeated arguments


def test_list_args_each_occurrence_parsed(tmp_path):
    schema = {"l": {"type": "list", "arg": "t"}}
    proc = run(tmp_path, schema, args=["--t", " a ,", "--t", "", "--t=,b,"])
    assert ok(proc) == {"l": ["a", "b"]}


def test_list_args_json_occurrence_with_empty_elements(tmp_path):
    schema = {"l": {"type": "list", "arg": "t"}}
    proc = run(tmp_path, schema, args=["--t", '["", "x,y"]', "--t", "z"])
    assert ok(proc) == {"l": ["", "x,y", "z"]}


def test_map_args_later_occurrence_wins(tmp_path):
    schema = {"m": {"type": "map", "arg": "m"}}
    proc = run(tmp_path, schema, args=["--m", '{"a": "1", "b": "x"}', "--m", " a : 2 "])
    assert ok(proc) == {"m": {"a": "2", "b": "x"}}


def test_map_args_failing_occurrence(tmp_path):
    schema = {"m": {"type": "map", "arg": "m"}}
    proc = run(tmp_path, schema, flags=JSON, args=["--m", "a:1", "--m", '{"b": 2}'])
    err = parse_err(proc, "map", source="arg")
    assert err["value"] == 'a:1,{"b": 2}'


def test_list_args_json_spanning_occurrences_fails(tmp_path):
    # each occurrence is parsed on its own: '["a"' is not a complete document
    schema = {"l": {"type": "list", "arg": "t"}}
    proc = run(tmp_path, schema, flags=JSON, args=["--t", '["a"', "--t", '"b"]'])
    err = parse_err(proc, "list", source="arg")
    assert err["value"] == '["a","b"]'


def test_repeated_args_explain_value_joined(tmp_path):
    schema = {"l": {"type": "list", "arg": "t"}}
    proc = run(tmp_path, schema, flags=["--explain"], args=["--t", " a ", "--t", '["b"]'])
    assert proc.returncode == 0, proc.stderr
    # explain reports the canonical representation of each layer
    report = json.loads(proc.stdout)
    assert report["l"]["source"] == "arg"
    assert report["l"]["values"]["arg"] == "a,b"


# ================================================================ --legacy-lists


@pytest.mark.parametrize("raw, expected", [
    ("a,,b", ["a", "", "b"]),
    (" a , b ", [" a ", " b "]),
    ('["a,b"]', ['["a', 'b"]']),
    ("[1]", ["[1]"]),
    ("", []),
])
def test_legacy_list_parsing(tmp_path, raw, expected):
    assert list_of(tmp_path, raw, flags=LEGACY) == expected


@pytest.mark.parametrize("raw, expected", [
    (" a : 1 ", {" a ": " 1 "}),
    (":x", {"": "x"}),
    ('{"a": "1"}', {'{"a"': ' "1"}'}),
    ("", {}),
])
def test_legacy_map_parsing(tmp_path, raw, expected):
    assert map_of(tmp_path, raw, flags=LEGACY) == expected


@pytest.mark.parametrize("raw", ["a:1,,b:2", '{"a"}'])
def test_legacy_map_every_segment_needs_colon(tmp_path, raw):
    proc = run(tmp_path, M(), flags=JSON + LEGACY, env={"M": raw})
    parse_err(proc, "map")


def test_legacy_list_choices_whole_value(tmp_path):
    schema = L(choices=["a,b"])
    assert ok(run(tmp_path, schema, flags=LEGACY, env={"L": "a,b"})) == {"l": ["a", "b"]}
    err = jerr(run(tmp_path, schema, flags=JSON + LEGACY, env={"L": "a"}), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == "choices"


def test_legacy_args_joined_then_parsed(tmp_path):
    schema = {"l": {"type": "list", "arg": "t"}}
    proc = run(tmp_path, schema, flags=LEGACY, args=["--t", '["a"', "--t", '"b"]'])
    assert ok(proc) == {"l": ['["a"', '"b"]']}


def test_legacy_flag_with_env_format(tmp_path):
    proc = run(tmp_path, L(), flags=LEGACY + ["--format", "env"], env={"L": "x,,y"})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "L=x,,y\n"


def test_legacy_flag_takes_no_value(tmp_path):
    # the schema path following the flag is not consumed as its value
    proc = run(tmp_path, L(), flags=LEGACY, env={"L": " a "})
    assert ok(proc) == {"l": [" a "]}


# ================================================================ watch mode


def test_watch_runtime_values_trimmed_and_failures_skipped(tmp_path, fake):
    fake.primary["app/tags"] = (" a , b ,", 1)
    fake.watch_script[0] = [{"key": "app/tags", "value": "[1]", "version": 2}]
    fake.watch_script[1] = [{"key": "app/tags", "value": '["c,d", " e"]', "version": 3}]
    fake.watch_script[2] = [{"key": "app/tags", "value": " c,d , e ", "version": 4}]
    schema = {"tags": {"type": "list", "primary-store": "app/tags"}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    assert proc.returncode != 0  # watch script exhausted -> fatal
    seed, config, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [("tags", "list", "", "a,b")]
    assert config == {"tags": ["a", "b"]}
    assert [key_of(e) for e in runtime] == [
        ("tags", "list", "a,b", "c,d, e"),
        ("tags", "list", "c,d, e", "c,d,e"),
    ]


def test_watch_map_runtime_json(tmp_path, fake):
    fake.primary["app/m"] = (" b : 2 , a:1 ", 1)
    fake.watch_script[0] = [{"key": "app/m", "value": '{"": "x"}', "version": 2}]
    fake.watch_script[1] = [{"key": "app/m", "value": '{"a": "1", "b": "2"}', "version": 3}]
    fake.watch_script[2] = [{"key": "app/m", "value": '{"a": "9"}', "version": 4}]
    schema = {"m": {"type": "map", "primary-store": "app/m"}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    assert proc.returncode != 0
    seed, config, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [("m", "map", "", "a:1,b:2")]
    assert config == {"m": {"a": "1", "b": "2"}}
    assert [key_of(e) for e in runtime] == [("m", "map", "a:1,b:2", "a:9")]


def test_watch_runtime_list_choices_element_wise(tmp_path, fake):
    fake.primary["app/tags"] = ("a", 1)
    fake.watch_script[0] = [{"key": "app/tags", "value": "a,c", "version": 2}]
    fake.watch_script[1] = [{"key": "app/tags", "value": "a, b", "version": 3}]
    schema = {"tags": {"type": "list", "primary-store": "app/tags", "choices": ["a", "b"]}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    assert proc.returncode != 0
    seed, config, runtime = split_output(lines(proc.stdout))
    assert config == {"tags": ["a"]}
    assert [key_of(e) for e in runtime] == [("tags", "list", "a", "a,b")]


def test_watch_legacy_lists(tmp_path, fake):
    fake.primary["app/tags"] = (" a ,", 1)
    fake.watch_script[0] = [{"key": "app/tags", "value": '["x"]', "version": 2}]
    schema = {"tags": {"type": "list", "primary-store": "app/tags"}}
    proc = run(tmp_path, schema, flags=LEGACY + primary(fake.url) + ["--watch"])
    assert proc.returncode != 0
    seed, config, runtime = split_output(lines(proc.stdout))
    assert config == {"tags": [" a ", ""]}
    assert [key_of(e) for e in runtime] == [("tags", "list", " a ,", '["x"]')]
