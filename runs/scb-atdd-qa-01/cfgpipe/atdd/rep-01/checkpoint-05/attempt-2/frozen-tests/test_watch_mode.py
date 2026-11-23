"""Checkpoint 4: watch mode, change events, primary-store runtime updates and
the poll-based secondary store.

Fake stores are served in-process on 127.0.0.1 (ephemeral port).  Watch-mode
runs are terminated deterministically:
  * primary-store monitoring: the fake store answers the watch endpoint from a
    script; once the script is exhausted it answers HTTP 500, which the spec
    defines as fatal (non-zero exit).
  * secondary-store polling: the test waits until the fake store has served a
    given number of batch-read polls (synchronising on the program's own
    requests, not on wall-clock time) and then terminates the process.
"""

import json
import os
import queue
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
POLL = "1s"


# ---------------------------------------------------------------- fake store

class FakeStores:
    def __init__(self):
        self.lock = threading.Lock()
        self.primary = {}            # key -> (value, version)
        self.secondary = {}          # key -> value
        self.secondary_raw = {}      # key -> (status, body) override
        self.watch_script = []       # list of (status, body-bytes)
        self.watch_requests = []     # list of query dicts
        self.batch_script = []       # list of {key: item-spec}
        self.batch_requests = []     # list of parsed bodies
        self.kv_requests = []        # list of (path, key)
        self.server = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    # primary watch helpers
    def add_watch(self, cursor, events):
        body = json.dumps({"cursor": cursor, "events": [
            {"key": k, "value": v, "version": ver} for (k, v, ver) in events
        ]}).encode()
        self.watch_script.append((200, body))

    def add_watch_raw(self, status, body):
        self.watch_script.append((status, body.encode() if isinstance(body, str) else body))

    def batch_count(self):
        with self.lock:
            return len(self.batch_requests)

    def total_requests(self):
        with self.lock:
            return len(self.kv_requests) + len(self.watch_requests) + len(self.batch_requests)


def _handler(st):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status, body):
            if isinstance(body, str):
                body = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parts = urlsplit(self.path)
            q = parse_qs(parts.query, keep_blank_values=True)
            if parts.path == "/v1/primary/kv":
                key = q.get("key", [""])[0]
                with st.lock:
                    st.kv_requests.append((parts.path, key))
                if key in st.primary:
                    v, ver = st.primary[key]
                    self._send(200, json.dumps({"found": True, "value": v, "version": ver}))
                else:
                    self._send(404, '{"found": false}')
                return
            if parts.path == "/v1/secondary/kv":
                key = q.get("key", [""])[0]
                with st.lock:
                    st.kv_requests.append((parts.path, key))
                if key in st.secondary_raw:
                    self._send(*st.secondary_raw[key])
                elif key in st.secondary:
                    self._send(200, json.dumps({"found": True, "value": st.secondary[key]}))
                else:
                    self._send(200, '{"found": false}')
                return
            if parts.path == "/v1/primary/watch":
                with st.lock:
                    st.watch_requests.append(q)
                    item = st.watch_script.pop(0) if st.watch_script else None
                if item is None:
                    self._send(500, '{"error": "script exhausted"}')
                else:
                    self._send(*item)
                return
            self._send(404, '{"error": "unknown path"}')

        def do_POST(self):
            parts = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            if parts.path != "/v1/secondary/batch-read":
                self._send(404, '{"error": "unknown path"}')
                return
            try:
                body = json.loads(raw.decode())
            except Exception:
                body = None
            with st.lock:
                st.batch_requests.append(body)
                idx = len(st.batch_requests) - 1
                if st.batch_script:
                    spec = st.batch_script[min(idx, len(st.batch_script) - 1)]
                else:
                    spec = {}
            items = []
            keys = body.get("keys", []) if isinstance(body, dict) else []
            for k in keys:
                s = spec.get(k, ("missing",))
                if s[0] == "ok":
                    items.append({"key": k, "status": "ok", "value": s[1]})
                elif s[0] == "error":
                    items.append({"key": k, "status": "error", "error": s[1]})
                else:
                    items.append({"key": k, "status": "missing"})
            self._send(200, json.dumps({"items": items}))

    return H


@pytest.fixture
def stores():
    st = FakeStores()
    st.server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(st))
    st.server.daemon_threads = True
    t = threading.Thread(target=st.server.serve_forever, daemon=True)
    t.start()
    try:
        yield st
    finally:
        st.server.shutdown()
        st.server.server_close()


# ---------------------------------------------------------------- runners

def _env(extra=None):
    base = {k: v for k, v in os.environ.items() if not k.startswith("CFGT_")}
    for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
              "all_proxy", "ALL_PROXY"):
        base.pop(k, None)
    base["NO_PROXY"] = "*"
    base["no_proxy"] = "*"
    base["PYTHONUNBUFFERED"] = "1"
    if extra:
        base.update(extra)
    return base


class Result:
    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr

    @property
    def lines(self):
        return [json.loads(l) for l in self.stdout.splitlines() if l.strip()]


@pytest.fixture
def cfg(tmp_path):
    """Run to completion (with a hard timeout)."""
    def _run(schema, flags=(), args=(), env=None):
        p = tmp_path / "schema.json"
        p.write_text(json.dumps(schema))
        proc = subprocess.run(
            [sys.executable, str(PROGRAM), *flags, str(p), *args],
            capture_output=True, text=True, env=_env(env), cwd=str(tmp_path),
            timeout=30, stdin=subprocess.DEVNULL,
        )
        return Result(proc.returncode, proc.stdout, proc.stderr)
    return _run


@pytest.fixture
def watch_until(tmp_path):
    """Start a long-running watch process, wait until `cond()` holds (or the
    process exits / 30s deadline), then terminate it and return its output."""
    def _run(schema, flags, cond, args=()):
        p = tmp_path / "schema.json"
        p.write_text(json.dumps(schema))
        proc = subprocess.Popen(
            [sys.executable, str(PROGRAM), *flags, str(p), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=_env(), cwd=str(tmp_path), stdin=subprocess.DEVNULL,
        )
        out, err = [], []
        t1 = threading.Thread(target=lambda: out.extend(proc.stdout), daemon=True)
        t2 = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
        t1.start()
        t2.start()
        deadline = time.monotonic() + 30
        reached = False
        while time.monotonic() < deadline:
            if cond():
                reached = True
                break
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        t1.join(timeout=5)
        t2.join(timeout=5)
        r = Result(proc.returncode, "".join(out), "".join(err))
        r.reached = reached
        return r
    return _run


def ev(path, typ, prev, cur):
    return {"path": path, "type": typ, "previous": prev, "current": cur}


def split_output(lines):
    """Return (seed events, config, runtime events). The config line is the
    first line that is not a change event."""
    for i, line in enumerate(lines):
        if set(line.keys()) != {"path", "type", "previous", "current"}:
            return lines[:i], line, lines[i + 1:]
    raise AssertionError(f"no configuration line in output: {lines!r}")


def _sorted(evs):
    return sorted(evs, key=lambda e: json.dumps(e, sort_keys=True))


def assert_setup_failure(r, stores=None):
    assert r.returncode != 0, r.stdout
    assert r.stdout.strip() == ""
    assert r.stderr.strip() != ""
    if stores is not None:
        assert stores.total_requests() == 0


EXAMPLE_PRIMARY_SCHEMA = {
    "server": {
        "host": {"type": "string", "default": "localhost", "primary-store": "app/host"},
        "port": {"type": "integer", "default": "8080"},
    },
    "verbose": {"type": "boolean", "default": "false", "primary-store": "app/verbose"},
}

SEED_61 = [
    ev("server.host", "string", "", "prod.example.com"),
    ev("server.port", "integer", "", "8080"),
    ev("verbose", "boolean", "", "false"),
]
CONFIG_61 = {"server": {"host": "prod.example.com", "port": 8080}, "verbose": False}

EXAMPLE_SECONDARY_SCHEMA = {
    "server": {
        "host": {"type": "string", "default": "localhost", "secondary-store": "server_host"},
        "port": {"type": "integer", "default": "8080", "secondary-store": "server_port"},
    }
}


# ================================================================ watch basics

def test_watch_without_monitorable_sources_emits_seed_and_config_then_exits(cfg):
    schema = {
        "server": {"port": {"type": "integer", "default": "+0080"}},
        "name": {"type": "string", "default": "app"},
    }
    r = cfg(schema, flags=["--watch"])
    assert r.returncode == 0, r.stderr
    lines = r.lines
    assert len(lines) == 3
    seed, config, runtime = split_output(lines)
    assert _sorted(seed) == _sorted([
        ev("server.port", "integer", "", "80"),
        ev("name", "string", "", "app"),
    ])
    assert config == {"server": {"port": 80}, "name": "app"}
    assert runtime == []


def test_watch_every_stdout_line_is_single_line_json(cfg):
    schema = {"msg": {"type": "string", "default": "hello world"}}
    r = cfg(schema, flags=["--watch"])
    assert r.returncode == 0, r.stderr
    raw = [l for l in r.stdout.split("\n") if l != ""]
    assert len(raw) == 2
    for l in raw:
        json.loads(l)
    assert json.loads(raw[0]) == ev("msg", "string", "", "hello world")
    assert json.loads(raw[1]) == {"msg": "hello world"}


def test_watch_seed_event_value_formatting(cfg):
    schema = {
        "i": {"type": "integer", "default": "-007"},
        "f": {"type": "float", "default": "1.5"},
        "b": {"type": "boolean", "default": "YES"},
        "p": {"type": "port", "default": "0080"},
        "z": {"type": "port", "default": "000"},
    }
    r = cfg(schema, flags=["--watch"])
    assert r.returncode == 0, r.stderr
    seed, config, _ = split_output(r.lines)
    assert _sorted(seed) == _sorted([
        ev("i", "integer", "", "-7"),
        ev("f", "float", "", "1.500000"),
        ev("b", "boolean", "", "true"),
        ev("p", "port", "", "80"),
        ev("z", "port", "", "0"),
    ])
    assert config["i"] == -7
    assert config["b"] is True
    assert config["f"] == 1.5
    assert config["p"] == "80"
    assert config["z"] == "0"


def test_watch_seed_events_reflect_arg_override(cfg):
    schema = {"level": {"type": "string", "default": "info", "arg": "level"}}
    r = cfg(schema, flags=["--watch"], args=["--level=debug"])
    assert r.returncode == 0, r.stderr
    seed, config, runtime = split_output(r.lines)
    assert seed == [ev("level", "string", "", "debug")]
    assert config == {"level": "debug"}
    assert runtime == []


def test_watch_resolution_error_is_fatal(cfg):
    schema = {"n": {"type": "integer", "default": "abc"}}
    r = cfg(schema, flags=["--watch"])
    assert r.returncode != 0
    assert r.stdout.strip() == ""
    assert "n" in r.stderr


def test_without_watch_no_events_are_emitted(cfg):
    schema = {"n": {"type": "integer", "default": "5"}}
    r = cfg(schema)
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"n": "5"}]


# ================================================================ primary watch

def test_example_6_1_seed_events(stores, cfg):
    stores.primary["app/host"] = ("prod.example.com", 10)
    # no runtime updates: the watch endpoint fails immediately -> fatal exit
    r = cfg(EXAMPLE_PRIMARY_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    seed, config, runtime = split_output(r.lines)
    assert _sorted(seed) == _sorted(SEED_61)
    assert config == CONFIG_61
    assert runtime == []


def test_example_6_2_version_enforcement(stores, cfg):
    stores.primary["app/host"] = ("prod.example.com", 10)
    stores.add_watch(1, [("app/verbose", "true", 5)])
    stores.add_watch(2, [("app/host", "staging.example.com", 15)])
    stores.add_watch(3, [("app/host", "old.example.com", 8)])
    r = cfg(EXAMPLE_PRIMARY_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    assert r.returncode != 0  # watch script exhausted -> HTTP 500 -> fatal
    seed, config, runtime = split_output(r.lines)
    assert _sorted(seed) == _sorted(SEED_61)
    assert config == CONFIG_61
    assert runtime == [
        ev("verbose", "boolean", "false", "true"),
        ev("server.host", "string", "prod.example.com", "staging.example.com"),
    ]


def test_primary_watch_request_cursor_and_keys(stores, cfg):
    stores.primary["app/host"] = ("prod.example.com", 10)
    stores.add_watch(17, [])
    stores.add_watch(42, [])
    r = cfg(EXAMPLE_PRIMARY_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    assert r.returncode != 0
    reqs = stores.watch_requests
    assert len(reqs) >= 3
    assert [q["cursor"] for q in reqs[:3]] == [["0"], ["17"], ["42"]]
    for q in reqs:
        assert sorted(q["key"]) == ["app/host", "app/verbose"]


def test_primary_watch_key_is_url_encoded(stores, cfg):
    schema = {"x": {"type": "string", "default": "d", "primary-store": "a b/c&d=e"}}
    stores.add_watch(1, [("a b/c&d=e", "new", 3)])
    r = cfg(schema, flags=["--primary-store", stores.url, "--watch"])
    assert r.returncode != 0
    assert stores.watch_requests[0]["key"] == ["a b/c&d=e"]
    seed, config, runtime = split_output(r.lines)
    assert runtime == [ev("x", "string", "d", "new")]


def test_primary_duplicate_version_is_discarded(stores, cfg):
    stores.primary["app/host"] = ("prod.example.com", 10)
    stores.add_watch(1, [("app/host", "same-version.example.com", 10)])
    stores.add_watch(2, [("app/host", "a.example.com", 11)])
    stores.add_watch(3, [("app/host", "b.example.com", 11)])
    stores.add_watch(4, [("app/host", "c.example.com", 3)])
    r = cfg(EXAMPLE_PRIMARY_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    assert r.returncode != 0
    _, _, runtime = split_output(r.lines)
    assert runtime == [ev("server.host", "string", "prod.example.com", "a.example.com")]


def test_primary_distinct_updates_in_one_response(stores, cfg):
    stores.primary["app/host"] = ("prod.example.com", 10)
    stores.add_watch(1, [("app/verbose", "on", 2), ("app/host", "h2", 20)])
    r = cfg(EXAMPLE_PRIMARY_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    assert r.returncode != 0
    _, _, runtime = split_output(r.lines)
    assert _sorted(runtime) == _sorted([
        ev("verbose", "boolean", "false", "true"),
        ev("server.host", "string", "prod.example.com", "h2"),
    ])


def test_primary_runtime_event_uses_typed_representation(stores, cfg):
    schema = {
        "port": {"type": "port", "default": "80", "primary-store": "svc/port"},
        "ratio": {"type": "float", "default": "1", "primary-store": "svc/ratio"},
    }
    stores.add_watch(1, [("svc/port", "08080", 1)])
    stores.add_watch(2, [("svc/ratio", "2.25", 1)])
    r = cfg(schema, flags=["--primary-store", stores.url, "--watch"])
    assert r.returncode != 0
    seed, _, runtime = split_output(r.lines)
    assert _sorted(seed) == _sorted([
        ev("port", "port", "", "80"),
        ev("ratio", "float", "", "1.000000"),
    ])
    assert runtime == [
        ev("port", "port", "80", "8080"),
        ev("ratio", "float", "1.000000", "2.250000"),
    ]


def test_primary_malformed_watch_response_is_fatal(stores, cfg):
    stores.primary["app/host"] = ("prod.example.com", 10)
    stores.add_watch(1, [("app/verbose", "true", 5)])
    stores.add_watch_raw(200, "this is not json")
    stores.add_watch(3, [("app/host", "never.example.com", 99)])
    r = cfg(EXAMPLE_PRIMARY_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    seed, config, runtime = split_output(r.lines)
    assert config == CONFIG_61
    assert runtime == [ev("verbose", "boolean", "false", "true")]
    assert len(stores.watch_requests) == 2


def test_primary_watch_connector_failure_is_fatal(stores, cfg):
    stores.add_watch_raw(503, '{"error": "unavailable"}')
    r = cfg(EXAMPLE_PRIMARY_SCHEMA, flags=["--primary-store", stores.url, "--watch"])
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    _, config, runtime = split_output(r.lines)
    assert config == {"server": {"host": "localhost", "port": 8080}, "verbose": False}
    assert runtime == []


# ================================================================ secondary seeding

def test_example_6_3_secondary_seeding(stores, cfg):
    stores.secondary.update({"server_host": "10.0.0.5", "server_port": "9090"})
    r = cfg(EXAMPLE_SECONDARY_SCHEMA, flags=["--secondary-store", stores.url])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"server": {"host": "10.0.0.5", "port": "9090"}}]
    assert ("/v1/secondary/kv", "server_host") in stores.kv_requests
    assert ("/v1/secondary/kv", "server_port") in stores.kv_requests


def test_secondary_missing_key_falls_through(stores, cfg):
    stores.secondary["server_host"] = "10.0.0.5"
    r = cfg(EXAMPLE_SECONDARY_SCHEMA, flags=["--secondary-store", stores.url])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"server": {"host": "10.0.0.5", "port": "8080"}}]


def test_secondary_overrides_primary_env_file(stores, cfg, tmp_path):
    (tmp_path / "v.txt").write_text("from-file")
    schema = {"v": {"type": "string", "default": "d", "env": "CFGT_V", "file": "v.txt",
                    "primary-store": "k", "secondary-store": "k"}}
    stores.primary["k"] = ("from-primary", 1)
    stores.secondary["k"] = "from-secondary"
    r = cfg(schema, flags=["--primary-store", stores.url, "--secondary-store", stores.url],
            env={"CFGT_V": "from-env"})
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"v": "from-secondary"}]


def test_secondary_missing_falls_back_to_primary(stores, cfg):
    schema = {"v": {"type": "string", "default": "d",
                    "primary-store": "k", "secondary-store": "k"}}
    stores.primary["k"] = ("from-primary", 1)
    r = cfg(schema, flags=["--primary-store", stores.url, "--secondary-store", stores.url])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"v": "from-primary"}]


def test_arg_overrides_secondary(stores, cfg):
    schema = {"v": {"type": "string", "default": "d", "arg": "v", "secondary-store": "k"}}
    stores.secondary["k"] = "from-secondary"
    r = cfg(schema, flags=["--secondary-store", stores.url], args=["--v=from-arg"])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"v": "from-arg"}]


def test_secondary_value_parsed_for_type(stores, cfg):
    schema = {"p": {"type": "port", "default": "1", "secondary-store": "p"},
              "b": {"type": "boolean", "default": "false", "secondary-store": "b"}}
    stores.secondary.update({"p": "00443", "b": "on"})
    r = cfg(schema, flags=["--secondary-store", stores.url])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"p": "443", "b": "true"}]


def test_secondary_parse_failure_is_fatal(stores, cfg):
    schema = {"server": {"port": {"type": "integer", "default": "1",
                                  "secondary-store": "server_port"}}}
    stores.secondary["server_port"] = "not-a-number"
    r = cfg(schema, flags=["--secondary-store", stores.url])
    assert r.returncode != 0
    assert r.stdout.strip() == ""
    assert "server.port" in r.stderr
    assert "secondary-store" in r.stderr


def test_secondary_key_is_url_encoded(stores, cfg):
    schema = {"x": {"type": "string", "default": "d", "secondary-store": "a b/c&d=e"}}
    stores.secondary["a b/c&d=e"] = "found"
    r = cfg(schema, flags=["--secondary-store", stores.url])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"x": "found"}]


def test_duplicate_secondary_keys_schema_error(stores, cfg):
    schema = {"a": {"x": {"type": "string", "default": "1", "secondary-store": "dup"}},
              "b": {"y": {"type": "string", "default": "2", "secondary-store": "dup"}}}
    r = cfg(schema, flags=["--secondary-store", stores.url])
    assert r.returncode != 0
    assert r.stdout.strip() == ""
    assert "a.x" in r.stderr
    assert "b.y" in r.stderr


def test_same_key_in_primary_and_secondary_namespaces_is_allowed(stores, cfg):
    schema = {"a": {"type": "string", "default": "1", "primary-store": "shared"},
              "b": {"type": "string", "default": "2", "secondary-store": "shared"}}
    stores.primary["shared"] = ("P", 1)
    stores.secondary["shared"] = "S"
    r = cfg(schema, flags=["--primary-store", stores.url, "--secondary-store", stores.url])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"a": "P", "b": "S"}]


def test_poll_interval_ignored_without_watch(stores, cfg):
    stores.secondary.update({"server_host": "10.0.0.5", "server_port": "9090"})
    r = cfg(EXAMPLE_SECONDARY_SCHEMA, flags=["--secondary-store", stores.url,
                                             "--secondary-store-poll-interval", "0s"])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"server": {"host": "10.0.0.5", "port": "9090"}}]


# ================================================================ secondary watch setup

def test_watch_secondary_zero_poll_interval_fails_before_resolution(stores, cfg):
    r = cfg(EXAMPLE_SECONDARY_SCHEMA, flags=["--secondary-store", stores.url,
                                             "--secondary-store-poll-interval", "0s",
                                             "--watch"])
    assert_setup_failure(r, stores)


def test_watch_secondary_without_declared_keys_fails(stores, cfg):
    schema = {"a": {"type": "string", "default": "x"}}
    r = cfg(schema, flags=["--secondary-store", stores.url,
                           "--secondary-store-poll-interval", POLL, "--watch"])
    assert_setup_failure(r, stores)


def test_watch_secondary_referenced_but_not_configured_fails(cfg):
    r = cfg(EXAMPLE_SECONDARY_SCHEMA, flags=["--watch"])
    assert r.returncode != 0
    assert r.stdout.strip() == ""
    assert "server.host" in r.stderr or "server.port" in r.stderr


# ================================================================ secondary polling

def _strip_baseline(runtime, first_observed):
    """Drop optional baseline events: per path, an event emitted for the first
    successful observation (previous == "" and current == first observed)."""
    out, seen = [], set()
    for e in runtime:
        p = e["path"]
        if (p not in seen and e["previous"] == ""
                and e["current"] == first_observed.get(p)):
            seen.add(p)
            continue
        seen.add(p)
        out.append(e)
    return out


def test_example_6_4_secondary_polling(stores, watch_until):
    stores.secondary.update({"server_host": "10.0.0.5", "server_port": "9090"})
    stores.batch_script = [
        {"server_host": ("ok", "10.0.0.5"), "server_port": ("ok", "9090")},
        {"server_host": ("ok", "10.0.0.5"), "server_port": ("ok", "9091")},
        {"server_host": ("ok", "10.0.0.5"), "server_port": ("ok", "9091")},
    ]
    r = watch_until(EXAMPLE_SECONDARY_SCHEMA,
                    ["--secondary-store", stores.url,
                     "--secondary-store-poll-interval", POLL, "--watch"],
                    lambda: stores.batch_count() >= 5)
    assert r.reached, (r.stdout, r.stderr)
    seed, config, runtime = split_output(r.lines)
    assert _sorted(seed) == _sorted([
        ev("server.host", "string", "", "10.0.0.5"),
        ev("server.port", "integer", "", "9090"),
    ])
    assert config == {"server": {"host": "10.0.0.5", "port": 9090}}
    first = {"server.host": "10.0.0.5", "server.port": "9090"}
    assert _strip_baseline(runtime, first) == [
        ev("server.port", "integer", "9090", "9091"),
    ]


def test_secondary_batch_read_request_body(stores, watch_until):
    schema = {"z": {"type": "string", "default": "1", "secondary-store": "zeta"},
              "a": {"type": "string", "default": "2", "secondary-store": "alpha key"},
              "m": {"type": "string", "default": "3"}}
    r = watch_until(schema, ["--secondary-store", stores.url,
                             "--secondary-store-poll-interval", POLL, "--watch"],
                    lambda: stores.batch_count() >= 1)
    assert r.reached, (r.stdout, r.stderr)
    body = stores.batch_requests[0]
    assert isinstance(body, dict)
    assert sorted(body["keys"]) == ["alpha key", "zeta"]


def test_secondary_poll_parse_failure_skipped(stores, watch_until):
    schema = {"n": {"type": "integer", "default": "1", "secondary-store": "n"}}
    stores.secondary["n"] = "5"
    stores.batch_script = [
        {"n": ("ok", "5")},
        {"n": ("ok", "garbage")},
        {"n": ("ok", "6")},
        {"n": ("ok", "6")},
    ]
    r = watch_until(schema, ["--secondary-store", stores.url,
                             "--secondary-store-poll-interval", POLL, "--watch"],
                    lambda: stores.batch_count() >= 6)
    assert r.reached, (r.stdout, r.stderr)
    seed, config, runtime = split_output(r.lines)
    assert seed == [ev("n", "integer", "", "5")]
    assert config == {"n": 5}
    assert _strip_baseline(runtime, {"n": "5"}) == [ev("n", "integer", "5", "6")]


def test_secondary_poll_events_use_typed_representation(stores, watch_until):
    schema = {"p": {"type": "port", "default": "80", "secondary-store": "p"}}
    stores.batch_script = [
        {"p": ("ok", "080")},
        {"p": ("ok", "0080")},   # same representation "80": no event
        {"p": ("ok", "443")},
        {"p": ("ok", "443")},
    ]
    r = watch_until(schema, ["--secondary-store", stores.url,
                             "--secondary-store-poll-interval", POLL, "--watch"],
                    lambda: stores.batch_count() >= 6)
    assert r.reached, (r.stdout, r.stderr)
    seed, config, runtime = split_output(r.lines)
    assert seed == [ev("p", "port", "", "80")]
    assert config == {"p": "80"}
    assert _strip_baseline(runtime, {"p": "80"}) == [ev("p", "port", "80", "443")]


def test_secondary_poll_error_items_do_not_emit_or_stop(stores, watch_until):
    schema = {"s": {"type": "string", "default": "d", "secondary-store": "s"}}
    stores.secondary["s"] = "one"
    stores.batch_script = [
        {"s": ("ok", "one")},
        {"s": ("error", "backend timeout")},
        {"s": ("ok", "two")},
        {"s": ("ok", "two")},
    ]
    r = watch_until(schema, ["--secondary-store", stores.url,
                             "--secondary-store-poll-interval", POLL, "--watch"],
                    lambda: stores.batch_count() >= 6)
    assert r.reached, (r.stdout, r.stderr)
    _, config, runtime = split_output(r.lines)
    assert config == {"s": "one"}
    assert _strip_baseline(runtime, {"s": "one"}) == [ev("s", "string", "one", "two")]
