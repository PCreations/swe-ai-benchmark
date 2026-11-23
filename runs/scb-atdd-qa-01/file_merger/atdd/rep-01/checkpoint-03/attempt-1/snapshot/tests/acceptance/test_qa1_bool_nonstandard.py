"""QA round 1: spec_errors/bool_nonstandard_strict.

The spec says `bool` accepts the standard values (true/false) plus `1`/`0`.
Non-standard spellings such as yes/no/y/n/t/f are not valid booleans, so
casting them into a `bool` column is a type error; with
`--on-type-error fail` the tool must report to stderr and exit non-zero.
"""
import json

import pytest

from conftest import parse


def _bool_schema(runner):
    return runner.write("schema.json", json.dumps({"columns": [
        {"name": "id", "type": "int"},
        {"name": "flag", "type": "bool"},
    ]}))


@pytest.mark.parametrize("value", ["yes", "no", "y", "n", "t", "f", "Yes", "N"])
def test_nonstandard_bool_fails_with_on_type_error_fail(runner, value):
    s = _bool_schema(runner)
    a = runner.write("a.csv", f"id,flag\n1,true\n2,{value}\n3,0\n")
    r = runner.run("--output", str(runner.tmp / "out.csv"), "--key", "id",
                   "--schema", s, "--infer", "strict", "--on-type-error", "fail", a)
    assert r.returncode != 0, f"stdout:{r.stdout}\nstderr:{r.stderr}"
    assert r.stderr.strip() != ""


@pytest.mark.parametrize("value", ["yes", "n"])
def test_nonstandard_bool_coerced_to_null_by_default(runner, value):
    s = _bool_schema(runner)
    a = runner.write("a.csv", f"id,flag\n1,{value}\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s, a)
    assert parse(r.stdout) == [["id", "flag"], ["1", ""]]


@pytest.mark.parametrize("value", ["yes", "n"])
def test_nonstandard_bool_kept_as_string(runner, value):
    s = _bool_schema(runner)
    a = runner.write("a.csv", f"id,flag\n1,{value}\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--schema", s,
                      "--on-type-error", "keep-string", a)
    assert parse(r.stdout) == [["id", "flag"], ["1", value]]


def test_strict_inference_does_not_treat_yes_no_as_bool(runner):
    a = runner.write("a.csv", "id,flag\n1,yes\n2,no\n")
    r = runner.run_ok("--output", "-", "--key", "id", "--infer", "strict", a)
    assert parse(r.stdout) == [["flag", "id"], ["yes", "1"], ["no", "2"]]
