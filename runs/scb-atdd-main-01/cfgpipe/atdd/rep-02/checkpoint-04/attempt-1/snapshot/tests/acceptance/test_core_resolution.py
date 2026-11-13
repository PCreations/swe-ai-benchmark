import pytest

from conftest import assert_failure, assert_success

P = "CFGPIPE_AT_"


# ---------------------------------------------------------------- examples

def test_example_defaults_and_env_override(run):
    schema = {
        "host": {"type": "string", "default": "localhost", "env": P + "APP_HOST"},
        "port": {"type": "integer", "default": "3000", "env": P + "APP_PORT"},
        "verbose": {"type": "boolean", "default": "false"},
    }
    data = assert_success(run(schema, env={P + "APP_PORT": "9090"}))
    assert data == {"host": "localhost", "port": "9090", "verbose": "false"}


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
    data = assert_success(
        run(schema, args=["-threshold=1.25"], env={P + "THRESHOLD": "0.75"})
    )
    assert set(data) == {"threshold"}
    assert float(data["threshold"]) == 1.25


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


# ---------------------------------------------------------------- priority

def test_file_overrides_env_and_default(run, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file\n")
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "file": str(f)}}
    data = assert_success(run(schema, env={P + "V": "from-env"}))
    assert data == {"v": "from-file"}


def test_env_overrides_default(run):
    schema = {"v": {"type": "string", "default": "d", "env": P + "V"}}
    assert assert_success(run(schema, env={P + "V": "e"})) == {"v": "e"}


def test_arg_overrides_everything(run, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {
        "v": {"type": "string", "default": "d", "env": P + "V", "file": str(f), "arg": "v"}
    }
    data = assert_success(run(schema, args=["--v=from-arg"], env={P + "V": "e"}))
    assert data == {"v": "from-arg"}


def test_default_only(run):
    assert assert_success(run({"v": {"type": "string", "default": "abc"}})) == {"v": "abc"}


def test_unset_env_falls_back_to_default(run):
    schema = {"v": {"type": "string", "default": "d", "env": P + "UNSET_VAR"}}
    assert assert_success(run(schema)) == {"v": "d"}


def test_missing_file_is_absent(run, tmp_path):
    schema = {"v": {"type": "string", "default": "d", "file": str(tmp_path / "nope.txt")}}
    assert assert_success(run(schema)) == {"v": "d"}


def test_directory_file_is_absent(run, tmp_path):
    d = tmp_path / "adir"
    d.mkdir()
    schema = {"v": {"type": "string", "default": "d", "file": str(d)}}
    assert assert_success(run(schema)) == {"v": "d"}


def test_whitespace_only_file_is_absent(run, tmp_path):
    f = tmp_path / "blank.txt"
    f.write_text("  \n\t\n")
    schema = {"v": {"type": "string", "default": "d", "file": str(f)}}
    assert assert_success(run(schema)) == {"v": "d"}


def test_file_content_is_trimmed(run, tmp_path):
    f = tmp_path / "port.conf"
    f.write_text("  8080  \n")
    schema = {"port": {"type": "integer", "file": str(f)}}
    assert assert_success(run(schema)) == {"port": "8080"}


def test_file_only_string(run, tmp_path):
    f = tmp_path / "name.txt"
    f.write_text("hello\n")
    assert assert_success(run({"n": {"type": "string", "file": str(f)}})) == {"n": "hello"}


def test_file_whitespace_only_unresolved_without_other_source(run, tmp_path):
    f = tmp_path / "blank.txt"
    f.write_text("\n\n")
    res = run({"lonely": {"type": "string", "file": str(f)}})
    assert_failure(res)
    assert "lonely" in res.stderr


def test_multiple_params_resolved_independently(run, tmp_path):
    f = tmp_path / "b.txt"
    f.write_text("bee")
    schema = {
        "a": {"type": "string", "default": "aa"},
        "b": {"type": "string", "file": str(f)},
        "c": {"type": "string", "env": P + "C"},
        "d": {"type": "string", "arg": "d"},
    }
    data = assert_success(run(schema, args=["--d=dee"], env={P + "C": "see"}))
    assert data == {"a": "aa", "b": "bee", "c": "see", "d": "dee"}


def test_empty_schema_object(run):
    # Changed in the groups checkpoint: the schema root must be non-empty.
    assert_failure(run({}))


# ---------------------------------------------------------------- arg matching

def test_arg_double_dash(run):
    schema = {"port": {"type": "integer", "arg": "port"}}
    assert assert_success(run(schema, args=["--port=8080"])) == {"port": "8080"}


def test_arg_single_dash(run):
    schema = {"port": {"type": "integer", "arg": "port"}}
    assert assert_success(run(schema, args=["-port=8081"])) == {"port": "8081"}


def test_arg_last_wins(run):
    schema = {"port": {"type": "integer", "arg": "port"}}
    res = run(schema, args=["--port=1", "-port=2", "--port=3"])
    assert assert_success(res) == {"port": "3"}


def test_arg_last_wins_mixed_order(run):
    schema = {"port": {"type": "integer", "arg": "port"}}
    res = run(schema, args=["--port=3", "--port=1"])
    assert assert_success(res) == {"port": "1"}


def test_arg_unrelated_args_ignored(run):
    schema = {"name": {"type": "string", "arg": "name", "default": "d"}}
    res = run(schema, args=["--other=x", "-nam=y", "--names=z"])
    assert assert_success(res) == {"name": "d"}


def test_arg_value_with_equals(run):
    schema = {"url": {"type": "string", "arg": "url"}}
    res = run(schema, args=["--url=a=b"])
    assert assert_success(res) == {"url": "a=b"}


def test_arg_name_differs_from_param_name(run):
    schema = {"listen_port": {"type": "integer", "arg": "lp"}}
    res = run(schema, args=["--lp=99", "--listen_port=1"])
    assert assert_success(res) == {"listen_port": "99"}


def test_schema_path_not_used_as_arg(run, tmp_path):
    # Only args after the schema path participate; schema path itself never matches.
    schema = {"x": {"type": "string", "arg": "x", "default": "dflt"}}
    assert assert_success(run(schema)) == {"x": "dflt"}


# ---------------------------------------------------------------- types

@pytest.mark.parametrize("raw,expected", [("42", "42"), ("-7", "-7"), ("0", "0"), ("1000000", "1000000")])
def test_integer_valid(run, raw, expected):
    assert assert_success(run({"i": {"type": "integer", "default": raw}})) == {"i": expected}


def test_integer_large_no_scientific(run):
    res = run({"i": {"type": "integer", "default": "123456789012"}})
    assert assert_success(res) == {"i": "123456789012"}


@pytest.mark.parametrize("raw", ["abc", "1.5", "12abc", "1e3", "0x10"])
def test_integer_invalid(run, raw):
    res = run({"num": {"type": "integer", "default": raw}})
    assert_failure(res)
    assert "num" in res.stderr
    assert "default" in res.stderr


@pytest.mark.parametrize("raw,expected", [("1.25", 1.25), ("0.5", 0.5), ("-3.75", -3.75), ("2", 2.0), ("10.0", 10.0)])
def test_float_valid(run, raw, expected):
    data = assert_success(run({"f": {"type": "float", "default": raw}}))
    assert float(data["f"]) == expected


@pytest.mark.parametrize("raw", ["abc", "1.2.3", "one"])
def test_float_invalid(run, raw):
    res = run({"ratio": {"type": "float", "default": raw}})
    assert_failure(res)
    assert "ratio" in res.stderr


@pytest.mark.parametrize(
    "raw,expected",
    [("true", "true"), ("false", "false"), ("TRUE", "true"), ("False", "false"),
     ("True", "true"), ("FALSE", "false"), ("1", "true"), ("0", "false")],
)
def test_boolean_valid(run, raw, expected):
    assert assert_success(run({"b": {"type": "boolean", "default": raw}})) == {"b": expected}


@pytest.mark.parametrize("raw", ["maybe", "2", "truthy"])
def test_boolean_invalid(run, raw):
    res = run({"flag": {"type": "boolean", "default": raw}})
    assert_failure(res)
    assert "flag" in res.stderr


def test_string_as_is(run):
    res = run({"s": {"type": "string", "default": "Hello, World! 123"}})
    assert assert_success(res) == {"s": "Hello, World! 123"}


def test_string_from_env_preserved(run):
    res = run({"s": {"type": "string", "env": P + "S"}}, env={P + "S": "a b=c"})
    assert assert_success(res) == {"s": "a b=c"}


def test_boolean_from_env(run):
    res = run({"b": {"type": "boolean", "env": P + "B"}}, env={P + "B": "TRUE"})
    assert assert_success(res) == {"b": "true"}


# ---------------------------------------------------------------- parse failures

def test_parse_failure_in_arg_reports_source(run):
    schema = {"port": {"type": "integer", "default": "3000", "arg": "port"}}
    res = run(schema, args=["--port=notanint"])
    assert_failure(res)
    assert "port" in res.stderr
    assert "arg" in res.stderr


def test_parse_failure_in_file_reports_source(run, tmp_path):
    f = tmp_path / "bad.txt"
    f.write_text("xyz\n")
    schema = {"count": {"type": "integer", "default": "1", "file": str(f)}}
    res = run(schema)
    assert_failure(res)
    assert "count" in res.stderr
    assert "file" in res.stderr


def test_parse_failure_in_env_with_valid_default_fails(run):
    schema = {"port": {"type": "integer", "default": "3000", "env": P + "PORT"}}
    res = run(schema, env={P + "PORT": "abc"})
    assert_failure(res)
    assert "port" in res.stderr
    assert "env" in res.stderr


def test_parse_failure_halts_before_unresolved_report(run):
    # Parse failure halts immediately; later unresolved params are not reported
    # as the cause (but in any case nothing goes to stdout and rc != 0).
    schema = {
        "bad": {"type": "boolean", "default": "nope"},
        "missing_one": {"type": "string", "env": P + "MISSING"},
    }
    res = run(schema)
    assert_failure(res)
    assert "bad" in res.stderr


def test_unresolved_single(run):
    schema = {"ok": {"type": "string", "default": "x"}, "gone": {"type": "string"}}
    res = run(schema)
    assert_failure(res)
    assert "gone" in res.stderr


# ---------------------------------------------------------------- schema errors

def test_missing_schema_file(run, tmp_path):
    res = run(schema_path=tmp_path / "does_not_exist.json")
    assert_failure(res)


def test_invalid_json_schema(run):
    res = run(raw_schema="{ not json ")
    assert_failure(res)


def test_schema_root_not_object(run):
    res = run(raw_schema='["a", "b"]')
    assert_failure(res)


def test_no_schema_argument(run_raw):
    res = run_raw([])
    assert_failure(res)


@pytest.mark.parametrize("field", ["default", "env", "file", "arg"])
def test_non_string_source_field_fails(run, field):
    schema = {"v": {"type": "string", "default": "d", field: 5}}
    res = run(schema)
    assert_failure(res)


def test_non_string_source_field_halts_before_resolution(run):
    # Even if another parameter would fail resolution, schema validation fails
    # first and no output is produced.
    schema = {
        "a": {"type": "string", "default": "ok"},
        "b": {"type": "string", "env": True},
    }
    res = run(schema)
    assert_failure(res)


def test_missing_type_fails(run):
    res = run({"v": {"default": "x"}})
    assert_failure(res)


def test_parameter_declaration_not_object_fails(run):
    res = run(raw_schema='{"v": "string"}')
    assert_failure(res)
