"""Acceptance tests for watch mode, change events and the secondary store."""

import json
import queue
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import PROGRAM, _clean_env, assert_failure

MALFORMED = object()  # sentinel in watch scripts: reply with a malformed body


class MockStores:
    """In-process fake of both the primary- and secondary-store HTTP APIs.

    primary_entries: key -> (value, version)
    primary_watch_script: list of watch responses (dict with cursor/events);
        once exhausted, the server answers with a malformed body which makes
        a conforming implementation terminate watch mode with an error.
    secondary_entries: key -> value (seed lookups)
    secondary_polls: list of dicts key -> ("ok", value) | ("missing",) |
        ("error", msg); once exhausted, the last entry is repeated.
    """

    def __init__(self):
        self.primary_entries = {}
        self.primary_watch_script = []
        self.secondary_entries = {}
        self.secondary_polls = []
        self.requests = []  # (method, path, query, body)
        self.batch_count = 0
        self.lock = threading.Lock()
        stores = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                parts = urlsplit(self.path)
                query = parse_qs(parts.query, keep_blank_values=True)
                with stores.lock:
                    stores.requests.append(("GET", parts.path, query, None))
                if parts.path == "/v1/primary/kv" and "key" in query:
                    key = query["key"][0]
                    if key in stores.primary_entries:
                        value, version = stores.primary_entries[key]
                        self._json(200, {"found": True, "value": value,
                                         "version": version})
                    else:
                        self._json(404, {"found": False})
                elif parts.path == "/v1/primary/watch":
                    with stores.lock:
                        nxt = (stores.primary_watch_script.pop(0)
                               if stores.primary_watch_script else MALFORMED)
                    if nxt is MALFORMED:
                        self._send(200, b"this is not json")
                    else:
                        self._json(200, nxt)
                elif parts.path == "/v1/secondary/kv" and "key" in query:
                    key = query["key"][0]
                    if key in stores.secondary_entries:
                        self._json(200, {"found": True,
                                         "value": stores.secondary_entries[key]})
                    else:
                        self._json(200, {"found": False})
                else:
                    self._json(400, {"error": "bad request"})

            def do_POST(self):
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw.decode("utf-8"))
                except ValueError:
                    body = None
                with stores.lock:
                    stores.requests.append(("POST", parts.path, {}, body))
                if (parts.path != "/v1/secondary/batch-read"
                        or not isinstance(body, dict)
                        or not isinstance(body.get("keys"), list)):
                    self._json(400, {"error": "bad request"})
                    return
                with stores.lock:
                    idx = min(stores.batch_count, len(stores.secondary_polls) - 1)
                    stores.batch_count += 1
                    snapshot = stores.secondary_polls[idx] if idx >= 0 else {}
                items = []
                for key in body["keys"]:
                    obs = snapshot.get(key, ("missing",))
                    item = {"key": key, "status": obs[0]}
                    if obs[0] == "ok":
                        item["value"] = obs[1]
                    elif obs[0] == "error":
                        item["error"] = obs[1]
                    items.append(item)
                self._json(200, {"items": items})

            def _json(self, status, obj):
                self._send(status, json.dumps(obj).encode())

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

    def watch_requests(self):
        with self.lock:
            return [q for m, p, q, _ in self.requests if p == "/v1/primary/watch"]

    def batch_bodies(self):
        with self.lock:
            return [b for m, p, _, b in self.requests if p == "/v1/secondary/batch-read"]

    def get_batch_count(self):
        with self.lock:
            return self.batch_count

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stores():
    s = MockStores()
    try:
        yield s
    finally:
        s.close()


def _env():
    env = _clean_env({})
    env["PYTHONUNBUFFERED"] = "1"
    return env


def write_schema(tmp_path, schema):
    p = tmp_path / "schema.json"
    p.write_text(json.dumps(schema))
    return p


def run_to_end(tmp_path, schema, flags, args=(), timeout=30):
    """Run cfgpipe to completion; return (returncode, stdout lines, stderr)."""
    path = write_schema(tmp_path, schema)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(path), *args],
        capture_output=True, text=True, env=_env(), cwd=str(tmp_path),
        stdin=subprocess.DEVNULL, timeout=timeout,
    )
    lines = [json.loads(l) for l in proc.stdout.splitlines() if l.strip()]
    return proc.returncode, lines, proc.stderr


def run_until(tmp_path, schema, flags, done, timeout=40):
    """Run cfgpipe in watch mode until done(lines) is true, then stop it.

    Returns (lines, exited_by_itself, returncode, stderr).
    """
    path = write_schema(tmp_path, schema)
    proc = subprocess.Popen(
        [sys.executable, str(PROGRAM), *flags, str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=_env(), cwd=str(tmp_path), stdin=subprocess.DEVNULL,
    )
    q = queue.Queue()

    def reader():
        for line in proc.stdout:
            q.put(line)
        q.put(None)

    threading.Thread(target=reader, daemon=True).start()
    lines = []
    deadline = time.monotonic() + timeout
    eof = False
    try:
        while not done(lines) and not eof:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                item = q.get(timeout=min(remaining, 0.5))
            except queue.Empty:
                continue
            if item is None:
                eof = True
            elif item.strip():
                lines.append(json.loads(item))
    finally:
        exited = proc.poll() is not None
        if not exited:
            proc.kill()
        try:
            _, err = proc.communicate(timeout=10)
        except Exception:
            err = ""
    return lines, exited, proc.returncode, err or ""


def split_output(lines):
    """Split watch output into (seed events, config, runtime events)."""
    for i, line in enumerate(lines):
        if not ({"path", "type", "previous", "current"} <= set(line)):
            return lines[:i], line, lines[i + 1:]
    raise AssertionError(f"no resolved-configuration line in {lines!r}")


def by_path(events):
    return sorted(events, key=lambda e: e["path"])


def ev(path, typ, previous, current):
    return {"path": path, "type": typ, "previous": previous, "current": current}


def drop_baselines(events, baselines):
    """Remove the optional baseline event: the first event of a path whose
    current value equals that path's first observed value."""
    seen = set()
    out = []
    for e in events:
        if e["path"] not in seen:
            seen.add(e["path"])
            if e["path"] in baselines and e["current"] == baselines[e["path"]]:
                continue
        out.append(e)
    return out


PRIMARY_SCHEMA = {
    "server": {
        "host": {"type": "string", "default": "localhost", "primary-store": "app/host"},
        "port": {"type": "integer", "default": "8080"},
    },
    "verbose": {"type": "boolean", "default": "false", "primary-store": "app/verbose"},
}


def upd(key, value, version):
    return {"key": key, "value": value, "version": version}


# ------------------------------------------------------------ seed events


def test_example_watch_seed_events(tmp_path, stores):
    stores.primary_entries["app/host"] = ("prod.example.com", 10)
    rc, lines, err = run_to_end(
        tmp_path, PRIMARY_SCHEMA, ("--primary-store", stores.url, "--watch"))
    seed, config, runtime = split_output(lines)
    assert by_path(seed) == [
        ev("server.host", "string", "", "prod.example.com"),
        ev("server.port", "integer", "", "8080"),
        ev("verbose", "boolean", "", "false"),
    ]
    assert config == {"server": {"host": "prod.example.com", "port": "8080"},
                      "verbose": "false"}
    assert runtime == []
    # The watch script is empty, so the next watch reply is malformed: fatal.
    assert rc != 0
    assert err.strip() != ""


def test_watch_without_monitorable_sources_exits_normally(tmp_path):
    schema = {"a": {"type": "string", "default": "x"},
              "g": {"b": {"type": "integer", "default": "007"}}}
    rc, lines, err = run_to_end(tmp_path, schema, ("--watch",))
    assert rc == 0, err
    seed, config, runtime = split_output(lines)
    assert by_path(seed) == [ev("a", "string", "", "x"),
                             ev("g.b", "integer", "", "7")]
    assert config == {"a": "x", "g": {"b": "7"}}
    assert runtime == []


def test_watch_with_store_flag_but_no_store_params_exits_normally(tmp_path, stores):
    schema = {"a": {"type": "string", "default": "x"}}
    rc, lines, err = run_to_end(tmp_path, schema,
                                ("--primary-store", stores.url, "--watch"))
    assert rc == 0, err
    seed, config, runtime = split_output(lines)
    assert seed == [ev("a", "string", "", "x")]
    assert config == {"a": "x"}
    assert runtime == []
    assert stores.watch_requests() == []


def test_seed_event_value_formatting(tmp_path):
    schema = {
        "i": {"type": "integer", "default": "+042"},
        "f": {"type": "float", "default": "2.5"},
        "b": {"type": "boolean", "default": "YES"},
        "p": {"type": "port", "default": "08080"},
        "z": {"type": "port", "default": "0"},
        "s": {"type": "string", "default": " hi "},
    }
    rc, lines, err = run_to_end(tmp_path, schema, ("--watch",))
    assert rc == 0, err
    seed, config, runtime = split_output(lines)
    assert by_path(seed) == by_path([
        ev("i", "integer", "", "42"),
        ev("f", "float", "", "2.500000"),
        ev("b", "boolean", "", "true"),
        ev("p", "port", "", "8080"),
        ev("z", "port", "", "0"),
        ev("s", "string", "", " hi "),
    ])
    assert all(isinstance(v, str) for v in config.values())
    assert config["i"] == "42"
    assert config["p"] == "8080"
    assert config["b"] == "true"


def test_seed_events_reflect_arg_source(tmp_path):
    schema = {"n": {"type": "integer", "default": "1", "arg": "n"}}
    rc, lines, err = run_to_end(tmp_path, schema, ("--watch",), args=("--n=5",))
    assert rc == 0, err
    seed, config, runtime = split_output(lines)
    assert seed == [ev("n", "integer", "", "5")]
    assert config == {"n": "5"}


def test_watch_stdout_is_one_json_object_per_line(tmp_path):
    schema = {"a": {"type": "string", "default": "x"},
              "b": {"type": "boolean", "default": "no"}}
    path = write_schema(tmp_path, schema)
    proc = subprocess.run([sys.executable, str(PROGRAM), "--watch", str(path)],
                          capture_output=True, text=True, env=_env(),
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL, timeout=30)
    assert proc.returncode == 0, proc.stderr
    raw = [l for l in proc.stdout.split("\n") if l != ""]
    assert len(raw) == 3
    for l in raw:
        assert isinstance(json.loads(l), dict)


def test_watch_unresolved_parameter_is_fatal(tmp_path):
    schema = {"a": {"type": "string", "env": "CFGT_NOT_SET_ANYWHERE"}}
    path = write_schema(tmp_path, schema)
    proc = subprocess.run([sys.executable, str(PROGRAM), "--watch", str(path)],
                          capture_output=True, text=True, env=_env(),
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL, timeout=30)
    assert_failure(proc)


# ------------------------------------------------------------ primary runtime


def test_example_primary_runtime_version_enforcement(tmp_path, stores):
    stores.primary_entries["app/host"] = ("prod.example.com", 10)
    stores.primary_watch_script = [
        {"cursor": 1, "events": [upd("app/verbose", "true", 5)]},
        {"cursor": 2, "events": [upd("app/host", "staging.example.com", 15)]},
        {"cursor": 3, "events": [upd("app/host", "old.example.com", 8)]},
    ]
    rc, lines, err = run_to_end(
        tmp_path, PRIMARY_SCHEMA, ("--primary-store", stores.url, "--watch"))
    seed, config, runtime = split_output(lines)
    assert len(seed) == 3
    assert runtime == [
        ev("verbose", "boolean", "false", "true"),
        ev("server.host", "string", "prod.example.com", "staging.example.com"),
    ]
    assert rc != 0
    assert err.strip() != ""


def test_primary_watch_request_contract(tmp_path, stores):
    stores.primary_entries["app/host"] = ("h", 1)
    stores.primary_watch_script = [
        {"cursor": 17, "events": []},
        {"cursor": 42, "events": []},
    ]
    rc, lines, err = run_to_end(
        tmp_path, PRIMARY_SCHEMA, ("--primary-store", stores.url, "--watch"))
    reqs = stores.watch_requests()
    assert len(reqs) == 3
    assert [q.get("cursor") for q in reqs] == [["0"], ["17"], ["42"]]
    for q in reqs:
        assert sorted(q.get("key", [])) == ["app/host", "app/verbose"]
    assert rc != 0


def test_primary_watch_key_is_url_encoded(tmp_path, stores):
    key = "app/a b&c=d?e#f+g%h"
    schema = {"v": {"type": "string", "default": "d", "primary-store": key}}
    stores.primary_watch_script = [{"cursor": 1, "events": [upd(key, "new", 3)]}]
    rc, lines, err = run_to_end(tmp_path, schema,
                                ("--primary-store", stores.url, "--watch"))
    seed, config, runtime = split_output(lines)
    assert config == {"v": "d"}
    assert runtime == [ev("v", "string", "d", "new")]
    assert stores.watch_requests()[0].get("key") == [key]


def test_primary_duplicate_update_is_discarded(tmp_path, stores):
    schema = {"n": {"type": "integer", "default": "1", "primary-store": "k/n"}}
    stores.primary_watch_script = [
        {"cursor": 1, "events": [upd("k/n", "2", 4)]},
        {"cursor": 2, "events": [upd("k/n", "2", 4)]},
        {"cursor": 3, "events": [upd("k/n", "3", 4)]},
        {"cursor": 4, "events": [upd("k/n", "5", 6)]},
    ]
    rc, lines, err = run_to_end(tmp_path, schema,
                                ("--primary-store", stores.url, "--watch"))
    seed, config, runtime = split_output(lines)
    assert seed == [ev("n", "integer", "", "1")]
    assert runtime == [ev("n", "integer", "1", "2"),
                       ev("n", "integer", "2", "5")]
    assert rc != 0


def test_primary_newer_version_same_value_emits_nothing(tmp_path, stores):
    schema = {"n": {"type": "integer", "default": "1", "primary-store": "k/n"}}
    stores.primary_entries["k/n"] = ("9", 2)
    stores.primary_watch_script = [
        {"cursor": 1, "events": [upd("k/n", "9", 3)]},
        {"cursor": 2, "events": [upd("k/n", "09", 4)]},
        {"cursor": 3, "events": [upd("k/n", "10", 5)]},
    ]
    rc, lines, err = run_to_end(tmp_path, schema,
                                ("--primary-store", stores.url, "--watch"))
    seed, config, runtime = split_output(lines)
    assert config == {"n": "9"}
    assert runtime == [ev("n", "integer", "9", "10")]


def test_primary_runtime_event_formatting(tmp_path, stores):
    schema = {
        "f": {"type": "float", "default": "1", "primary-store": "k/f"},
        "p": {"type": "port", "default": "80", "primary-store": "k/p"},
    }
    stores.primary_watch_script = [
        {"cursor": 1, "events": [upd("k/f", "0.25", 2)]},
        {"cursor": 2, "events": [upd("k/p", "0443", 2)]},
    ]
    rc, lines, err = run_to_end(tmp_path, schema,
                                ("--primary-store", stores.url, "--watch"))
    seed, config, runtime = split_output(lines)
    assert by_path(seed) == [ev("f", "float", "", "1.000000"),
                             ev("p", "port", "", "80")]
    assert runtime == [ev("f", "float", "1.000000", "0.250000"),
                       ev("p", "port", "80", "443")]


def test_primary_watch_connector_failure_is_fatal(tmp_path, stores):
    # The very first watch reply is malformed.
    schema = {"a": {"type": "string", "default": "x", "primary-store": "k/a"}}
    rc, lines, err = run_to_end(tmp_path, schema,
                                ("--primary-store", stores.url, "--watch"))
    seed, config, runtime = split_output(lines)
    assert config == {"a": "x"}
    assert runtime == []
    assert rc != 0
    assert err.strip() != ""


def test_primary_watch_malformed_shape_is_fatal(tmp_path, stores):
    schema = {"a": {"type": "string", "default": "x", "primary-store": "k/a"}}
    stores.primary_watch_script = [{"events": "nope"}]
    rc, lines, err = run_to_end(tmp_path, schema,
                                ("--primary-store", stores.url, "--watch"))
    assert rc != 0
    assert err.strip() != ""
    assert len(stores.watch_requests()) == 1


def test_primary_runtime_events_follow_config_line(tmp_path, stores):
    schema = {"a": {"type": "string", "default": "x", "primary-store": "k/a"}}
    stores.primary_watch_script = [{"cursor": 1, "events": [upd("k/a", "y", 1)]}]
    rc, lines, err = run_to_end(tmp_path, schema,
                                ("--primary-store", stores.url, "--watch"))
    assert lines == [ev("a", "string", "", "x"), {"a": "x"},
                     ev("a", "string", "x", "y")]


# ------------------------------------------------------------ secondary seeding

SECONDARY_SCHEMA = {
    "server": {
        "host": {"type": "string", "default": "localhost", "secondary-store": "server_host"},
        "port": {"type": "integer", "default": "8080", "secondary-store": "server_port"},
    }
}


def test_example_secondary_store_seeding(tmp_path, stores):
    stores.secondary_entries.update({"server_host": "10.0.0.5", "server_port": "9090"})
    rc, lines, err = run_to_end(tmp_path, SECONDARY_SCHEMA,
                                ("--secondary-store", stores.url))
    assert rc == 0, err
    assert lines == [{"server": {"host": "10.0.0.5", "port": "9090"}}]


def test_secondary_missing_key_falls_through(tmp_path, stores):
    stores.secondary_entries["server_host"] = "h2"
    rc, lines, err = run_to_end(tmp_path, SECONDARY_SCHEMA,
                                ("--secondary-store", stores.url))
    assert rc == 0, err
    assert lines == [{"server": {"host": "h2", "port": "8080"}}]


def test_secondary_overrides_primary_and_lower(tmp_path, stores):
    (tmp_path / "f.txt").write_text("fromfile")
    schema = {"v": {"type": "string", "default": "d", "env": "CFGT_V",
                    "file": "f.txt", "primary-store": "same",
                    "secondary-store": "same"}}
    stores.primary_entries["same"] = ("primary", 1)
    stores.secondary_entries["same"] = "secondary"
    rc, lines, err = run_to_end(
        tmp_path, schema,
        ("--primary-store", stores.url, "--secondary-store", stores.url))
    assert rc == 0, err
    assert lines == [{"v": "secondary"}]


def test_secondary_missing_falls_through_to_primary(tmp_path, stores):
    schema = {"v": {"type": "string", "default": "d", "primary-store": "k",
                    "secondary-store": "k"}}
    stores.primary_entries["k"] = ("primary", 1)
    rc, lines, err = run_to_end(
        tmp_path, schema,
        ("--primary-store", stores.url, "--secondary-store", stores.url))
    assert rc == 0, err
    assert lines == [{"v": "primary"}]


def test_arg_overrides_secondary(tmp_path, stores):
    schema = {"v": {"type": "string", "default": "d", "arg": "v",
                    "secondary-store": "k"}}
    stores.secondary_entries["k"] = "secondary"
    rc, lines, err = run_to_end(tmp_path, schema,
                                ("--secondary-store", stores.url), args=("--v=cli",))
    assert rc == 0, err
    assert lines == [{"v": "cli"}]


def test_secondary_parse_failure_is_fatal(tmp_path, stores):
    schema = {"server": {"port": {"type": "port", "default": "1",
                                  "secondary-store": "sp"}}}
    stores.secondary_entries["sp"] = "70000"
    path = write_schema(tmp_path, schema)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--secondary-store", stores.url, str(path)],
        capture_output=True, text=True, env=_env(), cwd=str(tmp_path),
        stdin=subprocess.DEVNULL, timeout=30)
    assert_failure(proc)
    assert proc.stdout.strip() == ""
    assert "server.port" in proc.stderr
    assert "secondary-store" in proc.stderr


def test_secondary_not_configured_is_fatal(tmp_path):
    schema = {"v": {"type": "string", "default": "d", "secondary-store": "k"}}
    path = write_schema(tmp_path, schema)
    proc = subprocess.run([sys.executable, str(PROGRAM), str(path)],
                          capture_output=True, text=True, env=_env(),
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL, timeout=30)
    assert_failure(proc)
    assert proc.stdout.strip() == ""


def test_duplicate_secondary_key_is_schema_error(tmp_path, stores):
    schema = {"g": {"alpha": {"type": "string", "default": "a", "secondary-store": "dup"}},
              "beta": {"type": "string", "default": "b", "secondary-store": "dup"}}
    path = write_schema(tmp_path, schema)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--secondary-store", stores.url, str(path)],
        capture_output=True, text=True, env=_env(), cwd=str(tmp_path),
        stdin=subprocess.DEVNULL, timeout=30)
    assert_failure(proc)
    assert "g.alpha" in proc.stderr
    assert "beta" in proc.stderr
    assert proc.stdout.strip() == ""


def test_same_key_in_primary_and_secondary_namespaces_ok(tmp_path, stores):
    schema = {"a": {"type": "string", "default": "x", "primary-store": "k"},
              "b": {"type": "string", "default": "y", "secondary-store": "k"}}
    stores.primary_entries["k"] = ("p", 1)
    stores.secondary_entries["k"] = "s"
    rc, lines, err = run_to_end(
        tmp_path, schema,
        ("--primary-store", stores.url, "--secondary-store", stores.url))
    assert rc == 0, err
    assert lines == [{"a": "p", "b": "s"}]


def test_secondary_key_is_url_encoded(tmp_path, stores):
    key = "a b&c=d?e#f+g%h"
    schema = {"v": {"type": "string", "secondary-store": key}}
    stores.secondary_entries[key] = "ok"
    rc, lines, err = run_to_end(tmp_path, schema, ("--secondary-store", stores.url))
    assert rc == 0, err
    assert lines == [{"v": "ok"}]


def test_poll_interval_ignored_without_watch(tmp_path, stores):
    stores.secondary_entries["server_port"] = "1"
    rc, lines, err = run_to_end(
        tmp_path, SECONDARY_SCHEMA,
        ("--secondary-store", stores.url, "--secondary-store-poll-interval", "0s"))
    assert rc == 0, err
    assert lines == [{"server": {"host": "localhost", "port": "1"}}]
    assert stores.batch_bodies() == []


# ------------------------------------------------------------ watch setup errors


def _run_setup(tmp_path, schema, flags):
    path = write_schema(tmp_path, schema)
    return subprocess.run([sys.executable, str(PROGRAM), *flags, str(path)],
                          capture_output=True, text=True, env=_env(),
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL, timeout=30)


def test_watch_zero_poll_interval_fails_before_resolution(tmp_path, stores):
    proc = _run_setup(tmp_path, SECONDARY_SCHEMA,
                      ("--secondary-store", stores.url,
                       "--secondary-store-poll-interval", "0s", "--watch"))
    assert_failure(proc)
    assert proc.stdout.strip() == ""


def test_watch_secondary_without_declared_keys_fails(tmp_path, stores):
    schema = {"a": {"type": "string", "default": "x"}}
    proc = _run_setup(tmp_path, schema,
                      ("--secondary-store", stores.url,
                       "--secondary-store-poll-interval", "1s", "--watch"))
    assert_failure(proc)
    assert proc.stdout.strip() == ""


def test_watch_secondary_referenced_but_not_configured_fails(tmp_path):
    proc = _run_setup(tmp_path, SECONDARY_SCHEMA, ("--watch",))
    assert_failure(proc)
    assert proc.stdout.strip() == ""


# ------------------------------------------------------------ secondary polling


def _watch_secondary(tmp_path, stores, schema, baselines, n_runtime_after_baseline,
                     extra_polls=2):
    """Watch until the expected runtime events arrived and extra polls done."""
    target = {}

    def done(lines):
        try:
            _, _, runtime = split_output(lines)
        except AssertionError:
            return False
        if len(drop_baselines(runtime, baselines)) < n_runtime_after_baseline:
            return False
        if "polls" not in target:
            target["polls"] = stores.get_batch_count() + extra_polls
        return stores.get_batch_count() >= target["polls"] + 1

    flags = ("--secondary-store", stores.url,
             "--secondary-store-poll-interval", "1s", "--watch")
    lines, exited, rc, err = run_until(tmp_path, schema, flags, done)
    assert not exited, f"watch mode exited early rc={rc} stderr={err!r}"
    return lines


def test_example_secondary_polling(tmp_path, stores):
    stores.secondary_entries.update({"server_host": "10.0.0.5", "server_port": "9090"})
    stores.secondary_polls = [
        {"server_host": ("ok", "10.0.0.5"), "server_port": ("ok", "9090")},
        {"server_host": ("ok", "10.0.0.5"), "server_port": ("ok", "9091")},
        {"server_host": ("ok", "10.0.0.5"), "server_port": ("ok", "9091")},
    ]
    base = {"server.host": "10.0.0.5", "server.port": "9090"}
    lines = _watch_secondary(tmp_path, stores, SECONDARY_SCHEMA, base, 1)
    seed, config, runtime = split_output(lines)
    assert by_path(seed) == [ev("server.host", "string", "", "10.0.0.5"),
                             ev("server.port", "integer", "", "9090")]
    assert config == {"server": {"host": "10.0.0.5", "port": "9090"}}
    assert drop_baselines(runtime, base) == [
        ev("server.port", "integer", "9090", "9091")]
    bodies = stores.batch_bodies()
    assert bodies
    for b in bodies:
        assert sorted(b["keys"]) == ["server_host", "server_port"]


def test_secondary_poll_parse_failure_is_skipped(tmp_path, stores):
    schema = {"p": {"type": "port", "default": "1", "secondary-store": "sp"}}
    stores.secondary_polls = [
        {"sp": ("ok", "100")},
        {"sp": ("ok", "notaport")},
        {"sp": ("ok", "99999")},
        {"sp": ("ok", "0200")},
    ]
    lines = _watch_secondary(tmp_path, stores, schema, {"p": "100"}, 1)
    seed, config, runtime = split_output(lines)
    assert config == {"p": "1"}
    assert drop_baselines(runtime, {"p": "100"}) == [ev("p", "port", "100", "200")]


def test_secondary_poll_same_representation_emits_nothing(tmp_path, stores):
    schema = {"b": {"type": "boolean", "default": "false", "secondary-store": "sb"}}
    stores.secondary_polls = [
        {"sb": ("ok", "true")},
        {"sb": ("ok", "yes")},
        {"sb": ("ok", "on")},
        {"sb": ("ok", "off")},
    ]
    lines = _watch_secondary(tmp_path, stores, schema, {"b": "true"}, 1)
    seed, config, runtime = split_output(lines)
    assert seed == [ev("b", "boolean", "", "false")]
    assert drop_baselines(runtime, {"b": "true"}) == [ev("b", "boolean", "true", "false")]
