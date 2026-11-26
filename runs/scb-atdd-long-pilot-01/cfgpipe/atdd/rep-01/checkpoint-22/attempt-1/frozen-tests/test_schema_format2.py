"""Acceptance tests for cfgpipe checkpoint 20: schema format 2, reserved root
keys (`$format`, `$...`) and `--migrate-schema`.

Driven only through `python cfgpipe.py`. No store is ever contacted: the
store URLs used point to a closed local port and are only given where the
specification says they are not needed or where resolution needs none.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"
TIMEOUT = 30
P = "CFGPIPE_AT20_"
JSON = ["--error-format", "json"]


def _clean_env(extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    env.update(extra or {})
    return env


def run(tmp_path, schema, flags=(), args=(), env=None, name="schema.json"):
    path = tmp_path / name
    if isinstance(schema, str):
        path.write_text(schema, encoding="utf-8")
    else:
        path.write_text(json.dumps(schema), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(path), *args],
        capture_output=True, text=True, timeout=TIMEOUT,
        env=_clean_env(env), cwd=str(tmp_path), stdin=subprocess.DEVNULL,
    )


def ok_json(proc):
    assert proc.returncode == 0, (proc.returncode, proc.stderr)
    return json.loads(proc.stdout)


def err_obj(proc, code, exit_status):
    assert proc.returncode == exit_status, (proc.returncode, proc.stdout, proc.stderr)
    assert proc.stdout == "", proc.stdout
    lines = [l for l in proc.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, proc.stderr
    obj = json.loads(lines[0])
    assert obj["code"] == code, obj
    return obj


def members(obj):
    return {k: v for k, v in obj.items() if k != "message"}


def schema_err(proc, **expected):
    obj = err_obj(proc, "SCHEMA", 3)
    assert members(obj) == {"code": "SCHEMA", **expected}, obj
    return obj


def usage_err(proc):
    obj = err_obj(proc, "USAGE", 2)
    return obj


def migrate(tmp_path, schema, flags=(), args=(), env=None):
    proc = run(tmp_path, schema, flags=["--migrate-schema", *JSON, *flags],
               args=args, env=env, name="migrate-in.json")
    assert proc.returncode == 0, (proc.returncode, proc.stderr)
    assert proc.stdout.endswith("\n")
    out_lines = proc.stdout.splitlines()
    assert len(out_lines) == 1, proc.stdout
    return out_lines[0]


def pairs(text):
    """Parse JSON keeping every object's key order as a list of pairs."""
    return json.loads(text, object_pairs_hook=lambda p: ("OBJ", p))


def key_order(node):
    assert node[0] == "OBJ"
    return [k for k, _ in node[1]]


def child(node, key):
    for k, v in node[1]:
        if k == key:
            return v
    raise KeyError(key)


# ============================================================ spec example

EXAMPLE = """{
  "$comment": "billing service",
  "server": {
    "port": { "type": "integer", "default": "08080", "env": "PORT", "arg": "port",
              "arg-aliases": ["p"], "min": "1", "max": "65535" },
    "debug": { "type": "boolean", "required": false, "env": "DEBUG" }
  },
  "mode": { "type": "string", "default": "safe", "choices": ["safe", "fast"] },
  "name": { "type": "string" }
}"""

EXAMPLE_OUT = {
    "$format": 2,
    "server": {
        "port": {"type": "integer",
                 "sources": {"default": "08080", "env": "PORT", "arg": "port",
                             "arg-aliases": ["p"]},
                 "constraints": {"min": "1", "max": "65535"}},
        "debug": {"type": "boolean", "sources": {"env": "DEBUG"},
                  "required": False},
    },
    "mode": {"type": "string", "sources": {"default": "safe"},
             "constraints": {"choices": ["safe", "fast"]}},
    "name": {"type": "string"},
}


def test_example_migration_content(tmp_path):
    line = migrate(tmp_path, EXAMPLE)
    assert json.loads(line) == EXAMPLE_OUT


def test_example_migration_key_order(tmp_path):
    tree = pairs(migrate(tmp_path, EXAMPLE))
    assert key_order(tree) == ["$format", "server", "mode", "name"]
    assert key_order(child(tree, "server")) == ["port", "debug"]


def test_example_migration_is_idempotent(tmp_path):
    first = migrate(tmp_path, EXAMPLE)
    second = migrate(tmp_path, first)
    assert json.loads(second) == json.loads(first)
    assert key_order(pairs(second)) == key_order(pairs(first))


def test_example_migration_without_error_format_flag(tmp_path):
    proc = run(tmp_path, EXAMPLE, flags=["--migrate-schema"])
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == EXAMPLE_OUT
    assert len(proc.stdout.splitlines()) == 1


def test_example_original_and_migrated_fail_the_same(tmp_path):
    original = run(tmp_path, EXAMPLE, flags=JSON, env={"PORT": "9000"})
    migrated_text = migrate(tmp_path, EXAMPLE)
    migrated = run(tmp_path, migrated_text, flags=JSON, env={"PORT": "9000"},
                   name="migrated.json")
    a = err_obj(original, "UNRESOLVED", 4)
    b = err_obj(migrated, "UNRESOLVED", 4)
    assert a["paths"] == ["name"]
    assert members(a) == members(b)


def test_example_env_next_to_type_rejected(tmp_path):
    doc = json.loads(migrate(tmp_path, EXAMPLE))
    doc["mode"]["env"] = "MODE"
    schema_err(run(tmp_path, doc, flags=JSON), path="mode", field="env")


def test_example_wrong_key_in_constraints(tmp_path):
    doc = json.loads(migrate(tmp_path, EXAMPLE))
    doc["mode"]["constraints"] = {"default": "x"}
    schema_err(run(tmp_path, doc, flags=JSON), path="mode",
               field="constraints", value="default")


def test_example_format_3_rejected(tmp_path):
    doc = json.loads(migrate(tmp_path, EXAMPLE))
    doc["$format"] = 3
    schema_err(run(tmp_path, doc, flags=JSON), path="", field="$format")


# ============================================================ reserved root keys


def test_reserved_key_ignored_in_format1(tmp_path):
    schema = {"$comment": "hello", "a": {"type": "string", "default": "x"}}
    assert ok_json(run(tmp_path, schema)) == {"a": "x"}


def test_reserved_key_with_declaration_like_value_ignored(tmp_path):
    schema = {
        "$meta": {"type": "string", "default": "m"},
        "$bad": {"type": "no-such-type", "env": 5},
        "$num": 12, "$null": None, "$list": [1, 2],
        "a": {"type": "integer", "default": "3"},
    }
    assert ok_json(run(tmp_path, schema)) == {"a": 3}


def test_reserved_key_ignored_in_format2(tmp_path):
    schema = {"$format": 2, "$x": {"type": "bogus"},
              "a": {"type": "string", "sources": {"default": "v"}}}
    assert ok_json(run(tmp_path, schema)) == {"a": "v"}


def test_reserved_keys_absent_from_flat_and_env(tmp_path):
    schema = {"$comment": "c", "$format": 1,
              "a": {"type": "string", "default": "x"}}
    flat = run(tmp_path, schema, flags=["--format", "flat"])
    assert flat.returncode == 0, flat.stderr
    assert "$" not in flat.stdout and "comment" not in flat.stdout.lower()
    env = run(tmp_path, schema, flags=["--format", "env"])
    assert env.returncode == 0, env.stderr
    assert env.stdout.strip() == "A=x"


def test_reserved_keys_absent_from_print_priority(tmp_path):
    schema = {"$comment": "c", "a": {"type": "string", "default": "x"}}
    data = ok_json(run(tmp_path, schema, flags=["--print-priority"]))
    assert list(data) == ["a"]


def test_reserved_keys_absent_from_explain(tmp_path):
    schema = {"$comment": {"type": "string", "default": "c"},
              "a": {"type": "string", "default": "x"}}
    data = ok_json(run(tmp_path, schema, flags=["--explain"]))
    assert list(data) == ["a"]


def test_dollar_key_below_root_is_ordinary(tmp_path):
    schema = {"g": {"$x": {"type": "string", "default": "a"}}}
    assert ok_json(run(tmp_path, schema)) == {"g": {"$x": "a"}}


def test_dollar_key_below_root_is_validated(tmp_path):
    schema = {"g": {"$x": {"type": "no-such-type"}}}
    obj = err_obj(run(tmp_path, schema, flags=JSON), "SCHEMA", 3)
    assert obj["path"] == "g.$x"


def test_dollar_format_below_root_is_ordinary(tmp_path):
    # a nested "$format" is a plain name: a parameter, not a marker
    schema = {"g": {"$format": {"type": "integer", "default": "7"}}}
    assert ok_json(run(tmp_path, schema)) == {"g": {"$format": 7}}


def test_explicit_format_1(tmp_path):
    schema = {"$format": 1, "a": {"type": "integer", "default": "5",
                                  "env": P + "A", "min": "1"}}
    assert ok_json(run(tmp_path, schema, env={P + "A": "9"})) == {"a": 9}


def test_format_1_with_sources_member_is_not_format_2(tmp_path):
    # without $format, the document is format 1: direct fields keep working
    schema = {"a": {"type": "string", "default": "x", "env": P + "A"}}
    assert ok_json(run(tmp_path, schema, env={P + "A": "y"})) == {"a": "y"}


@pytest.mark.parametrize("value", [3, 0, -1, "2", "1", True, False, None,
                                   [2], {"v": 2}])
def test_invalid_format_values(tmp_path, value):
    schema = {"$format": value, "a": {"type": "string", "default": "x"}}
    schema_err(run(tmp_path, schema, flags=JSON), path="", field="$format")


def test_invalid_format_text_error(tmp_path):
    schema = {"$format": 3, "a": {"type": "string", "default": "x"}}
    proc = run(tmp_path, schema)
    assert proc.returncode == 3
    assert proc.stdout == ""
    assert "$format" in proc.stderr


@pytest.mark.parametrize("schema", [
    {"$comment": "only"},
    {"$format": 2},
    {"$format": 1},
    {"$format": 2, "$comment": {"a": {"type": "string"}}},
])
def test_only_reserved_keys_rejected(tmp_path, schema):
    obj = err_obj(run(tmp_path, schema, flags=JSON), "SCHEMA", 3)
    assert obj["path"] == ""


def test_only_reserved_keys_rejected_by_migrate(tmp_path):
    proc = run(tmp_path, {"$comment": "x"}, flags=["--migrate-schema", *JSON])
    obj = err_obj(proc, "SCHEMA", 3)
    assert obj["path"] == ""


# ============================================================ format 2 resolution

F2 = {
    "$format": 2,
    "server": {
        "port": {"type": "integer",
                 "sources": {"default": "08080", "env": P + "PORT", "arg": "port",
                             "arg-aliases": ["p"]},
                 "constraints": {"min": "1", "max": "65535"}},
        "debug": {"type": "boolean", "sources": {"env": P + "DEBUG"},
                  "required": False},
    },
    "mode": {"type": "string", "sources": {"default": "safe", "env": P + "MODE"},
             "constraints": {"choices": ["safe", "fast"]}},
}

F1 = {
    "server": {
        "port": {"type": "integer", "default": "08080", "env": P + "PORT",
                 "arg": "port", "arg-aliases": ["p"], "min": "1", "max": "65535"},
        "debug": {"type": "boolean", "env": P + "DEBUG", "required": False},
    },
    "mode": {"type": "string", "default": "safe", "env": P + "MODE",
             "choices": ["safe", "fast"]},
}


def test_format2_defaults(tmp_path):
    assert ok_json(run(tmp_path, F2)) == {"server": {"port": 8080}, "mode": "safe"}


def test_format2_env_and_arg(tmp_path):
    env = {P + "PORT": "9000", P + "DEBUG": "yes", P + "MODE": "fast"}
    data = ok_json(run(tmp_path, F2, env=env))
    assert data == {"server": {"port": 9000, "debug": True}, "mode": "fast"}
    data = ok_json(run(tmp_path, F2, env=env, args=["-p", "81"]))
    assert data["server"]["port"] == 81
    data = ok_json(run(tmp_path, F2, env=env, args=["--port=82"]))
    assert data["server"]["port"] == 82


@pytest.mark.parametrize("env,args", [
    ({}, []),
    ({P + "PORT": "9000"}, []),
    ({P + "PORT": "70000"}, []),
    ({P + "PORT": "abc"}, []),
    ({P + "MODE": "slow"}, []),
    ({P + "DEBUG": "maybe"}, []),
    ({}, ["--port", "0"]),
    ({}, ["-p=443"]),
])
@pytest.mark.parametrize("flags", [[], ["--format", "flat"], ["--format", "env"],
                                   ["--explain"], ["--print-priority"],
                                   ["--legacy-priority"]])
def test_format2_behaves_like_format1(tmp_path, env, args, flags):
    a = run(tmp_path, F1, flags=[*JSON, *flags], env=env, args=args, name="f1.json")
    b = run(tmp_path, F2, flags=[*JSON, *flags], env=env, args=args, name="f2.json")
    assert a.returncode == b.returncode, (a.stderr, b.stderr)
    assert a.stdout == b.stdout
    if a.returncode != 0:
        ea, eb = json.loads(a.stderr.strip()), json.loads(b.stderr.strip())
        assert members(ea) == members(eb)


def test_format2_empty_sources_and_constraints(tmp_path):
    schema = {"$format": 2,
              "a": {"type": "string", "sources": {}, "constraints": {},
                    "required": False},
              "b": {"type": "string", "sources": {"default": "x"}, "constraints": {}}}
    assert ok_json(run(tmp_path, schema)) == {"b": "x"}


def test_format2_no_sources_is_unresolved(tmp_path):
    schema = {"$format": 2, "a": {"type": "string"}}
    obj = err_obj(run(tmp_path, schema, flags=JSON), "UNRESOLVED", 4)
    assert obj["paths"] == ["a"]


def test_format2_direct_members(tmp_path):
    schema = {"$format": 2,
              "f": {"type": "float", "precision": 2,
                    "sources": {"default": "1.23456", "env": P + "F"},
                    "priority": ["env", "default", "file", "primary-store", "secondary-store", "arg"]},
              "d": {"type": "string", "deprecated": "use f",
                    "sources": {"default": "old"}},
              "o": {"type": "string", "required": False}}
    assert ok_json(run(tmp_path, schema)) == {"f": 1.23, "d": "old"}


def test_format2_file_source(tmp_path):
    (tmp_path / "val.txt").write_text("from-file\n", encoding="utf-8")
    f2 = {"$format": 2, "a": {"type": "string",
                              "sources": {"file": str(tmp_path / "val.txt")}}}
    f1 = {"a": {"type": "string", "file": str(tmp_path / "val.txt")}}
    a = run(tmp_path, f1, name="f1.json")
    b = run(tmp_path, f2, name="f2.json")
    assert a.returncode == 0, a.stderr
    assert (b.returncode, b.stdout) == (a.returncode, a.stdout)


def test_format2_schemes_constraint(tmp_path):
    f2 = {"$format": 2, "u": {"type": "url",
                              "sources": {"env": P + "U"},
                              "constraints": {"schemes": ["https"]}}}
    f1 = {"u": {"type": "url", "env": P + "U", "schemes": ["https"]}}
    for value in ("https://a.example/x", "http://a.example/x"):
        env = {P + "U": value}
        a = run(tmp_path, f1, flags=JSON, env=env, name="f1.json")
        b = run(tmp_path, f2, flags=JSON, env=env, name="f2.json")
        assert a.returncode == b.returncode
        assert a.stdout == b.stdout
        if a.returncode:
            assert members(json.loads(a.stderr)) == members(json.loads(b.stderr))


def test_format2_store_sources_need_store_flags_like_format1(tmp_path):
    f2 = {"$format": 2, "a": {"type": "string",
                              "sources": {"primary-store": "k", "default": "d"}}}
    f1 = {"a": {"type": "string", "primary-store": "k", "default": "d"}}
    a = run(tmp_path, f1, flags=JSON, name="f1.json")
    b = run(tmp_path, f2, flags=JSON, name="f2.json")
    assert a.returncode == b.returncode
    assert a.stdout == b.stdout
    if a.returncode:
        assert members(json.loads(a.stderr)) == members(json.loads(b.stderr))


def test_format2_groups_and_paths(tmp_path):
    schema = {"$format": 2,
              "db": {"main": {"host": {"type": "string",
                                       "sources": {"default": "h"}}}},
              "db.main.port": {"type": "port", "sources": {"default": "5432"}}}
    f1 = {"db": {"main": {"host": {"type": "string", "default": "h"}}},
          "db.main.port": {"type": "port", "default": "5432"}}
    a = run(tmp_path, f1, flags=JSON, name="f1.json")
    b = run(tmp_path, schema, flags=JSON, name="f2.json")
    assert (b.returncode, b.stdout) == (a.returncode, a.stdout)


# ============================================================ format 2 schema errors

SOURCE_NAMES = ["default", "env", "file", "primary-store", "secondary-store", "arg",
                "arg-aliases"]
CONSTRAINT_NAMES = ["choices", "min", "max", "schemes"]

DIRECT_VALUES = {"default": "1", "env": P + "X", "file": "f.txt",
                 "primary-store": "k", "secondary-store": "k", "arg": "x",
                 "arg-aliases": ["y"], "choices": ["1"], "min": "0",
                 "max": "9", "schemes": ["https"]}


@pytest.mark.parametrize("field", SOURCE_NAMES + CONSTRAINT_NAMES)
def test_direct_field_in_format2_declaration(tmp_path, field):
    decl = {"type": "integer", "sources": {"default": "1"}}
    if field == "schemes":
        decl = {"type": "url", "sources": {"default": "https://a.example"}}
    decl[field] = DIRECT_VALUES[field]
    schema = {"$format": 2, "g": {"p": decl}}
    schema_err(run(tmp_path, schema, flags=JSON), path="g.p", field=field)


def test_direct_field_rejected_even_without_sources(tmp_path):
    schema = {"$format": 2, "a": {"type": "string", "default": "x"}}
    schema_err(run(tmp_path, schema, flags=JSON), path="a", field="default")


@pytest.mark.parametrize("member", ["sources", "constraints"])
@pytest.mark.parametrize("value", ["x", 1, True, None, [], [{"default": "x"}]])
def test_member_not_object(tmp_path, member, value):
    schema = {"$format": 2, "a": {"type": "string", member: value}}
    schema_err(run(tmp_path, schema, flags=JSON), path="a", field=member)


@pytest.mark.parametrize("member,key", [
    ("sources", "min"), ("sources", "choices"), ("sources", "schemes"),
    ("sources", "required"), ("sources", "type"), ("sources", "priority"),
    ("sources", "unknown"),
    ("constraints", "required"), ("constraints", "default"),
    ("constraints", "env"), ("constraints", "precision"),
    ("constraints", "arg-aliases"), ("constraints", "unknown"),
])
def test_wrong_key_inside_member(tmp_path, member, key):
    schema = {"$format": 2, "g": {"a": {"type": "integer", member: {key: "1"}}}}
    schema_err(run(tmp_path, schema, flags=JSON), path="g.a", field=member,
               value=key)


@pytest.mark.parametrize("f1_decl,f2_decl", [
    ({"type": "string", "env": 5},
     {"type": "string", "sources": {"env": 5}}),
    ({"type": "string", "default": ["x"]},
     {"type": "string", "sources": {"default": ["x"]}}),
    ({"type": "string", "arg-aliases": ["a"]},
     {"type": "string", "sources": {"arg-aliases": ["a"]}}),
    ({"type": "string", "arg": "a", "arg-aliases": "b"},
     {"type": "string", "sources": {"arg": "a", "arg-aliases": "b"}}),
    ({"type": "integer", "default": "1", "min": "x"},
     {"type": "integer", "sources": {"default": "1"}, "constraints": {"min": "x"}}),
    ({"type": "integer", "default": "1", "min": "5", "max": "2"},
     {"type": "integer", "sources": {"default": "1"},
      "constraints": {"min": "5", "max": "2"}}),
    ({"type": "string", "default": "1", "choices": "a"},
     {"type": "string", "sources": {"default": "1"}, "constraints": {"choices": "a"}}),
    ({"type": "string", "default": "1", "schemes": ["https"]},
     {"type": "string", "sources": {"default": "1"},
      "constraints": {"schemes": ["https"]}}),
    ({"type": "string", "default": "1", "required": "yes"},
     {"type": "string", "sources": {"default": "1"}, "required": "yes"}),
    ({"type": "string", "default": "1", "precision": 2},
     {"type": "string", "sources": {"default": "1"}, "precision": 2}),
    ({"type": "string", "default": "1", "priority": ["nope"]},
     {"type": "string", "sources": {"default": "1"}, "priority": ["nope"]}),
    ({"type": "string", "default": "${missing}"},
     {"type": "string", "sources": {"default": "${missing}"}}),
])
def test_field_errors_same_as_format1(tmp_path, f1_decl, f2_decl):
    a = run(tmp_path, {"g": {"a": f1_decl}}, flags=JSON, name="f1.json")
    b = run(tmp_path, {"$format": 2, "g": {"a": f2_decl}}, flags=JSON,
            name="f2.json")
    ea = err_obj(a, "SCHEMA", 3)
    eb = err_obj(b, "SCHEMA", 3)
    assert members(ea) == members(eb)


@pytest.mark.parametrize("field,value", [("default", "x"), ("min", "1"),
                                         ("precision", 2), ("required", True)])
def test_group_annotations_still_rejected_in_format2(tmp_path, field, value):
    f1 = {"g": {field: value, "a": {"type": "string", "default": "x"}}}
    f2 = {"$format": 2,
          "g": {field: value, "a": {"type": "string", "sources": {"default": "x"}}}}
    ea = err_obj(run(tmp_path, f1, flags=JSON, name="f1.json"), "SCHEMA", 3)
    eb = err_obj(run(tmp_path, f2, flags=JSON, name="f2.json"), "SCHEMA", 3)
    assert ea["path"] == "g"
    assert members(ea) == members(eb)


def test_format2_errors_with_migrate(tmp_path):
    schema = {"$format": 2, "a": {"type": "string", "env": P + "A"}}
    proc = run(tmp_path, schema, flags=["--migrate-schema", *JSON])
    schema_err(proc, path="a", field="env")


# ============================================================ --migrate-schema


def test_migrate_copies_values_exactly(tmp_path):
    schema = {
        "f": {"type": "float", "default": "1.50", "precision": 3,
              "priority": ["arg", "env", "default", "file", "primary-store", "secondary-store"], "env": P + "F",
              "arg": "f", "min": "-0.0", "max": "1e3",
              "deprecated": "use g", "required": True},
        "l": {"type": "list", "default": "a,,b", "choices": ["a,,b", "c"]},
        "u": {"type": "url", "default": "https://h.example:0443/p",
              "schemes": ["https", "http"]},
        "s": {"type": "string", "default": "${f}-x"},
    }
    data = json.loads(migrate(tmp_path, schema))
    assert data == {
        "$format": 2,
        "f": {"type": "float", "precision": 3,
              "priority": ["arg", "env", "default", "file", "primary-store", "secondary-store"],
              "deprecated": "use g", "required": True,
              "sources": {"default": "1.50", "env": P + "F", "arg": "f"},
              "constraints": {"min": "-0.0", "max": "1e3"}},
        "l": {"type": "list", "sources": {"default": "a,,b"},
              "constraints": {"choices": ["a,,b", "c"]}},
        "u": {"type": "url", "sources": {"default": "https://h.example:0443/p"},
              "constraints": {"schemes": ["https", "http"]}},
        "s": {"type": "string", "sources": {"default": "${f}-x"}},
    }


def test_migrate_store_and_file_sources(tmp_path):
    schema = {"a": {"type": "string", "primary-store": "app/a",
                    "secondary-store": "a", "file": "/nonexistent/cfgpipe/x"}}
    data = json.loads(migrate(tmp_path, schema))
    assert data == {"$format": 2, "a": {"type": "string", "sources": {
        "primary-store": "app/a", "secondary-store": "a",
        "file": "/nonexistent/cfgpipe/x"}}}


def test_migrate_drops_unknown_members_and_reserved_keys(tmp_path):
    schema = {"$comment": "x", "$other": {"type": "string"},
              "a": {"type": "string", "default": "x", "description": "d",
                    "note": ["k", 1]}}
    tree = pairs(migrate(tmp_path, schema))
    assert key_order(tree) == ["$format", "a"]
    assert json.loads(migrate(tmp_path, schema)) == {
        "$format": 2, "a": {"type": "string", "sources": {"default": "x"}}}


def test_migrate_preserves_document_order(tmp_path):
    text = ('{"z": {"type": "string", "default": "1"},'
            ' "$c": 1,'
            ' "g": {"y": {"type": "string", "default": "2"},'
            '       "b": {"type": "string", "default": "3"},'
            '       "h": {"q": {"type": "string", "default": "4"},'
            '             "a": {"type": "string", "default": "5"}}},'
            ' "a.b": {"type": "string", "default": "6"},'
            ' "m": {"type": "string", "default": "7"}}')
    tree = pairs(migrate(tmp_path, text))
    assert key_order(tree) == ["$format", "z", "g", "a.b", "m"]
    assert key_order(child(tree, "g")) == ["y", "b", "h"]
    assert key_order(child(child(tree, "g"), "h")) == ["q", "a"]


def test_migrate_keeps_dollar_names_below_root(tmp_path):
    schema = {"g": {"$x": {"type": "string", "default": "a"}}}
    assert json.loads(migrate(tmp_path, schema)) == {
        "$format": 2, "g": {"$x": {"type": "string", "sources": {"default": "a"}}}}


def test_migrate_format2_input_unchanged(tmp_path):
    schema = {"$format": 2, "$note": "dropped",
              "server": {"port": {"type": "port", "required": False,
                                  "sources": {"env": P + "P", "arg": "p"},
                                  "constraints": {"min": "1024"}}},
              "x": {"type": "string", "sources": {}, "constraints": {}},
              "y": {"type": "float", "precision": 2,
                    "sources": {"default": "0.5"}}}
    data = json.loads(migrate(tmp_path, schema))
    assert data == {"$format": 2,
                    "server": {"port": {"type": "port", "required": False,
                                        "sources": {"env": P + "P", "arg": "p"},
                                        "constraints": {"min": "1024"}}},
                    "x": {"type": "string"},
                    "y": {"type": "float", "precision": 2,
                          "sources": {"default": "0.5"}}}


def test_migrate_explicit_format1_input(tmp_path):
    schema = {"$format": 1, "a": {"type": "string", "default": "x"}}
    assert json.loads(migrate(tmp_path, schema)) == {
        "$format": 2, "a": {"type": "string", "sources": {"default": "x"}}}


def test_migrate_does_not_resolve(tmp_path):
    # unresolved required parameter, bad env value, store sources without
    # store flags, missing file, arg candidates that would be invalid
    schema = {
        "need": {"type": "string"},
        "n": {"type": "integer", "env": P + "N", "arg": "n"},
        "s": {"type": "string", "primary-store": "k", "secondary-store": "k"},
        "f": {"type": "string", "file": str(tmp_path / "missing.txt")},
    }
    line = migrate(tmp_path, schema, env={P + "N": "not-a-number"},
                   args=["--n"])
    assert json.loads(line)["need"] == {"type": "string"}


def test_migrate_ignores_strict_unknown_candidates(tmp_path):
    schema = {"a": {"type": "string", "default": "x", "arg": "a"}}
    line = migrate(tmp_path, schema, args=["--unknown", "stray", "--a"])
    assert json.loads(line)["a"]["sources"] == {"default": "x", "arg": "a"}


def test_migrate_does_not_contact_store(tmp_path):
    schema = {"a": {"type": "string", "primary-store": "k"},
              "b": {"type": "string", "secondary-store": "k"}}
    # port 9 on loopback: nothing should be contacted at all
    line = migrate(tmp_path, schema,
                   flags=["--primary-store", "http://127.0.0.1:9",
                          "--secondary-store", "http://127.0.0.1:9"])
    assert json.loads(line)["a"] == {"type": "string",
                                     "sources": {"primary-store": "k"}}


def test_migrate_invalid_schema_not_migrated(tmp_path):
    schema = {"a": {"type": "integer", "default": "1", "min": "x"}}
    proc = run(tmp_path, schema, flags=["--migrate-schema", *JSON])
    obj = err_obj(proc, "SCHEMA", 3)
    assert obj["path"] == "a"


def test_migrate_missing_schema_file(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--migrate-schema", *JSON,
         str(tmp_path / "nope.json")],
        capture_output=True, text=True, timeout=TIMEOUT, env=_clean_env(),
        stdin=subprocess.DEVNULL)
    obj = err_obj(proc, "SCHEMA", 3)
    assert obj["path"] == ""


def test_migrate_invalid_json(tmp_path):
    proc = run(tmp_path, "{not json", flags=["--migrate-schema", *JSON])
    err_obj(proc, "SCHEMA", 3)


def test_migrate_missing_schema_argument(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--migrate-schema", *JSON],
        capture_output=True, text=True, timeout=TIMEOUT, env=_clean_env(),
        stdin=subprocess.DEVNULL)
    assert proc.returncode == 2
    assert proc.stdout == ""


def test_migrate_with_format_json_allowed(tmp_path):
    line = migrate(tmp_path, EXAMPLE, flags=["--format", "json"])
    assert json.loads(line) == EXAMPLE_OUT


@pytest.mark.parametrize("flags", [
    ["--watch"],
    ["--output", "out.json"],
    ["--print-priority"],
    ["--explain"],
    ["--format", "env"],
    ["--format", "flat"],
])
def test_migrate_conflicting_flags(tmp_path, flags):
    proc = run(tmp_path, {"a": {"type": "string", "default": "x"}},
               flags=["--migrate-schema", *JSON, *flags])
    obj = usage_err(proc)
    assert set(obj) == {"code", "message"}, obj
    assert not (tmp_path / "out.json").exists()


def test_migrate_conflict_flag_before_migrate(tmp_path):
    # usage errors are setup errors; the schema need not even be valid
    proc = run(tmp_path, {"a": {"type": "string", "default": "x"}},
               flags=["--watch", "--migrate-schema", *JSON])
    usage_err(proc)


def test_migrate_flag_takes_no_value(tmp_path):
    # the token after --migrate-schema is the schema file, not a flag value
    line = migrate(tmp_path, {"a": {"type": "string", "default": "x"}})
    assert json.loads(line)["a"]["sources"] == {"default": "x"}


def test_migrate_output_is_compact_single_line(tmp_path):
    proc = run(tmp_path, EXAMPLE, flags=["--migrate-schema"])
    assert proc.returncode == 0
    assert proc.stdout.count("\n") == 1
    assert proc.stdout.startswith('{"$format":2')
    assert proc.stderr == ""


# ------------------------------------------------ migrated resolves the same

ROUND_TRIP = {
    "$comment": "rt",
    "server": {
        "host": {"type": "string", "default": "localhost", "env": P + "HOST"},
        "port": {"type": "port", "default": "08080", "env": P + "PORT",
                 "arg": "port", "arg-aliases": ["p"], "min": "1024"},
        "tls": {"type": "boolean", "default": "off", "arg": "tls"},
    },
    "timeout": {"type": "duration", "default": "1m30s", "env": P + "TIMEOUT",
                "max": "10m", "priority": ["env", "default", "file", "primary-store", "secondary-store", "arg"]},
    "ratio": {"type": "float", "default": "0.123456", "precision": 3},
    "mode": {"type": "string", "default": "safe", "choices": ["safe", "fast"],
             "env": P + "MODE"},
    "url": {"type": "url", "default": "https://a.example/${server.host}",
            "schemes": ["https"]},
    "tags": {"type": "list", "env": P + "TAGS", "required": False},
    "old": {"type": "string", "default": "o", "deprecated": "gone soon"},
}


@pytest.mark.parametrize("env,args", [
    ({}, []),
    ({P + "HOST": "h.example", P + "PORT": "9000", P + "TAGS": "a,b"},
     ["--tls"]),
    ({P + "TIMEOUT": "20m"}, []),
    ({P + "PORT": "80"}, []),
    ({P + "MODE": "x"}, []),
    ({}, ["-p", "2000", "--no-tls"]),
])
@pytest.mark.parametrize("flags", [[], ["--format", "flat"], ["--format", "env"],
                                   ["--explain"], ["--print-priority"],
                                   ["--allow-unresolved"],
                                   ["--prune-empty-groups"]])
def test_migrated_resolves_like_original(tmp_path, env, args, flags):
    migrated = migrate(tmp_path, ROUND_TRIP)
    a = run(tmp_path, ROUND_TRIP, flags=[*JSON, *flags], env=env, args=args,
            name="orig.json")
    b = run(tmp_path, migrated, flags=[*JSON, *flags], env=env, args=args,
            name="migrated.json")
    assert a.returncode == b.returncode, (a.stderr, b.stderr)
    assert a.stdout == b.stdout
    if a.returncode == 0:
        assert a.stderr == b.stderr  # e.g. the same deprecation warnings
    else:
        la = [json.loads(l) for l in a.stderr.splitlines() if l.strip()]
        lb = [json.loads(l) for l in b.stderr.splitlines() if l.strip()]
        assert [members(x) for x in la] == [members(x) for x in lb]
