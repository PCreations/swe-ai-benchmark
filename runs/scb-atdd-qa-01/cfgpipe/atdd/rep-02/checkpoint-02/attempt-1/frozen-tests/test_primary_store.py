"""Acceptance tests for the primary store (checkpoint 2).

A fake primary store is served from an in-process HTTP server bound to
127.0.0.1 on an ephemeral port (loopback only, no external network).

Priority: default < env < file < primary-store < arg.
"""
import json
import os
import socket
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


def assert_failure(res):
    assert res.returncode != 0, res.stdout
    assert res.stdout.strip() == "", f"stdout must be empty on failure: {res.stdout!r}"
    assert res.stderr.strip() != ""


# ---------------------------------------------------------------- fake store


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence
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
        elif key in srv.responses:
            status, body = srv.responses[key]
        elif key in srv.values:
            status = 200
            body = json.dumps({"found": True, "value": srv.values[key], "version": 7}).encode()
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
    srv.values = {}       # key -> string value (200 found)
    srv.responses = {}    # key -> (status, raw body bytes) override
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
    """Run cfgpipe: pc(schema, args_after_schema..., flags=[...], env={...})."""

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


def _closed_port_url():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return "http://127.0.0.1:%d" % port


# ---------------------------------------------------------------- spec examples


def test_example_primary_store_overrides_default(pc, store):
    store.values["app/port"] = "9090"
    schema = {
        "port": {"type": "integer", "default": "3000", "primary-store": "app/port"},
        "host": {"type": "string", "default": "localhost"},
    }
    res = pc(schema, flags=["--primary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": "9090", "host": "localhost"}


def test_example_missing_key_falls_through(pc, store):
    schema = {"retries": {"type": "integer", "default": "3", "primary-store": "app/retries"}}
    res = pc(schema, flags=["--primary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"retries": "3"}
    assert any(q.get("key") == ["app/retries"] for _, q in store.requests)


def test_example_missing_store_configuration_is_fatal(pc):
    schema = {"timeout": {"type": "float", "primary-store": "app/timeout"}}
    res = pc(schema)
    assert_failure(res)
    assert "timeout" in res.stderr


def test_missing_store_configuration_fatal_even_with_other_sources(pc):
    schema = {
        "name": {"type": "string", "default": "myapp"},
        "debug": {"type": "boolean", "default": "false", "primary-store": "config/debug"},
    }
    res = pc(schema, "--debug=true")
    assert_failure(res)
    assert "debug" in res.stderr


def test_flag_optional_when_no_parameter_declares_primary_store(pc, store):
    schema = {"name": {"type": "string", "default": "myapp"}}
    res = pc(schema)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"name": "myapp"}
    res = pc(schema, flags=["--primary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"name": "myapp"}


# ---------------------------------------------------------------- priority


def test_primary_store_overrides_env_and_file(pc, store, tmp_path):
    f = tmp_path / "port.txt"
    f.write_text("7000\n")
    store.values["config/port"] = "9999"
    schema = {
        "port": {"type": "integer", "default": "8080", "env": P + "APP_PORT",
                 "file": str(f), "primary-store": "config/port"},
    }
    res = pc(schema, flags=["--primary-store", store.url], env={P + "APP_PORT": "5000"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": "9999"}


def test_arg_overrides_primary_store(pc, store):
    store.values["config/port"] = "9999"
    schema = {"port": {"type": "integer", "default": "8080",
                       "primary-store": "config/port", "arg": "port"}}
    res = pc(schema, "--port=1234", flags=["--primary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": "1234"}


def test_missing_key_falls_through_to_env(pc, store):
    schema = {"port": {"type": "integer", "default": "8080", "env": P + "APP_PORT",
                       "primary-store": "config/port"}}
    res = pc(schema, flags=["--primary-store", store.url], env={P + "APP_PORT": "5000"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": "5000"}


def test_primary_store_as_only_source(pc, store):
    store.values["svc/name"] = "hello world"
    schema = {"name": {"type": "string", "primary-store": "svc/name"}}
    res = pc(schema, flags=["--primary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"name": "hello world"}


def test_missing_key_without_other_source_is_unresolved(pc, store):
    schema = {"secret": {"type": "string", "primary-store": "svc/secret"}}
    res = pc(schema, flags=["--primary-store", store.url])
    assert_failure(res)
    assert "secret" in res.stderr


def test_multiple_parameters_and_types(pc, store):
    store.values["config/port"] = "9090"
    store.values["config/debug"] = "true"
    schema = {
        "port": {"type": "integer", "default": "8080", "env": P + "APP_PORT",
                 "primary-store": "config/port"},
        "debug": {"type": "boolean", "default": "false", "primary-store": "config/debug"},
        "name": {"type": "string", "default": "myapp"},
    }
    res = pc(schema, flags=["--primary-store", store.url])
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out == {"port": "9090", "debug": "true", "name": "myapp"}
    assert all(isinstance(v, str) for v in out.values())


# ---------------------------------------------------------------- parse errors


def test_primary_store_parse_error_is_fatal(pc, store):
    store.values["config/port"] = "not-a-number"
    schema = {"port": {"type": "integer", "default": "8080", "arg": "port",
                       "primary-store": "config/port"}}
    res = pc(schema, "--port=1234", flags=["--primary-store", store.url])
    assert_failure(res)
    assert "port" in res.stderr
    assert "primary-store" in res.stderr


# ---------------------------------------------------------------- access contract


def test_key_is_url_encoded(pc, store):
    key = "app/my key&x=1?#%"
    store.values[key] = "ok"
    schema = {"v": {"type": "string", "default": "fallback", "primary-store": key}}
    res = pc(schema, flags=["--primary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "ok"}
    assert ("/v1/primary/kv", {"key": [key]}) in store.requests


def test_only_value_participates(pc, store):
    store.responses["k/num"] = (
        200, json.dumps({"found": True, "value": "42", "version": 99}).encode())
    schema = {"num": {"type": "integer", "default": "1", "primary-store": "k/num"}}
    res = pc(schema, flags=["--primary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"num": "42"}


@pytest.mark.parametrize("status", [500, 503, 400, 403])
def test_non_200_status_is_fatal(pc, store, status):
    store.responses["config/port"] = (status, b'{"error": "boom"}')
    schema = {"port": {"type": "integer", "default": "8080", "primary-store": "config/port"}}
    res = pc(schema, flags=["--primary-store", store.url])
    assert_failure(res)


@pytest.mark.parametrize("body", [
    b"this is not json",
    b"",
    b"[1, 2, 3]",
    b'{"found": true}',
    b'{"found": true, "value": 9090, "version": 1}',
])
def test_malformed_200_response_is_fatal(pc, store, body):
    store.responses["config/port"] = (200, body)
    schema = {"port": {"type": "integer", "default": "8080", "primary-store": "config/port"}}
    res = pc(schema, flags=["--primary-store", store.url])
    assert_failure(res)


def test_network_error_is_fatal(pc):
    schema = {"port": {"type": "integer", "default": "8080", "primary-store": "config/port"}}
    res = pc(schema, flags=["--primary-store", _closed_port_url()])
    assert_failure(res)


# ---------------------------------------------------------------- schema errors


def test_duplicate_primary_store_key_is_schema_error(pc, store):
    store.values["shared/key"] = "1"
    schema = {
        "alpha": {"type": "integer", "default": "1", "primary-store": "shared/key"},
        "middle": {"type": "string", "default": "m"},
        "beta": {"type": "integer", "default": "2", "primary-store": "shared/key"},
    }
    res = pc(schema, flags=["--primary-store", store.url])
    assert_failure(res)
    assert "alpha" in res.stderr
    assert "beta" in res.stderr
    assert store.requests == []  # fails before resolution


def test_duplicate_primary_store_key_without_flag(pc):
    schema = {
        "alpha": {"type": "string", "primary-store": "dup"},
        "beta": {"type": "string", "primary-store": "dup"},
    }
    res = pc(schema)
    assert_failure(res)
    assert "alpha" in res.stderr
    assert "beta" in res.stderr


def test_missing_flag_fails_before_resolution(pc):
    # A parse error in another parameter would be reported during resolution;
    # setup must fail first and name the primary-store parameter.
    schema = {
        "bad": {"type": "integer", "default": "oops"},
        "remote": {"type": "string", "default": "x", "primary-store": "r/key"},
    }
    res = pc(schema)
    assert_failure(res)
    assert "remote" in res.stderr


# ---------------------------------------------------------------- CLI shape


def test_global_flag_before_schema_with_args_after(pc, store):
    store.values["config/port"] = "9090"
    schema = {
        "port": {"type": "integer", "primary-store": "config/port"},
        "host": {"type": "string", "default": "localhost", "arg": "host"},
    }
    res = pc(schema, "--host=example.org", flags=["--primary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": "9090", "host": "example.org"}
