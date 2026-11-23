"""Checkpoint 3: parameter groups, custom types (port), stricter schema validation."""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"


def assert_failure(r):
    assert r.returncode != 0, r.stdout
    assert r.stdout.strip() == ""
    assert r.stderr.strip() != ""


# ---------- minimal loopback fake primary store ----------

@pytest.fixture
def store_url():
    values = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            parts = urlsplit(self.path)
            key = parse_qs(parts.query, keep_blank_values=True).get("key", [None])[0]
            if parts.path == "/v1/primary/kv" and key in values:
                body = json.dumps({"found": True, "value": values[key], "version": 1})
                status = 200
            else:
                body = json.dumps({"found": False})
                status = 404
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield values, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def run_with_flags(tmp_path, schema, flags=(), args=()):
    p = tmp_path / "schema.json"
    p.write_text(json.dumps(schema))
    import os
    env = {k: v for k, v in os.environ.items() if not k.startswith("CFGT_")}
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(p), *args],
        capture_output=True, text=True, env=env, cwd=str(tmp_path),
        timeout=30, stdin=subprocess.DEVNULL,
    )
    return proc


# ---------- Spec examples ----------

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
    r = run(schema, env={"CFGT_DB_HOST": "proddb.internal"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {
        "server": {"host": "localhost", "port": 8080},
        "db": {"connection": {"host": "proddb.internal", "port": 5432}},
    }


def test_example_custom_type_validation_failure(run):
    schema = {"server": {"listen_port": {"type": "port", "env": "CFGT_LISTEN_PORT"}}}
    r = run(schema, env={"CFGT_LISTEN_PORT": "99999"})
    assert_failure(r)
    assert "server.listen_port" in r.stderr
    assert "env" in r.stderr


def test_example_group_carries_source_annotation(run):
    schema = {"cache": {"env": "CFGT_CACHE_CONFIG",
                        "ttl": {"type": "integer", "default": "300"}}}
    r = run(schema, env={"CFGT_CACHE_CONFIG": "x"})
    assert_failure(r)
    assert "cache" in r.stderr
    assert "env" in r.stderr


def test_example_duplicate_primary_store_across_groups(run):
    schema = {
        "frontend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
        "backend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
    }
    r = run(schema)
    assert_failure(r)
    assert "frontend.timeout" in r.stderr
    assert "backend.timeout" in r.stderr
    assert "service/timeout" in r.stderr


def test_example_unrecognized_type_in_nested_group(run):
    schema = {"metrics": {"endpoint": {"type": "url", "default": "http://localhost:9090"}}}
    r = run(schema)
    assert_failure(r)
    assert "metrics.endpoint" in r.stderr
    assert "url" in r.stderr


# ---------- Grouped output structure ----------

def test_deep_nesting_mirrors_schema(run):
    schema = {
        "a": {"b": {"c": {"d": {"leaf": {"type": "boolean", "default": "yes"}}}}},
        "top": {"type": "integer", "default": "007"},
    }
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"a": {"b": {"c": {"d": {"leaf": True}}}}, "top": 7}


def test_same_leaf_name_in_different_groups(run):
    schema = {
        "x": {"name": {"type": "string", "default": "one"}},
        "y": {"name": {"type": "string", "default": "two"}},
        "name": {"type": "string", "default": "root"},
    }
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"x": {"name": "one"}, "y": {"name": "two"}, "name": "root"}


def test_nested_parameters_use_all_sources(run, tmp_path):
    f = tmp_path / "pw.txt"
    f.write_text("s3cret\n")
    schema = {
        "svc": {
            "auth": {
                "password": {"type": "string", "default": "d", "file": str(f)},
                "user": {"type": "string", "default": "d", "env": "CFGT_USER"},
            },
            "workers": {"type": "integer", "default": "1", "env": "CFGT_W", "arg": "workers"},
        }
    }
    r = run(schema, "--workers=12", env={"CFGT_USER": "alice", "CFGT_W": "4"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"svc": {"auth": {"password": "s3cret", "user": "alice"},
                                "workers": 12}}


def test_nested_leaf_values_are_type_native(run):
    schema = {"g": {"i": {"type": "integer", "default": "5"},
                    "b": {"type": "boolean", "default": "off"},
                    "f": {"type": "float", "default": "1.5"},
                    "p": {"type": "port", "default": "443"}}}
    r = run(schema)
    assert r.returncode == 0, r.stderr
    out = r.json()["g"]
    assert out["i"] == 5 and isinstance(out["i"], int)
    assert out["b"] is False
    assert out["p"] == "443"
    assert isinstance(out["f"], float) and out["f"] == 1.5


def test_group_named_like_source_annotation_with_object_value(run):
    # An object-valued 'env' entry inside a group is itself a group, not an annotation.
    schema = {"svc": {"env": {"name": {"type": "string", "default": "a"}}}}
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"svc": {"env": {"name": "a"}}}


# ---------- Full composed paths in errors ----------

def test_unresolved_nested_parameter_reports_full_path(run):
    schema = {"db": {"connection": {"host": {"type": "string", "env": "CFGT_NOPE_HOST"}}},
              "ok": {"type": "string", "default": "x"}}
    r = run(schema)
    assert_failure(r)
    assert "db.connection.host" in r.stderr


def test_multiple_unresolved_nested_parameters_all_reported(run):
    schema = {"a": {"x": {"type": "string", "env": "CFGT_NOPE_1"}},
              "b": {"c": {"y": {"type": "integer", "env": "CFGT_NOPE_2"}}}}
    r = run(schema)
    assert_failure(r)
    assert "a.x" in r.stderr
    assert "b.c.y" in r.stderr


def test_nested_parse_failure_reports_full_path_and_source(run):
    schema = {"db": {"connection": {"port": {"type": "integer", "default": "5432",
                                             "arg": "dbport"}}}}
    r = run(schema, "--dbport=abc")
    assert_failure(r)
    assert "db.connection.port" in r.stderr
    assert "arg" in r.stderr


def test_nested_primary_store_without_flag_reports_full_path(run):
    schema = {"svc": {"timeout": {"type": "float", "primary-store": "svc/timeout"}}}
    r = run(schema)
    assert_failure(r)
    assert "svc.timeout" in r.stderr


def test_nested_parameter_from_primary_store(tmp_path, store_url):
    values, url = store_url
    values["db/port"] = "6543"
    schema = {"db": {"port": {"type": "port", "default": "5432", "primary-store": "db/port"}}}
    proc = run_with_flags(tmp_path, schema, flags=["--primary-store", url])
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"db": {"port": "6543"}}


def test_duplicate_primary_store_nested_vs_top_level(run):
    schema = {
        "timeout": {"type": "integer", "default": "1", "primary-store": "shared/key"},
        "deep": {"er": {"timeout": {"type": "integer", "default": "2",
                                    "primary-store": "shared/key"}}},
    }
    r = run(schema)
    assert_failure(r)
    assert "deep.er.timeout" in r.stderr
    assert "shared/key" in r.stderr


def test_duplicate_primary_store_detected_with_store_configured(tmp_path, store_url):
    values, url = store_url
    values["k/shared"] = "1"
    schema = {"a": {"p": {"type": "integer", "primary-store": "k/shared"}},
              "b": {"p": {"type": "integer", "primary-store": "k/shared"}}}
    proc = run_with_flags(tmp_path, schema, flags=["--primary-store", url])
    assert proc.returncode != 0
    assert proc.stdout.strip() == ""
    assert "a.p" in proc.stderr and "b.p" in proc.stderr


# ---------- port custom type ----------

@pytest.mark.parametrize("raw,expected", [
    ("0", "0"), ("1", "1"), ("80", "80"), ("8080", "8080"),
    ("65535", "65535"), ("00080", "80"), ("000", "0"),
])
def test_port_valid_values(run, raw, expected):
    schema = {"svc": {"port": {"type": "port", "env": "CFGT_PORT"}}}
    r = run(schema, env={"CFGT_PORT": raw})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"svc": {"port": expected}}


@pytest.mark.parametrize("raw", ["65536", "99999", "-1", "abc", "80.0", "1e3", "0x50",
                                 "8 0"])
def test_port_invalid_values(run, raw):
    schema = {"svc": {"port": {"type": "port", "env": "CFGT_PORT"}}}
    r = run(schema, env={"CFGT_PORT": raw})
    assert_failure(r)
    assert "svc.port" in r.stderr
    assert "env" in r.stderr


def test_port_top_level_parameter(run):
    r = run({"port": {"type": "port", "default": "3000", "arg": "port"}}, "--port=4000")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"port": "4000"}


def test_port_invalid_default_not_rescued_by_arg(run):
    schema = {"svc": {"port": {"type": "port", "default": "70000", "arg": "port"}}}
    r = run(schema, "--port=80")
    assert_failure(r)
    assert "svc.port" in r.stderr
    assert "default" in r.stderr


def test_port_from_file(run, tmp_path):
    f = tmp_path / "port.txt"
    f.write_text("9000\n")
    r = run({"listen": {"port": {"type": "port", "file": str(f)}}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"listen": {"port": "9000"}}


# ---------- Schema validation ----------

@pytest.mark.parametrize("raw", ["[]", "42", "null", '"str"', "true", "{}"])
def test_root_must_be_non_empty_object(run, raw):
    r = run(None, raw_schema=raw)
    assert_failure(r)


def test_unrecognized_type_top_level(run):
    # 'duration' became a built-in type in checkpoint 5; use another unknown name.
    r = run({"x": {"type": "timespan", "default": "5s"}})
    assert_failure(r)
    assert "x" in r.stderr
    assert "timespan" in r.stderr


def test_unrecognized_type_reported_before_resolution(run):
    # A schema error must win over a resolution failure elsewhere.
    schema = {"a": {"b": {"type": "url", "default": "http://x"}},
              "c": {"type": "string", "env": "CFGT_NOT_SET_EVER"}}
    r = run(schema)
    assert_failure(r)
    assert "a.b" in r.stderr
    assert "url" in r.stderr


def test_unrecognized_type_reported_before_parse_failure(run):
    schema = {"bad": {"p": {"type": "integer", "default": "notanint"}},
              "z": {"q": {"type": "uuid", "default": "x"}}}
    r = run(schema)
    assert_failure(r)
    assert "z.q" in r.stderr
    assert "uuid" in r.stderr


@pytest.mark.parametrize("field", ["default", "env", "file", "arg", "primary-store"])
def test_group_with_string_annotation_fails(run, field):
    schema = {"grp": {field: "something",
                      "leaf": {"type": "string", "default": "v"}}}
    r = run(schema)
    assert_failure(r)
    assert "grp" in r.stderr
    assert field in r.stderr


def test_nested_group_with_annotation_reports_full_group_path(run):
    schema = {"outer": {"inner": {"default": "1",
                                  "leaf": {"type": "integer", "default": "2"}}}}
    r = run(schema)
    assert_failure(r)
    assert "outer.inner" in r.stderr
    assert "default" in r.stderr


@pytest.mark.parametrize("value", [5, None, True, ["a"]])
def test_group_with_non_string_non_object_annotation_fails(run, value):
    schema = {"grp": {"env": value, "leaf": {"type": "string", "default": "v"}}}
    r = run(schema)
    assert_failure(r)
    assert "grp" in r.stderr


@pytest.mark.parametrize("value", ["note", 3, None, False, ["x"]])
def test_group_entry_must_be_object(run, value):
    schema = {"server": {"host": {"type": "string", "default": "h"}, "extra": value}}
    r = run(schema)
    assert_failure(r)
    assert "server" in r.stderr


@pytest.mark.parametrize("value", [3, None, ["string"], {"name": "string"}])
def test_non_string_type_field_makes_invalid_group(run, value):
    # A non-string 'type' does not make a parameter declaration; the object is a
    # group whose entries must all be objects, so this is a schema error.
    schema = {"svc": {"p": {"type": value, "default": "x"}}}
    r = run(schema)
    assert_failure(r)


def test_root_entry_must_be_object(run):
    r = run({"ok": {"type": "string", "default": "v"}, "bad": "string"})
    assert_failure(r)


def test_root_level_annotation_fails(run):
    r = run({"env": "CFGT_X", "ok": {"type": "string", "default": "v"}})
    assert_failure(r)
    assert "env" in r.stderr
