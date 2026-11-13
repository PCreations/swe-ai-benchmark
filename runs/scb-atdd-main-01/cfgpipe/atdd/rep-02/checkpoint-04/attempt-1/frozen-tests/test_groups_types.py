"""Acceptance tests for the groups and custom types checkpoint."""

import json
import subprocess
import sys

import pytest

from conftest import PROGRAM, Result, _base_env, assert_failure
from test_primary_store import FakeStore

P = "CFGPIPE_AT_"


@pytest.fixture
def store():
    s = FakeStore()
    yield s
    s.close()


@pytest.fixture
def cli(tmp_path):
    def _run(schema=None, flags=(), args=(), env=None, raw_schema=None):
        schema_path = tmp_path / "schema.json"
        if raw_schema is not None:
            schema_path.write_text(raw_schema)
        else:
            schema_path.write_text(json.dumps(schema))
        cmd = [sys.executable, str(PROGRAM), *flags, str(schema_path), *args]
        proc = subprocess.run(
            cmd,
            cwd=str(tmp_path),
            env=_base_env(env),
            capture_output=True,
            text=True,
            timeout=30,
        )
        return Result(proc)

    return _run


def _assert_leaves_are_strings(obj):
    assert isinstance(obj, dict)
    for v in obj.values():
        if isinstance(v, dict):
            _assert_leaves_are_strings(v)
        else:
            assert isinstance(v, str), f"leaf {v!r} is not a string"


def ok(res):
    assert res.returncode == 0, f"rc={res.returncode} stderr={res.stderr!r}"
    data = res.json()
    _assert_leaves_are_strings(data)
    return data


# ---------------------------------------------------------------- spec examples

def test_example_nested_groups(cli):
    schema = {
        "server": {
            "host": {"type": "string", "default": "localhost", "env": P + "SERVER_HOST"},
            "port": {"type": "integer", "default": "8080"},
        },
        "db": {
            "connection": {
                "host": {"type": "string", "env": P + "DB_HOST"},
                "port": {"type": "integer", "default": "5432"},
            }
        },
    }
    data = ok(cli(schema, env={P + "DB_HOST": "proddb.internal"}))
    assert data == {
        "server": {"host": "localhost", "port": "8080"},
        "db": {"connection": {"host": "proddb.internal", "port": "5432"}},
    }


def test_example_custom_type_validation_failure(cli):
    schema = {"server": {"listen_port": {"type": "port", "env": P + "LISTEN_PORT"}}}
    res = cli(schema, env={P + "LISTEN_PORT": "99999"})
    assert_failure(res)
    assert "server.listen_port" in res.stderr
    assert "env" in res.stderr


def test_example_group_carries_source_annotation(cli):
    schema = {"cache": {"env": P + "CACHE_CONFIG", "ttl": {"type": "integer", "default": "300"}}}
    res = cli(schema, env={P + "CACHE_CONFIG": "x"})
    assert_failure(res)
    assert "cache" in res.stderr
    assert "env" in res.stderr


def test_example_duplicate_primary_store_across_groups(cli, store):
    schema = {
        "frontend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
        "backend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
    }
    store.data["service/timeout"] = "5"
    res = cli(schema, flags=["--primary-store", store.url])
    assert_failure(res)
    assert "frontend.timeout" in res.stderr
    assert "backend.timeout" in res.stderr
    assert "service/timeout" in res.stderr
    assert store.keys_requested() == []


def test_example_unrecognized_type_in_nested_group(cli):
    schema = {"metrics": {"endpoint": {"type": "url", "default": "http://localhost:9090"}}}
    res = cli(schema)
    assert_failure(res)
    assert "metrics.endpoint" in res.stderr
    assert "url" in res.stderr


# ---------------------------------------------------------------- nesting & output

def test_mixed_top_level_params_and_groups(cli):
    schema = {
        "name": {"type": "string", "default": "app"},
        "log": {"level": {"type": "string", "default": "info"}},
    }
    assert ok(cli(schema)) == {"name": "app", "log": {"level": "info"}}


def test_deep_nesting(cli):
    schema = {"a": {"b": {"c": {"d": {"e": {"type": "boolean", "default": "yes"}}}}}}
    assert ok(cli(schema)) == {"a": {"b": {"c": {"d": {"e": "true"}}}}}


def test_same_leaf_name_in_different_groups(cli):
    schema = {
        "x": {"port": {"type": "integer", "default": "1"}},
        "y": {"port": {"type": "integer", "default": "2"}},
        "port": {"type": "integer", "default": "3"},
    }
    assert ok(cli(schema)) == {"x": {"port": "1"}, "y": {"port": "2"}, "port": "3"}


def test_nested_all_sources(cli, tmp_path, store):
    f = tmp_path / "val.txt"
    f.write_text("  fromfile \n")
    store.data["g/ps"] = "fromstore"
    schema = {
        "g": {
            "d": {"type": "string", "default": "dflt"},
            "e": {"type": "string", "default": "dflt", "env": P + "E"},
            "f": {"type": "string", "default": "dflt", "env": P + "F", "file": str(f)},
            "ps": {"type": "string", "default": "dflt", "primary-store": "g/ps"},
            "inner": {"a": {"type": "string", "default": "dflt", "arg": "inner-a"}},
        }
    }
    res = cli(
        schema,
        flags=["--primary-store", store.url],
        args=["--inner-a=fromarg"],
        env={P + "E": "fromenv", P + "F": "fromenv"},
    )
    assert ok(res) == {
        "g": {
            "d": "dflt",
            "e": "fromenv",
            "f": "fromfile",
            "ps": "fromstore",
            "inner": {"a": "fromarg"},
        }
    }


def test_nested_typed_values_normalized(cli):
    schema = {
        "t": {
            "i": {"type": "integer", "default": "007"},
            "f": {"type": "float", "default": "1.50"},
            "b": {"type": "boolean", "default": "OFF"},
        }
    }
    data = ok(cli(schema))
    assert data["t"]["i"] == "7"
    assert data["t"]["b"] == "false"
    assert float(data["t"]["f"]) == 1.5


def test_group_named_like_annotation_with_object_value(cli):
    # An annotation key holding an object value is a nested group, not an annotation.
    schema = {"g": {"default": {"type": "string", "default": "x"}}}
    assert ok(cli(schema)) == {"g": {"default": "x"}}


# ---------------------------------------------------------------- error paths

def test_unresolved_nested_reports_full_path(cli):
    schema = {
        "db": {"connection": {"host": {"type": "string", "env": P + "NOPE"}}},
        "ok": {"type": "string", "default": "v"},
    }
    res = cli(schema)
    assert_failure(res)
    assert "db.connection.host" in res.stderr


def test_unresolved_multiple_nested_all_named(cli):
    schema = {
        "a": {"x": {"type": "string"}},
        "b": {"c": {"y": {"type": "integer"}}},
    }
    res = cli(schema)
    assert_failure(res)
    assert "a.x" in res.stderr
    assert "b.c.y" in res.stderr


def test_parse_failure_nested_reports_full_path_and_source(cli):
    schema = {"svc": {"limits": {"max": {"type": "integer", "default": "1", "arg": "max"}}}}
    res = cli(schema, args=["--max=lots"])
    assert_failure(res)
    assert "svc.limits.max" in res.stderr
    assert "arg" in res.stderr


def test_missing_store_config_nested_reports_full_path(cli):
    schema = {"app": {"timeout": {"type": "float", "primary-store": "app/timeout"}}}
    res = cli(schema)
    assert_failure(res)
    assert "app.timeout" in res.stderr


def test_duplicate_primary_store_different_depths(cli, store):
    schema = {
        "k": {"type": "string", "primary-store": "dup/key"},
        "deep": {"er": {"k": {"type": "string", "primary-store": "dup/key"}}},
    }
    res = cli(schema, flags=["--primary-store", store.url])
    assert_failure(res)
    assert "deep.er.k" in res.stderr
    assert "dup/key" in res.stderr
    assert store.keys_requested() == []


def test_distinct_primary_store_keys_across_groups_ok(cli, store):
    store.data["a/t"] = "1"
    store.data["b/t"] = "2"
    schema = {
        "a": {"t": {"type": "integer", "primary-store": "a/t"}},
        "b": {"t": {"type": "integer", "primary-store": "b/t"}},
    }
    res = cli(schema, flags=["--primary-store", store.url])
    assert ok(res) == {"a": {"t": "1"}, "b": {"t": "2"}}


# ---------------------------------------------------------------- schema validation

@pytest.mark.parametrize("raw", ["[]", '["a"]', "42", '"str"', "null", "true", "{}"])
def test_root_must_be_non_empty_object(cli, raw):
    assert_failure(cli(raw_schema=raw))


@pytest.mark.parametrize("field", ["default", "env", "file", "arg", "primary-store"])
def test_group_with_non_object_annotation_fails(cli, field):
    schema = {"grp": {field: "something", "p": {"type": "string", "default": "v"}}}
    res = cli(schema)
    assert_failure(res)
    assert "grp" in res.stderr


def test_nested_group_with_annotation_reports_full_path(cli):
    schema = {"outer": {"inner": {"default": "5", "p": {"type": "integer", "default": "1"}}}}
    res = cli(schema)
    assert_failure(res)
    assert "outer.inner" in res.stderr
    assert "default" in res.stderr


def test_group_entry_not_object_fails(cli):
    schema = {"grp": {"p": {"type": "string", "default": "v"}, "q": 5}}
    res = cli(schema)
    assert_failure(res)
    assert "grp" in res.stderr


@pytest.mark.parametrize("value", [5, "str", None, True, ["a"]])
def test_nested_entry_non_object_values_fail(cli, value):
    schema = {"g": {"h": {"p": {"type": "string", "default": "v"}, "bad": value}}}
    assert_failure(cli(schema))


def test_group_with_string_type_and_children_fails(cli):
    schema = {"grp": {"type": "string", "child": {"type": "string", "default": "v"}}}
    assert_failure(cli(schema))


@pytest.mark.parametrize("bad_type", ["url", "Port", "int", "PORT", ""])
def test_unknown_types_fail(cli, bad_type):
    schema = {"g": {"p": {"type": bad_type, "default": "1"}}}
    res = cli(schema)
    assert_failure(res)
    assert "g.p" in res.stderr


def test_unknown_type_halts_before_resolution(cli, store):
    store.data["k"] = "v"
    schema = {
        "a": {"type": "string", "primary-store": "k"},
        "m": {"e": {"type": "url", "default": "x"}},
    }
    res = cli(schema, flags=["--primary-store", store.url])
    assert_failure(res)
    assert "m.e" in res.stderr
    assert store.keys_requested() == []


def test_group_annotation_halts_before_resolution(cli, store):
    store.data["k"] = "v"
    schema = {
        "a": {"type": "string", "primary-store": "k"},
        "cache": {"env": "X", "ttl": {"type": "integer", "default": "300"}},
    }
    res = cli(schema, flags=["--primary-store", store.url])
    assert_failure(res)
    assert "cache" in res.stderr
    assert store.keys_requested() == []


def test_schema_error_takes_precedence_over_parse_error(cli):
    schema = {
        "a": {"type": "integer", "default": "notanint"},
        "m": {"e": {"type": "url", "default": "x"}},
    }
    res = cli(schema)
    assert_failure(res)
    assert "m.e" in res.stderr


# ---------------------------------------------------------------- port type

@pytest.mark.parametrize(
    "raw, expected",
    [("0", "0"), ("1", "1"), ("80", "80"), ("8080", "8080"), ("65535", "65535"),
     ("080", "80"), ("00000", "0"), ("0443", "443")],
)
def test_port_valid(cli, raw, expected):
    schema = {"s": {"p": {"type": "port", "default": raw}}}
    assert ok(cli(schema)) == {"s": {"p": expected}}


@pytest.mark.parametrize("raw", ["65536", "99999", "-1", "abc", "80.0", "0x50", "1e3", "8o8", "100000000000"])
def test_port_invalid(cli, raw):
    schema = {"s": {"p": {"type": "port", "default": raw}}}
    res = cli(schema)
    assert_failure(res)
    assert "s.p" in res.stderr
    assert "default" in res.stderr


def test_port_top_level(cli):
    assert ok(cli({"p": {"type": "port", "default": "22"}})) == {"p": "22"}


def test_port_priority_env_overrides_default(cli):
    schema = {"p": {"type": "port", "default": "80", "env": P + "PORT"}}
    assert ok(cli(schema, env={P + "PORT": "8443"})) == {"p": "8443"}


def test_port_from_arg(cli):
    schema = {"net": {"p": {"type": "port", "default": "80", "arg": "port"}}}
    assert ok(cli(schema, args=["--port=9000"])) == {"net": {"p": "9000"}}


def test_port_from_file(cli, tmp_path):
    f = tmp_path / "port.txt"
    f.write_text("3306\n")
    schema = {"db": {"p": {"type": "port", "file": str(f)}}}
    assert ok(cli(schema)) == {"db": {"p": "3306"}}


def test_port_from_primary_store(cli, store):
    store.data["svc/port"] = "6379"
    schema = {"cache": {"p": {"type": "port", "default": "1", "primary-store": "svc/port"}}}
    res = cli(schema, flags=["--primary-store", store.url])
    assert ok(res) == {"cache": {"p": "6379"}}


def test_port_invalid_higher_priority_fails_despite_valid_default(cli):
    schema = {"server": {"lp": {"type": "port", "default": "80", "arg": "lp"}}}
    res = cli(schema, args=["--lp=70000"])
    assert_failure(res)
    assert "server.lp" in res.stderr
    assert "arg" in res.stderr


def test_port_absent_higher_source_falls_back(cli):
    schema = {"p": {"type": "port", "default": "81", "env": P + "UNSET_PORT"}}
    assert ok(cli(schema)) == {"p": "81"}


def test_port_unresolved(cli):
    schema = {"svc": {"p": {"type": "port", "env": P + "UNSET_PORT"}}}
    res = cli(schema)
    assert_failure(res)
    assert "svc.p" in res.stderr
