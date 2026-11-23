"""Acceptance tests for checkpoint 4: watch mode, change events, primary-store
runtime monitoring and the poll-based secondary store.

Fake stores are in-process HTTP servers bound to 127.0.0.1 on ephemeral ports.
Runtime behaviour is scripted per request (not per wall-clock time); stale /
duplicate updates are verified with a later "sentinel" update so that tests
never depend on timing: if the stale update had produced output, it would be
observed before the sentinel's event.
"""
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"
P = "CFGPIPE_T_"
PROXY_VARS = {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
LINE_TIMEOUT = 20.0


# ---------------------------------------------------------------- fake stores


def _send(handler, status, body):
    if not isinstance(body, bytes):
        body = json.dumps(body).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        srv = self.server
        parts = urlsplit(self.path)
        query = parse_qs(parts.query, keep_blank_values=True)
        with srv.lock:
            srv.requests.append(("GET", parts.path, query, None))
        if parts.path == "/v1/primary/kv":
            key = query.get("key", [None])[0]
            if key in srv.primary:
                value, version = srv.primary[key]
                return _send(self, 200, {"found": True, "value": value, "version": version})
            return _send(self, 404, {"found": False})
        if parts.path == "/v1/primary/watch":
            return self._watch(query)
        if parts.path == "/v1/secondary/kv":
            key = query.get("key", [None])[0]
            if key in srv.secondary:
                return _send(self, 200, {"found": True, "value": srv.secondary[key]})
            return _send(self, srv.secondary_missing_status, {"found": False})
        return _send(self, 400, {"error": "bad request"})

    def _watch(self, query):
        srv = self.server
        with srv.lock:
            idx = len(srv.watch_log)
            item = srv.watch_script.pop(0) if srv.watch_script else None
            next_cursor = 1000 + idx + 1
            srv.watch_log.append({"query": query, "returned": next_cursor})
        if item is None:
            # Long-poll idle: hold briefly, then report no events.
            time.sleep(0.3)
            return _send(self, 200, {"cursor": next_cursor, "events": []})
        if isinstance(item, tuple):  # (status, raw body)
            return _send(self, item[0], item[1])
        events = [{"key": k, "value": v, "version": ver} for (k, v, ver) in item]
        return _send(self, 200, {"cursor": next_cursor, "events": events})

    def do_POST(self):
        srv = self.server
        parts = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            body = None
        with srv.lock:
            srv.requests.append(("POST", parts.path, None, body))
        if parts.path != "/v1/secondary/batch-read" or not isinstance(body, dict):
            return _send(self, 400, {"error": "bad request"})
        with srv.lock:
            srv.poll_bodies.append(body)
            if len(srv.poll_script) > 1:
                obs = srv.poll_script.pop(0)
            elif srv.poll_script:
                obs = srv.poll_script[0]
            else:
                obs = {}
        items = []
        for key in body.get("keys", []):
            o = obs.get(key)
            if o is None:
                items.append({"key": key, "status": "missing"})
            elif o[0] == "ok":
                items.append({"key": key, "status": "ok", "value": o[1]})
            elif o[0] == "error":
                items.append({"key": key, "status": "error", "error": o[1]})
            else:
                items.append({"key": key, "status": "missing"})
        return _send(self, 200, {"items": items})


@pytest.fixture
def store():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    srv.lock = threading.Lock()
    srv.primary = {}            # key -> (value, version)
    srv.secondary = {}          # key -> value
    srv.secondary_missing_status = 200
    srv.watch_script = []       # list of [ (key, value, version), ... ] or (status, body)
    srv.watch_log = []
    srv.poll_script = []        # list of {key: ("ok", v) | ("error", msg) | ("missing",)}
    srv.poll_bodies = []
    srv.requests = []
    srv.url = "http://127.0.0.1:%d" % srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=5)


# ---------------------------------------------------------------- runners


def _env(extra=None):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(P) and k.lower() not in PROXY_VARS}
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    if extra:
        env.update(extra)
    return env


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def lines(self):
        return [json.loads(line) for line in self.stdout.splitlines() if line.strip()]

    def json(self):
        return json.loads(self.stdout)


@pytest.fixture
def run(tmp_path):
    """Run cfgpipe to completion: run(schema, *args, flags=[...], env={...})."""

    def _run(schema, *args, flags=(), env=None):
        path = tmp_path / "schema.json"
        path.write_text(json.dumps(schema))
        proc = subprocess.run(
            [sys.executable, str(PROGRAM), *flags, str(path), *args],
            capture_output=True, text=True, env=_env(env), cwd=str(tmp_path),
            timeout=30, stdin=subprocess.DEVNULL,
        )
        return Result(proc)

    return _run


class Watcher:
    def __init__(self, cmd, env, cwd):
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env, cwd=cwd, stdin=subprocess.DEVNULL,
        )
        self.q = queue.Queue()
        self.stderr_chunks = []
        threading.Thread(target=self._pump_out, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    def _pump_out(self):
        for line in self.proc.stdout:
            self.q.put(line)
        self.q.put(None)

    def _pump_err(self):
        for chunk in self.proc.stderr:
            self.stderr_chunks.append(chunk)

    @property
    def stderr(self):
        return "".join(self.stderr_chunks)

    def next_json(self, timeout=LINE_TIMEOUT):
        try:
            line = self.q.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(f"timed out waiting for output; stderr={self.stderr!r}")
        if line is None:
            raise AssertionError(
                f"stdout closed (rc={self.proc.poll()}); stderr={self.stderr!r}")
        return json.loads(line)

    def read_initial(self, n_params):
        """Read n seed events then the resolved-configuration line."""
        seeds = [self.next_json() for _ in range(n_params)]
        config = self.next_json()
        return seeds, config

    def wait_exit(self, timeout=LINE_TIMEOUT):
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise AssertionError("process did not exit")

    def remaining_stdout(self):
        out = []
        while True:
            try:
                line = self.q.get(timeout=5)
            except queue.Empty:
                break
            if line is None:
                break
            out.append(line)
        return out

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


@pytest.fixture
def watch(tmp_path):
    watchers = []

    def _start(schema, *args, flags=(), env=None):
        path = tmp_path / "schema.json"
        path.write_text(json.dumps(schema))
        w = Watcher([sys.executable, str(PROGRAM), *flags, str(path), *args],
                    _env(env), str(tmp_path))
        watchers.append(w)
        return w

    yield _start
    for w in watchers:
        w.close()


def ev(path, typ, previous, current):
    return {"path": path, "type": typ, "previous": previous, "current": current}


def _key(e):
    return json.dumps(e, sort_keys=True)


def assert_failure(res):
    assert res.returncode != 0, res.stdout
    assert res.stdout.strip() == "", f"stdout must be empty on failure: {res.stdout!r}"
    assert res.stderr.strip() != ""


def _closed_port_url():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return "http://127.0.0.1:%d" % port


EX_SCHEMA = {
    "server": {
        "host": {"type": "string", "default": "localhost", "primary-store": "app/host"},
        "port": {"type": "integer", "default": "8080"},
    },
    "verbose": {"type": "boolean", "default": "false", "primary-store": "app/verbose"},
}

SEC_SCHEMA = {
    "server": {
        "host": {"type": "string", "default": "localhost", "secondary-store": "server_host"},
        "port": {"type": "integer", "default": "8080", "secondary-store": "server_port"},
    }
}


# ---------------------------------------------------------------- watch: no monitorable sources


def test_watch_without_monitorable_sources_emits_seed_then_exits(run):
    schema = {
        "server": {
            "host": {"type": "string", "default": "localhost"},
            "port": {"type": "integer", "default": "+0080"},
        },
        "listen": {"type": "port", "default": "0443"},
        "verbose": {"type": "boolean", "default": "yes"},
        "ratio": {"type": "float", "default": "1.5"},
    }
    res = run(schema, flags=["--watch"])
    assert res.returncode == 0, res.stderr
    lines = res.lines()
    assert len(lines) == 6, res.stdout
    seeds, config = lines[:5], lines[5]
    expected = [
        ev("server.host", "string", "", "localhost"),
        ev("server.port", "integer", "", "80"),
        ev("listen", "port", "", "443"),
        ev("verbose", "boolean", "", "true"),
        ev("ratio", "float", "", "1.500000"),
    ]
    assert sorted(map(_key, seeds)) == sorted(map(_key, expected))
    assert config["server"] == {"host": "localhost", "port": "80"}
    assert config["listen"] == "443"
    assert config["verbose"] == "true"
    assert isinstance(config["ratio"], str) and float(config["ratio"]) == 1.5


def test_watch_stdout_is_one_json_object_per_line(run):
    schema = {"a": {"type": "integer", "default": "1"}, "g": {"b": {"type": "string", "default": "x y"}}}
    res = run(schema, flags=["--watch"])
    assert res.returncode == 0, res.stderr
    raw = [l for l in res.stdout.split("\n") if l != ""]
    assert len(raw) == 3
    for line in raw:
        assert isinstance(json.loads(line), dict)
    assert json.loads(raw[2]) == {"a": "1", "g": {"b": "x y"}}


def test_watch_seed_event_reflects_arg_override(run):
    schema = {"n": {"type": "integer", "default": "1", "arg": "n"}}
    res = run(schema, "--n=42", flags=["--watch"])
    assert res.returncode == 0, res.stderr
    assert res.lines() == [ev("n", "integer", "", "42"), {"n": "42"}]


def test_watch_resolution_failure_is_fatal(run):
    schema = {"n": {"type": "integer", "default": "abc"}}
    res = run(schema, flags=["--watch"])
    assert_failure(res)


def test_non_watch_output_unchanged(run):
    res = run({"n": {"type": "integer", "default": "5"}})
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip().count("\n") == 0
    assert res.json() == {"n": "5"}


# ---------------------------------------------------------------- watch: primary store


def test_example_primary_seed_events(watch, store):
    store.primary["app/host"] = ("prod.example.com", 10)
    w = watch(EX_SCHEMA, flags=["--primary-store", store.url, "--watch"])
    seeds, config = w.read_initial(3)
    expected = [
        ev("server.host", "string", "", "prod.example.com"),
        ev("server.port", "integer", "", "8080"),
        ev("verbose", "boolean", "", "false"),
    ]
    assert sorted(map(_key, seeds)) == sorted(map(_key, expected))
    assert config == {"server": {"host": "prod.example.com", "port": "8080"}, "verbose": "false"}


def test_example_primary_runtime_version_enforcement(watch, store):
    store.primary["app/host"] = ("prod.example.com", 10)
    store.watch_script = [
        [("app/verbose", "true", 5)],
        [("app/host", "staging.example.com", 15)],
        [("app/host", "old.example.com", 8)],          # stale: discarded
        [("app/host", "final.example.com", 20)],       # sentinel
    ]
    w = watch(EX_SCHEMA, flags=["--primary-store", store.url, "--watch"])
    w.read_initial(3)
    assert w.next_json() == ev("verbose", "boolean", "false", "true")
    assert w.next_json() == ev("server.host", "string", "prod.example.com", "staging.example.com")
    assert w.next_json() == ev("server.host", "string", "staging.example.com", "final.example.com")
    assert w.proc.poll() is None


def test_primary_update_older_than_seed_version_is_discarded(watch, store):
    store.primary["app/host"] = ("prod.example.com", 10)
    store.watch_script = [
        [("app/host", "older.example.com", 9)],
        [("app/host", "same-version.example.com", 10)],
        [("app/host", "new.example.com", 11)],
    ]
    w = watch(EX_SCHEMA, flags=["--primary-store", store.url, "--watch"])
    w.read_initial(3)
    assert w.next_json() == ev("server.host", "string", "prod.example.com", "new.example.com")


def test_primary_duplicate_update_is_discarded(watch, store):
    store.watch_script = [
        [("app/verbose", "true", 3)],
        [("app/verbose", "false", 3)],                 # duplicate version: discarded
        [("app/verbose", "true", 3)],
        [("app/host", "h2", 4)],                       # sentinel
    ]
    w = watch(EX_SCHEMA, flags=["--primary-store", store.url, "--watch"])
    w.read_initial(3)
    assert w.next_json() == ev("verbose", "boolean", "false", "true")
    assert w.next_json() == ev("server.host", "string", "localhost", "h2")


def test_primary_runtime_values_are_normalized(watch, store):
    schema = {
        "n": {"type": "integer", "default": "1", "primary-store": "k/n"},
        "p": {"type": "port", "default": "80", "primary-store": "k/p"},
        "b": {"type": "boolean", "default": "false", "primary-store": "k/b"},
        "f": {"type": "float", "default": "0.5", "primary-store": "k/f"},
    }
    store.watch_script = [
        [("k/n", "+007", 1)],
        [("k/p", "08080", 1)],
        [("k/b", "yes", 1)],
        [("k/f", "2.25", 1)],
    ]
    w = watch(schema, flags=["--primary-store", store.url, "--watch"])
    seeds, _config = w.read_initial(4)
    assert ev("f", "float", "", "0.500000") in seeds
    assert ev("p", "port", "", "80") in seeds
    assert w.next_json() == ev("n", "integer", "1", "7")
    assert w.next_json() == ev("p", "port", "80", "8080")
    assert w.next_json() == ev("b", "boolean", "false", "true")
    assert w.next_json() == ev("f", "float", "0.500000", "2.250000")


def test_primary_multiple_events_in_one_response(watch, store):
    store.watch_script = [
        [("app/verbose", "true", 2), ("app/host", "multi.example.com", 2)],
    ]
    w = watch(EX_SCHEMA, flags=["--primary-store", store.url, "--watch"])
    w.read_initial(3)
    got = [w.next_json(), w.next_json()]
    expected = [
        ev("verbose", "boolean", "false", "true"),
        ev("server.host", "string", "localhost", "multi.example.com"),
    ]
    assert sorted(map(_key, got)) == sorted(map(_key, expected))


def test_primary_watch_request_cursor_and_keys(watch, store):
    store.primary["app/host"] = ("prod.example.com", 10)
    store.watch_script = [
        [],
        [("app/verbose", "true", 1)],
        [],
        [("app/host", "z", 11)],
    ]
    w = watch(EX_SCHEMA, flags=["--primary-store", store.url, "--watch"])
    w.read_initial(3)
    assert w.next_json() == ev("verbose", "boolean", "false", "true")
    assert w.next_json() == ev("server.host", "string", "prod.example.com", "z")
    with store.lock:
        log = list(store.watch_log)
    assert len(log) >= 4
    assert log[0]["query"]["cursor"] == ["0"]
    for prev, cur in zip(log, log[1:4]):
        assert cur["query"]["cursor"] == [str(prev["returned"])]
    for entry in log:
        assert sorted(entry["query"]["key"]) == ["app/host", "app/verbose"]


def test_primary_single_store_only_parameter_seed_and_update(watch, store):
    # Parameter whose only source is the primary store.
    store.primary["cfg/x"] = ("a", 1)
    schema = {"x": {"type": "string", "primary-store": "cfg/x"}}
    store.watch_script = [[("cfg/x", "b", 2)]]
    w = watch(schema, flags=["--primary-store", store.url, "--watch"])
    seeds, config = w.read_initial(1)
    assert seeds == [ev("x", "string", "", "a")]
    assert config == {"x": "a"}
    assert w.next_json() == ev("x", "string", "a", "b")


@pytest.mark.parametrize("item", [
    (200, b"not json"),
    (200, b'{"events": []}'),
    (200, b'{"cursor": 1, "events": "nope"}'),
    (500, b'{"error": "boom"}'),
])
def test_primary_watch_failure_is_fatal(watch, store, item):
    store.watch_script = [item]
    w = watch(EX_SCHEMA, flags=["--primary-store", store.url, "--watch"])
    w.read_initial(3)
    rc = w.wait_exit()
    assert rc != 0
    assert w.stderr.strip() != ""


def test_primary_watch_failure_after_events_is_fatal(watch, store):
    store.watch_script = [[("app/verbose", "true", 1)], (200, b"[]")]
    w = watch(EX_SCHEMA, flags=["--primary-store", store.url, "--watch"])
    w.read_initial(3)
    assert w.next_json() == ev("verbose", "boolean", "false", "true")
    rc = w.wait_exit()
    assert rc != 0
    assert w.stderr.strip() != ""


# ---------------------------------------------------------------- secondary store: seeding


def test_example_secondary_store_seeding(run, store):
    store.secondary.update({"server_host": "10.0.0.5", "server_port": "9090"})
    res = run(SEC_SCHEMA, flags=["--secondary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"server": {"host": "10.0.0.5", "port": "9090"}}
    paths = [r[1] for r in store.requests]
    assert set(paths) == {"/v1/secondary/kv"}
    keys = sorted(r[2]["key"][0] for r in store.requests)
    assert keys == ["server_host", "server_port"]


@pytest.mark.parametrize("status", [200, 404])
def test_secondary_missing_key_falls_through(run, store, status):
    store.secondary_missing_status = status
    store.secondary["server_host"] = "10.0.0.5"
    res = run(SEC_SCHEMA, flags=["--secondary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"server": {"host": "10.0.0.5", "port": "8080"}}


def test_secondary_missing_without_other_source_is_unresolved(run, store):
    schema = {"x": {"type": "string", "secondary-store": "x"}}
    res = run(schema, flags=["--secondary-store", store.url])
    assert_failure(res)
    assert "x" in res.stderr


def test_secondary_key_is_url_encoded(run, store):
    store.secondary["a/b c&d=e"] = "v"
    schema = {"x": {"type": "string", "secondary-store": "a/b c&d=e"}}
    res = run(schema, flags=["--secondary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"x": "v"}


def test_secondary_overrides_primary_env_file_default(run, store, tmp_path):
    f = tmp_path / "val.txt"
    f.write_text("from-file\n")
    store.primary["p/k"] = ("from-primary", 3)
    store.secondary["s/k"] = "from-secondary"
    schema = {"x": {"type": "string", "default": "d", "env": P + "X", "file": str(f),
                    "primary-store": "p/k", "secondary-store": "s/k"}}
    res = run(schema, flags=["--primary-store", store.url, "--secondary-store", store.url],
              env={P + "X": "from-env"})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"x": "from-secondary"}


def test_secondary_missing_falls_back_to_primary(run, store):
    store.primary["p/k"] = ("from-primary", 3)
    schema = {"x": {"type": "string", "default": "d",
                    "primary-store": "p/k", "secondary-store": "s/k"}}
    res = run(schema, flags=["--primary-store", store.url, "--secondary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"x": "from-primary"}


def test_arg_overrides_secondary(run, store):
    store.secondary["s/k"] = "from-secondary"
    schema = {"x": {"type": "string", "secondary-store": "s/k", "arg": "x"}}
    res = run(schema, "--x=from-arg", flags=["--secondary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"x": "from-arg"}


def test_secondary_values_are_parsed(run, store):
    store.secondary.update({"n": "+012", "p": "65535", "b": "off"})
    schema = {
        "n": {"type": "integer", "secondary-store": "n"},
        "p": {"type": "port", "secondary-store": "p"},
        "b": {"type": "boolean", "default": "true", "secondary-store": "b"},
    }
    res = run(schema, flags=["--secondary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": "12", "p": "65535", "b": "false"}


@pytest.mark.parametrize("typ,value", [("integer", "abc"), ("port", "65536"), ("boolean", "maybe")])
def test_secondary_parse_failure_is_fatal(run, store, typ, value):
    store.secondary["k"] = value
    schema = {"grp": {"param": {"type": typ, "default": "1", "secondary-store": "k"}}}
    res = run(schema, flags=["--secondary-store", store.url])
    assert_failure(res)
    assert "grp.param" in res.stderr
    assert "secondary-store" in res.stderr


def test_secondary_parse_failure_overridden_by_arg_still_fatal(run, store):
    store.secondary["k"] = "abc"
    schema = {"n": {"type": "integer", "secondary-store": "k", "arg": "n"}}
    res = run(schema, "--n=5", flags=["--secondary-store", store.url])
    assert_failure(res)
    assert "secondary-store" in res.stderr


def test_duplicate_secondary_store_key_is_schema_error(run, store):
    schema = {
        "a": {"one": {"type": "string", "default": "x", "secondary-store": "dup"}},
        "b": {"two": {"type": "string", "default": "y", "secondary-store": "dup"}},
    }
    res = run(schema, flags=["--secondary-store", store.url])
    assert_failure(res)
    assert "a.one" in res.stderr and "b.two" in res.stderr
    assert store.requests == []


def test_same_key_in_primary_and_secondary_is_not_a_conflict(run, store):
    store.primary["shared"] = ("p", 1)
    store.secondary["shared"] = "s"
    schema = {
        "a": {"type": "string", "primary-store": "shared"},
        "b": {"type": "string", "secondary-store": "shared"},
    }
    res = run(schema, flags=["--primary-store", store.url, "--secondary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"a": "p", "b": "s"}


def test_secondary_referenced_but_not_configured_is_fatal(run):
    schema = {"x": {"type": "string", "default": "d", "secondary-store": "k"}}
    res = run(schema)
    assert_failure(res)
    assert "x" in res.stderr


def test_secondary_flag_without_declarations_ok_without_watch(run, store):
    res = run({"x": {"type": "string", "default": "d"}}, flags=["--secondary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"x": "d"}


def test_poll_interval_ignored_without_watch(run, store):
    store.secondary["server_port"] = "9090"
    res = run(SEC_SCHEMA, flags=["--secondary-store", store.url,
                                 "--secondary-store-poll-interval", "0s"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"server": {"host": "localhost", "port": "9090"}}


def test_secondary_flags_combined_with_args_after_schema(run, store):
    store.secondary["server_host"] = "10.0.0.5"
    schema = {"server": {"host": {"type": "string", "secondary-store": "server_host"}},
              "n": {"type": "integer", "arg": "n"}}
    res = run(schema, "--n=3", flags=["--secondary-store", store.url,
                                      "--secondary-store-poll-interval", "2s"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"server": {"host": "10.0.0.5"}, "n": "3"}


# ---------------------------------------------------------------- secondary store: watch setup


@pytest.mark.parametrize("interval", ["0s", "-2s"])
def test_watch_non_positive_poll_interval_fails_before_resolution(run, store, interval):
    store.secondary["server_port"] = "9090"
    res = run(SEC_SCHEMA, flags=["--secondary-store", store.url,
                                 "--secondary-store-poll-interval", interval, "--watch"])
    assert_failure(res)
    assert store.requests == []


def test_watch_secondary_without_declared_keys_fails(run, store):
    schema = {"x": {"type": "string", "default": "d"}}
    res = run(schema, flags=["--secondary-store", store.url,
                             "--secondary-store-poll-interval", "1s", "--watch"])
    assert_failure(res)
    assert store.requests == []


def test_watch_secondary_with_only_primary_declarations_fails(run, store):
    store.primary["p"] = ("v", 1)
    schema = {"x": {"type": "string", "default": "d", "primary-store": "p"}}
    res = run(schema, flags=["--primary-store", store.url, "--secondary-store", store.url,
                             "--secondary-store-poll-interval", "1s", "--watch"])
    assert_failure(res)
    assert store.requests == []


def test_watch_secondary_referenced_but_not_configured_fails(run):
    res = run(SEC_SCHEMA, flags=["--watch"])
    assert_failure(res)


# ---------------------------------------------------------------- secondary store: polling


def _drop_baseline(events, path, baseline):
    """Drop optional baseline events for `path` (current == seed value)."""
    out = []
    seen_change = False
    for e in events:
        if not seen_change and e["path"] == path and e["current"] == baseline:
            continue
        if e["path"] == path:
            seen_change = True
        out.append(e)
    return out


def _collect_until(w, predicate):
    got = []
    while True:
        e = w.next_json()
        got.append(e)
        if predicate(e):
            return got


def test_example_secondary_polling(watch, store):
    store.secondary.update({"server_host": "10.0.0.5", "server_port": "9090"})
    base = {"server_host": ("ok", "10.0.0.5")}
    store.poll_script = [
        {**base, "server_port": ("ok", "9090")},
        {**base, "server_port": ("ok", "9091")},
        {**base, "server_port": ("ok", "9091")},     # unchanged: no event
        {**base, "server_port": ("ok", "9092")},     # sentinel
    ]
    w = watch(SEC_SCHEMA, flags=["--secondary-store", store.url,
                                 "--secondary-store-poll-interval", "1s", "--watch"])
    seeds, config = w.read_initial(2)
    assert sorted(map(_key, seeds)) == sorted(map(_key, [
        ev("server.host", "string", "", "10.0.0.5"),
        ev("server.port", "integer", "", "9090"),
    ]))
    assert config == {"server": {"host": "10.0.0.5", "port": "9090"}}
    got = _collect_until(w, lambda e: e["path"] == "server.port" and e["current"] == "9092")
    host_events = [e for e in got if e["path"] == "server.host"]
    assert all(e["current"] == "10.0.0.5" for e in host_events), got
    port_events = _drop_baseline([e for e in got if e["path"] == "server.port"],
                                 "server.port", "9090")
    assert port_events == [
        ev("server.port", "integer", "9090", "9091"),
        ev("server.port", "integer", "9091", "9092"),
    ]
    with store.lock:
        bodies = list(store.poll_bodies)
    assert bodies, "expected batch-read requests"
    for body in bodies:
        assert sorted(body["keys"]) == ["server_host", "server_port"]


def test_secondary_polling_skips_parse_failures(watch, store):
    store.secondary["server_port"] = "9090"
    store.poll_script = [
        {"server_port": ("ok", "9090")},
        {"server_port": ("ok", "not-a-number")},     # skipped silently
        {"server_port": ("ok", "9091")},
        {"server_port": ("ok", "x")},                # skipped silently
        {"server_port": ("ok", "9091")},             # same as last successful: no event
        {"server_port": ("ok", "9093")},             # sentinel
    ]
    schema = {"server": {"port": {"type": "integer", "default": "8080", "secondary-store": "server_port"}}}
    w = watch(schema, flags=["--secondary-store", store.url,
                             "--secondary-store-poll-interval", "1s", "--watch"])
    w.read_initial(1)
    got = _collect_until(w, lambda e: e["current"] == "9093")
    events = _drop_baseline(got, "server.port", "9090")
    assert events == [
        ev("server.port", "integer", "9090", "9091"),
        ev("server.port", "integer", "9091", "9093"),
    ]
    assert w.proc.poll() is None


def test_secondary_polling_compares_normalized_representation(watch, store):
    store.secondary["k"] = "true"
    store.poll_script = [
        {"k": ("ok", "true")},
        {"k": ("ok", "yes")},                        # same representation: no event
        {"k": ("ok", "on")},
        {"k": ("ok", "off")},                        # sentinel
    ]
    schema = {"flag": {"type": "boolean", "secondary-store": "k"}}
    w = watch(schema, flags=["--secondary-store", store.url,
                             "--secondary-store-poll-interval", "1s", "--watch"])
    seeds, config = w.read_initial(1)
    assert seeds == [ev("flag", "boolean", "", "true")]
    assert config == {"flag": "true"}
    got = _collect_until(w, lambda e: e["current"] == "false")
    events = _drop_baseline(got, "flag", "true")
    assert events == [ev("flag", "boolean", "true", "false")]


def test_secondary_polling_custom_type_representation(watch, store):
    store.secondary["lp"] = "80"
    store.poll_script = [
        {"lp": ("ok", "80")},
        {"lp": ("ok", "0080")},                      # same representation
        {"lp": ("ok", "99999")},                     # parse failure: skipped
        {"lp": ("ok", "08443")},
    ]
    schema = {"listen": {"type": "port", "secondary-store": "lp"}}
    w = watch(schema, flags=["--secondary-store", store.url,
                             "--secondary-store-poll-interval", "1s", "--watch"])
    seeds, config = w.read_initial(1)
    assert seeds == [ev("listen", "port", "", "80")]
    assert config == {"listen": "80"}
    got = _collect_until(w, lambda e: e["current"] == "8443")
    events = _drop_baseline(got, "listen", "80")
    assert events == [ev("listen", "port", "80", "8443")]
