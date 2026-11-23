"""Acceptance tests for checkpoint 3: parameter groups, custom types (`port`)
and stricter schema validation.

Every output path and every error path must use the full dotted composed
path; resolved leaf values are type-native JSON (since checkpoint 5); output mirrors the group hierarchy.
"""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"
P = "CFGPIPE_T_"
PROXY_VARS = {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
ANNOTATIONS = ("default", "env", "file", "arg", "primary-store")


def assert_failure(res):
    assert res.returncode != 0, res.stdout
    assert res.stdout.strip() == "", f"stdout must be empty on failure: {res.stdout!r}"
    assert res.stderr.strip() != ""


def assert_success(res):
    assert res.returncode == 0, res.stderr
    return res.json()


# ---------------------------------------------------------------- fake store


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        srv = self.server
        parts = urlsplit(self.path)
        query = parse_qs(parts.query, keep_blank_values=True)
        with srv.lock:
            srv.requests.append((parts.path, query))
        key = query.get("key", [None])[0]
        if parts.path != "/v1/primary/kv" or key is None:
            status, body = 400, b'{"error": "bad request"}'
        elif key in srv.values:
            status = 200
            body = json.dumps({"found": True, "value": srv.values[key], "version": 1}).encode()
        else:
            status, body = 404, b'{"found": false}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def store():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    srv.values = {}
    srv.requests = []
    srv.lock = threading.Lock()
    srv.url = "http://127.0.0.1:%d" % srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=5)


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


@pytest.fixture
def pc(tmp_path):
    """pc(schema, args..., flags=[...], env={...})."""

    def _run(schema, *args, flags=(), env=None):
        schema_path = tmp_path / "schema.json"
        schema_path.write_text(json.dumps(schema))
        full_env = {
            k: v for k, v in os.environ.items()
            if not k.startswith(P) and k.lower() not in PROXY_VARS
        }
        full_env["NO_PROXY"] = "127.0.0.1,localhost"
        full_env["no_proxy"] = "127.0.0.1,localhost"
        if env:
            full_env.update(env)
        proc = subprocess.run(
            [sys.executable, str(PROGRAM), *flags, str(schema_path), *args],
            capture_output=True,
            text=True,
            env=full_env,
            cwd=str(tmp_path),
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        return Result(proc)

    return _run


# ---------------------------------------------------------------- spec examples


def test_example_nested_groups(pc):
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
    out = assert_success(pc(schema, env={P + "DB_HOST": "proddb.internal"}))
    assert out == {
        "server": {"host": "localhost", "port": 8080},
        "db": {"connection": {"host": "proddb.internal", "port": 5432}},
    }


def test_example_custom_type_validation_failure(pc):
    schema = {"server": {"listen_port": {"type": "port", "env": P + "LISTEN_PORT"}}}
    res = pc(schema, env={P + "LISTEN_PORT": "99999"})
    assert_failure(res)
    assert "server.listen_port" in res.stderr
    assert "env" in res.stderr


def test_example_group_carries_source_annotation(pc):
    schema = {"cache": {"env": P + "CACHE_CONFIG",
                        "ttl": {"type": "integer", "default": "300"}}}
    res = pc(schema, env={P + "CACHE_CONFIG": "whatever"})
    assert_failure(res)
    assert "cache" in res.stderr
    assert "env" in res.stderr


def test_example_duplicate_primary_store_across_groups(pc, store):
    schema = {
        "frontend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
        "backend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
    }
    store.values["service/timeout"] = "30"
    res = pc(schema, flags=["--primary-store", store.url])
    assert_failure(res)
    assert "frontend.timeout" in res.stderr
    assert "backend.timeout" in res.stderr
    assert "service/timeout" in res.stderr
    assert store.requests == []  # detected before resolution


def test_example_duplicate_primary_store_without_flag(pc):
    schema = {
        "frontend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
        "backend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
    }
    res = pc(schema)
    assert_failure(res)
    assert "frontend.timeout" in res.stderr
    assert "backend.timeout" in res.stderr
    assert "service/timeout" in res.stderr


def test_example_unrecognized_type_in_nested_group(pc):
    schema = {"metrics": {"endpoint": {"type": "url", "default": "http://localhost:9090"}}}
    res = pc(schema)
    assert_failure(res)
    assert "metrics.endpoint" in res.stderr
    assert "url" in res.stderr


# ---------------------------------------------------------------- grouped output


def test_deep_nesting_output_mirrors_schema(pc):
    schema = {"a": {"b": {"c": {"d": {"leaf": {"type": "boolean", "default": "yes"}}}}}}
    out = assert_success(pc(schema))
    assert out == {"a": {"b": {"c": {"d": {"leaf": True}}}}}


def test_root_parameters_mixed_with_groups(pc):
    schema = {
        "name": {"type": "string", "default": "svc"},
        "net": {
            "ratio": {"type": "float", "default": "0.5"},
            "tls": {"enabled": {"type": "boolean", "default": "off"}},
        },
    }
    out = assert_success(pc(schema))
    assert out == {"name": "svc", "net": {"ratio": 0.5, "tls": {"enabled": False}}}


def test_same_leaf_name_in_different_groups(pc):
    schema = {
        "port": {"type": "integer", "default": "1"},
        "a": {"port": {"type": "integer", "default": "2"}},
        "b": {"port": {"type": "integer", "default": "3"},
              "a": {"port": {"type": "integer", "default": "4"}}},
    }
    out = assert_success(pc(schema))
    assert out == {"port": 1, "a": {"port": 2}, "b": {"port": 3, "a": {"port": 4}}}


def test_nested_parameters_use_all_sources(pc, store, tmp_path):
    f = tmp_path / "level.txt"
    f.write_text("  42 \n")
    store.values["app/region"] = "eu-west"
    schema = {
        "app": {
            "level": {"type": "integer", "default": "1", "env": P + "LEVEL", "file": str(f)},
            "geo": {
                "region": {"type": "string", "default": "us", "primary-store": "app/region"},
                "zone": {"type": "string", "default": "z1", "arg": "zone"},
            },
        }
    }
    res = pc(schema, "--zone=z9", flags=["--primary-store", store.url],
             env={P + "LEVEL": "7"})
    out = assert_success(res)
    assert out == {"app": {"level": 42, "geo": {"region": "eu-west", "zone": "z9"}}}


def test_child_named_like_annotation_with_object_value_is_allowed(pc):
    # A group may only not hold annotation keys with *non-object* values;
    # an object-valued entry named "env" is just a child parameter.
    schema = {"settings": {"env": {"type": "string", "default": "prod"},
                           "default": {"type": "integer", "default": "5"}}}
    out = assert_success(pc(schema))
    assert out == {"settings": {"env": "prod", "default": 5}}


def test_leaf_values_are_type_native(pc):
    schema = {"g": {"i": {"type": "integer", "default": "10"},
                    "p": {"type": "port", "default": "80"},
                    "b": {"type": "boolean", "default": "1"},
                    "f": {"type": "float", "default": "2.5"}}}
    out = assert_success(pc(schema))
    assert out == {"g": {"i": 10, "p": "80", "b": True, "f": 2.5}}
    # port (custom) keeps its canonical string representation
    assert isinstance(out["g"]["p"], str)


# ---------------------------------------------------------------- error paths


def test_unresolved_nested_parameters_use_full_paths(pc):
    schema = {
        "db": {"connection": {"host": {"type": "string", "env": P + "UNSET_HOST"},
                              "port": {"type": "integer", "default": "5432"}}},
        "cache": {"url": {"type": "string", "env": P + "UNSET_URL"}},
    }
    res = pc(schema)
    assert_failure(res)
    assert "db.connection.host" in res.stderr
    assert "cache.url" in res.stderr


def test_parse_error_nested_uses_full_path(pc):
    schema = {"db": {"connection": {"port": {"type": "integer", "arg": "dbport"}}}}
    res = pc(schema, "--dbport=abc")
    assert_failure(res)
    assert "db.connection.port" in res.stderr
    assert "arg" in res.stderr


def test_missing_store_flag_names_nested_parameter(pc):
    schema = {"svc": {"remote": {"key": {"type": "string", "default": "x",
                                         "primary-store": "svc/key"}}}}
    res = pc(schema)
    assert_failure(res)
    assert "svc.remote.key" in res.stderr


def test_store_parse_error_nested_uses_full_path(pc, store):
    store.values["svc/port"] = "70000"
    schema = {"svc": {"port": {"type": "port", "default": "80", "primary-store": "svc/port"}}}
    res = pc(schema, flags=["--primary-store", store.url])
    assert_failure(res)
    assert "svc.port" in res.stderr
    assert "primary-store" in res.stderr


def test_nested_group_annotation_error_uses_full_path(pc):
    schema = {"outer": {"inner": {"default": "x",
                                  "v": {"type": "string", "default": "y"}}}}
    res = pc(schema)
    assert_failure(res)
    assert "outer.inner" in res.stderr
    assert "default" in res.stderr


# ---------------------------------------------------------------- schema validation


@pytest.mark.parametrize("raw", ["[]", '["a"]', "42", '"text"', "null", "true", "{}"])
def test_root_must_be_non_empty_object(pc, tmp_path, raw):
    # pc writes json.dumps(schema); use json.loads to pass the raw value through.
    res = pc(json.loads(raw))
    assert_failure(res)


@pytest.mark.parametrize("annotation", ANNOTATIONS)
@pytest.mark.parametrize("value", ["some-value", 5, True, None, ["x"]])
def test_group_with_non_object_annotation_is_error(pc, annotation, value):
    schema = {"grp": {annotation: value, "v": {"type": "string", "default": "ok"}}}
    res = pc(schema)
    assert_failure(res)
    assert "grp" in res.stderr


def test_root_level_annotation_is_error(pc):
    # The root schema object is an implicit group.
    schema = {"default": "x", "v": {"type": "string", "default": "ok"}}
    res = pc(schema)
    assert_failure(res)


@pytest.mark.parametrize("value", ["text", 3, None, [{"type": "string"}], False])
def test_non_object_entry_in_group_is_error(pc, value):
    schema = {"grp": {"ok": {"type": "string", "default": "x"}, "bad": value}}
    res = pc(schema)
    assert_failure(res)


def test_unknown_type_detected_before_resolution(pc, store):
    store.values["a/b"] = "1"
    schema = {
        "a": {"b": {"type": "integer", "primary-store": "a/b"}},
        "z": {"deep": {"x": {"type": "uuid", "default": "abc"}}},
    }
    res = pc(schema, flags=["--primary-store", store.url])
    assert_failure(res)
    assert "z.deep.x" in res.stderr
    assert "uuid" in res.stderr
    assert store.requests == []


def test_schema_error_wins_over_unresolved(pc):
    # A would-be-unresolved parameter must not mask the schema error.
    schema = {"a": {"missing": {"type": "string", "env": P + "UNSET"}},
              "b": {"x": {"type": "url", "default": "y"}}}
    res = pc(schema)
    assert_failure(res)
    assert "b.x" in res.stderr
    assert "url" in res.stderr


def test_duplicate_primary_store_root_vs_nested(pc):
    schema = {
        "timeout": {"type": "integer", "default": "1", "primary-store": "k/shared"},
        "deep": {"er": {"timeout": {"type": "integer", "default": "2",
                                    "primary-store": "k/shared"}}},
    }
    res = pc(schema)
    assert_failure(res)
    assert "deep.er.timeout" in res.stderr
    assert "k/shared" in res.stderr


def test_distinct_primary_store_keys_across_groups_ok(pc, store):
    store.values["fe/t"] = "10"
    store.values["be/t"] = "20"
    schema = {
        "frontend": {"timeout": {"type": "integer", "primary-store": "fe/t"}},
        "backend": {"timeout": {"type": "integer", "primary-store": "be/t"}},
    }
    out = assert_success(pc(schema, flags=["--primary-store", store.url]))
    assert out == {"frontend": {"timeout": 10}, "backend": {"timeout": 20}}


# ---------------------------------------------------------------- port type


@pytest.mark.parametrize("raw,expected", [
    ("0", "0"),
    ("1", "1"),
    ("80", "80"),
    ("8080", "8080"),
    ("65535", "65535"),
    ("00080", "80"),
    ("000", "0"),
])
def test_port_valid(pc, raw, expected):
    schema = {"p": {"type": "port", "env": P + "PORT"}}
    out = assert_success(pc(schema, env={P + "PORT": raw}))
    assert out == {"p": expected}


@pytest.mark.parametrize("raw", ["65536", "99999", "-1", "abc", "80.0", "0x50", "8 0", "1e3"])
def test_port_invalid(pc, raw):
    schema = {"net": {"p": {"type": "port", "env": P + "PORT"}}}
    res = pc(schema, env={P + "PORT": raw})
    assert_failure(res)
    assert "net.p" in res.stderr
    assert "env" in res.stderr


def test_port_from_all_sources_with_priority(pc, store, tmp_path):
    f = tmp_path / "p.txt"
    f.write_text("3000\n")
    store.values["svc/port"] = "4000"
    schema = {"svc": {"port": {"type": "port", "default": "1000", "env": P + "PORT",
                               "file": str(f), "primary-store": "svc/port",
                               "arg": "port"}}}
    flags = ["--primary-store", store.url]
    env = {P + "PORT": "2000"}
    assert assert_success(pc(schema, "--port=5000", flags=flags, env=env)) == \
        {"svc": {"port": "5000"}}
    assert assert_success(pc(schema, flags=flags, env=env)) == {"svc": {"port": "4000"}}


def test_port_invalid_default_halts(pc):
    schema = {"svc": {"port": {"type": "port", "default": "70000", "arg": "port"}}}
    res = pc(schema, "--port=80")
    assert_failure(res)
    assert "svc.port" in res.stderr
    assert "default" in res.stderr


def test_port_at_root(pc):
    out = assert_success(pc({"port": {"type": "port", "arg": "p"}}, "-p=443"))
    assert out == {"port": "443"}
