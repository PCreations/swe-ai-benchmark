"""Acceptance tests for cfgpipe core resolution (checkpoint 1).

Precedence note: the spec examples (8.1: env overrides default; 8.2: the CLI
arg is the "highest-priority source") establish that the effective precedence
is arg > file > env > default.
"""
import json

import pytest

P = "CFGPIPE_T_"  # env var prefix; conftest strips these from inherited env


def assert_failure(res):
    assert res.returncode != 0, res.stdout
    assert res.stdout.strip() == "", f"stdout must be empty on failure: {res.stdout!r}"
    assert res.stderr.strip() != ""


# ---------------------------------------------------------------- examples


def test_example_defaults_and_env_override(run):
    schema = {
        "host": {"type": "string", "default": "localhost", "env": P + "APP_HOST"},
        "port": {"type": "integer", "default": "3000", "env": P + "APP_PORT"},
        "verbose": {"type": "boolean", "default": "false"},
    }
    res = run(schema, env={P + "APP_PORT": "9090"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"host": "localhost", "port": "9090", "verbose": "false"}


def test_example_highest_priority_source_wins(run, tmp_path):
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
    res = run(schema, "-threshold=1.25", env={P + "THRESHOLD": "0.75"})
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert set(out) == {"threshold"}
    assert isinstance(out["threshold"], str)
    assert float(out["threshold"]) == 1.25


def test_example_unresolved_parameters_all_named(run):
    schema = {
        "db_host": {"type": "string", "env": P + "DB_HOST"},
        "db_port": {"type": "integer", "env": P + "DB_PORT"},
        "db_name": {"type": "string", "env": P + "DB_NAME"},
    }
    res = run(schema)
    assert_failure(res)
    for name in ("db_host", "db_port", "db_name"):
        assert name in res.stderr


def test_example_parse_failure_halts(run):
    schema = {
        "port": {"type": "integer", "env": P + "APP_PORT"},
        "debug": {"type": "boolean", "default": "false"},
    }
    res = run(schema, env={P + "APP_PORT": "abc"})
    assert_failure(res)
    assert "port" in res.stderr
    assert "env" in res.stderr


# ---------------------------------------------------------------- precedence


def test_file_overrides_env_and_default(run, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "file": str(f)}}
    res = run(schema, env={P + "V": "from-env"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "from-file"}


def test_arg_overrides_file(run, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"v": {"type": "string", "file": str(f), "arg": "v"}}
    res = run(schema, "--v=from-arg")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "from-arg"}


def test_default_only(run):
    res = run({"name": {"type": "string", "default": "hello world"}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"name": "hello world"}


def test_unset_env_falls_back_to_default(run):
    res = run({"v": {"type": "integer", "default": "1", "env": P + "UNSET"}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "1"}


def test_missing_file_counts_as_absent(run, tmp_path):
    schema = {"v": {"type": "integer", "env": P + "V", "file": str(tmp_path / "nope.txt")}}
    res = run(schema, env={P + "V": "5"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "5"}


def test_directory_path_counts_as_absent(run, tmp_path):
    d = tmp_path / "adir"
    d.mkdir()
    schema = {"v": {"type": "integer", "default": "7", "file": str(d)}}
    res = run(schema)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "7"}


def test_whitespace_only_file_counts_as_absent(run, tmp_path):
    f = tmp_path / "blank.txt"
    f.write_text("  \n\t\n")
    schema = {"v": {"type": "integer", "default": "7", "file": str(f)}}
    res = run(schema)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "7"}


def test_file_value_is_trimmed(run, tmp_path):
    f = tmp_path / "port.conf"
    f.write_text("  8080\n")
    res = run({"port": {"type": "integer", "file": str(f)}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": "8080"}


def test_missing_file_only_source_is_unresolved(run, tmp_path):
    res = run({"v": {"type": "string", "file": str(tmp_path / "nope")}})
    assert_failure(res)
    assert "v" in res.stderr


# ---------------------------------------------------------------- CLI args


def test_double_dash_arg(run):
    res = run({"port": {"type": "integer", "arg": "port"}}, "--port=8000")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": "8000"}


def test_single_dash_arg(run):
    res = run({"port": {"type": "integer", "arg": "port"}}, "-port=8001")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": "8001"}


def test_last_arg_wins(run):
    res = run(
        {"port": {"type": "integer", "arg": "port"}},
        "--port=1", "-port=2", "--port=3",
    )
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": "3"}


def test_arg_name_can_differ_from_param_name(run):
    res = run({"listen_port": {"type": "integer", "arg": "lp"}}, "--lp=42")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"listen_port": "42"}


def test_unrelated_args_ignored(run):
    res = run(
        {"port": {"type": "integer", "default": "5", "arg": "port"}},
        "--other=9", "--portx=10",
    )
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": "5"}


def test_arg_value_may_contain_equals(run):
    res = run({"url": {"type": "string", "arg": "url"}}, "--url=a=b")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"url": "a=b"}


def test_schema_path_does_not_participate_in_arg_matching(run, tmp_path):
    # The schema file itself is named like an arg; it must not be matched.
    path = tmp_path / "--name=fromschema"
    path.write_text(json.dumps({"name": {"type": "string", "default": "d", "arg": "name"}}))
    res = run(None, schema_path=path)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"name": "d"}


# ---------------------------------------------------------------- types


@pytest.mark.parametrize("raw,expected", [("42", "42"), ("-17", "-17"), ("0", "0")])
def test_integer_valid(run, raw, expected):
    res = run({"n": {"type": "integer", "default": raw}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": expected}


@pytest.mark.parametrize("raw", ["abc", "3.5", "12abc", "1e3"])
def test_integer_invalid(run, raw):
    res = run({"n": {"type": "integer", "env": P + "N"}}, env={P + "N": raw})
    assert_failure(res)
    assert "n" in res.stderr
    assert "env" in res.stderr


@pytest.mark.parametrize("raw,expected", [("3.14", 3.14), ("-0.5", -0.5), ("2", 2.0)])
def test_float_valid(run, raw, expected):
    res = run({"f": {"type": "float", "default": raw}})
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert isinstance(out["f"], str)
    assert float(out["f"]) == expected


@pytest.mark.parametrize("raw", ["abc", "1.2.3"])
def test_float_invalid(run, raw):
    res = run({"ratio": {"type": "float", "env": P + "F"}}, env={P + "F": raw})
    assert_failure(res)
    assert "ratio" in res.stderr
    assert "env" in res.stderr


@pytest.mark.parametrize(
    "raw,expected",
    [("true", "true"), ("false", "false"), ("TRUE", "true"), ("False", "false"),
     ("1", "true"), ("0", "false")],
)
def test_boolean_valid(run, raw, expected):
    res = run({"b": {"type": "boolean", "default": raw}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"b": expected}


def test_boolean_invalid(run):
    res = run({"flag": {"type": "boolean", "env": P + "B"}}, env={P + "B": "maybe"})
    assert_failure(res)
    assert "flag" in res.stderr
    assert "env" in res.stderr


def test_string_is_verbatim(run):
    res = run({"s": {"type": "string", "env": P + "S"}}, env={P + "S": "  a b  "})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"s": "  a b  "}


def test_parse_failure_from_file_names_source(run, tmp_path):
    f = tmp_path / "n.txt"
    f.write_text("notanumber\n")
    res = run({"count": {"type": "integer", "file": str(f)}})
    assert_failure(res)
    assert "count" in res.stderr
    assert "file" in res.stderr


def test_parse_failure_from_arg_names_source(run):
    res = run({"count": {"type": "integer", "arg": "count"}}, "--count=xyz")
    assert_failure(res)
    assert "count" in res.stderr
    assert "arg" in res.stderr


def test_parse_failure_from_default(run):
    res = run({"count": {"type": "integer", "default": "nope"}})
    assert_failure(res)
    assert "count" in res.stderr
    assert "default" in res.stderr


def test_all_values_are_strings(run):
    schema = {
        "s": {"type": "string", "default": "x"},
        "i": {"type": "integer", "default": "10"},
        "f": {"type": "float", "default": "1.5"},
        "b": {"type": "boolean", "default": "true"},
    }
    res = run(schema)
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert set(out) == {"s", "i", "f", "b"}
    assert all(isinstance(v, str) for v in out.values())
    assert out["s"] == "x" and out["i"] == "10" and out["b"] == "true"
    assert float(out["f"]) == 1.5


# ---------------------------------------------------------------- schema errors


def test_empty_schema_is_schema_error(run):
    # Checkpoint 3: "The schema root must be a non-empty JSON object."
    res = run({})
    assert_failure(res)


def test_missing_schema_file(run, tmp_path):
    res = run(None, schema_path=tmp_path / "does-not-exist.json")
    assert_failure(res)


def test_invalid_json_schema(run):
    res = run(None, raw_schema="{ not json")
    assert_failure(res)


def test_non_object_root(run):
    res = run(None, raw_schema='["a", "b"]')
    assert_failure(res)


def test_missing_type_field(run):
    res = run({"v": {"default": "x"}})
    assert_failure(res)


@pytest.mark.parametrize("field,value", [
    ("default", 3000), ("env", 1), ("file", True), ("arg", None), ("default", ["x"]),
])
def test_non_string_source_field_fails(run, field, value):
    res = run({"v": {"type": "string", field: value}})
    assert_failure(res)


def test_non_string_source_field_halts_before_resolution(run):
    # Another parameter would be unresolved; validation error must still fail.
    schema = {
        "ok": {"type": "string", "default": "x"},
        "bad": {"type": "integer", "default": 5},
    }
    res = run(schema)
    assert_failure(res)
