import json

import pytest

from conftest import assert_failure


# ---------------------------------------------------------------- examples


def test_example_defaults_and_env_override(run):
    schema = {
        "host": {"type": "string", "default": "localhost", "env": "CFGT_APP_HOST"},
        "port": {"type": "integer", "default": "3000", "env": "CFGT_APP_PORT"},
        "verbose": {"type": "boolean", "default": "false"},
    }
    res = run(schema, env={"CFGT_APP_PORT": "9090"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"host": "localhost", "port": 9090, "verbose": False}


def test_example_highest_priority_source_wins(run, tmp_path):
    f = tmp_path / "threshold.txt"
    f.write_text("0.9\n")
    schema = {
        "threshold": {
            "type": "float",
            "default": "0.5",
            "env": "CFGT_THRESHOLD",
            "file": str(f),
            "arg": "threshold",
        }
    }
    res = run(schema, "-threshold=1.25", env={"CFGT_THRESHOLD": "0.75"})
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert list(out) == ["threshold"]
    # Changed in the extended-types checkpoint: floats are JSON numbers.
    assert isinstance(out["threshold"], float)
    assert out["threshold"] == 1.25
    assert "1.250000" in res.stdout


def test_example_unresolved_parameters_all_named(run):
    schema = {
        "db_host": {"type": "string", "env": "CFGT_DB_HOST"},
        "db_port": {"type": "integer", "env": "CFGT_DB_PORT"},
        "db_name": {"type": "string", "env": "CFGT_DB_NAME"},
    }
    res = run(schema)
    assert_failure(res)
    for name in ("db_host", "db_port", "db_name"):
        assert name in res.stderr


def test_example_parse_failure_halts(run):
    schema = {
        "port": {"type": "integer", "env": "CFGT_APP_PORT"},
        "debug": {"type": "boolean", "default": "false"},
    }
    res = run(schema, env={"CFGT_APP_PORT": "abc"})
    assert_failure(res)
    assert "port" in res.stderr
    assert "env" in res.stderr


# ---------------------------------------------------------------- priority


def test_file_overrides_env_and_default(run, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"v": {"type": "string", "default": "d", "env": "CFGT_V", "file": str(f)}}
    res = run(schema, env={"CFGT_V": "from-env"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "from-file"}


def test_arg_overrides_file(run, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"v": {"type": "string", "file": str(f), "arg": "v"}}
    res = run(schema, "--v=from-arg")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "from-arg"}


def test_env_used_when_no_higher_source(run, tmp_path):
    schema = {
        "v": {
            "type": "string",
            "default": "d",
            "env": "CFGT_V",
            "file": str(tmp_path / "missing.txt"),
            "arg": "v",
        }
    }
    res = run(schema, env={"CFGT_V": "from-env"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "from-env"}


def test_default_only(run):
    res = run({"name": {"type": "string", "default": "hello world"}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"name": "hello world"}


def test_parameters_resolved_independently(run):
    schema = {
        "a": {"type": "string", "default": "da", "env": "CFGT_A"},
        "b": {"type": "string", "default": "db", "env": "CFGT_B"},
    }
    res = run(schema, env={"CFGT_B": "eb"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"a": "da", "b": "eb"}


def test_empty_schema_object_is_rejected(run):
    # Changed in the groups checkpoint: the schema root must be non-empty.
    res = run({})
    assert_failure(res)


# ---------------------------------------------------------------- file source


def test_file_content_is_trimmed(run, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("  \n  value with inner space \t\n\n")
    res = run({"v": {"type": "string", "file": str(f)}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "value with inner space"}


def test_whitespace_only_file_is_absent(run, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("   \n\t\n")
    res = run({"v": {"type": "string", "default": "d", "file": str(f)}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "d"}


def test_empty_file_is_absent(run, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("")
    res = run({"v": {"type": "string", "default": "d", "file": str(f)}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "d"}


def test_missing_file_is_absent(run, tmp_path):
    schema = {"v": {"type": "string", "default": "d", "file": str(tmp_path / "nope.txt")}}
    res = run(schema)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "d"}


def test_directory_file_path_is_absent(run, tmp_path):
    d = tmp_path / "adir"
    d.mkdir()
    res = run({"v": {"type": "string", "default": "d", "file": str(d)}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "d"}


def test_file_integer_trimmed(run, tmp_path):
    f = tmp_path / "port.conf"
    f.write_text("8080\n")
    res = run({"port": {"type": "integer", "file": str(f)}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": 8080}


def test_file_only_missing_is_unresolved(run, tmp_path):
    res = run({"file_only_param": {"type": "string", "file": str(tmp_path / "nope.txt")}})
    assert_failure(res)
    assert "file_only_param" in res.stderr


# ---------------------------------------------------------------- env source


def test_unset_env_is_absent(run):
    res = run({"v": {"type": "string", "default": "d", "env": "CFGT_UNSET"}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "d"}


def test_env_string_preserved_as_is(run):
    res = run({"v": {"type": "string", "env": "CFGT_V"}}, env={"CFGT_V": "a b=c"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "a b=c"}


# ---------------------------------------------------------------- arg matching


def test_arg_double_dash(run):
    res = run({"port": {"type": "integer", "arg": "port"}}, "--port=8080")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": 8080}


def test_arg_single_dash(run):
    res = run({"port": {"type": "integer", "arg": "port"}}, "-port=8081")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": 8081}


def test_arg_last_wins(run):
    res = run(
        {"port": {"type": "integer", "arg": "port"}},
        "--port=1",
        "-port=2",
        "--port=3",
    )
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": 3}


def test_arg_last_wins_mixed_order(run):
    res = run({"port": {"type": "integer", "arg": "port"}}, "--port=1", "-port=2")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": 2}


def test_arg_value_may_contain_equals(run):
    res = run({"q": {"type": "string", "arg": "q"}}, "--q=a=b")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"q": "a=b"}


def test_arg_name_differs_from_param_name(run):
    res = run({"listen_port": {"type": "integer", "arg": "lport"}}, "--lport=99")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"listen_port": 99}


def test_unrelated_args_ignored(run):
    schema = {"port": {"type": "integer", "default": "5", "arg": "port"}}
    res = run(schema, "--other=1", "-portx=7", "--por=8")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": 5}


def test_schema_path_does_not_participate_in_matching(run, tmp_path):
    # The schema-file path itself looks like an arg candidate; it must not match.
    schema_path = tmp_path / "--name=fromschema"
    schema_path.write_text(json.dumps({"name": {"type": "string", "default": "d", "arg": "name"}}))
    res = run(None, schema_path=schema_path)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"name": "d"}


# ---------------------------------------------------------------- types


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("42", 42),
        ("0", 0),
        ("-17", -17),
        ("12345678901234567890", 12345678901234567890),
    ],
)
def test_integer_valid(run, raw, expected):
    res = run({"n": {"type": "integer", "env": "CFGT_N"}}, env={"CFGT_N": raw})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": expected}


def test_integer_large_no_scientific_notation(run):
    res = run({"n": {"type": "integer", "default": "100000000000000000000000"}})
    assert res.returncode == 0, res.stderr
    out = res.json()["n"]
    assert out == 100000000000000000000000
    assert "100000000000000000000000" in res.stdout
    assert "e" not in res.stdout.lower()


@pytest.mark.parametrize("raw", ["abc", "3.5", "1e3", "12abc", "0x10"])
def test_integer_invalid(run, raw):
    res = run({"worker_count": {"type": "integer", "arg": "n"}}, f"--n={raw}")
    assert_failure(res)
    assert "worker_count" in res.stderr
    assert "arg" in res.stderr


@pytest.mark.parametrize(
    "raw,value,text",
    [("0.75", 0.75, "0.750000"), ("1.25", 1.25, "1.250000"), ("-2.5", -2.5, "-2.500000"),
     ("3", 3.0, "3.000000"), ("0.0", 0.0, "0.000000")],
)
def test_float_valid(run, raw, value, text):
    res = run({"f": {"type": "float", "env": "CFGT_F"}}, env={"CFGT_F": raw})
    assert res.returncode == 0, res.stderr
    out = res.json()["f"]
    assert isinstance(out, float)
    assert out == value
    assert text in res.stdout


@pytest.mark.parametrize("raw", ["abc", "1.2.3", "1,5"])
def test_float_invalid(run, raw):
    res = run({"ratio": {"type": "float", "env": "CFGT_F"}}, env={"CFGT_F": raw})
    assert_failure(res)
    assert "ratio" in res.stderr
    assert "env" in res.stderr


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("true", True),
        ("false", False),
        ("TRUE", True),
        ("False", False),
        ("1", True),
        ("0", False),
    ],
)
def test_boolean_valid(run, raw, expected):
    res = run({"b": {"type": "boolean", "env": "CFGT_B"}}, env={"CFGT_B": raw})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"b": expected}


@pytest.mark.parametrize("raw", ["maybe", "2", "tru"])
def test_boolean_invalid(run, raw):
    res = run({"flag": {"type": "boolean", "default": raw}})
    assert_failure(res)
    assert "flag" in res.stderr
    assert "default" in res.stderr


def test_all_output_values_are_type_native(run):
    schema = {
        "s": {"type": "string", "default": "x"},
        "i": {"type": "integer", "default": "7"},
        "f": {"type": "float", "default": "1.5"},
        "b": {"type": "boolean", "default": "true"},
    }
    res = run(schema)
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert set(out) == {"s", "i", "f", "b"}
    # Changed in the extended-types checkpoint: type-native JSON leaves.
    assert out == {"s": "x", "i": 7, "f": 1.5, "b": True}
    assert isinstance(out["i"], int) and isinstance(out["f"], float)


# ---------------------------------------------------------------- parse failure semantics


def test_parse_failure_does_not_fall_back_to_lower_source(run):
    # env provides an invalid value; the valid default must not be used.
    schema = {"port": {"type": "integer", "default": "3000", "env": "CFGT_PORT"}}
    res = run(schema, env={"CFGT_PORT": "notanumber"})
    assert_failure(res)
    assert "port" in res.stderr
    assert "env" in res.stderr


def test_parse_failure_from_file_names_source(run, tmp_path):
    f = tmp_path / "p.conf"
    f.write_text("xyz\n")
    res = run({"port": {"type": "integer", "file": str(f)}})
    assert_failure(res)
    assert "port" in res.stderr
    assert "file" in res.stderr


def test_parse_failure_reported_instead_of_unresolved(run):
    # 'first' fails to parse; resolution halts so 'second' (unresolvable)
    # is never reached and must not be reported as unresolved.
    schema = {
        "first": {"type": "integer", "default": "bad"},
        "second_unresolvable": {"type": "string", "env": "CFGT_NOPE"},
    }
    res = run(schema)
    assert_failure(res)
    assert "first" in res.stderr
    assert "second_unresolvable" not in res.stderr


def test_unresolved_mixed_with_resolved(run):
    schema = {
        "ok": {"type": "string", "default": "x"},
        "missing_one": {"type": "string", "env": "CFGT_M1"},
        "missing_two": {"type": "integer", "arg": "m2"},
    }
    res = run(schema)
    assert_failure(res)
    assert "missing_one" in res.stderr
    assert "missing_two" in res.stderr


def test_parameter_with_no_sources_is_unresolved(run):
    res = run({"lonely": {"type": "string"}})
    assert_failure(res)
    assert "lonely" in res.stderr


# ---------------------------------------------------------------- schema errors


def test_missing_schema_file(run, tmp_path):
    res = run(None, schema_path=tmp_path / "does-not-exist.json")
    assert_failure(res)


def test_invalid_json_schema(run):
    res = run(None, raw_schema='{"a": {"type": "string", "default": "x"')
    assert_failure(res)


def test_root_not_object(run):
    res = run(None, raw_schema='[{"type": "string"}]')
    assert_failure(res)


@pytest.mark.parametrize("field", ["default", "env", "file", "arg"])
def test_non_string_source_field_fails(run, field):
    value = 3000 if field == "default" else 123
    schema = {"p": {"type": "string", field: value}}
    res = run(schema)
    assert_failure(res)


def test_non_string_source_field_halts_before_resolution(run):
    # Even though 'good' is resolvable and the bad one is later, nothing is output.
    schema = {
        "good": {"type": "string", "default": "x"},
        "bad": {"type": "boolean", "default": True},
    }
    res = run(schema)
    assert_failure(res)


def test_missing_type_field_fails(run):
    res = run({"p": {"default": "x"}})
    assert_failure(res)


def test_parameter_declaration_not_object_fails(run):
    res = run({"p": "string"})
    assert_failure(res)


def test_no_arguments_fails(tmp_path):
    import subprocess
    import sys

    from conftest import PROGRAM

    proc = subprocess.run(
        [sys.executable, str(PROGRAM)],
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
        stdin=subprocess.DEVNULL,
        timeout=30,
    )
    assert proc.returncode != 0
    assert proc.stdout.strip() == ""
