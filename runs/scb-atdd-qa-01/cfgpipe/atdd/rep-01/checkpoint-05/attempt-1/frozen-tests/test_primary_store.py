"""Checkpoint 2: network-backed primary store.

A fake primary store is served in-process on 127.0.0.1 (loopback only, an
ephemeral port), so no external network is used.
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


# ---------- fake primary store ----------

class FakeStore:
    def __init__(self):
        self.values = {}          # key -> string value (present keys)
        self.overrides = {}       # key -> (status, raw body bytes)
        self.requests = []        # list of (path, query dict)
        self.lock = threading.Lock()
        self.server = None
        self.thread = None

    @property
    def url(self):
        host, port = self.server.server_address[:2]
        return f"http://127.0.0.1:{port}"

    def set(self, key, value, version=1):
        self.values[key] = (value, version)

    def respond(self, key, status, body):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.overrides[key] = (status, body)

    def looked_up_keys(self):
        with self.lock:
            out = []
            for path, query in self.requests:
                out.extend(query.get("key", []))
            return out


def _make_handler(store):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status, body):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parts = urlsplit(self.path)
            query = parse_qs(parts.query, keep_blank_values=True)
            with store.lock:
                store.requests.append((parts.path, query))
            if parts.path != "/v1/primary/kv" or "key" not in query:
                self._send(400, b'{"error": "bad request"}')
                return
            key = query["key"][0]
            if key in store.overrides:
                status, body = store.overrides[key]
                self._send(status, body)
                return
            if key in store.values:
                value, version = store.values[key]
                body = json.dumps({"found": True, "value": value, "version": version})
                self._send(200, body.encode("utf-8"))
                return
            self._send(404, b'{"found": false}')

    return Handler


@pytest.fixture
def store():
    s = FakeStore()
    s.server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(s))
    s.server.daemon_threads = True
    s.thread = threading.Thread(target=s.server.serve_forever, daemon=True)
    s.thread.start()
    try:
        yield s
    finally:
        s.server.shutdown()
        s.server.server_close()


# ---------- runner with global flags before schema ----------

class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


@pytest.fixture
def cfg(tmp_path):
    def _run(schema, flags=(), args=(), env=None):
        schema_path = tmp_path / "schema.json"
        schema_path.write_text(json.dumps(schema))
        base = {k: v for k, v in os.environ.items() if not k.startswith("CFGT_")}
        # make sure no proxy interferes with loopback requests
        for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
                  "all_proxy", "ALL_PROXY"):
            base.pop(k, None)
        base["NO_PROXY"] = "*"
        base["no_proxy"] = "*"
        if env:
            base.update(env)
        proc = subprocess.run(
            [sys.executable, str(PROGRAM), *flags, str(schema_path), *args],
            capture_output=True,
            text=True,
            env=base,
            cwd=str(tmp_path),
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        return Result(proc)

    return _run


def assert_failure(r):
    assert r.returncode != 0, r.stdout
    assert r.stdout.strip() == ""
    assert r.stderr.strip() != ""


# ---------- Spec examples ----------

def test_example_store_overrides_default(cfg, store):
    store.set("app/port", "9090")
    schema = {
        "port": {"type": "integer", "default": "3000", "primary-store": "app/port"},
        "host": {"type": "string", "default": "localhost"},
    }
    r = cfg(schema, flags=["--primary-store", store.url])
    assert r.returncode == 0, r.stderr
    assert r.json() == {"port": 9090, "host": "localhost"}


def test_example_missing_key_falls_through(cfg, store):
    schema = {"retries": {"type": "integer", "default": "3", "primary-store": "app/retries"}}
    r = cfg(schema, flags=["--primary-store", store.url])
    assert r.returncode == 0, r.stderr
    assert r.json() == {"retries": 3}
    assert "app/retries" in store.looked_up_keys()


def test_example_missing_store_configuration_is_fatal(cfg):
    schema = {"timeout": {"type": "float", "primary-store": "app/timeout"}}
    r = cfg(schema)
    assert_failure(r)
    assert "timeout" in r.stderr


# ---------- Setup errors ----------

def test_missing_store_configuration_fatal_even_with_other_sources(cfg):
    schema = {
        "port": {"type": "integer", "default": "1", "arg": "port",
                 "primary-store": "app/port"},
        "name": {"type": "string", "default": "x"},
    }
    r = cfg(schema, args=["--port=5"])
    assert_failure(r)
    assert "port" in r.stderr


def test_flag_optional_without_annotations(cfg):
    schema = {"name": {"type": "string", "default": "myapp"}}
    r = cfg(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"name": "myapp"}


def test_flag_accepted_without_annotations(cfg, store):
    schema = {"name": {"type": "string", "default": "myapp"}}
    r = cfg(schema, flags=["--primary-store", store.url])
    assert r.returncode == 0, r.stderr
    assert r.json() == {"name": "myapp"}


def test_duplicate_primary_store_key_is_schema_error(cfg, store):
    store.set("config/shared", "1")
    schema = {
        "alpha": {"type": "integer", "default": "1", "primary-store": "config/shared"},
        "beta": {"type": "integer", "default": "2", "primary-store": "config/shared"},
        "gamma": {"type": "string", "default": "g"},
    }
    r = cfg(schema, flags=["--primary-store", store.url])
    assert_failure(r)
    assert "alpha" in r.stderr
    assert "beta" in r.stderr


def test_duplicate_primary_store_key_fails_without_flag(cfg):
    schema = {
        "alpha": {"type": "integer", "default": "1", "primary-store": "k"},
        "beta": {"type": "integer", "default": "2", "primary-store": "k"},
    }
    r = cfg(schema)
    assert_failure(r)
    assert "alpha" in r.stderr
    assert "beta" in r.stderr


# ---------- Priority ----------

def test_store_overrides_env_and_file(cfg, store, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file\n")
    store.set("svc/name", "from-store")
    schema = {"p": {"type": "string", "default": "d", "env": "CFGT_P",
                    "file": str(f), "primary-store": "svc/name"}}
    r = cfg(schema, flags=["--primary-store", store.url], env={"CFGT_P": "from-env"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": "from-store"}


def test_arg_overrides_store(cfg, store):
    store.set("svc/port", "9090")
    schema = {"port": {"type": "integer", "default": "1", "primary-store": "svc/port",
                       "arg": "port"}}
    r = cfg(schema, flags=["--primary-store", store.url], args=["--port=7070"])
    assert r.returncode == 0, r.stderr
    assert r.json() == {"port": 7070}


def test_missing_key_falls_through_to_file(cfg, store, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file\n")
    schema = {"p": {"type": "string", "default": "d", "env": "CFGT_P",
                    "file": str(f), "primary-store": "svc/absent"}}
    r = cfg(schema, flags=["--primary-store", store.url], env={"CFGT_P": "from-env"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": "from-file"}


def test_missing_key_falls_through_to_env(cfg, store):
    schema = {"p": {"type": "string", "default": "d", "env": "CFGT_P",
                    "primary-store": "svc/absent"}}
    r = cfg(schema, flags=["--primary-store", store.url], env={"CFGT_P": "from-env"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": "from-env"}


def test_store_only_source(cfg, store):
    store.set("svc/debug", "true")
    schema = {"debug": {"type": "boolean", "primary-store": "svc/debug"}}
    r = cfg(schema, flags=["--primary-store", store.url])
    assert r.returncode == 0, r.stderr
    assert r.json() == {"debug": True}


def test_missing_key_only_source_is_unresolved(cfg, store):
    schema = {"retries": {"type": "integer", "primary-store": "app/retries"}}
    r = cfg(schema, flags=["--primary-store", store.url])
    assert_failure(r)
    assert "retries" in r.stderr


def test_unannotated_parameter_not_looked_up(cfg, store):
    store.set("name", "from-store")
    store.set("svc/port", "9090")
    schema = {
        "name": {"type": "string", "default": "myapp"},
        "port": {"type": "integer", "default": "1", "primary-store": "svc/port"},
    }
    r = cfg(schema, flags=["--primary-store", store.url])
    assert r.returncode == 0, r.stderr
    assert r.json() == {"name": "myapp", "port": 9090}
    assert store.looked_up_keys() == ["svc/port"]


def test_multiple_parameters_from_store(cfg, store):
    store.set("config/port", "8081")
    store.set("config/debug", "true")
    schema = {
        "port": {"type": "integer", "default": "8080", "env": "CFGT_APP_PORT",
                 "primary-store": "config/port"},
        "debug": {"type": "boolean", "default": "false", "primary-store": "config/debug"},
        "name": {"type": "string", "default": "myapp"},
    }
    r = cfg(schema, flags=["--primary-store", store.url], env={"CFGT_APP_PORT": "1"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"port": 8081, "debug": True, "name": "myapp"}


def test_store_float_value_returned_as_json_number(cfg, store):
    store.set("svc/ratio", "1.5", version=42)
    schema = {"ratio": {"type": "float", "primary-store": "svc/ratio"}}
    r = cfg(schema, flags=["--primary-store", store.url])
    assert r.returncode == 0, r.stderr
    out = r.json()
    assert isinstance(out["ratio"], float)
    assert out["ratio"] == pytest.approx(1.5)
    assert "1.500000" in r.stdout


# ---------- Access contract ----------

def test_key_is_url_encoded(cfg, store):
    key = "app/my key&x=1+y?z#w%"
    store.set(key, "hello")
    schema = {"greeting": {"type": "string", "default": "d", "primary-store": key}}
    r = cfg(schema, flags=["--primary-store", store.url])
    assert r.returncode == 0, r.stderr
    assert r.json() == {"greeting": "hello"}
    assert store.looked_up_keys() == [key]
    assert all(path == "/v1/primary/kv" for path, _ in store.requests)


# ---------- Parse failures ----------

def test_store_parse_failure_is_fatal(cfg, store):
    store.set("svc/port", "abc")
    schema = {
        "port": {"type": "integer", "default": "1", "primary-store": "svc/port"},
        "name": {"type": "string", "default": "x"},
    }
    r = cfg(schema, flags=["--primary-store", store.url])
    assert_failure(r)
    assert "port" in r.stderr
    assert "primary-store" in r.stderr


def test_store_parse_failure_not_rescued_by_arg(cfg, store):
    store.set("svc/flag", "maybe")
    schema = {"flag": {"type": "boolean", "primary-store": "svc/flag", "arg": "flag"}}
    r = cfg(schema, flags=["--primary-store", store.url], args=["-flag=true"])
    assert_failure(r)
    assert "flag" in r.stderr
    assert "primary-store" in r.stderr


# ---------- Connector failures ----------

@pytest.mark.parametrize("status,body", [
    (500, '{"error": "boom"}'),
    (503, ''),
    (403, '{"found": false}'),
])
def test_non_200_status_is_fatal(cfg, store, status, body):
    store.respond("svc/port", status, body)
    schema = {"port": {"type": "integer", "default": "1", "primary-store": "svc/port"}}
    r = cfg(schema, flags=["--primary-store", store.url])
    assert_failure(r)


@pytest.mark.parametrize("body", [
    "not json at all",
    "",
    "[1, 2, 3]",
])
def test_malformed_200_response_is_fatal(cfg, store, body):
    store.respond("svc/port", 200, body)
    schema = {"port": {"type": "integer", "default": "1", "primary-store": "svc/port"}}
    r = cfg(schema, flags=["--primary-store", store.url])
    assert_failure(r)


def test_network_error_is_fatal(cfg):
    # Bound but not listening: connections are refused.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    try:
        schema = {"port": {"type": "integer", "default": "1",
                           "primary-store": "svc/port"}}
        r = cfg(schema, flags=["--primary-store", f"http://127.0.0.1:{port}"])
        assert_failure(r)
    finally:
        sock.close()


def test_connector_failure_not_treated_as_missing_even_with_arg(cfg, store):
    store.respond("svc/port", 500, '{"error": "boom"}')
    schema = {"port": {"type": "integer", "default": "1", "primary-store": "svc/port",
                       "arg": "port"}}
    r = cfg(schema, flags=["--primary-store", store.url], args=["--port=5"])
    assert_failure(r)


# ---------- Backward compatibility ----------

def test_schema_first_still_works_with_args(cfg):
    schema = {"p": {"type": "string", "default": "d", "arg": "p"}}
    r = cfg(schema, args=["--p=x"])
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": "x"}
