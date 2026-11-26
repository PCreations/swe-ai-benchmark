"""Acceptance tests for cfgpipe checkpoint 3: groups and custom types.

Driven only through `python cfgpipe.py`.
"""
import json

import pytest

from test_primary_store import fails, ps, run, store  # noqa: F401

P = "CFGPIPE_AT_"


def _check_leaves(node, path=""):
    assert isinstance(node, dict), f"{path or '<root>'} is not an object: {node!r}"
    for k, v in node.items():
        sub = f"{path}.{k}" if path else k
        if isinstance(v, dict):
            _check_leaves(v, sub)
        else:
            assert isinstance(v, str), f"non-string leaf at {sub}: {v!r}"


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    data = json.loads(proc.stdout)
    _check_leaves(data)
    return data


# ---------------------------------------------------------------- spec examples


def test_example_nested_groups(tmp_path):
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
    data = ok(run(tmp_path, schema, env={P + "DB_HOST": "proddb.internal"}))
    assert data == {
        "server": {"host": "localhost", "port": "8080"},
        "db": {"connection": {"host": "proddb.internal", "port": "5432"}},
    }


def test_example_port_validation_failure(tmp_path):
    schema = {"server": {"listen_port": {"type": "port", "env": P + "LISTEN_PORT"}}}
    err = fails(run(tmp_path, schema, env={P + "LISTEN_PORT": "99999"}))
    assert "server.listen_port" in err, err
    assert "env" in err, err


def test_example_group_with_source_annotation(tmp_path):
    schema = {"cache": {"env": P + "CACHE_CONFIG", "ttl": {"type": "integer", "default": "300"}}}
    err = fails(run(tmp_path, schema, env={P + "CACHE_CONFIG": "x"}))
    assert "cache" in err, err
    assert "env" in err, err


def test_example_duplicate_store_key_across_groups(tmp_path, store):
    store.entries["service/timeout"] = "5"
    schema = {
        "frontend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
        "backend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
    }
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    assert "frontend.timeout" in err, err
    assert "backend.timeout" in err, err
    assert "service/timeout" in err, err
    assert store.keys_requested() == [], "must fail before resolution"


def test_example_unrecognized_type_in_nested_group(tmp_path):
    schema = {"metrics": {"endpoint": {"type": "url", "default": "http://localhost:9090"}}}
    err = fails(run(tmp_path, schema))
    assert "metrics.endpoint" in err, err
    assert "url" in err, err


# ---------------------------------------------------------------- structure


def test_deep_nesting_mirrors_schema(tmp_path):
    schema = {"a": {"b": {"c": {"d": {"leaf": {"type": "boolean", "default": "YES"}}}}}}
    assert ok(run(tmp_path, schema)) == {"a": {"b": {"c": {"d": {"leaf": "true"}}}}}


def test_mixed_root_parameters_and_groups(tmp_path):
    schema = {
        "name": {"type": "string", "default": "svc"},
        "net": {"port": {"type": "integer", "default": "+07"}},
    }
    assert ok(run(tmp_path, schema)) == {"name": "svc", "net": {"port": "7"}}


def test_same_leaf_name_in_different_groups_is_independent(tmp_path):
    schema = {
        "x": {"v": {"type": "string", "default": "one", "arg": "xv"}},
        "y": {"v": {"type": "string", "default": "two", "arg": "yv"}},
    }
    data = ok(run(tmp_path, schema, ["--yv=changed"]))
    assert data == {"x": {"v": "one"}, "y": {"v": "changed"}}


def test_grouped_parameters_use_all_sources(tmp_path, store):
    f = tmp_path / "val.txt"
    f.write_text("  from-file \n")
    store.entries["g/s"] = "from-store"
    schema = {
        "g": {
            "d": {"type": "string", "default": "from-default"},
            "e": {"type": "string", "default": "x", "env": P + "E"},
            "f": {"type": "string", "default": "x", "file": str(f)},
            "s": {"type": "string", "default": "x", "primary-store": "g/s"},
            "a": {"type": "string", "default": "x", "arg": "ga"},
        }
    }
    data = ok(run(tmp_path, schema, ["--ga=from-arg"], flags=ps(store.url), env={P + "E": "from-env"}))
    assert data == {
        "g": {
            "d": "from-default",
            "e": "from-env",
            "f": "from-file",
            "s": "from-store",
            "a": "from-arg",
        }
    }


def test_group_entry_named_like_annotation_with_object_value(tmp_path):
    # An annotation key with an object value is a nested entry, not an annotation.
    schema = {"cfg": {"default": {"type": "string", "default": "dv"}}}
    assert ok(run(tmp_path, schema)) == {"cfg": {"default": "dv"}}


# ---------------------------------------------------------------- full paths in errors


def test_unresolved_nested_uses_full_path(tmp_path):
    schema = {
        "db": {"connection": {"password": {"type": "string", "env": P + "UNSET_PW"}}},
        "ok": {"type": "string", "default": "x"},
    }
    err = fails(run(tmp_path, schema))
    assert "db.connection.password" in err, err


def test_unresolved_names_all_nested_params(tmp_path):
    schema = {
        "a": {"one": {"type": "string"}},
        "b": {"c": {"two": {"type": "integer"}}},
    }
    err = fails(run(tmp_path, schema))
    assert "a.one" in err, err
    assert "b.c.two" in err, err


def test_parse_failure_nested_uses_full_path(tmp_path):
    schema = {"svc": {"limits": {"max": {"type": "integer", "default": "1", "arg": "max"}}}}
    err = fails(run(tmp_path, schema, ["--max=lots"]))
    assert "svc.limits.max" in err, err
    assert "arg" in err, err


def test_missing_store_flag_names_full_path(tmp_path):
    schema = {"remote": {"token": {"type": "string", "primary-store": "remote/token"}}}
    err = fails(run(tmp_path, schema))
    assert "remote.token" in err, err


def test_store_error_names_full_path(tmp_path, store):
    store.responses["k"] = (500, "{}")
    schema = {"grp": {"item": {"type": "string", "primary-store": "k"}}}
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    assert "grp.item" in err, err


# ---------------------------------------------------------------- port type


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("0", "0"),
        ("1", "1"),
        ("80", "80"),
        ("8080", "8080"),
        ("65535", "65535"),
        ("00080", "80"),
        ("000", "0"),
    ],
)
def test_port_valid(tmp_path, raw, expected):
    schema = {"net": {"p": {"type": "port", "env": P + "PORT"}}}
    assert ok(run(tmp_path, schema, env={P + "PORT": raw})) == {"net": {"p": expected}}


@pytest.mark.parametrize("raw", ["65536", "99999", "-1", "abc", "80.0", "", "0x50", "1e3", "8 0"])
def test_port_invalid(tmp_path, raw):
    schema = {"net": {"p": {"type": "port", "default": "1", "arg": "p"}}}
    err = fails(run(tmp_path, schema, ["--p=" + raw]))
    assert "net.p" in err, err
    assert "arg" in err, err


def test_port_at_root(tmp_path):
    schema = {"listen": {"type": "port", "default": "443"}}
    assert ok(run(tmp_path, schema)) == {"listen": "443"}


def test_port_invalid_default_fails(tmp_path):
    schema = {"listen": {"type": "port", "default": "70000", "arg": "listen"}}
    err = fails(run(tmp_path, schema, ["--listen=80"]))
    assert "listen" in err, err
    assert "default" in err, err


def test_port_from_file_and_store(tmp_path, store):
    f = tmp_path / "port.txt"
    f.write_text("9000\n")
    store.entries["svc/port"] = "9443"
    schema = {
        "a": {"type": "port", "file": str(f)},
        "b": {"type": "port", "default": "1", "primary-store": "svc/port"},
    }
    assert ok(run(tmp_path, schema, flags=ps(store.url))) == {"a": "9000", "b": "9443"}


def test_port_from_store_invalid_fails(tmp_path, store):
    store.entries["svc/port"] = "123456"
    schema = {"svc": {"port": {"type": "port", "primary-store": "svc/port"}}}
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    assert "svc.port" in err, err
    assert "primary-store" in err, err


# ---------------------------------------------------------------- schema validation


@pytest.mark.parametrize("field", ["default", "env", "file", "arg", "primary-store"])
@pytest.mark.parametrize("value", ["text", 5, True, None, ["x"]])
def test_group_with_non_object_annotation_fails(tmp_path, field, value):
    schema = {"outer": {"cache": {field: value, "ttl": {"type": "integer", "default": "300"}}}}
    err = fails(run(tmp_path, schema))
    assert "outer.cache" in err, err
    assert field in err, err


def test_group_annotation_halts_before_resolution(tmp_path, store):
    store.entries["k"] = "v"
    schema = {
        "good": {"type": "string", "primary-store": "k"},
        "grp": {"primary-store": "k2", "x": {"type": "string", "default": "x"}},
    }
    fails(run(tmp_path, schema, flags=ps(store.url)))
    assert store.keys_requested() == [], "must fail before resolution"


@pytest.mark.parametrize("value", ["str", 1, True, None, ["a"]])
def test_group_entry_must_be_object(tmp_path, value):
    schema = {"grp": {"ok": {"type": "string", "default": "x"}, "bad": value}}
    fails(run(tmp_path, schema))


@pytest.mark.parametrize("ptype", ["url", "int", "String", "", "ports"])
def test_unknown_type_fails(tmp_path, ptype):
    schema = {"g": {"h": {"p": {"type": ptype, "default": "1"}}}}
    err = fails(run(tmp_path, schema))
    assert "g.h.p" in err, err


def test_unknown_type_at_root_fails(tmp_path):
    schema = {"endpoint": {"type": "url", "default": "http://x"}}
    err = fails(run(tmp_path, schema))
    assert "endpoint" in err, err
    assert "url" in err, err


def test_unknown_type_halts_before_resolution(tmp_path, store):
    store.entries["k"] = "v"
    schema = {
        "first": {"type": "string", "primary-store": "k"},
        "later": {"deep": {"type": "uuid", "default": "x"}},
    }
    fails(run(tmp_path, schema, flags=ps(store.url)))
    assert store.keys_requested() == [], "must fail before resolution"


def test_duplicate_store_key_root_vs_deep_group(tmp_path, store):
    schema = {
        "top": {"type": "string", "primary-store": "shared"},
        "a": {"b": {"c": {"type": "string", "primary-store": "shared"}}},
    }
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    assert "top" in err, err
    assert "a.b.c" in err, err
    assert "shared" in err, err
    assert store.keys_requested() == []


def test_duplicate_store_key_without_flag_fails_nested(tmp_path):
    schema = {
        "x": {"p": {"type": "string", "primary-store": "dup"}},
        "y": {"q": {"type": "string", "primary-store": "dup"}},
    }
    err = fails(run(tmp_path, schema))
    assert "x.p" in err and "y.q" in err, err


def test_same_store_key_name_distinct_keys_ok(tmp_path, store):
    store.entries["fe/timeout"] = "1"
    store.entries["be/timeout"] = "2"
    schema = {
        "frontend": {"timeout": {"type": "integer", "primary-store": "fe/timeout"}},
        "backend": {"timeout": {"type": "integer", "primary-store": "be/timeout"}},
    }
    data = ok(run(tmp_path, schema, flags=ps(store.url)))
    assert data == {"frontend": {"timeout": "1"}, "backend": {"timeout": "2"}}


@pytest.mark.parametrize("raw", ["[]", "null", "3", '"s"', "{}"])
def test_root_must_be_non_empty_object(tmp_path, raw):
    path = tmp_path / "raw.json"
    path.write_text(raw)
    import os
    import subprocess
    import sys
    from test_primary_store import PROGRAM, TIMEOUT

    env = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), str(path)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    fails(proc)
