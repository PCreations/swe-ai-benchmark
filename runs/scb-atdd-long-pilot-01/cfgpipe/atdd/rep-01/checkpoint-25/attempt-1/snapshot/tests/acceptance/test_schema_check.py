"""Acceptance tests for cfgpipe: `--check` (schema check report).

Driven only through `python cfgpipe.py`. No store is ever contacted: the
store URLs used point to a closed local port and `--check` must not use them.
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
P = "CFGPIPE_AT24_"
JSON = ["--error-format", "json"]
DEAD_STORE = "http://127.0.0.1:9"


def _clean_env(extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    env.update(extra or {})
    return env


def run(tmp_path, schema, flags=(), args=(), env=None, name="schema.json"):
    path = tmp_path / name
    if schema is not None:
        if isinstance(schema, str):
            path.write_text(schema, encoding="utf-8")
        else:
            path.write_text(json.dumps(schema), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(path), *args],
        capture_output=True, text=True, timeout=TIMEOUT,
        env=_clean_env(env), cwd=str(tmp_path), stdin=subprocess.DEVNULL,
    )


def check(tmp_path, schema, flags=(), args=(), env=None, valid=None):
    proc = run(tmp_path, schema, flags=["--check", *flags], args=args, env=env)
    assert proc.stderr == "", proc.stderr
    assert proc.stdout.endswith("\n"), proc.stdout
    lines = proc.stdout.splitlines()
    assert len(lines) == 1, proc.stdout
    report = json.loads(lines[0])
    assert set(report) == {"valid", "parameters", "errors"}, report
    assert isinstance(report["errors"], list)
    for e in report["errors"]:
        assert set(e) == {"path", "code", "field", "message"}, e
        assert isinstance(e["message"], str) and e["message"].strip(), e
        assert e["field"] is None or isinstance(e["field"], str), e
    assert report["valid"] is (report["errors"] == []), report
    assert proc.returncode == (0 if report["valid"] else 3), (proc.returncode, report)
    if valid is not None:
        assert report["valid"] is valid, report
    return report


def triples(report):
    return [(e["path"], e["code"], e["field"]) for e in report["errors"]]


def assert_errors(report, expected):
    """expected: list of (path, code, field) in entry order. Errors of one
    entry may come in any order, but entries must be in the given order."""
    got = triples(report)
    assert sorted(got) == sorted(expected), got

    def blocks(seq):
        out = []
        for path, *_ in seq:
            if not out or out[-1] != path:
                out.append(path)
        return out

    assert blocks(got) == blocks(expected), got


def err_obj(proc, code, exit_status):
    assert proc.returncode == exit_status, (proc.returncode, proc.stdout, proc.stderr)
    assert proc.stdout == "", proc.stdout
    lines = [l for l in proc.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, proc.stderr
    obj = json.loads(lines[0])
    assert obj["code"] == code, obj
    return obj


SPEC_EXAMPLE = """{
  "$format": 1,
  "port": { "type": "integer", "default": 80, "min": "1", "max": "x", "env": "PORT" },
  "cache": {
    "env": "CACHE",
    "ttl": { "type": "duraton", "min": 5 },
    "size": 10
  },
  "a": { "type": "string", "default": "${b}" },
  "b": { "type": "string", "default": "${a}${nope}", "priority": ["env"] },
  "c": { "type": "string", "default": "${a}" }
}"""


# ------------------------------------------------------------ the example


def test_spec_example_report(tmp_path):
    r = check(tmp_path, SPEC_EXAMPLE, valid=False)
    assert r["parameters"] == 5
    assert_errors(r, [
        ("port", "INVALID_FIELD", "default"),
        ("port", "INVALID_CONSTRAINT", "max"),
        ("cache", "INVALID_GROUP", "env"),
        ("cache.ttl", "UNKNOWN_TYPE", "type"),
        ("cache.size", "INVALID_ENTRY", None),
        ("a", "REFERENCE_CYCLE", "default"),
        ("b", "INVALID_PRIORITY", "priority"),
        ("b", "INVALID_REFERENCE", "default"),
        ("b", "REFERENCE_CYCLE", "default"),
    ])


def test_spec_example_without_check_single_schema_error(tmp_path):
    proc = run(tmp_path, SPEC_EXAMPLE, flags=JSON)
    obj = err_obj(proc, "SCHEMA", 3)
    assert obj.get("path") in ("port", "cache", "cache.ttl", "cache.size",
                               "a", "b", None), obj


# ------------------------------------------------------------ valid schemas


def test_valid_schema_report(tmp_path):
    schema = {
        "host": {"type": "string", "default": "localhost", "env": "H"},
        "db": {
            "port": {"type": "port", "default": "5432", "min": "1024"},
            "url": {"type": "url", "default": "http://${host}/x",
                    "schemes": ["http"]},
        },
    }
    proc = run(tmp_path, schema, flags=["--check"])
    assert proc.returncode == 0, proc.stdout
    assert proc.stderr == ""
    assert proc.stdout == '{"valid":true,"parameters":3,"errors":[]}\n' or \
        json.loads(proc.stdout) == {"valid": True, "parameters": 3, "errors": []}
    assert len(proc.stdout.splitlines()) == 1


def test_valid_format2_schema(tmp_path):
    schema = {
        "$format": 2,
        "a": {"type": "integer", "sources": {"default": "3", "env": "A"},
              "constraints": {"min": "1", "max": "5"}, "required": True},
        "g": {"b": {"type": "string"}},
    }
    r = check(tmp_path, schema, valid=True)
    assert r == {"valid": True, "parameters": 2, "errors": []}


def test_check_reads_nothing_but_schema(tmp_path):
    schema = {
        "a": {"type": "integer", "env": P + "A", "file": "missing-file.txt",
              "primary-store": "k", "secondary-store": "k2", "arg": "a",
              "required": True},
    }
    r = check(tmp_path, schema,
              flags=["--env-file", str(tmp_path / "no-such.env"),
                     "--require", "nope.nothing", "--optional", "zzz",
                     "--strict-args"],
              args=["--unknown-candidate=1", "garbage", "--a=notanint"],
              env={P + "A": "not-an-integer"}, valid=True)
    assert r["parameters"] == 1


def test_check_does_not_contact_store(tmp_path):
    schema = {"a": {"type": "string", "primary-store": "k",
                    "secondary-store": "k"}}
    r = check(tmp_path, schema,
              flags=["--primary-store", DEAD_STORE,
                     "--secondary-store", DEAD_STORE], valid=True)
    assert r["parameters"] == 1


def test_check_with_explicit_json_format_and_text_errors(tmp_path):
    schema = {"a": {"type": "nope"}}
    r = check(tmp_path, schema, flags=["--format", "json",
                                       "--error-format", "text"], valid=False)
    assert_errors(r, [("a", "UNKNOWN_TYPE", "type")])


# ------------------------------------------------------------ fatal / usage


def test_missing_schema_file(tmp_path):
    proc = run(tmp_path, None, flags=["--check", *JSON], name="absent.json")
    err_obj(proc, "SCHEMA", 3)


def test_schema_not_json(tmp_path):
    proc = run(tmp_path, "{not json", flags=["--check", *JSON])
    err_obj(proc, "SCHEMA", 3)


@pytest.mark.parametrize("extra", [
    ["--watch"],
    ["--output", "out.json"],
    ["--print-priority"],
    ["--explain"],
    ["--migrate-schema"],
    ["--format", "env"],
    ["--format", "flat"],
])
def test_incompatible_flags_usage(tmp_path, extra):
    proc = run(tmp_path, {"a": {"type": "string", "default": "x"}},
               flags=["--check", *JSON, *extra])
    obj = err_obj(proc, "USAGE", 2)
    assert set(obj) == {"code", "message"}, obj
    assert not (tmp_path / "out.json").exists()


def test_unknown_flag_with_check_is_usage(tmp_path):
    proc = run(tmp_path, {"a": {"type": "string"}},
               flags=["--check", *JSON, "--bogus-flag"])
    err_obj(proc, "USAGE", 2)


# ------------------------------------------------------------ root / format


@pytest.mark.parametrize("doc", ["[]", "{}", '{"$format": 1}', '"text"'])
def test_invalid_root(tmp_path, doc):
    r = check(tmp_path, doc, valid=False)
    assert r["parameters"] == 0
    assert triples(r) == [("", "INVALID_ROOT", None)]


def test_invalid_format_is_only_error(tmp_path):
    schema = {"$format": 3, "a": {"type": "nope"}, "b": 5}
    r = check(tmp_path, schema, valid=False)
    assert r["parameters"] == 0
    assert triples(r) == [("", "INVALID_FORMAT", "$format")]


# ------------------------------------------------------------ entries / groups


def test_invalid_entries_and_count(tmp_path):
    schema = {"a": 1, "g": {"b": [1], "c": {"type": "string"}},
              "d": {"type": "string"}}
    r = check(tmp_path, schema, valid=False)
    assert r["parameters"] == 2
    assert_errors(r, [("a", "INVALID_ENTRY", None),
                      ("g.b", "INVALID_ENTRY", None)])


def test_group_defining_type_content_not_examined(tmp_path):
    schema = {
        "g": {"type": "string", "x": {"type": "bogus"}, "y": 3},
        "ok": {"type": "string"},
    }
    r = check(tmp_path, schema, valid=False)
    assert r["parameters"] == 1
    assert triples(r) == [("g", "INVALID_GROUP", "type")]


def test_group_annotations_each_reported_entries_examined(tmp_path):
    schema = {
        "g": {
            "env": "G",
            "min": "3",
            "x": {"type": "integer", "min": "a"},
            "y": {"type": "string"},
        },
    }
    r = check(tmp_path, schema, valid=False)
    assert r["parameters"] == 2
    assert_errors(r, [("g", "INVALID_GROUP", "env"),
                      ("g", "INVALID_GROUP", "min"),
                      ("g.x", "INVALID_CONSTRAINT", "min")])


def test_error_order_follows_document(tmp_path):
    schema = {
        "z": {"type": "nope"},
        "g": {"required": "x", "inner": {"type": "string", "env": 1}},
        "a": {"type": "string", "priority": "env"},
    }
    r = check(tmp_path, schema, valid=False)
    assert triples(r) == [("z", "UNKNOWN_TYPE", "type"),
                          ("g", "INVALID_GROUP", "required"),
                          ("g.inner", "INVALID_FIELD", "env"),
                          ("a", "INVALID_PRIORITY", "priority")]


# ------------------------------------------------------------ declarations


def test_unknown_type_skips_other_fields_but_exists_for_refs(tmp_path):
    schema = {
        "t": {"type": "colour", "min": 5, "env": 3, "priority": 1,
              "default": "${missing}"},
        "u": {"type": "string", "default": "${t}"},
    }
    r = check(tmp_path, schema, valid=False)
    assert r["parameters"] == 2
    assert triples(r) == [("t", "UNKNOWN_TYPE", "type")]


def test_every_field_examined(tmp_path):
    schema = {
        "p": {"type": "integer", "env": 1, "file": [], "required": "yes",
              "deprecated": True, "choices": "1", "priority": ["x"],
              "precision": 3, "arg-aliases": ["q"]},
    }
    r = check(tmp_path, schema, valid=False)
    assert r["parameters"] == 1
    assert_errors(r, [("p", "INVALID_FIELD", "env"),
                      ("p", "INVALID_FIELD", "file"),
                      ("p", "INVALID_FIELD", "required"),
                      ("p", "INVALID_FIELD", "deprecated"),
                      ("p", "INVALID_CONSTRAINT", "choices"),
                      ("p", "INVALID_PRIORITY", "priority"),
                      ("p", "INVALID_FIELD", "precision"),
                      ("p", "INVALID_FIELD", "arg-aliases")])


def test_faulty_field_gives_one_error(tmp_path):
    schema = {
        "n": {"type": "integer", "choices": ["x", "y", 3]},
        "s": {"type": "string", "default": "${p}-${q}"},
        "o": {"type": "string", "priority": ["foo", "bar", "env", "env"]},
    }
    r = check(tmp_path, schema, valid=False)
    assert_errors(r, [("n", "INVALID_CONSTRAINT", "choices"),
                      ("s", "INVALID_REFERENCE", "default"),
                      ("o", "INVALID_PRIORITY", "priority")])


def test_reference_to_group_and_unterminated(tmp_path):
    schema = {
        "g": {"x": {"type": "string"}},
        "a": {"type": "string", "default": "${g}"},
        "b": {"type": "string", "default": "abc ${x"},
    }
    r = check(tmp_path, schema, valid=False)
    assert_errors(r, [("a", "INVALID_REFERENCE", "default"),
                      ("b", "INVALID_REFERENCE", "default")])


def test_min_greater_than_max_one_error_on_min(tmp_path):
    schema = {"a": {"type": "integer", "min": "10", "max": "2"}}
    r = check(tmp_path, schema, valid=False)
    assert triples(r) == [("a", "INVALID_CONSTRAINT", "min")]


def test_both_bounds_invalid(tmp_path):
    schema = {"a": {"type": "integer", "min": "x", "max": 3}}
    r = check(tmp_path, schema, valid=False)
    assert_errors(r, [("a", "INVALID_CONSTRAINT", "min"),
                      ("a", "INVALID_CONSTRAINT", "max")])


def test_min_max_comparison_needs_both_valid(tmp_path):
    schema = {"a": {"type": "integer", "min": "10", "max": "zz"}}
    r = check(tmp_path, schema, valid=False)
    assert triples(r) == [("a", "INVALID_CONSTRAINT", "max")]


def test_constraint_on_wrong_type(tmp_path):
    schema = {"a": {"type": "string", "min": "1", "schemes": ["http"]}}
    r = check(tmp_path, schema, valid=False)
    assert_errors(r, [("a", "INVALID_CONSTRAINT", "min"),
                      ("a", "INVALID_CONSTRAINT", "schemes")])


def test_redacted_constraints_one_error(tmp_path):
    schema = {"s": {"type": "redacted", "choices": ["a"], "min": "1",
                    "max": "x", "env": 4}}
    r = check(tmp_path, schema, valid=False)
    got = triples(r)
    assert len(got) == 2, got
    assert ("s", "INVALID_FIELD", "env") in got
    other = [t for t in got if t != ("s", "INVALID_FIELD", "env")]
    assert len(other) == 1
    assert other[0][:2] == ("s", "INVALID_CONSTRAINT")
    assert other[0][2] in ("choices", "min", "max")


# ------------------------------------------------------------ cycles


def test_self_reference_cycle(tmp_path):
    schema = {"a": {"type": "string", "default": "x${a}"}}
    r = check(tmp_path, schema, valid=False)
    assert triples(r) == [("a", "REFERENCE_CYCLE", "default")]


def test_cycle_members_only(tmp_path):
    schema = {
        "pre": {"type": "string", "default": "${x}"},
        "x": {"type": "string", "default": "${y}"},
        "y": {"type": "string", "default": "${z}"},
        "z": {"type": "string", "default": "${x}"},
        "post": {"type": "string", "default": "${z}"},
        "free": {"type": "string", "default": "plain"},
    }
    r = check(tmp_path, schema, valid=False)
    assert r["parameters"] == 6
    assert triples(r) == [("x", "REFERENCE_CYCLE", "default"),
                          ("y", "REFERENCE_CYCLE", "default"),
                          ("z", "REFERENCE_CYCLE", "default")]


def test_unterminated_default_references_nothing(tmp_path):
    schema = {
        "a": {"type": "string", "default": "${b}"},
        "b": {"type": "string", "default": "${a"},
        "c": {"type": "integer", "default": 5},
    }
    r = check(tmp_path, schema, valid=False)
    assert_errors(r, [("b", "INVALID_REFERENCE", "default"),
                      ("c", "INVALID_FIELD", "default")])


# ------------------------------------------------------------ format 2


def test_format2_faults(tmp_path):
    schema = {
        "$format": 2,
        "a": {"type": "integer", "env": "A", "min": "x"},
        "b": {"type": "string", "sources": "env"},
        "c": {"type": "integer", "constraints": []},
        "d": {"type": "integer", "sources": {"bogus": "1", "env": "D"},
              "constraints": {"limit": "3", "max": "q"}},
    }
    r = check(tmp_path, schema, valid=False)
    assert r["parameters"] == 4
    assert_errors(r, [("a", "INVALID_FIELD", "env"),
                      ("a", "INVALID_FIELD", "min"),
                      ("b", "INVALID_FIELD", "sources"),
                      ("c", "INVALID_FIELD", "constraints"),
                      ("d", "INVALID_FIELD", "sources"),
                      ("d", "INVALID_FIELD", "constraints"),
                      ("d", "INVALID_CONSTRAINT", "max")])


def test_format2_misplaced_default_not_a_reference(tmp_path):
    schema = {
        "$format": 2,
        "a": {"type": "string", "default": "${a}"},
    }
    r = check(tmp_path, schema, valid=False)
    assert triples(r) == [("a", "INVALID_FIELD", "default")]


def test_format2_cycle_in_sources(tmp_path):
    schema = {
        "$format": 2,
        "a": {"type": "string", "sources": {"default": "${a}"}},
    }
    r = check(tmp_path, schema, valid=False)
    assert triples(r) == [("a", "REFERENCE_CYCLE", "default")]


# ------------------------------------------------------------ parsing flags


def test_float_precision_applies(tmp_path):
    schema = {"f": {"type": "float", "min": "1.04", "max": "1.01"}}
    r = check(tmp_path, schema, valid=False)
    assert triples(r) == [("f", "INVALID_CONSTRAINT", "min")]
    r = check(tmp_path, schema, flags=["--float-precision", "1"], valid=True)
    assert r["parameters"] == 1


def test_legacy_lists_applies(tmp_path):
    schema = {"m": {"type": "map", "choices": ['{"a":1}']}}
    r = check(tmp_path, schema, valid=False)
    assert triples(r) == [("m", "INVALID_CONSTRAINT", "choices")]
    r = check(tmp_path, schema, flags=["--legacy-lists"], valid=True)
    assert r["parameters"] == 1


def test_valid_iff_no_schema_error_without_check(tmp_path):
    schema = {"a": {"type": "string", "default": "x"},
              "b": {"type": "integer", "default": "${a}"}}
    r = check(tmp_path, schema, valid=True)
    proc = run(tmp_path, schema, flags=JSON)
    assert proc.returncode != 3, proc.stderr
