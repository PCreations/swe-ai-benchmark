import json
import re

import pytest


def assert_failure(r):
    assert r.returncode != 0
    assert r.stdout.strip() == ""
    assert r.stderr.strip() != ""


# ---------- Spec examples ----------

def test_example_defaults_and_env_override(run):
    schema = {
        "host": {"type": "string", "default": "localhost", "env": "CFGT_APP_HOST"},
        "port": {"type": "integer", "default": "3000", "env": "CFGT_APP_PORT"},
        "verbose": {"type": "boolean", "default": "false"},
    }
    r = run(schema, env={"CFGT_APP_PORT": "9090"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"host": "localhost", "port": 9090, "verbose": False}


def test_example_highest_priority_arg_wins(run, tmp_path):
    f = tmp_path / "threshold.txt"
    f.write_text("0.9\n")
    schema = {"threshold": {"type": "float", "default": "0.5", "env": "CFGT_THRESHOLD",
                            "file": str(f), "arg": "threshold"}}
    r = run(schema, "-threshold=1.25", env={"CFGT_THRESHOLD": "0.75"})
    assert r.returncode == 0, r.stderr
    out = r.json()
    assert isinstance(out["threshold"], float)
    assert out["threshold"] == pytest.approx(1.25)
    assert '"threshold": 1.250000' in r.stdout or '"threshold":1.250000' in r.stdout


def test_example_unresolved_names_all(run):
    schema = {
        "db_host": {"type": "string", "env": "CFGT_DB_HOST"},
        "db_port": {"type": "integer", "env": "CFGT_DB_PORT"},
        "db_name": {"type": "string", "env": "CFGT_DB_NAME"},
    }
    r = run(schema)
    assert_failure(r)
    for name in ("db_host", "db_port", "db_name"):
        assert name in r.stderr


def test_example_parse_failure_halts(run):
    schema = {
        "port": {"type": "integer", "env": "CFGT_APP_PORT"},
        "debug": {"type": "boolean", "default": "false"},
    }
    r = run(schema, env={"CFGT_APP_PORT": "abc"})
    assert_failure(r)
    assert "port" in r.stderr
    assert "env" in r.stderr


# ---------- Priority ----------

def test_file_overrides_env_and_default(run, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file\n")
    schema = {"p": {"type": "string", "default": "d", "env": "CFGT_P", "file": str(f)}}
    r = run(schema, env={"CFGT_P": "from-env"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": "from-file"}


def test_env_used_when_file_missing(run, tmp_path):
    schema = {"p": {"type": "string", "default": "d", "env": "CFGT_P",
                    "file": str(tmp_path / "nope.txt")}}
    r = run(schema, env={"CFGT_P": "from-env"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": "from-env"}


def test_default_used_when_all_else_absent(run, tmp_path):
    schema = {"p": {"type": "string", "default": "d", "env": "CFGT_P",
                    "file": str(tmp_path / "nope.txt"), "arg": "p"}}
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": "d"}


def test_arg_overrides_file(run, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("5")
    schema = {"n": {"type": "integer", "file": str(f), "arg": "n"}}
    r = run(schema, "--n=7")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"n": 7}


def test_parameters_resolved_independently(run):
    schema = {
        "a": {"type": "string", "default": "x", "arg": "a"},
        "b": {"type": "string", "default": "y", "arg": "b"},
    }
    r = run(schema, "--a=override")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"a": "override", "b": "y"}


# ---------- File source edge cases ----------

def test_file_content_trimmed(run, tmp_path):
    f = tmp_path / "port.conf"
    f.write_text("  8080 \n\n")
    schema = {"port": {"type": "integer", "file": str(f)}}
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"port": 8080}


@pytest.mark.parametrize("content", ["", "   \n\t\n"])
def test_empty_file_is_absent(run, tmp_path, content):
    f = tmp_path / "e.txt"
    f.write_text(content)
    schema = {"p": {"type": "string", "default": "dflt", "file": str(f)}}
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": "dflt"}


def test_directory_file_path_is_absent(run, tmp_path):
    d = tmp_path / "adir"
    d.mkdir()
    schema = {"p": {"type": "string", "default": "dflt", "file": str(d)}}
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": "dflt"}


def test_missing_file_only_source_is_unresolved(run, tmp_path):
    schema = {"p": {"type": "string", "file": str(tmp_path / "missing.txt")}}
    r = run(schema)
    assert_failure(r)
    assert "p" in r.stderr


# ---------- Arg matching ----------

def test_double_dash_arg(run):
    r = run({"name": {"type": "string", "arg": "name"}}, "--name=alice")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"name": "alice"}


def test_single_dash_arg(run):
    r = run({"name": {"type": "string", "arg": "name"}}, "-name=bob")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"name": "bob"}


def test_arg_last_wins(run):
    r = run({"name": {"type": "string", "arg": "name"}}, "--name=first", "-name=second", "--name=third")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"name": "third"}


def test_arg_last_wins_mixed_forms(run):
    r = run({"name": {"type": "string", "arg": "name"}}, "--name=first", "-name=second")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"name": "second"}


def test_unrelated_args_ignored(run):
    schema = {"name": {"type": "string", "default": "d", "arg": "name"}}
    r = run(schema, "--other=x", "-names=y", "--nam=z")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"name": "d"}


def test_arg_name_distinct_from_param_name(run):
    schema = {"listen_port": {"type": "integer", "arg": "port"}}
    r = run(schema, "--port=81")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"listen_port": 81}


def test_arg_value_may_contain_equals(run):
    r = run({"u": {"type": "string", "arg": "u"}}, "--u=a=b")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"u": "a=b"}


# ---------- Types ----------

def test_string_as_is(run):
    r = run({"s": {"type": "string", "env": "CFGT_S"}}, env={"CFGT_S": "Hello World 123"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"s": "Hello World 123"}


@pytest.mark.parametrize("inp,out", [("42", 42), ("-7", -7), ("0", 0),
                                     ("1000000", 1000000)])
def test_integer_valid(run, inp, out):
    r = run({"i": {"type": "integer", "env": "CFGT_I"}}, env={"CFGT_I": inp})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"i": out}


@pytest.mark.parametrize("inp", ["abc", "1.5", "12abc", "true"])
def test_integer_invalid(run, inp):
    r = run({"i": {"type": "integer", "env": "CFGT_I"}}, env={"CFGT_I": inp})
    assert_failure(r)
    assert "i" in r.stderr


@pytest.mark.parametrize("inp,val", [("0.5", 0.5), ("-2.25", -2.25), ("3", 3.0), ("10.0", 10.0)])
def test_float_valid(run, inp, val):
    r = run({"f": {"type": "float", "env": "CFGT_F"}}, env={"CFGT_F": inp})
    assert r.returncode == 0, r.stderr
    out = r.json()["f"]
    assert isinstance(out, float)
    assert out == pytest.approx(val)
    assert re.search(r'"f":\s*-?\d+\.\d{6}\s*}', r.stdout), r.stdout


@pytest.mark.parametrize("inp", ["abc", "1.2.3", "x1.5"])
def test_float_invalid(run, inp):
    r = run({"f": {"type": "float", "env": "CFGT_F"}}, env={"CFGT_F": inp})
    assert_failure(r)


@pytest.mark.parametrize("inp,out", [("true", True), ("false", False),
                                     ("TRUE", True), ("False", False),
                                     ("1", True), ("0", False)])
def test_boolean_valid(run, inp, out):
    r = run({"b": {"type": "boolean", "env": "CFGT_B"}}, env={"CFGT_B": inp})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"b": out}


@pytest.mark.parametrize("inp", ["maybe", "2", "truthy"])
def test_boolean_invalid(run, inp):
    r = run({"b": {"type": "boolean", "env": "CFGT_B"}}, env={"CFGT_B": inp})
    assert_failure(r)


def test_all_values_are_type_native(run):
    schema = {
        "s": {"type": "string", "default": "x"},
        "i": {"type": "integer", "default": "5"},
        "f": {"type": "float", "default": "1.5"},
        "b": {"type": "boolean", "default": "true"},
    }
    r = run(schema)
    assert r.returncode == 0, r.stderr
    out = r.json()
    assert set(out) == {"s", "i", "f", "b"}
    assert out["i"] == 5 and isinstance(out["i"], int)
    assert out["b"] is True
    assert out["s"] == "x"
    assert isinstance(out["f"], float) and out["f"] == pytest.approx(1.5)


# ---------- Parse failure semantics ----------

def test_parse_failure_does_not_fall_back(run):
    schema = {"port": {"type": "integer", "default": "3000", "env": "CFGT_PORT"}}
    r = run(schema, env={"CFGT_PORT": "notanumber"})
    assert_failure(r)
    assert "port" in r.stderr
    assert "env" in r.stderr


def test_parse_failure_from_arg_names_source(run):
    schema = {"port": {"type": "integer", "default": "3000", "arg": "port"}}
    r = run(schema, "--port=xyz")
    assert_failure(r)
    assert "port" in r.stderr
    assert "arg" in r.stderr


def test_parse_failure_from_file_names_source(run, tmp_path):
    f = tmp_path / "flag.txt"
    f.write_text("nope\n")
    schema = {"enabled": {"type": "boolean", "default": "false", "file": str(f)}}
    r = run(schema)
    assert_failure(r)
    assert "enabled" in r.stderr
    assert "file" in r.stderr


def test_parse_failure_of_default(run):
    r = run({"n": {"type": "integer", "default": "abc"}})
    assert_failure(r)
    assert "default" in r.stderr


# ---------- Schema errors ----------

def test_missing_schema_file(run, tmp_path):
    r = run(None, schema_path=tmp_path / "does-not-exist.json")
    assert_failure(r)


def test_invalid_json_schema(run):
    r = run(None, raw_schema='{"a": {"type": "string", ')
    assert_failure(r)


def test_root_not_object(run):
    r = run(None, raw_schema='[{"type": "string"}]')
    assert_failure(r)


@pytest.mark.parametrize("field,value", [("default", 3000), ("env", 5), ("file", ["x"]),
                                         ("arg", True), ("default", None)])
def test_non_string_source_field_fails(run, field, value):
    schema = {
        "ok": {"type": "string", "default": "fine"},
        "bad": {"type": "string", field: value},
    }
    r = run(schema, "--bad=x")
    assert_failure(r)


def test_empty_schema_object(run):
    # Checkpoint 3: the schema root must be a non-empty JSON object.
    r = run({})
    assert_failure(r)


def test_output_is_single_json_object(run):
    r = run({"a": {"type": "string", "default": "1"}})
    assert r.returncode == 0, r.stderr
    assert isinstance(json.loads(r.stdout), dict)
