"""Acceptance tests for cfgpipe checkpoint 2: primary store.

A fake primary-store HTTP server is started on 127.0.0.1 (ephemeral port)
for each test that needs one. The program is driven only through
`python cfgpipe.py`.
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
TIMEOUT = 30
P = "CFGPIPE_AT_"


# ---------------------------------------------------------------- fake store


class FakeStore:
    """Serves GET /v1/primary/kv?key=... from an in-memory table.

    `entries` maps key -> string value (present).
    `responses` maps key -> (status, raw_body) to force specific replies.
    `default_response` (status, raw_body) overrides every reply when set.
    Keys not in either table get 404 {"found": false}.
    """

    def __init__(self):
        self.entries = {}
        self.responses = {}
        self.default_response = None
        self.requests = []  # list of (path, query_dict)
        self._lock = threading.Lock()
        store = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                parts = urlsplit(self.path)
                query = parse_qs(parts.query, keep_blank_values=True)
                with store._lock:
                    store.requests.append((parts.path, query))
                status, body = store._reply(parts.path, query)
                data = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _reply(self, path, query):
        if self.default_response is not None:
            return self.default_response
        if path != "/v1/primary/kv" or len(query.get("key", [])) != 1:
            return 400, json.dumps({"error": "bad request"})
        key = query["key"][0]
        if key in self.responses:
            return self.responses[key]
        if key in self.entries:
            return 200, json.dumps({"found": True, "value": self.entries[key], "version": 7})
        return 404, json.dumps({"found": False})

    def keys_requested(self):
        with self._lock:
            return [q.get("key", [None])[0] for _, q in self.requests]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def store():
    s = FakeStore()
    try:
        yield s
    finally:
        s.close()


def closed_port_url():
    # Bind then release a port so nothing is listening on it.
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return "http://127.0.0.1:%d" % port


# ---------------------------------------------------------------- helpers


def run(tmp_path, schema, args=(), flags=(), env=None):
    schema_path = tmp_path / "schema.json"
    schema_path.write_text(json.dumps(schema))
    base = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    if env:
        base.update(env)
    return subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(schema_path), *args],
        cwd=str(tmp_path),
        env=base,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    data = json.loads(proc.stdout)
    assert isinstance(data, dict)
    for v in data.values():
        assert isinstance(v, str), f"non-string leaf {v!r}"
    return data


def fails(proc):
    assert proc.returncode != 0, f"expected failure, stdout={proc.stdout!r}"
    assert proc.stdout.strip() == "", f"stdout must be empty on failure: {proc.stdout!r}"
    assert proc.stderr.strip() != "", "expected an error message on stderr"
    return proc.stderr


def ps(url):
    return ["--primary-store", url]


# ---------------------------------------------------------------- spec examples


def test_example_store_overrides_default(tmp_path, store):
    store.entries["app/port"] = "9090"
    schema = {
        "port": {"type": "integer", "default": "3000", "primary-store": "app/port"},
        "host": {"type": "string", "default": "localhost"},
    }
    data = ok(run(tmp_path, schema, flags=ps(store.url)))
    assert data == {"port": "9090", "host": "localhost"}


def test_example_missing_key_falls_through(tmp_path, store):
    schema = {"retries": {"type": "integer", "default": "3", "primary-store": "app/retries"}}
    data = ok(run(tmp_path, schema, flags=ps(store.url)))
    assert data == {"retries": "3"}
    assert store.keys_requested() == ["app/retries"]


def test_example_missing_store_configuration_is_fatal(tmp_path):
    schema = {"timeout": {"type": "float", "primary-store": "app/timeout"}}
    err = fails(run(tmp_path, schema))
    assert "timeout" in err


# ---------------------------------------------------------------- priority


def test_store_overrides_env(tmp_path, store):
    store.entries["k/v"] = "from-store"
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "primary-store": "k/v"}}
    data = ok(run(tmp_path, schema, flags=ps(store.url), env={P + "V": "from-env"}))
    assert data == {"v": "from-store"}


def test_store_overrides_file(tmp_path, store):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    store.entries["k/v"] = "from-store"
    schema = {
        "v": {
            "type": "string",
            "default": "d",
            "env": P + "V",
            "file": str(f),
            "primary-store": "k/v",
        }
    }
    data = ok(run(tmp_path, schema, flags=ps(store.url), env={P + "V": "from-env"}))
    assert data == {"v": "from-store"}


def test_arg_overrides_store(tmp_path, store):
    store.entries["k/port"] = "9090"
    schema = {"port": {"type": "integer", "default": "1", "primary-store": "k/port", "arg": "port"}}
    data = ok(run(tmp_path, schema, ["--port=7070"], flags=ps(store.url)))
    assert data == {"port": "7070"}


def test_missing_key_falls_through_to_file(tmp_path, store):
    f = tmp_path / "v.txt"
    f.write_text("from-file\n")
    schema = {"v": {"type": "string", "default": "d", "file": str(f), "primary-store": "k/none"}}
    assert ok(run(tmp_path, schema, flags=ps(store.url))) == {"v": "from-file"}


def test_missing_key_falls_through_to_env(tmp_path, store):
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "primary-store": "k/none"}}
    data = ok(run(tmp_path, schema, flags=ps(store.url), env={P + "V": "e"}))
    assert data == {"v": "e"}


def test_store_only_source(tmp_path, store):
    store.entries["only"] = "hello world"
    schema = {"s": {"type": "string", "primary-store": "only"}}
    assert ok(run(tmp_path, schema, flags=ps(store.url))) == {"s": "hello world"}


def test_missing_key_with_no_other_source_is_unresolved(tmp_path, store):
    schema = {
        "ok": {"type": "string", "default": "x"},
        "ghost": {"type": "string", "primary-store": "k/ghost"},
    }
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    assert "ghost" in err


def test_mixed_parameters(tmp_path, store):
    store.entries["config/port"] = "8443"
    store.entries["config/debug"] = "yes"
    schema = {
        "port": {"type": "integer", "default": "8080", "env": P + "APP_PORT", "primary-store": "config/port"},
        "debug": {"type": "boolean", "default": "false", "primary-store": "config/debug"},
        "name": {"type": "string", "default": "myapp"},
    }
    data = ok(run(tmp_path, schema, flags=ps(store.url), env={P + "APP_PORT": "1234"}))
    assert data == {"port": "8443", "debug": "true", "name": "myapp"}
    assert sorted(store.keys_requested()) == ["config/debug", "config/port"]


def test_store_value_type_normalized(tmp_path, store):
    store.entries["b"] = "TRUE"
    store.entries["n"] = "-42"
    store.entries["f"] = "2.5"
    schema = {
        "b": {"type": "boolean", "primary-store": "b"},
        "n": {"type": "integer", "primary-store": "n"},
        "f": {"type": "float", "primary-store": "f"},
    }
    data = ok(run(tmp_path, schema, flags=ps(store.url)))
    assert data["b"] == "true"
    assert data["n"] == "-42"
    assert float(data["f"]) == 2.5


def test_store_value_is_string_leaf(tmp_path, store):
    store.entries["k"] = "12"
    schema = {"n": {"type": "integer", "primary-store": "k"}}
    proc = run(tmp_path, schema, flags=ps(store.url))
    ok(proc)
    assert json.loads(proc.stdout)["n"] == "12"


def test_empty_string_store_value_is_present(tmp_path, store):
    store.entries["k"] = ""
    schema = {"s": {"type": "string", "default": "d", "primary-store": "k"}}
    assert ok(run(tmp_path, schema, flags=ps(store.url))) == {"s": ""}


# ---------------------------------------------------------------- request shape


def test_request_path_and_url_encoded_key(tmp_path, store):
    key = "a b/c&d=e?f%g+h"
    store.entries[key] = "val"
    schema = {"s": {"type": "string", "primary-store": key}}
    assert ok(run(tmp_path, schema, flags=ps(store.url))) == {"s": "val"}
    assert store.requests, "no request made"
    for path, query in store.requests:
        assert path == "/v1/primary/kv"
        assert query == {"key": [key]}


def test_only_declared_parameters_are_looked_up(tmp_path, store):
    store.entries["x"] = "1"
    schema = {
        "a": {"type": "integer", "primary-store": "x"},
        "b": {"type": "string", "default": "y"},
    }
    ok(run(tmp_path, schema, flags=ps(store.url)))
    assert set(store.keys_requested()) == {"x"}


# ---------------------------------------------------------------- parse failure


def test_store_parse_failure_is_fatal(tmp_path, store):
    store.entries["k/port"] = "not-a-number"
    schema = {
        "port": {"type": "integer", "default": "3000", "primary-store": "k/port"},
        "host": {"type": "string", "default": "h"},
    }
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    assert "port" in err
    assert "primary-store" in err


def test_store_parse_failure_not_rescued_by_arg(tmp_path, store):
    store.entries["k/flag"] = "maybe"
    schema = {"flag": {"type": "boolean", "default": "false", "primary-store": "k/flag", "arg": "flag"}}
    err = fails(run(tmp_path, schema, ["--flag=true"], flags=ps(store.url)))
    assert "flag" in err
    assert "primary-store" in err


# ---------------------------------------------------------------- connector failures


@pytest.mark.parametrize("status", [500, 503, 403, 400])
def test_non_200_non_404_status_is_fatal(tmp_path, store, status):
    store.responses["k"] = (status, json.dumps({"error": "boom"}))
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k"}}
    fails(run(tmp_path, schema, flags=ps(store.url)))


@pytest.mark.parametrize(
    "body",
    [
        "this is not json",
        "",
        "[]",
        json.dumps({"found": True}),
        json.dumps({"found": True, "value": 9090, "version": 1}),
        json.dumps({"value": "x", "version": 1}),
    ],
)
def test_malformed_200_response_is_fatal(tmp_path, store, body):
    store.responses["k"] = (200, body)
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k"}}
    fails(run(tmp_path, schema, flags=ps(store.url)))


def test_network_error_is_fatal(tmp_path):
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k"}}
    fails(run(tmp_path, schema, flags=ps(closed_port_url())))


def test_connector_failure_does_not_fall_through_to_arg(tmp_path, store):
    store.responses["k"] = (500, "{}")
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k", "arg": "v"}}
    fails(run(tmp_path, schema, ["--v=x"], flags=ps(store.url)))


# ---------------------------------------------------------------- setup / schema errors


def test_missing_flag_names_affected_parameter(tmp_path):
    schema = {
        "plain": {"type": "string", "default": "x"},
        "remote_timeout": {"type": "float", "default": "1.5", "primary-store": "app/timeout"},
    }
    err = fails(run(tmp_path, schema))
    assert "remote_timeout" in err


def test_missing_flag_fails_even_if_arg_given(tmp_path):
    schema = {"port": {"type": "integer", "default": "1", "primary-store": "k", "arg": "port"}}
    err = fails(run(tmp_path, schema, ["--port=5"]))
    assert "port" in err


def test_flag_optional_when_no_parameter_uses_store(tmp_path):
    schema = {"v": {"type": "string", "default": "d"}}
    assert ok(run(tmp_path, schema)) == {"v": "d"}


def test_flag_accepted_when_no_parameter_uses_store(tmp_path, store):
    schema = {"v": {"type": "string", "default": "d", "arg": "v"}}
    assert ok(run(tmp_path, schema, ["--v=z"], flags=ps(store.url))) == {"v": "z"}


def test_duplicate_store_key_is_schema_error(tmp_path, store):
    store.entries["shared/key"] = "1"
    schema = {
        "alpha_param": {"type": "integer", "default": "1", "primary-store": "shared/key"},
        "beta_param": {"type": "integer", "default": "2", "primary-store": "shared/key"},
    }
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    assert "alpha_param" in err
    assert "beta_param" in err
    assert store.keys_requested() == [], "must fail before resolution"


def test_duplicate_store_key_without_flag_fails(tmp_path):
    schema = {
        "alpha_param": {"type": "integer", "default": "1", "primary-store": "dup"},
        "beta_param": {"type": "integer", "default": "2", "primary-store": "dup"},
    }
    fails(run(tmp_path, schema))


def test_distinct_store_keys_ok(tmp_path, store):
    store.entries["k1"] = "1"
    store.entries["k2"] = "2"
    schema = {
        "a": {"type": "integer", "primary-store": "k1"},
        "b": {"type": "integer", "primary-store": "k2"},
    }
    assert ok(run(tmp_path, schema, flags=ps(store.url))) == {"a": "1", "b": "2"}


# ---------------------------------------------------------------- global flags vs arg candidates


def test_global_flag_before_schema_with_arg_candidates(tmp_path, store):
    store.entries["k/port"] = "9090"
    schema = {
        "port": {"type": "integer", "primary-store": "k/port"},
        "name": {"type": "string", "default": "n", "arg": "name"},
    }
    data = ok(run(tmp_path, schema, ["--name=svc", "-other=1"], flags=ps(store.url)))
    assert data == {"port": "9090", "name": "svc"}
