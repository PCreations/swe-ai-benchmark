"""Acceptance tests for watch mode, change events and the secondary store.

Fake primary and secondary stores run in-process on 127.0.0.1 (ephemeral
ports).  Watch-mode processes are driven by scripted store responses and are
terminated by the test once the expected output has been observed; absence of
an event is checked by scripting a later "sentinel" update and asserting that
the sentinel event is the next one emitted.
"""

import json
import queue
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import PROGRAM, _base_env, assert_failure, assert_success, Result

P = "CFGPIPE_AT_"
LINE_TIMEOUT = 20


# ------------------------------------------------------------------ fake stores

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, status, body):
        if isinstance(body, (dict, list)):
            body = json.dumps(body)
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        st = self.server.store
        parts = urlsplit(self.path)
        qs = parse_qs(parts.query, keep_blank_values=True)
        with st.lock:
            st.requests.append(("GET", parts.path, qs))
        if parts.path == "/v1/primary/kv":
            key = qs.get("key", [None])[0]
            if key in st.primary:
                value, version = st.primary[key]
                self._send(200, {"found": True, "value": value, "version": version})
            else:
                self._send(404, {"found": False})
        elif parts.path == "/v1/primary/watch":
            try:
                cursor = int(qs.get("cursor", [""])[0])
            except ValueError:
                self._send(400, {"error": "bad cursor"})
                return
            with st.lock:
                st.watch_requests.append({"cursor": cursor, "keys": qs.get("key", [])})
                entry = st.watch_script.get(cursor)
            if entry is None:
                # Nothing scripted: behave like an idle long poll.
                time.sleep(0.3)
                self._send(200, {"cursor": cursor, "events": []})
                return
            if isinstance(entry, tuple) and entry and entry[0] == "raw":
                _, status, body = entry
                self._send(status, body)
                return
            next_cursor, events = entry
            self._send(200, {
                "cursor": next_cursor,
                "events": [{"key": k, "value": v, "version": ver} for k, v, ver in events],
            })
        elif parts.path == "/v1/secondary/kv":
            key = qs.get("key", [None])[0]
            if key in st.secondary_raw:
                status, body = st.secondary_raw[key]
                self._send(status, body)
            elif key in st.secondary:
                self._send(200, {"found": True, "value": st.secondary[key]})
            else:
                self._send(200, {"found": False})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        st = self.server.store
        parts = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = None
        with st.lock:
            st.requests.append(("POST", parts.path, body))
        if parts.path != "/v1/secondary/batch-read" or not isinstance(body, dict):
            self._send(400, {"error": "bad request"})
            return
        keys = body.get("keys")
        with st.lock:
            st.poll_requests.append(keys)
            n = len(st.poll_requests) - 1
            script = st.poll_script
            snapshot = script[min(n, len(script) - 1)] if script else {}
        items = []
        for k in keys:
            obs = snapshot.get(k)
            if obs is None:
                items.append({"key": k, "status": "missing"})
            elif isinstance(obs, tuple) and obs[0] == "error":
                items.append({"key": k, "status": "error", "error": obs[1]})
            else:
                items.append({"key": k, "status": "ok", "value": obs})
        self._send(200, {"items": items})


class FakeStores:
    def __init__(self):
        self.primary = {}          # key -> (value, version)
        self.watch_script = {}     # cursor -> (next_cursor, [(key, value, version)]) | ("raw", status, body)
        self.secondary = {}        # key -> value
        self.secondary_raw = {}    # key -> (status, body)
        self.poll_script = []      # list of {key: value | ("error", msg)}; last repeats
        self.requests = []
        self.watch_requests = []
        self.poll_requests = []
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.server.store = self
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stores():
    s = FakeStores()
    yield s
    s.close()


# ------------------------------------------------------------------ process helpers

class WatchProc:
    def __init__(self, cmd, cwd, env):
        self.proc = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.lines = queue.Queue()
        self.err = []
        self._t_out = threading.Thread(target=self._pump_out, daemon=True)
        self._t_err = threading.Thread(target=self._pump_err, daemon=True)
        self._t_out.start()
        self._t_err.start()

    def _pump_out(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _pump_err(self):
        for line in self.proc.stderr:
            self.err.append(line)

    def next_json(self, timeout=LINE_TIMEOUT):
        while True:
            try:
                line = self.lines.get(timeout=timeout)
            except queue.Empty:
                raise AssertionError(
                    f"timed out waiting for output; stderr={''.join(self.err)!r}"
                )
            if line is None:
                raise AssertionError(
                    f"stdout closed (rc={self.proc.poll()}); stderr={''.join(self.err)!r}"
                )
            if line.strip() == "":
                continue
            return json.loads(line)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    def wait_exit(self, timeout=30):
        try:
            rc = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
            raise AssertionError("process did not exit on its own")
        self._t_out.join(timeout=5)
        self._t_err.join(timeout=5)
        rest = []
        while True:
            try:
                item = self.lines.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                rest.append(item)
        return rc, "".join(rest), "".join(self.err)


@pytest.fixture
def cli(tmp_path):
    def _run(schema, flags=(), args=(), env=None):
        schema_path = tmp_path / "schema.json"
        schema_path.write_text(json.dumps(schema))
        cmd = [sys.executable, str(PROGRAM), *flags, str(schema_path), *args]
        proc = subprocess.run(
            cmd, cwd=str(tmp_path), env=_base_env(env), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=30,
        )
        return Result(proc)

    return _run


@pytest.fixture
def watch(tmp_path):
    procs = []

    def _start(schema, flags=(), args=(), env=None):
        schema_path = tmp_path / "schema.json"
        schema_path.write_text(json.dumps(schema))
        cmd = [sys.executable, str(PROGRAM), *flags, str(schema_path), *args]
        wp = WatchProc(cmd, str(tmp_path), _base_env(env))
        procs.append(wp)
        return wp

    yield _start
    for wp in procs:
        wp.stop()


def ev(path, type_, previous, current):
    return {"path": path, "type": type_, "previous": previous, "current": current}


def read_seed(wp, n):
    """Read n seed events followed by the configuration line."""
    events = [wp.next_json() for _ in range(n)]
    for e in events:
        assert set(e) == {"path", "type", "previous", "current"}, e
    config = wp.next_json()
    assert isinstance(config, dict)
    return events, config


def by_path(events):
    return sorted(events, key=lambda e: e["path"])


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


def sec(stores, interval=None):
    flags = ["--secondary-store", stores.url]
    if interval is not None:
        flags += ["--secondary-store-poll-interval", interval]
    return flags


# ================================================================== watch: seed

def test_example_watch_seed_events(watch, stores):
    stores.primary["app/host"] = ("prod.example.com", 10)
    wp = watch(EX_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    events, config = read_seed(wp, 3)
    assert by_path(events) == [
        ev("server.host", "string", "", "prod.example.com"),
        ev("server.port", "integer", "", "8080"),
        ev("verbose", "boolean", "", "false"),
    ]
    assert config == {"server": {"host": "prod.example.com", "port": "8080"}, "verbose": "false"}


def test_watch_without_monitorable_sources_exits(watch):
    schema = {
        "a": {"type": "string", "default": "x"},
        "g": {"n": {"type": "integer", "default": "5"}},
    }
    wp = watch(schema, flags=["--watch"])
    rc, out, err = wp.wait_exit()
    assert rc == 0, err
    lines = [json.loads(l) for l in out.splitlines() if l.strip()]
    assert len(lines) == 3
    assert by_path(lines[:2]) == [
        ev("a", "string", "", "x"),
        ev("g.n", "integer", "", "5"),
    ]
    assert lines[2] == {"a": "x", "g": {"n": "5"}}


def test_watch_seed_event_type_formatting(watch, tmp_path):
    schema = {
        "i": {"type": "integer", "default": "007"},
        "f": {"type": "float", "default": "1.5"},
        "b": {"type": "boolean", "default": "yes"},
        "p": {"type": "port", "default": "0080"},
        "z": {"type": "port", "default": "0"},
        "s": {"type": "string", "default": " hi "},
    }
    wp = watch(schema, flags=["--watch"])
    rc, out, err = wp.wait_exit()
    assert rc == 0, err
    lines = [json.loads(l) for l in out.splitlines() if l.strip()]
    assert len(lines) == 7
    got = {e["path"]: e for e in lines[:6]}
    assert got["i"] == ev("i", "integer", "", "7")
    assert got["f"] == ev("f", "float", "", "1.500000")
    assert got["b"] == ev("b", "boolean", "", "true")
    assert got["p"] == ev("p", "port", "", "80")
    assert got["z"] == ev("z", "port", "", "0")
    assert got["s"] == ev("s", "string", "", " hi ")
    config = lines[6]
    assert set(config) == {"i", "f", "b", "p", "z", "s"}
    assert config["i"] == "7" and config["b"] == "true" and config["p"] == "80"
    assert all(isinstance(v, str) for v in config.values())


def test_watch_config_line_matches_non_watch_output(watch, cli, tmp_path):
    f = tmp_path / "val.txt"
    f.write_text("from-file\n")
    schema = {
        "a": {"type": "string", "default": "d", "file": str(f)},
        "b": {"type": "integer", "default": "1", "env": P + "B"},
        "c": {"type": "string", "default": "x", "arg": "c"},
    }
    plain = assert_success(cli(schema, args=["--c=from-arg"], env={P + "B": "42"}))
    wp = watch(schema, flags=["--watch"], args=["--c=from-arg"], env={P + "B": "42"})
    rc, out, err = wp.wait_exit()
    assert rc == 0, err
    lines = [json.loads(l) for l in out.splitlines() if l.strip()]
    assert lines[-1] == plain == {"a": "from-file", "b": "42", "c": "from-arg"}
    assert by_path(lines[:-1]) == [
        ev("a", "string", "", "from-file"),
        ev("b", "integer", "", "42"),
        ev("c", "string", "", "from-arg"),
    ]


def test_watch_seed_resolution_error_fatal(watch):
    schema = {"a": {"type": "integer", "default": "abc"}}
    wp = watch(schema, flags=["--watch"])
    rc, out, err = wp.wait_exit()
    assert rc != 0
    assert out.strip() == ""
    assert err.strip() != ""


# ================================================================== watch: primary runtime

def test_example_primary_runtime_version_enforcement(watch, stores):
    stores.primary["app/host"] = ("prod.example.com", 10)
    stores.watch_script = {
        0: (1, [("app/verbose", "true", 5)]),
        1: (2, [("app/host", "staging.example.com", 15)]),
        2: (3, [("app/host", "old.example.com", 8)]),
        3: (4, [("app/host", "final.example.com", 20)]),
    }
    wp = watch(EX_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    read_seed(wp, 3)
    assert wp.next_json() == ev("verbose", "boolean", "false", "true")
    assert wp.next_json() == ev("server.host", "string", "prod.example.com", "staging.example.com")
    # The v8 update is stale and must produce nothing; the next event is v20.
    assert wp.next_json() == ev("server.host", "string", "staging.example.com", "final.example.com")


def test_primary_watch_request_shape(watch, stores):
    stores.primary["app/host"] = ("h", 1)
    stores.watch_script = {
        0: (7, [("app/host", "h2", 2)]),
        7: (9, [("app/host", "h3", 3)]),
    }
    wp = watch(EX_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    read_seed(wp, 3)
    assert wp.next_json() == ev("server.host", "string", "h", "h2")
    assert wp.next_json() == ev("server.host", "string", "h2", "h3")
    with stores.lock:
        reqs = list(stores.watch_requests)
    assert reqs[0]["cursor"] == 0
    assert reqs[1]["cursor"] == 7
    for r in reqs:
        assert sorted(r["keys"]) == ["app/host", "app/verbose"]


def test_primary_runtime_stale_versus_seed_version_discarded(watch, stores):
    stores.primary["app/host"] = ("prod", 10)
    stores.watch_script = {
        0: (1, [("app/host", "older", 8)]),
        1: (2, [("app/host", "newer", 12)]),
    }
    wp = watch(EX_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    read_seed(wp, 3)
    assert wp.next_json() == ev("server.host", "string", "prod", "newer")


def test_primary_runtime_duplicate_discarded(watch, stores):
    stores.primary["app/host"] = ("prod", 10)
    stores.watch_script = {
        0: (1, [("app/host", "a", 15)]),
        1: (2, [("app/host", "a", 15)]),
        2: (3, [("app/host", "b", 15)]),
        3: (4, [("app/host", "c", 16)]),
    }
    wp = watch(EX_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    read_seed(wp, 3)
    assert wp.next_json() == ev("server.host", "string", "prod", "a")
    assert wp.next_json() == ev("server.host", "string", "a", "c")


def test_primary_runtime_value_normalized_for_type(watch, stores):
    schema = {
        "n": {"type": "integer", "default": "1", "primary-store": "k/n"},
        "b": {"type": "boolean", "default": "false", "primary-store": "k/b"},
    }
    stores.watch_script = {
        0: (1, [("k/n", "0042", 3)]),
        1: (2, [("k/b", "on", 3)]),
    }
    wp = watch(schema, flags=["--primary-store", stores.url, "--watch"])
    read_seed(wp, 2)
    assert wp.next_json() == ev("n", "integer", "1", "42")
    assert wp.next_json() == ev("b", "boolean", "false", "true")


def test_primary_runtime_events_after_config_line(watch, stores):
    stores.primary["app/host"] = ("prod", 1)
    stores.watch_script = {0: (1, [("app/host", "next", 2)])}
    wp = watch(EX_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    lines = [wp.next_json() for _ in range(5)]
    assert all("current" in l for l in lines[:3])
    assert lines[3] == {"server": {"host": "prod", "port": "8080"}, "verbose": "false"}
    assert lines[4] == ev("server.host", "string", "prod", "next")


def test_primary_watch_server_error_fatal(watch, stores):
    stores.watch_script = {0: ("raw", 500, {"error": "boom"})}
    wp = watch(EX_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    read_seed(wp, 3)
    rc, out, err = wp.wait_exit()
    assert rc != 0
    assert err.strip() != ""


def test_primary_watch_malformed_response_fatal(watch, stores):
    stores.watch_script = {0: ("raw", 200, "this is not json")}
    wp = watch(EX_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    read_seed(wp, 3)
    rc, out, err = wp.wait_exit()
    assert rc != 0
    assert err.strip() != ""


# ================================================================== secondary: seeding

def test_example_secondary_seeding(cli, stores):
    stores.secondary.update({"server_host": "10.0.0.5", "server_port": "9090"})
    data = assert_success(cli(SEC_SCHEMA, flags=sec(stores)))
    assert data == {"server": {"host": "10.0.0.5", "port": "9090"}}


def test_secondary_missing_key_falls_through(cli, stores):
    stores.secondary["server_host"] = "10.0.0.5"
    data = assert_success(cli(SEC_SCHEMA, flags=sec(stores)))
    assert data == {"server": {"host": "10.0.0.5", "port": "8080"}}


def test_secondary_overrides_primary_env_file(cli, stores, tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {
        "v": {
            "type": "string", "default": "d", "env": P + "V", "file": str(f),
            "primary-store": "p/v", "secondary-store": "s/v",
        }
    }
    stores.primary["p/v"] = ("from-primary", 1)
    stores.secondary["s/v"] = "from-secondary"
    flags = ["--primary-store", stores.url, *sec(stores)]
    data = assert_success(cli(schema, flags=flags, env={P + "V": "from-env"}))
    assert data == {"v": "from-secondary"}


def test_secondary_missing_falls_through_to_primary(cli, stores):
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k", "secondary-store": "k"}}
    stores.primary["k"] = ("from-primary", 1)
    flags = ["--primary-store", stores.url, *sec(stores)]
    assert assert_success(cli(schema, flags=flags)) == {"v": "from-primary"}


def test_arg_overrides_secondary(cli, stores):
    schema = {"v": {"type": "string", "default": "d", "secondary-store": "s/v", "arg": "v"}}
    stores.secondary["s/v"] = "from-secondary"
    data = assert_success(cli(schema, flags=sec(stores), args=["--v=from-arg"]))
    assert data == {"v": "from-arg"}


def test_secondary_value_parsed_for_type(cli, stores):
    schema = {
        "n": {"type": "integer", "secondary-store": "n"},
        "p": {"type": "port", "secondary-store": "p"},
        "b": {"type": "boolean", "secondary-store": "b"},
    }
    stores.secondary.update({"n": "0012", "p": "00443", "b": "YES"})
    assert assert_success(cli(schema, flags=sec(stores))) == {"n": "12", "p": "443", "b": "true"}


def test_secondary_parse_failure_fatal(cli, stores):
    schema = {"svc": {"port": {"type": "port", "default": "80", "secondary-store": "svc_port"}}}
    stores.secondary["svc_port"] = "70000"
    res = cli(schema, flags=sec(stores))
    assert_failure(res)
    assert "svc.port" in res.stderr
    assert "secondary-store" in res.stderr


def test_secondary_key_url_encoded(cli, stores):
    key = "a b/c&d=e?"
    schema = {"v": {"type": "string", "secondary-store": key}}
    stores.secondary[key] = "ok"
    assert assert_success(cli(schema, flags=sec(stores))) == {"v": "ok"}
    with stores.lock:
        gets = [r for r in stores.requests if r[1] == "/v1/secondary/kv"]
    assert gets and gets[0][2]["key"] == [key]


def test_secondary_duplicate_keys_schema_error(cli, stores):
    schema = {
        "a": {"x": {"type": "string", "default": "1", "secondary-store": "dup"}},
        "b": {"type": "string", "default": "2", "secondary-store": "dup"},
    }
    res = cli(schema, flags=sec(stores))
    assert_failure(res)
    assert "a.x" in res.stderr and "b" in res.stderr


def test_same_key_in_primary_and_secondary_allowed(cli, stores):
    schema = {
        "a": {"type": "string", "default": "1", "primary-store": "shared"},
        "b": {"type": "string", "default": "2", "secondary-store": "shared"},
    }
    stores.primary["shared"] = ("P", 1)
    stores.secondary["shared"] = "S"
    flags = ["--primary-store", stores.url, *sec(stores)]
    assert assert_success(cli(schema, flags=flags)) == {"a": "P", "b": "S"}


def test_poll_interval_ignored_without_watch(cli, stores):
    stores.secondary["server_port"] = "9090"
    data = assert_success(cli(SEC_SCHEMA, flags=sec(stores, "0s")))
    assert data == {"server": {"host": "localhost", "port": "9090"}}


# ================================================================== secondary: watch setup

@pytest.mark.parametrize("interval", ["0s", "-1s"])
def test_watch_nonpositive_poll_interval_fails(cli, stores, interval):
    stores.secondary["server_port"] = "9090"
    res = cli(SEC_SCHEMA, flags=[*sec(stores, interval), "--watch"])
    assert_failure(res)
    with stores.lock:
        assert stores.poll_requests == []


def test_watch_secondary_without_declared_keys_fails(cli, stores):
    schema = {"a": {"type": "string", "default": "x"}}
    res = cli(schema, flags=[*sec(stores, "1s"), "--watch"])
    assert_failure(res)


def test_watch_secondary_referenced_but_not_configured_fails(cli):
    res = cli(SEC_SCHEMA, flags=["--watch"])
    assert_failure(res)
    assert "server.host" in res.stderr or "server.port" in res.stderr


# ================================================================== secondary: polling

def _runtime_without_baseline(events, first_obs):
    """Drop an optional baseline event per path (first runtime event whose
    current equals the first polled observation)."""
    seen = set()
    out = []
    for e in events:
        p = e["path"]
        if p not in seen:
            seen.add(p)
            if p in first_obs and e["current"] == first_obs[p]:
                continue
        out.append(e)
    return out


def test_example_secondary_polling(watch, stores):
    stores.secondary.update({"server_host": "10.0.0.5", "server_port": "9090"})
    stores.poll_script = [
        {"server_host": "10.0.0.5", "server_port": "9090"},
        {"server_host": "10.0.0.5", "server_port": "9091"},
        {"server_host": "10.0.0.5", "server_port": "9091"},
        {"server_host": "10.0.0.5", "server_port": "9092"},
    ]
    wp = watch(SEC_SCHEMA, flags=[*sec(stores, "1s"), "--watch"])
    events, config = read_seed(wp, 2)
    assert by_path(events) == [
        ev("server.host", "string", "", "10.0.0.5"),
        ev("server.port", "integer", "", "9090"),
    ]
    assert config == {"server": {"host": "10.0.0.5", "port": "9090"}}
    runtime = []
    while not (runtime and runtime[-1].get("current") == "9092"):
        runtime.append(wp.next_json())
        assert len(runtime) <= 6, runtime
    rest = _runtime_without_baseline(
        runtime, {"server.host": "10.0.0.5", "server.port": "9090"}
    )
    assert rest == [
        ev("server.port", "integer", "9090", "9091"),
        ev("server.port", "integer", "9091", "9092"),
    ]
    with stores.lock:
        polls = list(stores.poll_requests)
    assert polls and sorted(polls[0]) == ["server_host", "server_port"]


def test_secondary_polling_parse_failure_skipped(watch, stores):
    schema = {"port": {"type": "port", "default": "80", "secondary-store": "p"}}
    stores.poll_script = [
        {"p": "81"},
        {"p": "not-a-port"},
        {"p": "99999"},
        {"p": "82"},
    ]
    wp = watch(schema, flags=[*sec(stores, "1s"), "--watch"])
    events, config = read_seed(wp, 1)
    assert events == [ev("port", "port", "", "80")]
    assert config == {"port": "80"}
    runtime = []
    while not (runtime and runtime[-1].get("current") == "82"):
        runtime.append(wp.next_json())
        assert len(runtime) <= 4, runtime
    rest = _runtime_without_baseline(runtime, {"port": "81"})
    assert rest == [ev("port", "port", "81", "82")]
    assert wp.proc.poll() is None


def test_secondary_polling_normalized_value_no_change(watch, stores):
    schema = {"n": {"type": "integer", "default": "1", "secondary-store": "n"}}
    stores.poll_script = [{"n": "5"}, {"n": "005"}, {"n": "+5"}, {"n": "6"}]
    wp = watch(schema, flags=[*sec(stores, "1s"), "--watch"])
    read_seed(wp, 1)
    runtime = []
    while not (runtime and runtime[-1].get("current") == "6"):
        runtime.append(wp.next_json())
        assert len(runtime) <= 4, runtime
    rest = _runtime_without_baseline(runtime, {"n": "5"})
    assert rest == [ev("n", "integer", "5", "6")]
