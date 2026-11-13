"""Acceptance tests for the network-backed primary store."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import assert_failure


class MockStore:
    """In-process fake of the primary-store HTTP API.

    ``entries`` maps key -> value (string) for present keys.
    ``overrides`` maps key -> (status, raw_body_bytes) for custom responses.
    Keys in neither are reported as missing (404, {"found": false}).
    """

    def __init__(self):
        self.entries = {}
        self.overrides = {}
        self.requests = []  # list of (path, query-dict)
        self.lock = threading.Lock()
        store = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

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
                elif key in store.entries:
                    body = json.dumps(
                        {"found": True, "value": store.entries[key], "version": 7}
                    ).encode()
                    self._send(200, body)
                else:
                    self._send(404, b'{"found": false}')

            def _send(self, status, body):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def keys_requested(self):
        with self.lock:
            return [q["key"][0] for _, q in self.requests if "key" in q]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def store():
    s = MockStore()
    try:
        yield s
    finally:
        s.close()


def closed_port_url():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return "http://127.0.0.1:%d" % port


def ps(store):
    return ("--primary-store", store.url)


# ---------------------------------------------------------------- examples


def test_example_primary_store_overrides_default(run, store):
    store.entries["app/port"] = "9090"
    schema = {
        "port": {"type": "integer", "default": "3000", "primary-store": "app/port"},
        "host": {"type": "string", "default": "localhost"},
    }
    res = run(schema, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": "9090", "host": "localhost"}


def test_example_missing_key_falls_through(run, store):
    schema = {"retries": {"type": "integer", "default": "3", "primary-store": "app/retries"}}
    res = run(schema, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"retries": "3"}
    assert "app/retries" in store.keys_requested()


def test_example_missing_store_configuration_is_fatal(run):
    schema = {"timeout": {"type": "float", "primary-store": "app/timeout"}}
    res = run(schema)
    assert_failure(res)
    assert "timeout" in res.stderr
    assert res.stdout.strip() == ""


# ---------------------------------------------------------------- flag handling


def test_flag_optional_when_no_parameter_uses_store(run):
    schema = {"name": {"type": "string", "default": "myapp"}}
    res = run(schema)
    assert res.returncode == 0, res.stderr
    assert res.json() == {"name": "myapp"}


def test_flag_accepted_when_no_parameter_uses_store(run, store):
    schema = {"name": {"type": "string", "default": "myapp"}}
    res = run(schema, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"name": "myapp"}


def test_arg_candidates_still_work_after_global_flag(run, store):
    store.entries["k/v"] = "from-store"
    schema = {
        "v": {"type": "string", "primary-store": "k/v", "arg": "v"},
        "w": {"type": "string", "arg": "w"},
    }
    res = run(schema, "--w=hello", flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "from-store", "w": "hello"}


def test_missing_configuration_fatal_even_with_default(run):
    schema = {
        "port": {"type": "integer", "default": "8080", "primary-store": "config/port"},
        "name": {"type": "string", "default": "myapp"},
    }
    res = run(schema)
    assert_failure(res)
    assert "port" in res.stderr
    assert res.stdout.strip() == ""


def test_missing_configuration_fatal_even_when_arg_given(run):
    schema = {"port": {"type": "integer", "primary-store": "config/port", "arg": "port"}}
    res = run(schema, "--port=1")
    assert_failure(res)
    assert "port" in res.stderr


# ---------------------------------------------------------------- priority


def test_store_overrides_env_and_file(run, store, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    store.entries["cfg/v"] = "from-store"
    schema = {
        "v": {
            "type": "string",
            "default": "d",
            "env": "CFGT_V",
            "file": str(f),
            "primary-store": "cfg/v",
        }
    }
    res = run(schema, env={"CFGT_V": "from-env"}, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "from-store"}


def test_arg_overrides_store(run, store):
    store.entries["cfg/v"] = "from-store"
    schema = {"v": {"type": "string", "primary-store": "cfg/v", "arg": "v"}}
    res = run(schema, "-v=from-arg", flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "from-arg"}


def test_missing_key_falls_through_to_file(run, store, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {
        "v": {"type": "string", "env": "CFGT_V", "file": str(f), "primary-store": "cfg/v"}
    }
    res = run(schema, env={"CFGT_V": "from-env"}, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "from-file"}


def test_missing_key_falls_through_to_env(run, store):
    schema = {"v": {"type": "string", "default": "d", "env": "CFGT_V", "primary-store": "cfg/v"}}
    res = run(schema, env={"CFGT_V": "from-env"}, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "from-env"}


def test_missing_key_with_no_other_source_is_unresolved(run, store):
    schema = {
        "a": {"type": "string", "primary-store": "cfg/a"},
        "b": {"type": "string", "default": "x"},
    }
    res = run(schema, flags=ps(store))
    assert_failure(res)
    assert "a" in res.stderr


def test_store_only_parameter_resolves(run, store):
    store.entries["cfg/only"] = "value with spaces"
    schema = {"only": {"type": "string", "primary-store": "cfg/only"}}
    res = run(schema, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"only": "value with spaces"}


def test_multiple_parameters_from_store(run, store):
    store.entries["config/port"] = "9000"
    store.entries["config/debug"] = "true"
    schema = {
        "port": {"type": "integer", "default": "8080", "env": "CFGT_APP_PORT",
                 "primary-store": "config/port"},
        "debug": {"type": "boolean", "default": "false", "primary-store": "config/debug"},
        "name": {"type": "string", "default": "myapp"},
    }
    res = run(schema, env={"CFGT_APP_PORT": "1"}, flags=ps(store))
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out == {"port": "9000", "debug": "true", "name": "myapp"}
    assert all(isinstance(v, str) for v in out.values())


def test_store_float_value_output_is_string(run, store):
    store.entries["cfg/t"] = "1.5"
    schema = {"t": {"type": "float", "primary-store": "cfg/t"}}
    res = run(schema, flags=ps(store))
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert isinstance(out["t"], str)
    assert float(out["t"]) == 1.5


# ---------------------------------------------------------------- access contract


def test_key_is_url_encoded(run, store):
    key = "app/a b&c=d?e#f+g%h"
    store.entries[key] = "ok"
    schema = {"v": {"type": "string", "primary-store": key}}
    res = run(schema, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "ok"}
    assert key in store.keys_requested()


def test_request_uses_kv_endpoint(run, store):
    store.entries["cfg/v"] = "x"
    schema = {"v": {"type": "string", "primary-store": "cfg/v"}}
    res = run(schema, flags=ps(store))
    assert res.returncode == 0, res.stderr
    paths = [p for p, _ in store.requests]
    assert paths and all(p == "/v1/primary/kv" for p in paths)


def test_version_field_ignored(run, store):
    store.overrides["cfg/v"] = (
        200, json.dumps({"found": True, "value": "42", "version": 123456}).encode()
    )
    schema = {"v": {"type": "integer", "default": "1", "primary-store": "cfg/v"}}
    res = run(schema, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"v": "42"}


# ---------------------------------------------------------------- parse failure


def test_store_parse_failure_is_fatal(run, store):
    store.entries["cfg/port"] = "not-a-number"
    schema = {
        "port": {"type": "integer", "default": "8080", "primary-store": "cfg/port"},
        "name": {"type": "string", "default": "x"},
    }
    res = run(schema, flags=ps(store))
    assert_failure(res)
    assert "port" in res.stderr
    assert "primary-store" in res.stderr
    assert res.stdout.strip() == ""


def test_store_parse_failure_boolean(run, store):
    store.entries["cfg/debug"] = "maybe"
    schema = {"debug": {"type": "boolean", "default": "false", "primary-store": "cfg/debug"}}
    res = run(schema, flags=ps(store))
    assert_failure(res)
    assert "debug" in res.stderr
    assert "primary-store" in res.stderr


# ---------------------------------------------------------------- connector failures


@pytest.mark.parametrize(
    "status,body",
    [
        (500, b'{"error": "internal"}'),
        (503, b""),
        (403, b'{"found": false}'),
        (200, b"this is not json"),
        (200, b'{"found": true}'),
        (200, b'{"found": true, "value": 9090, "version": 1}'),
        (200, b"[1, 2, 3]"),
    ],
    ids=[
        "500", "503-empty", "403", "200-not-json", "200-no-value",
        "200-non-string-value", "200-array",
    ],
)
def test_connector_failure_is_fatal(run, store, status, body):
    store.overrides["cfg/port"] = (status, body)
    schema = {"port": {"type": "integer", "default": "8080", "primary-store": "cfg/port"}}
    res = run(schema, flags=ps(store))
    assert_failure(res)
    assert res.stdout.strip() == ""


def test_network_error_is_fatal(run):
    schema = {"port": {"type": "integer", "default": "8080", "primary-store": "cfg/port"}}
    res = run(schema, flags=("--primary-store", closed_port_url()))
    assert_failure(res)
    assert res.stdout.strip() == ""


def test_connector_failure_not_overridden_by_arg_elsewhere(run, store):
    store.overrides["cfg/a"] = (500, b"{}")
    schema = {
        "a": {"type": "string", "default": "x", "primary-store": "cfg/a"},
        "b": {"type": "string", "arg": "b"},
    }
    res = run(schema, "--b=1", flags=ps(store))
    assert_failure(res)


# ---------------------------------------------------------------- schema validation


def test_duplicate_store_key_is_schema_error(run, store):
    store.entries["shared/key"] = "v"
    schema = {
        "alpha": {"type": "string", "default": "a", "primary-store": "shared/key"},
        "beta": {"type": "string", "default": "b", "primary-store": "shared/key"},
    }
    res = run(schema, flags=ps(store))
    assert_failure(res)
    assert "alpha" in res.stderr
    assert "beta" in res.stderr
    assert res.stdout.strip() == ""
    assert store.keys_requested() == []


def test_distinct_store_keys_are_fine(run, store):
    store.entries["k/1"] = "one"
    store.entries["k/2"] = "two"
    schema = {
        "a": {"type": "string", "primary-store": "k/1"},
        "b": {"type": "string", "primary-store": "k/2"},
    }
    res = run(schema, flags=ps(store))
    assert res.returncode == 0, res.stderr
    assert res.json() == {"a": "one", "b": "two"}
