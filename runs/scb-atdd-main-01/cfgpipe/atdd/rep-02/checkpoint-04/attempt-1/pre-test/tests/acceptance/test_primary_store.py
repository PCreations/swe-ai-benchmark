"""Acceptance tests for the primary-store checkpoint.

A fake primary store runs in-process on 127.0.0.1 (ephemeral port).
"""

import json
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import PROGRAM, _base_env, assert_failure, assert_success, Result

P = "CFGPIPE_AT_"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence
        pass

    def do_GET(self):
        store = self.server.store
        parts = urlsplit(self.path)
        qs = parse_qs(parts.query, keep_blank_values=True)
        key = qs.get("key", [None])[0]
        with store.lock:
            store.requests.append({"path": parts.path, "key": key, "raw": self.path})
        if parts.path != "/v1/primary/kv" or key is None:
            self._send(400, b'{"error": "bad request"}')
            return
        if key in store.raw:
            status, body = store.raw[key]
            self._send(status, body)
            return
        if key in store.data:
            body = json.dumps({"found": True, "value": store.data[key], "version": 7})
            self._send(200, body.encode())
        else:
            self._send(404, b'{"found": false}')

    def _send(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FakeStore:
    def __init__(self):
        self.data = {}
        self.raw = {}
        self.requests = []
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.server.store = self
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def keys_requested(self):
        with self.lock:
            return [r["key"] for r in self.requests]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def store():
    s = FakeStore()
    yield s
    s.close()


@pytest.fixture
def cli(tmp_path):
    """Run cfgpipe with explicit global flags before the schema path."""

    def _run(schema, flags=(), args=(), env=None):
        schema_path = tmp_path / "schema.json"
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


def ps(store):
    return ["--primary-store", store.url]


def _closed_port_url():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"


# ---------------------------------------------------------------- examples

def test_example_primary_store_overrides_default(cli, store):
    store.data["app/port"] = "9090"
    schema = {
        "port": {"type": "integer", "default": "3000", "primary-store": "app/port"},
        "host": {"type": "string", "default": "localhost"},
    }
    data = assert_success(cli(schema, flags=ps(store)))
    assert data == {"port": "9090", "host": "localhost"}


def test_example_missing_key_falls_through(cli, store):
    schema = {"retries": {"type": "integer", "default": "3", "primary-store": "app/retries"}}
    data = assert_success(cli(schema, flags=ps(store)))
    assert data == {"retries": "3"}
    assert "app/retries" in store.keys_requested()


def test_example_missing_store_configuration_fatal(cli):
    schema = {"timeout": {"type": "float", "primary-store": "app/timeout"}}
    res = cli(schema)
    assert_failure(res)
    assert "timeout" in res.stderr


# ---------------------------------------------------------------- flag handling

def test_flag_optional_without_annotations(cli):
    schema = {"name": {"type": "string", "default": "myapp"}}
    assert assert_success(cli(schema)) == {"name": "myapp"}


def test_flag_accepted_without_annotations(cli, store):
    schema = {"name": {"type": "string", "default": "myapp"}}
    assert assert_success(cli(schema, flags=ps(store))) == {"name": "myapp"}
    assert store.keys_requested() == []


def test_flag_with_arg_candidates_after_schema(cli, store):
    store.data["k/port"] = "1111"
    schema = {
        "port": {"type": "integer", "primary-store": "k/port"},
        "name": {"type": "string", "arg": "name"},
    }
    data = assert_success(cli(schema, flags=ps(store), args=["--name=svc"]))
    assert data == {"port": "1111", "name": "svc"}


def test_missing_store_config_names_param_among_others(cli):
    schema = {
        "name": {"type": "string", "default": "x"},
        "retry_limit": {"type": "integer", "default": "3", "primary-store": "app/rl"},
    }
    res = cli(schema)
    assert_failure(res)
    assert "retry_limit" in res.stderr


def test_missing_store_config_fails_even_with_other_sources(cli):
    schema = {
        "port": {"type": "integer", "default": "1", "arg": "port", "primary-store": "app/port"},
    }
    res = cli(schema, args=["--port=5"])
    assert_failure(res)
    assert "port" in res.stderr


def test_missing_store_config_fails_before_resolution(cli):
    # A parse failure elsewhere must not be what is reported: setup fails first.
    schema = {
        "bad": {"type": "integer", "default": "notanint"},
        "zeta_param": {"type": "string", "primary-store": "app/zeta"},
    }
    res = cli(schema)
    assert_failure(res)
    assert "zeta_param" in res.stderr


# ---------------------------------------------------------------- priority

def test_primary_store_overrides_env_and_file(cli, store, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file\n")
    store.data["app/v"] = "from-store"
    schema = {
        "v": {
            "type": "string",
            "default": "d",
            "env": P + "V",
            "file": str(f),
            "primary-store": "app/v",
        }
    }
    data = assert_success(cli(schema, flags=ps(store), env={P + "V": "from-env"}))
    assert data == {"v": "from-store"}


def test_arg_overrides_primary_store(cli, store):
    store.data["app/v"] = "from-store"
    schema = {"v": {"type": "string", "default": "d", "primary-store": "app/v", "arg": "v"}}
    data = assert_success(cli(schema, flags=ps(store), args=["--v=from-arg"]))
    assert data == {"v": "from-arg"}


def test_missing_key_falls_through_to_file(cli, store, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"v": {"type": "string", "default": "d", "file": str(f), "primary-store": "app/v"}}
    assert assert_success(cli(schema, flags=ps(store))) == {"v": "from-file"}


def test_missing_key_falls_through_to_env(cli, store):
    schema = {"v": {"type": "string", "env": P + "V", "primary-store": "app/v"}}
    data = assert_success(cli(schema, flags=ps(store), env={P + "V": "e"}))
    assert data == {"v": "e"}


def test_primary_store_only_source(cli, store):
    store.data["only"] = "hello world"
    schema = {"s": {"type": "string", "primary-store": "only"}}
    assert assert_success(cli(schema, flags=ps(store))) == {"s": "hello world"}


def test_missing_key_no_other_source_unresolved(cli, store):
    schema = {"lonely": {"type": "string", "primary-store": "nope"}}
    res = cli(schema, flags=ps(store))
    assert_failure(res)
    assert "lonely" in res.stderr


def test_unannotated_param_not_looked_up(cli, store):
    store.data["a"] = "1"
    schema = {
        "a": {"type": "integer", "primary-store": "a"},
        "b": {"type": "string", "default": "x"},
    }
    data = assert_success(cli(schema, flags=ps(store)))
    assert data == {"a": "1", "b": "x"}
    assert set(store.keys_requested()) == {"a"}


def test_multiple_store_params(cli, store):
    store.data["config/port"] = "8500"
    store.data["config/debug"] = "yes"
    schema = {
        "port": {"type": "integer", "default": "8080", "env": P + "APP_PORT", "primary-store": "config/port"},
        "debug": {"type": "boolean", "default": "false", "primary-store": "config/debug"},
        "name": {"type": "string", "default": "myapp"},
    }
    data = assert_success(cli(schema, flags=ps(store), env={P + "APP_PORT": "1"}))
    assert data == {"port": "8500", "debug": "true", "name": "myapp"}


# ---------------------------------------------------------------- typing

def test_store_value_parsed_integer_normalized(cli, store):
    store.data["n"] = "+042"
    schema = {"n": {"type": "integer", "primary-store": "n"}}
    assert assert_success(cli(schema, flags=ps(store))) == {"n": "42"}


def test_store_value_parsed_float(cli, store):
    store.data["f"] = "2.5"
    schema = {"f": {"type": "float", "primary-store": "f"}}
    data = assert_success(cli(schema, flags=ps(store)))
    assert float(data["f"]) == 2.5


def test_store_value_parse_failure_fatal(cli, store):
    store.data["app/port"] = "not-a-number"
    schema = {
        "port": {"type": "integer", "default": "3000", "primary-store": "app/port"},
        "other": {"type": "string", "default": "x"},
    }
    res = cli(schema, flags=ps(store))
    assert_failure(res)
    assert "port" in res.stderr
    assert "primary-store" in res.stderr


def test_store_boolean_parse_failure_with_valid_default_fatal(cli, store):
    store.data["b"] = "maybe"
    schema = {"flag": {"type": "boolean", "default": "true", "primary-store": "b"}}
    res = cli(schema, flags=ps(store))
    assert_failure(res)
    assert "flag" in res.stderr
    assert "primary-store" in res.stderr


def test_version_ignored(cli, store):
    store.raw["v"] = (200, b'{"found": true, "value": "abc", "version": 99999}')
    schema = {"v": {"type": "string", "primary-store": "v"}}
    assert assert_success(cli(schema, flags=ps(store))) == {"v": "abc"}


def test_empty_string_value_present(cli, store):
    store.data["e"] = ""
    schema = {"e": {"type": "string", "default": "d", "primary-store": "e"}}
    assert assert_success(cli(schema, flags=ps(store))) == {"e": ""}


# ---------------------------------------------------------------- access contract

def test_request_path_and_key_encoding(cli, store):
    key = "app/my key&x=1?#%"
    store.data[key] = "ok"
    schema = {"v": {"type": "string", "primary-store": key}}
    assert assert_success(cli(schema, flags=ps(store))) == {"v": "ok"}
    with store.lock:
        reqs = list(store.requests)
    assert reqs, "no request reached the store"
    for r in reqs:
        assert r["path"] == "/v1/primary/kv"
        assert r["key"] == key


def test_unicode_key(cli, store):
    key = "app/café"
    store.data[key] = "v"
    schema = {"v": {"type": "string", "primary-store": key}}
    assert assert_success(cli(schema, flags=ps(store))) == {"v": "v"}


def test_server_error_is_fatal_not_fallthrough(cli, store):
    store.raw["k"] = (500, b'{"error": "boom"}')
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k"}}
    assert_failure(cli(schema, flags=ps(store)))


def test_other_non_200_status_is_fatal(cli, store):
    store.raw["k"] = (403, b'{"found": false}')
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k"}}
    assert_failure(cli(schema, flags=ps(store)))


def test_malformed_json_body_is_fatal(cli, store):
    store.raw["k"] = (200, b"this is not json")
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k"}}
    assert_failure(cli(schema, flags=ps(store)))


def test_200_missing_value_is_fatal(cli, store):
    store.raw["k"] = (200, b'{"found": true, "version": 1}')
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k"}}
    assert_failure(cli(schema, flags=ps(store)))


def test_200_non_string_value_is_fatal(cli, store):
    store.raw["k"] = (200, b'{"found": true, "value": 5, "version": 1}')
    schema = {"v": {"type": "integer", "default": "1", "primary-store": "k"}}
    assert_failure(cli(schema, flags=ps(store)))


def test_200_body_not_object_is_fatal(cli, store):
    store.raw["k"] = (200, b'["value"]')
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k"}}
    assert_failure(cli(schema, flags=ps(store)))


def test_network_error_is_fatal(cli):
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k"}}
    assert_failure(cli(schema, flags=["--primary-store", _closed_port_url()]))


# ---------------------------------------------------------------- schema validation

def test_duplicate_store_key_names_both_params(cli, store):
    store.data["shared"] = "1"
    schema = {
        "alpha_param": {"type": "string", "default": "a", "primary-store": "shared"},
        "beta_param": {"type": "string", "default": "b", "primary-store": "shared"},
    }
    res = cli(schema, flags=ps(store))
    assert_failure(res)
    assert "alpha_param" in res.stderr
    assert "beta_param" in res.stderr
    assert store.keys_requested() == []


def test_duplicate_store_key_fails_before_resolution(cli, store):
    schema = {
        "bad": {"type": "integer", "default": "notanint"},
        "alpha_param": {"type": "string", "primary-store": "dup"},
        "beta_param": {"type": "string", "primary-store": "dup"},
    }
    res = cli(schema, flags=ps(store))
    assert_failure(res)
    assert "alpha_param" in res.stderr
    assert "beta_param" in res.stderr


def test_distinct_store_keys_ok(cli, store):
    store.data["k1"] = "one"
    store.data["k2"] = "two"
    schema = {
        "a": {"type": "string", "primary-store": "k1"},
        "b": {"type": "string", "primary-store": "k2"},
    }
    assert assert_success(cli(schema, flags=ps(store))) == {"a": "one", "b": "two"}
