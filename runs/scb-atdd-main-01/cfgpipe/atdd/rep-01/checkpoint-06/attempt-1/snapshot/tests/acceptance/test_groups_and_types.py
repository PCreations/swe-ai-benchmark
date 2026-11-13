"""Acceptance tests for parameter groups, custom types and schema validation."""

import pytest

from conftest import assert_failure
from test_primary_store import MockStore


@pytest.fixture
def store():
    s = MockStore()
    try:
        yield s
    finally:
        s.close()


def ps(store):
    return ("--primary-store", store.url)


# ---------------------------------------------------------------- spec examples


def test_example_nested_groups(run):
    schema = {
        "server": {
            "host": {"type": "string", "default": "localhost", "env": "CFGT_SERVER_HOST"},
            "port": {"type": "integer", "default": "8080"},
        },
        "db": {
            "connection": {
                "host": {"type": "string", "env": "CFGT_DB_HOST"},
                "port": {"type": "integer", "default": "5432"},
            }
        },
    }
    res = run(schema, env={"CFGT_DB_HOST": "proddb.internal"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {
        "server": {"host": "localhost", "port": 8080},
        "db": {"connection": {"host": "proddb.internal", "port": 5432}},
    }


def test_example_custom_type_validation_failure(run):
    schema = {"server": {"listen_port": {"type": "port", "env": "CFGT_LISTEN_PORT"}}}
    res = run(schema, env={"CFGT_LISTEN_PORT": "99999"})
    assert_failure(res)
    assert "server.listen_port" in res.stderr
    assert "env" in res.stderr


def test_example_group_carries_source_annotation(run):
    schema = {"cache": {"env": "CFGT_CACHE_CONFIG", "ttl": {"type": "integer", "default": "300"}}}
    res = run(schema, env={"CFGT_CACHE_CONFIG": "x"})
    assert_failure(res)
    assert "cache" in res.stderr
    assert "env" in res.stderr


def test_example_duplicate_primary_store_across_groups(run, store):
    store.entries["service/timeout"] = "5"
    schema = {
        "frontend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
        "backend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
    }
    res = run(schema, flags=ps(store))
    assert_failure(res)
    assert "frontend.timeout" in res.stderr
    assert "backend.timeout" in res.stderr
    assert "service/timeout" in res.stderr
    assert store.keys_requested() == []


def test_example_unrecognized_type_in_nested_group(run):
    schema = {"metrics": {"endpoint": {"type": "url", "default": "http://localhost:9090"}}}
    res = run(schema)
    assert_failure(res)
    assert "metrics.endpoint" in res.stderr
    assert "url" in res.stderr


# ---------------------------------------------------------------- grouped output


def test_deep_nesting_mirrors_schema(run):
    schema = {"a": {"b": {"c": {"d": {"leaf": {"type": "string", "default": "deep"}}}}}}
    res = run(schema)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"a": {"b": {"c": {"d": {"leaf": "deep"}}}}}


def test_root_parameters_mixed_with_groups(run):
    schema = {
        "name": {"type": "string", "default": "app"},
        "log": {"level": {"type": "string", "default": "info"}, "verbose": {"type": "boolean", "default": "yes"}},
    }
    res = run(schema)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"name": "app", "log": {"level": "info", "verbose": True}}


def test_same_leaf_name_in_different_groups_is_independent(run):
    schema = {
        "a": {"timeout": {"type": "integer", "default": "1", "arg": "a-timeout"}},
        "b": {"timeout": {"type": "integer", "default": "2", "arg": "b-timeout"}},
    }
    res = run(schema, "--b-timeout=20")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"a": {"timeout": 1}, "b": {"timeout": 20}}


def test_grouped_values_are_type_native(run):
    schema = {
        "g": {
            "i": {"type": "integer", "default": "007"},
            "f": {"type": "float", "default": "1.5"},
            "b": {"type": "boolean", "default": "off"},
            "p": {"type": "port", "default": "443"},
        }
    }
    res = run(schema)
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert set(out) == {"g"}
    g = out["g"]
    # Changed in the extended-types checkpoint: type-native JSON leaves;
    # the custom port type stays a JSON string.
    assert g == {"i": 7, "f": 1.5, "b": False, "p": "443"}


def test_grouped_parameters_use_all_sources(run, tmp_path, store):
    f = tmp_path / "v.txt"
    f.write_text("  from-file \n")
    store.entries["svc/s"] = "from-store"
    store.entries["svc/a"] = "from-store-a"
    schema = {
        "src": {
            "d": {"type": "string", "default": "from-default"},
            "e": {"type": "string", "default": "x", "env": "CFGT_E"},
            "f": {"type": "string", "default": "x", "env": "CFGT_E", "file": str(f)},
            "s": {"type": "string", "default": "x", "file": str(f), "primary-store": "svc/s"},
            "a": {"type": "string", "primary-store": "svc/a", "arg": "aa"},
        }
    }
    res = run(schema, "--aa=from-arg", env={"CFGT_E": "from-env"}, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {
        "src": {
            "d": "from-default",
            "e": "from-env",
            "f": "from-file",
            "s": "from-store",
            "a": "from-arg",
        }
    }


def test_annotation_named_parameter_inside_group_is_allowed(run):
    # Source-annotation keys are only forbidden in groups with non-object values;
    # an object-valued entry named like an annotation is a normal parameter.
    schema = {"app": {"env": {"type": "string", "default": "prod"}, "default": {"type": "integer", "default": "1"}}}
    res = run(schema)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"app": {"env": "prod", "default": 1}}


# ---------------------------------------------------------------- paths in errors


def test_unresolved_nested_parameters_use_full_paths(run):
    schema = {
        "db": {
            "connection": {
                "hostname": {"type": "string", "env": "CFGT_NOPE_HOST"},
                "port": {"type": "integer", "default": "5432"},
            }
        },
        "cache": {"secret_key": {"type": "string", "arg": "nope"}},
    }
    res = run(schema)
    assert_failure(res)
    assert "db.connection.hostname" in res.stderr
    assert "cache.secret_key" in res.stderr
    assert "db.connection.port" not in res.stderr


def test_parse_failure_nested_uses_full_path(run):
    schema = {"svc": {"limits": {"max_conn": {"type": "integer", "arg": "mc"}}}}
    res = run(schema, "--mc=lots")
    assert_failure(res)
    assert "svc.limits.max_conn" in res.stderr
    assert "arg" in res.stderr


def test_missing_store_configuration_nested_uses_full_path(run):
    schema = {"db": {"password": {"type": "string", "default": "x", "primary-store": "db/pw"}}}
    res = run(schema)
    assert_failure(res)
    assert "db.password" in res.stderr
    assert res.stdout.strip() == ""


def test_store_failure_nested_uses_full_path(run, store):
    store.overrides["db/pw"] = (500, b'{"error": "boom"}')
    schema = {"db": {"password": {"type": "string", "default": "x", "primary-store": "db/pw"}}}
    res = run(schema, flags=ps(store))
    assert_failure(res)
    assert "db.password" in res.stderr


def test_duplicate_primary_store_root_and_nested(run, store):
    schema = {
        "token": {"type": "string", "primary-store": "shared/key"},
        "auth": {"inner": {"token": {"type": "string", "primary-store": "shared/key"}}},
    }
    res = run(schema, flags=ps(store))
    assert_failure(res)
    assert "auth.inner.token" in res.stderr
    assert "shared/key" in res.stderr
    assert store.keys_requested() == []


def test_distinct_primary_store_keys_across_groups_ok(run, store):
    store.entries["fe/t"] = "10"
    store.entries["be/t"] = "20"
    schema = {
        "frontend": {"timeout": {"type": "integer", "primary-store": "fe/t"}},
        "backend": {"timeout": {"type": "integer", "primary-store": "be/t"}},
    }
    res = run(schema, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"frontend": {"timeout": 10}, "backend": {"timeout": 20}}


# ---------------------------------------------------------------- port type


@pytest.mark.parametrize(
    "raw,expected",
    [("0", "0"), ("1", "1"), ("80", "80"), ("8080", "8080"), ("65535", "65535"), ("00080", "80"), ("000", "0")],
)
def test_port_valid(run, raw, expected):
    res = run({"p": {"type": "port", "env": "CFGT_P"}}, env={"CFGT_P": raw})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"p": expected}


@pytest.mark.parametrize("raw", ["65536", "99999", "-1", "abc", "80.0", "0x50", "1e3", "8 080"])
def test_port_invalid(run, raw):
    res = run({"listen": {"type": "port", "arg": "listen"}}, f"--listen={raw}")
    assert_failure(res)
    assert "listen" in res.stderr
    assert "arg" in res.stderr


def test_port_from_default_and_file(run, tmp_path):
    f = tmp_path / "port.txt"
    f.write_text("9443\n")
    schema = {
        "a": {"type": "port", "default": "22"},
        "b": {"type": "port", "default": "1", "file": str(f)},
    }
    res = run(schema)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"a": "22", "b": "9443"}


def test_port_from_primary_store(run, store):
    store.entries["svc/port"] = "6379"
    res = run({"redis": {"port": {"type": "port", "primary-store": "svc/port"}}}, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"redis": {"port": "6379"}}


def test_port_invalid_from_default_names_source(run):
    res = run({"srv": {"port": {"type": "port", "default": "70000"}}})
    assert_failure(res)
    assert "srv.port" in res.stderr
    assert "default" in res.stderr


def test_port_invalid_higher_source_does_not_fall_back(run):
    schema = {"port": {"type": "port", "default": "8080", "env": "CFGT_P"}}
    res = run(schema, env={"CFGT_P": "65536"})
    assert_failure(res)
    assert "env" in res.stderr


def test_port_unresolved_is_reported(run):
    res = run({"net": {"bind_port": {"type": "port", "env": "CFGT_UNSET_PORT"}}})
    assert_failure(res)
    assert "net.bind_port" in res.stderr


# ---------------------------------------------------------------- schema validation


@pytest.mark.parametrize("raw", ["{}", "[]", "null", "42", '"text"', "true"])
def test_root_must_be_non_empty_object(run, raw):
    res = run(None, raw_schema=raw)
    assert_failure(res)


@pytest.mark.parametrize("ptype", ["url", "int", "String", "", "Port", "List", "secret"])
def test_unrecognized_type_rejected(run, ptype):
    res = run({"g": {"p": {"type": ptype, "default": "1"}}})
    assert_failure(res)
    assert "g.p" in res.stderr


@pytest.mark.parametrize("field", ["default", "env", "file", "arg", "primary-store"])
@pytest.mark.parametrize("value", ["X", 5, True, None, ["a"]])
def test_group_with_non_object_annotation_rejected(run, field, value):
    schema = {"grp": {field: value, "inner": {"type": "string", "default": "x"}}}
    res = run(schema)
    assert_failure(res)
    assert "grp" in res.stderr
    assert field in res.stderr


def test_nested_group_with_annotation_uses_full_path(run):
    schema = {"outer": {"mid": {"arg": "foo", "leaf": {"type": "string", "default": "x"}}}}
    res = run(schema)
    assert_failure(res)
    assert "outer.mid" in res.stderr
    assert "arg" in res.stderr


@pytest.mark.parametrize("value", ["str", 1, None, [], ["x"], False])
def test_group_entry_must_be_object(run, value):
    schema = {"grp": {"ok": {"type": "string", "default": "x"}, "bad": value}}
    res = run(schema)
    assert_failure(res)
    assert "bad" in res.stderr


def test_schema_error_halts_before_resolution(run, store):
    store.entries["a/v"] = "1"
    schema = {
        "a": {"v": {"type": "integer", "primary-store": "a/v"}, "u": {"type": "string", "env": "CFGT_UNSET"}},
        "b": {"w": {"type": "url", "default": "http://x"}},
    }
    res = run(schema, flags=ps(store))
    assert_failure(res)
    assert "b.w" in res.stderr
    assert "a.u" not in res.stderr
    assert store.keys_requested() == []


def test_group_annotation_error_halts_before_resolution(run, store):
    schema = {
        "a": {"v": {"type": "integer", "primary-store": "a/v"}},
        "z": {"default": "1", "q": {"type": "string", "default": "x"}},
    }
    res = run(schema, flags=ps(store))
    assert_failure(res)
    assert store.keys_requested() == []


def test_nested_parameter_non_string_source_field_rejected(run):
    res = run({"g": {"p": {"type": "string", "default": 3000}}})
    assert_failure(res)
