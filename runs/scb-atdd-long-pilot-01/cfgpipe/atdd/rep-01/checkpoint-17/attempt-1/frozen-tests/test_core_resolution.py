"""Acceptance tests for cfgpipe checkpoint 1: core resolution.

All tests drive the program only through `python cfgpipe.py`.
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

# Prefix for every env var used by tests so we can scrub them reliably.
P = "CFGPIPE_AT_"


def run(tmp_path, schema, args=(), env=None, raw_schema=None, schema_path=None):
    if schema_path is None:
        schema_path = tmp_path / "schema.json"
        if raw_schema is not None:
            schema_path.write_text(raw_schema)
        else:
            schema_path.write_text(json.dumps(schema))
    base = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    if env:
        base.update(env)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), str(schema_path), *args],
        cwd=str(tmp_path),
        env=base,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    return proc


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    data = json.loads(proc.stdout)
    assert isinstance(data, dict)
    return data


def fails(proc):
    assert proc.returncode != 0, f"expected failure, stdout={proc.stdout!r}"
    assert proc.stdout.strip() == "", f"stdout must be empty on failure: {proc.stdout!r}"
    assert proc.stderr.strip() != "", "expected an error message on stderr"
    return proc.stderr


# ---------------------------------------------------------------- examples


def test_example_defaults_and_env_override(tmp_path):
    schema = {
        "host": {"type": "string", "default": "localhost", "env": P + "APP_HOST"},
        "port": {"type": "integer", "default": "3000", "env": P + "APP_PORT"},
        "verbose": {"type": "boolean", "default": "false"},
    }
    data = ok(run(tmp_path, schema, env={P + "APP_PORT": "9090"}))
    assert data == {"host": "localhost", "port": 9090, "verbose": False}


def test_example_highest_priority_arg_wins(tmp_path):
    f = tmp_path / "threshold.txt"
    f.write_text("0.9\n")
    schema = {
        "threshold": {
            "type": "float",
            "default": "0.5",
            "env": P + "THRESHOLD",
            "file": str(f),
            "arg": "threshold",
        }
    }
    data = ok(run(tmp_path, schema, ["-threshold=1.25"], env={P + "THRESHOLD": "0.75"}))
    assert set(data) == {"threshold"}
    assert float(data["threshold"]) == 1.25


def test_example_unresolved_names_all(tmp_path):
    schema = {
        "db_host": {"type": "string", "env": P + "DB_HOST"},
        "db_port": {"type": "integer", "env": P + "DB_PORT"},
        "db_name": {"type": "string", "env": P + "DB_NAME"},
    }
    err = fails(run(tmp_path, schema))
    for name in ("db_host", "db_port", "db_name"):
        assert name in err


def test_example_parse_failure_halts(tmp_path):
    schema = {
        "port": {"type": "integer", "env": P + "APP_PORT"},
        "debug": {"type": "boolean", "default": "false"},
    }
    err = fails(run(tmp_path, schema, env={P + "APP_PORT": "abc"}))
    assert "port" in err
    assert "env" in err


# ---------------------------------------------------------------- priority


def test_env_overrides_file_and_default(tmp_path):
    # Changed in the source-priority checkpoint: env now ranks above file.
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "file": str(f)}}
    assert ok(run(tmp_path, schema, env={P + "V": "from-env"})) == {"v": "from-env"}


def test_file_overrides_default_when_env_unset(tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "file": str(f)}}
    assert ok(run(tmp_path, schema)) == {"v": "from-file"}


def test_env_overrides_default(tmp_path):
    schema = {"v": {"type": "string", "default": "d", "env": P + "V"}}
    assert ok(run(tmp_path, schema, env={P + "V": "e"})) == {"v": "e"}


def test_arg_overrides_file(tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"v": {"type": "string", "file": str(f), "arg": "v"}}
    assert ok(run(tmp_path, schema, ["--v=from-arg"])) == {"v": "from-arg"}


def test_default_only(tmp_path):
    schema = {"v": {"type": "string", "default": "hello world"}}
    assert ok(run(tmp_path, schema)) == {"v": "hello world"}


def test_parameters_resolved_independently(tmp_path):
    f = tmp_path / "b.txt"
    f.write_text("bee")
    schema = {
        "a": {"type": "string", "default": "x", "env": P + "A"},
        "b": {"type": "string", "default": "y", "file": str(f)},
        "c": {"type": "string", "default": "z", "arg": "c"},
        "d": {"type": "string", "default": "w"},
    }
    data = ok(run(tmp_path, schema, ["--c=sea"], env={P + "A": "ay"}))
    assert data == {"a": "ay", "b": "bee", "c": "sea", "d": "w"}


def test_empty_schema_is_rejected(tmp_path):
    # Checkpoint 3 changed this: the schema root must be a non-empty object.
    fails(run(tmp_path, {}))


# ---------------------------------------------------------------- absent sources


def test_unset_env_falls_back_to_default(tmp_path):
    schema = {"v": {"type": "string", "default": "d", "env": P + "UNSET"}}
    assert ok(run(tmp_path, schema)) == {"v": "d"}


def test_missing_file_is_absent(tmp_path):
    schema = {"v": {"type": "string", "default": "d", "file": str(tmp_path / "nope.txt")}}
    assert ok(run(tmp_path, schema)) == {"v": "d"}


def test_directory_file_is_absent(tmp_path):
    d = tmp_path / "adir"
    d.mkdir()
    schema = {"v": {"type": "string", "default": "d", "file": str(d)}}
    assert ok(run(tmp_path, schema)) == {"v": "d"}


@pytest.mark.parametrize("content", ["", "   ", "\n", " \n\t \n"])
def test_empty_or_whitespace_file_is_absent(tmp_path, content):
    f = tmp_path / "v.txt"
    f.write_text(content)
    schema = {"v": {"type": "string", "default": "d", "file": str(f)}}
    assert ok(run(tmp_path, schema)) == {"v": "d"}


def test_file_content_is_trimmed(tmp_path):
    f = tmp_path / "port.conf"
    f.write_text("  8080 \n")
    schema = {"port": {"type": "integer", "file": str(f)}}
    assert ok(run(tmp_path, schema)) == {"port": 8080}


def test_string_file_content_trimmed(tmp_path):
    f = tmp_path / "s.txt"
    f.write_text("\n  hello there \n\n")
    schema = {"s": {"type": "string", "file": str(f)}}
    assert ok(run(tmp_path, schema)) == {"s": "hello there"}


def test_unresolved_when_all_sources_absent(tmp_path):
    schema = {
        "ok": {"type": "string", "default": "fine"},
        "missing": {
            "type": "string",
            "env": P + "NOPE",
            "file": str(tmp_path / "nope"),
            "arg": "missing",
        },
    }
    err = fails(run(tmp_path, schema))
    assert "missing" in err


def test_parameter_with_no_sources_is_unresolved(tmp_path):
    schema = {"lonely": {"type": "string"}}
    err = fails(run(tmp_path, schema))
    assert "lonely" in err


# ---------------------------------------------------------------- arg matching


def test_double_dash_arg(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"}}
    assert ok(run(tmp_path, schema, ["--port=8000"])) == {"port": 8000}


def test_single_dash_arg(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"}}
    assert ok(run(tmp_path, schema, ["-port=8001"])) == {"port": 8001}


def test_arg_last_wins(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"}}
    data = ok(run(tmp_path, schema, ["--port=1", "-port=2", "--port=3"]))
    assert data == {"port": 3}


def test_arg_last_wins_mixed_forms(tmp_path):
    schema = {"name": {"type": "string", "arg": "name"}}
    data = ok(run(tmp_path, schema, ["--name=first", "-name=second"]))
    assert data == {"name": "second"}


def test_arg_value_may_contain_equals(tmp_path):
    schema = {"url": {"type": "string", "arg": "url"}}
    data = ok(run(tmp_path, schema, ["--url=a=b=c"]))
    assert data == {"url": "a=b=c"}


def test_arg_name_from_arg_field_not_param_name(tmp_path):
    schema = {"listen_port": {"type": "integer", "default": "1", "arg": "lp"}}
    data = ok(run(tmp_path, schema, ["--listen_port=5", "--lp=7"]))
    assert data == {"listen_port": 7}


def test_arg_name_must_match_exactly(tmp_path):
    schema = {"port": {"type": "integer", "default": "1", "arg": "port"}}
    data = ok(run(tmp_path, schema, ["--portx=5", "--por=6"]))
    assert data == {"port": 1}


# ---------------------------------------------------------------- types


@pytest.mark.parametrize(
    "raw,expected",
    [("42", 42), ("0", 0), ("-17", -17), ("12345678901234567890", 12345678901234567890)],
)
def test_integer_values(tmp_path, raw, expected):
    schema = {"n": {"type": "integer", "arg": "n"}}
    assert ok(run(tmp_path, schema, [f"--n={raw}"])) == {"n": expected}


def test_large_integer_no_scientific_notation(tmp_path):
    schema = {"n": {"type": "integer", "default": "100000000000000000000000"}}
    proc = run(tmp_path, schema)
    data = ok(proc)
    assert data == {"n": 100000000000000000000000}
    assert ": 100000000000000000000000" in proc.stdout.replace(":100", ": 100")
    assert "e" not in proc.stdout.replace('"n"', "").lower()


@pytest.mark.parametrize("raw", ["abc", "1.5", "12abc", "0x10", "", "1e3"])
def test_integer_invalid(tmp_path, raw):
    schema = {"n": {"type": "integer", "arg": "n"}}
    err = fails(run(tmp_path, schema, [f"--n={raw}"]))
    assert "n" in err
    assert "arg" in err


@pytest.mark.parametrize("raw,value", [("1.25", 1.25), ("0.5", 0.5), ("-3.75", -3.75), ("2", 2.0), ("0", 0.0)])
def test_float_values(tmp_path, raw, value):
    schema = {"f": {"type": "float", "arg": "f"}}
    data = ok(run(tmp_path, schema, [f"--f={raw}"]))
    assert float(data["f"]) == value


@pytest.mark.parametrize("raw", ["abc", "1.2.3", "", "1,5"])
def test_float_invalid(tmp_path, raw):
    schema = {"ratio": {"type": "float", "arg": "ratio"}}
    err = fails(run(tmp_path, schema, [f"--ratio={raw}"]))
    assert "ratio" in err
    assert "arg" in err


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("true", True),
        ("false", False),
        ("TRUE", True),
        ("FALSE", False),
        ("True", True),
        ("False", False),
        ("1", True),
        ("0", False),
    ],
)
def test_boolean_values(tmp_path, raw, expected):
    schema = {"flag": {"type": "boolean", "env": P + "FLAG"}}
    assert ok(run(tmp_path, schema, env={P + "FLAG": raw})) == {"flag": expected}


@pytest.mark.parametrize("raw", ["maybe", "2", "tru", "falsey"])
def test_boolean_invalid(tmp_path, raw):
    schema = {"flag": {"type": "boolean", "env": P + "FLAG"}}
    err = fails(run(tmp_path, schema, env={P + "FLAG": raw}))
    assert "flag" in err
    assert "env" in err


def test_string_kept_as_is(tmp_path):
    schema = {"s": {"type": "string", "env": P + "S"}}
    val = "  Mixed Case: 1.0e5 / true  "
    assert ok(run(tmp_path, schema, env={P + "S": val})) == {"s": val}


def test_default_is_type_parsed(tmp_path):
    schema = {"b": {"type": "boolean", "default": "TRUE"}}
    assert ok(run(tmp_path, schema)) == {"b": True}


# ---------------------------------------------------------------- parse-failure semantics


def test_invalid_default_fails_with_source_default(tmp_path):
    schema = {"count": {"type": "integer", "default": "many"}}
    err = fails(run(tmp_path, schema))
    assert "count" in err
    assert "default" in err


def test_invalid_file_fails_with_source_file(tmp_path):
    f = tmp_path / "c.txt"
    f.write_text("notanumber\n")
    schema = {"count": {"type": "integer", "default": "1", "file": str(f)}}
    err = fails(run(tmp_path, schema))
    assert "count" in err
    assert "file" in err


def test_invalid_higher_source_does_not_fall_back(tmp_path):
    # arg provides an invalid value; valid lower-priority sources are not consulted.
    schema = {"port": {"type": "integer", "default": "3000", "env": P + "PORT", "arg": "port"}}
    err = fails(run(tmp_path, schema, ["--port=xyz"], env={P + "PORT": "4000"}))
    assert "port" in err
    assert "arg" in err


def test_invalid_lower_source_fails_even_if_higher_valid(tmp_path):
    # Corrected per QA round 1: sources are consulted in order default, env,
    # file, arg; an invalid default halts resolution even though env is valid.
    schema = {"port": {"type": "integer", "default": "bad", "env": P + "PORT"}}
    err = fails(run(tmp_path, schema, env={P + "PORT": "4000"}))
    assert "port" in err
    assert "default" in err
    assert "integer" in err


# ---------------------------------------------------------------- QA round 1


def test_qa1_default_parse_error_stops(tmp_path):
    schema = {
        "port": {"type": "integer", "default": "oops", "env": P + "P1", "arg": "port"},
        "timeout": {"type": "integer", "default": "30"},
    }
    err = fails(run(tmp_path, schema, ["--port=7000"], env={P + "P1": "9000"}))
    assert "port" in err
    assert "default" in err
    assert "integer" in err


def test_qa1_file_parse_error_stops(tmp_path):
    f = tmp_path / "port.txt"
    f.write_text("not-an-int\n")
    schema = {"port": {"type": "integer", "file": str(f), "arg": "port"}}
    err = fails(run(tmp_path, schema, ["--port=7000"]))
    assert "port" in err
    assert "file" in err
    assert "integer" in err


def test_qa1_env_parse_error_priority(tmp_path):
    schema = {"port": {"type": "integer", "env": P + "P2", "arg": "port"}}
    err = fails(run(tmp_path, schema, ["--port=9000"], env={P + "P2": "oops"}))
    assert "port" in err
    assert "env" in err
    assert "integer" in err


def test_parse_failure_with_other_unresolved_still_fails(tmp_path):
    schema = {
        "port": {"type": "integer", "env": P + "PORT"},
        "other": {"type": "string", "env": P + "OTHER"},
    }
    err = fails(run(tmp_path, schema, env={P + "PORT": "abc"}))
    assert "port" in err


# ---------------------------------------------------------------- schema errors


def test_missing_schema_file(tmp_path):
    fails(run(tmp_path, None, schema_path=tmp_path / "does_not_exist.json"))


def test_no_arguments_fails(tmp_path):
    base = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    proc = subprocess.run(
        [sys.executable, str(PROGRAM)],
        cwd=str(tmp_path),
        env=base,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode != 0
    assert proc.stdout.strip() == ""


@pytest.mark.parametrize("raw", ["{not json", "", '{"a": {"type": "string", "default": "x"}'])
def test_invalid_json_schema(tmp_path, raw):
    fails(run(tmp_path, None, raw_schema=raw))


@pytest.mark.parametrize("raw", ["[]", '"str"', "42", "null"])
def test_schema_root_must_be_object(tmp_path, raw):
    fails(run(tmp_path, None, raw_schema=raw))


@pytest.mark.parametrize("field", ["default", "env", "file", "arg"])
@pytest.mark.parametrize("value", [3000, True, None, ["x"], {"k": "v"}])
def test_non_string_source_field_fails(tmp_path, field, value):
    decl = {"type": "integer", "default": "1"}
    decl[field] = value
    schema = {"p": decl}
    fails(run(tmp_path, schema, ["--p=5"]))


def test_non_string_source_halts_before_resolution(tmp_path):
    # Even though the first parameter would resolve fine, a validation error
    # elsewhere in the schema produces no output.
    schema = {
        "good": {"type": "string", "default": "x"},
        "bad": {"type": "integer", "default": 5},
    }
    fails(run(tmp_path, schema))


def test_missing_type_fails(tmp_path):
    schema = {"p": {"default": "x"}}
    fails(run(tmp_path, schema))


def test_declaration_must_be_object(tmp_path):
    fails(run(tmp_path, {"p": "string"}))


def test_duplicate_parameter_names_fail(tmp_path):
    raw = '{"p": {"type": "string", "default": "a"}, "p": {"type": "string", "default": "b"}}'
    fails(run(tmp_path, None, raw_schema=raw))
