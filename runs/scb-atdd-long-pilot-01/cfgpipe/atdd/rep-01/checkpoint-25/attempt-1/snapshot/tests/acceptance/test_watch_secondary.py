"""Acceptance tests for cfgpipe checkpoint 4: watch mode, change events,
primary-store runtime updates and the poll-based secondary store.

A single fake HTTP server on 127.0.0.1 (ephemeral port) implements both the
primary store (kv + watch) and the secondary store (kv + batch-read).

Determinism strategy:
* Primary-store watch tests script the watch endpoint by cursor; once the
  script is exhausted the server answers 500, which the spec makes fatal, so
  the program terminates on its own and all of its output is final.
* Secondary-store polling tests script batch-read responses by call index,
  wait until the server has served enough calls (so the scripted responses
  have all been processed), then terminate the process and inspect stdout.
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
TIMEOUT = 30
P = "CFGPIPE_AT4_"


# ---------------------------------------------------------------- fake stores


class FakeStores:
    def __init__(self):
        # primary: key -> (value, version)
        self.primary = {}
        # cursor -> list of events; cursor -> next cursor
        self.watch_script = {}
        self.watch_next = {}
        self.watch_raw = {}  # cursor -> (status, body) override
        # secondary: key -> value (seed)
        self.secondary = {}
        # list of dicts key -> ("ok", value) | ("missing",) | ("error", msg);
        # call index i uses script[min(i, len-1)]
        self.batch_script = []
        self.requests = []  # (method, path, query, body)
        self.batch_calls = 0
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, body):
                data = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                parts = urlsplit(self.path)
                query = parse_qs(parts.query, keep_blank_values=True)
                with fake._lock:
                    fake.requests.append(("GET", parts.path, query, None))
                self._send(*fake._get(parts.path, query))

            def do_POST(self):
                parts = urlsplit(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:
                    body = None
                with fake._lock:
                    seed = fake._is_seed_batch(parts.path)
                    fake.requests.append(("POST", parts.path, {}, body))
                if seed:
                    # Checkpoint 25: schemas with two or more secondary keys
                    # are seeded with a batch-read.  It is answered from the
                    # seed table and does not consume the poll script.
                    self._send(*fake._seed_batch(body))
                else:
                    self._send(*fake._post(parts.path, body))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    # -- GET
    def _get(self, path, query):
        if path == "/v1/primary/kv":
            keys = query.get("key", [])
            if len(keys) != 1:
                return 400, json.dumps({"error": "bad request"})
            if keys[0] in self.primary:
                value, version = self.primary[keys[0]]
                return 200, json.dumps({"found": True, "value": value, "version": version})
            return 404, json.dumps({"found": False})
        if path == "/v1/primary/watch":
            try:
                cursor = int(query.get("cursor", [""])[0])
            except ValueError:
                return 400, json.dumps({"error": "bad cursor"})
            if cursor in self.watch_raw:
                return self.watch_raw[cursor]
            if cursor not in self.watch_script:
                return 500, json.dumps({"error": "script exhausted"})
            return 200, json.dumps({
                "cursor": self.watch_next.get(cursor, cursor + 1),
                "events": self.watch_script[cursor],
            })
        if path == "/v1/secondary/kv":
            keys = query.get("key", [])
            if len(keys) != 1:
                return 400, json.dumps({"error": "bad request"})
            if keys[0] in self.secondary:
                return 200, json.dumps({"found": True, "value": self.secondary[keys[0]]})
            return 404, json.dumps({"found": False})
        return 404, json.dumps({"error": "no route"})

    # -- POST
    def _is_seed_batch(self, path):
        """A batch-read is a seed read when it is the first secondary request
        of the run (no secondary GET and no batch-read before it).  Called
        under the lock, before the request is recorded."""
        if path != "/v1/secondary/batch-read":
            return False
        return not any(p in ("/v1/secondary/kv", "/v1/secondary/batch-read")
                       for _, p, _, _ in self.requests)

    def _seed_batch(self, body):
        if not isinstance(body, dict) or not isinstance(body.get("keys"), list):
            return 400, json.dumps({"error": "bad body"})
        items = []
        for key in body["keys"]:
            if key in self.secondary:
                items.append({"key": key, "status": "ok", "value": self.secondary[key]})
            else:
                items.append({"key": key, "status": "missing"})
        return 200, json.dumps({"items": items})

    def _post(self, path, body):
        if path != "/v1/secondary/batch-read":
            return 404, json.dumps({"error": "no route"})
        if not isinstance(body, dict) or not isinstance(body.get("keys"), list):
            return 400, json.dumps({"error": "bad body"})
        with self._lock:
            idx = self.batch_calls
            self.batch_calls += 1
        if self.batch_script:
            table = self.batch_script[min(idx, len(self.batch_script) - 1)]
        else:
            table = {k: ("ok", v) for k, v in self.secondary.items()}
        items = []
        for key in body["keys"]:
            entry = table.get(key, ("missing",))
            if entry[0] == "ok":
                items.append({"key": key, "status": "ok", "value": entry[1]})
            elif entry[0] == "error":
                items.append({"key": key, "status": "error", "error": entry[1]})
            else:
                items.append({"key": key, "status": "missing"})
        return 200, json.dumps({"items": items})

    def watch_requests(self):
        with self._lock:
            return [q for m, p, q, _ in self.requests if p == "/v1/primary/watch"]

    def secondary_kv_keys(self):
        with self._lock:
            return [q.get("key", [None])[0] for m, p, q, _ in self.requests
                    if p == "/v1/secondary/kv"]

    def batch_bodies(self):
        with self._lock:
            return [b for m, p, q, b in self.requests if p == "/v1/secondary/batch-read"]

    def all_requests(self):
        with self._lock:
            return list(self.requests)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake():
    s = FakeStores()
    try:
        yield s
    finally:
        s.close()


# ---------------------------------------------------------------- helpers


def _env(env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    if env:
        base.update(env)
    return base


def _schema_file(tmp_path, schema):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema))
    return path


def run(tmp_path, schema, flags=(), args=(), env=None):
    path = _schema_file(tmp_path, schema)
    return subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(path), *args],
        cwd=str(tmp_path), env=_env(env), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )


def lines(stdout):
    out = []
    for line in stdout.splitlines():
        if line.strip() == "":
            continue
        out.append(json.loads(line))
    for obj in out:
        assert isinstance(obj, dict), obj
    return out


def is_event(obj):
    return set(obj.keys()) == {"path", "type", "previous", "current"}


def split_output(objs):
    """Return (seed_events, config, runtime_events)."""
    idx = None
    for i, obj in enumerate(objs):
        if not is_event(obj):
            idx = i
            break
    assert idx is not None, f"no configuration line in {objs!r}"
    seed, config, runtime = objs[:idx], objs[idx], objs[idx + 1:]
    for ev in runtime:
        assert is_event(ev), f"non-event line after configuration: {ev!r}"
    return seed, config, runtime


def ev(path, typ, previous, current):
    return {"path": path, "type": typ, "previous": previous, "current": current}


def key_of(e):
    return (e["path"], e["type"], e["previous"], e["current"])


def assert_same_events(actual, expected):
    assert sorted(map(key_of, actual)) == sorted(map(key_of, expected)), actual


def fails(proc):
    assert proc.returncode != 0, f"expected failure, stdout={proc.stdout!r}"
    assert proc.stderr.strip() != "", "expected an error message on stderr"
    return proc.stderr


def fails_clean(proc):
    err = fails(proc)
    assert proc.stdout.strip() == "", f"stdout must be empty: {proc.stdout!r}"
    return err


def ok_json(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    return json.loads(proc.stdout)


class Watcher:
    """Run cfgpipe in the background and collect stdout lines."""

    def __init__(self, tmp_path, schema, flags, env=None):
        path = _schema_file(tmp_path, schema)
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM), *flags, str(path)],
            cwd=str(tmp_path), env=_env(env), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.q = queue.Queue()
        self.collected = []
        self.t = threading.Thread(target=self._read, daemon=True)
        self.t.start()
        self.err = []
        self.te = threading.Thread(target=self._read_err, daemon=True)
        self.te.start()

    def _read(self):
        for line in self.proc.stdout:
            self.q.put(line)
        self.q.put(None)

    def _read_err(self):
        for line in self.proc.stderr:
            self.err.append(line)

    def wait_until(self, cond, timeout=TIMEOUT):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cond():
                return True
            if self.proc.poll() is not None and not cond():
                time.sleep(0.2)
                return cond()
            time.sleep(0.05)
        return False

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        self.t.join(timeout=10)
        self.te.join(timeout=10)
        out = []
        while True:
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                out.append(item)
        return "".join(out)


@pytest.fixture
def watchers():
    started = []
    yield started
    for w in started:
        try:
            w.stop()
        except Exception:
            pass


def primary(url):
    return ["--primary-store", url]


def secondary(url):
    return ["--secondary-store", url]


# ================================================================ watch basics


EX_SCHEMA = {
    "server": {
        "host": {"type": "string", "default": "localhost", "primary-store": "app/host"},
        "port": {"type": "integer", "default": "8080"},
    },
    "verbose": {"type": "boolean", "default": "false", "primary-store": "app/verbose"},
}


def test_example_watch_seed_events(tmp_path, fake):
    fake.primary["app/host"] = ("prod.example.com", 10)
    proc = run(tmp_path, EX_SCHEMA, flags=primary(fake.url) + ["--watch"])
    # watch script empty -> first watch request fails -> fatal termination
    objs = lines(proc.stdout)
    seed, config, runtime = split_output(objs)
    assert_same_events(seed, [
        ev("server.host", "string", "", "prod.example.com"),
        ev("server.port", "integer", "", "8080"),
        ev("verbose", "boolean", "", "false"),
    ])
    assert config == {"server": {"host": "prod.example.com", "port": 8080}, "verbose": False}
    assert runtime == []


def test_watch_monitoring_failure_is_fatal(tmp_path, fake):
    fake.primary["app/host"] = ("prod.example.com", 10)
    proc = run(tmp_path, EX_SCHEMA, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    assert fake.watch_requests(), "watch endpoint was never called"


def test_example_primary_runtime_version_enforcement(tmp_path, fake):
    fake.primary["app/host"] = ("prod.example.com", 10)
    fake.watch_script[0] = [{"key": "app/verbose", "value": "true", "version": 5}]
    fake.watch_script[1] = [{"key": "app/host", "value": "staging.example.com", "version": 15}]
    fake.watch_script[2] = [{"key": "app/host", "value": "old.example.com", "version": 8}]
    proc = run(tmp_path, EX_SCHEMA, flags=primary(fake.url) + ["--watch"])
    fails(proc)  # script exhausted at cursor 3 -> 500 -> fatal
    _, config, runtime = split_output(lines(proc.stdout))
    assert config == {"server": {"host": "prod.example.com", "port": 8080}, "verbose": False}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("verbose", "boolean", "false", "true")),
        key_of(ev("server.host", "string", "prod.example.com", "staging.example.com")),
    ]


def test_watch_request_shape_and_cursor_progression(tmp_path, fake):
    fake.primary["app/host"] = ("h", 1)
    fake.watch_script[0] = []
    fake.watch_next[0] = 41
    fake.watch_script[41] = []
    fake.watch_next[41] = 977
    fails(run(tmp_path, EX_SCHEMA, flags=primary(fake.url) + ["--watch"]))
    reqs = fake.watch_requests()
    cursors = [q.get("cursor") for q in reqs]
    assert cursors[:3] == [["0"], ["41"], ["977"]], cursors
    for q in reqs:
        assert sorted(q.get("key", [])) == ["app/host", "app/verbose"], q


def test_watch_url_encodes_keys(tmp_path, fake):
    key = "a b/c&d=e?f%g+h"
    schema = {"s": {"type": "string", "default": "d", "primary-store": key}}
    fake.watch_script[0] = [{"key": key, "value": "new", "version": 3}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    reqs = fake.watch_requests()
    assert reqs and reqs[0].get("key") == [key]
    _, config, runtime = split_output(lines(proc.stdout))
    assert config == {"s": "d"}
    assert [key_of(e) for e in runtime] == [key_of(ev("s", "string", "d", "new"))]


def test_watch_stale_relative_to_seed_version_discarded(tmp_path, fake):
    fake.primary["app/host"] = ("prod.example.com", 10)
    fake.watch_script[0] = [{"key": "app/host", "value": "older.example.com", "version": 9}]
    fake.watch_script[1] = [{"key": "app/host", "value": "newer.example.com", "version": 11}]
    proc = run(tmp_path, EX_SCHEMA, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    _, _, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in runtime] == [
        key_of(ev("server.host", "string", "prod.example.com", "newer.example.com")),
    ]


def test_watch_duplicate_update_discarded(tmp_path, fake):
    fake.watch_script[0] = [{"key": "app/host", "value": "a.example", "version": 20}]
    fake.watch_script[1] = [{"key": "app/host", "value": "a.example", "version": 20}]
    fake.watch_script[2] = [{"key": "app/host", "value": "b.example", "version": 20}]
    fake.watch_script[3] = [{"key": "app/host", "value": "c.example", "version": 21}]
    proc = run(tmp_path, EX_SCHEMA, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    _, _, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in runtime] == [
        key_of(ev("server.host", "string", "localhost", "a.example")),
        key_of(ev("server.host", "string", "a.example", "c.example")),
    ]


def test_watch_no_event_when_value_unchanged(tmp_path, fake):
    fake.primary["app/host"] = ("same", 10)
    fake.watch_script[0] = [{"key": "app/host", "value": "same", "version": 12}]
    fake.watch_script[1] = [{"key": "app/host", "value": "next", "version": 13}]
    proc = run(tmp_path, EX_SCHEMA, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    _, _, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in runtime] == [
        key_of(ev("server.host", "string", "same", "next")),
    ]


def test_watch_multiple_keys_in_one_response(tmp_path, fake):
    fake.watch_script[0] = [
        {"key": "app/host", "value": "x.example", "version": 2},
        {"key": "app/verbose", "value": "yes", "version": 3},
    ]
    proc = run(tmp_path, EX_SCHEMA, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    _, _, runtime = split_output(lines(proc.stdout))
    assert_same_events(runtime, [
        ev("server.host", "string", "localhost", "x.example"),
        ev("verbose", "boolean", "false", "true"),
    ])


def test_watch_runtime_values_normalized(tmp_path, fake):
    schema = {
        "n": {"type": "integer", "default": "1", "primary-store": "k/n"},
        "f": {"type": "float", "default": "1", "primary-store": "k/f"},
        "p": {"type": "port", "default": "80", "primary-store": "k/p"},
        "b": {"type": "boolean", "default": "no", "primary-store": "k/b"},
    }
    fake.watch_script[0] = [{"key": "k/n", "value": "+0042", "version": 1}]
    fake.watch_script[1] = [{"key": "k/f", "value": "2.5", "version": 1}]
    fake.watch_script[2] = [{"key": "k/p", "value": "00443", "version": 1}]
    fake.watch_script[3] = [{"key": "k/b", "value": "ON", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    seed, _, runtime = split_output(lines(proc.stdout))
    assert_same_events(seed, [
        ev("n", "integer", "", "1"),
        ev("f", "float", "", "1.0"),
        ev("p", "port", "", "80"),
        ev("b", "boolean", "", "false"),
    ])
    assert [key_of(e) for e in runtime] == [
        key_of(ev("n", "integer", "1", "42")),
        key_of(ev("f", "float", "1.0", "2.5")),
        key_of(ev("p", "port", "80", "443")),
        key_of(ev("b", "boolean", "false", "true")),
    ]


@pytest.mark.parametrize("raw", [
    (200, "not json"),
    (200, "[]"),
    (200, json.dumps({"events": []})),
    (200, json.dumps({"cursor": 1})),
    (503, json.dumps({"error": "down"})),
])
def test_watch_malformed_or_failed_response_is_fatal(tmp_path, fake, raw):
    fake.watch_raw[0] = raw
    fake.watch_script[1] = []  # if a broken reply were accepted, keep going
    fake.watch_script[2] = []
    proc = run(tmp_path, EX_SCHEMA, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    # the initial state was still emitted before monitoring failed
    seed, config, runtime = split_output(lines(proc.stdout))
    assert len(seed) == 3
    assert runtime == []
    # it must not have continued with a later cursor
    cursors = [q.get("cursor") for q in fake.watch_requests()]
    assert ["1"] not in cursors and ["2"] not in cursors, cursors


def test_watch_without_monitorable_sources_exits_normally(tmp_path):
    schema = {
        "a": {"type": "integer", "default": "007"},
        "g": {"b": {"type": "float", "default": "0.25"}, "c": {"type": "port", "default": "0"}},
    }
    proc = run(tmp_path, schema, flags=["--watch"])
    assert proc.returncode == 0, proc.stderr
    seed, config, runtime = split_output(lines(proc.stdout))
    assert_same_events(seed, [
        ev("a", "integer", "", "7"),
        ev("g.b", "float", "", "0.25"),
        ev("g.c", "port", "", "0"),
    ])
    assert config["a"] == 7
    assert config["g"]["c"] == "0"
    assert float(config["g"]["b"]) == 0.25
    assert runtime == []


def test_watch_with_primary_flag_but_no_monitored_params_exits(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "x"}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    assert proc.returncode == 0, proc.stderr
    seed, config, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [key_of(ev("a", "string", "", "x"))]
    assert config == {"a": "x"}
    assert runtime == []


def test_watch_seed_event_reflects_effective_source(tmp_path, fake):
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "arg": "v"}}
    proc = run(tmp_path, schema, flags=["--watch"], args=["--v=cli"], env={P + "V": "e"})
    assert proc.returncode == 0, proc.stderr
    seed, config, _ = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [key_of(ev("v", "string", "", "cli"))]
    assert config == {"v": "cli"}


def test_watch_seed_failure_is_fatal_without_output(tmp_path):
    schema = {"p": {"type": "port", "default": "70000"}}
    fails_clean(run(tmp_path, schema, flags=["--watch"]))


def test_watch_each_stdout_line_is_compact_json(tmp_path):
    schema = {"a": {"type": "string", "default": "x"}, "b": {"type": "boolean", "default": "1"}}
    proc = run(tmp_path, schema, flags=["--watch"])
    assert proc.returncode == 0, proc.stderr
    raw_lines = [l for l in proc.stdout.split("\n") if l != ""]
    assert len(raw_lines) == 3
    for l in raw_lines:
        assert isinstance(json.loads(l), dict)
    assert json.loads(raw_lines[-1]) == {"a": "x", "b": True}


def test_without_watch_output_unchanged(tmp_path, fake):
    fake.primary["app/host"] = ("prod.example.com", 10)
    proc = run(tmp_path, EX_SCHEMA, flags=primary(fake.url))
    assert ok_json(proc) == {"server": {"host": "prod.example.com", "port": 8080}, "verbose": False}
    assert fake.watch_requests() == []


# ================================================================ secondary seeding


SEC_SCHEMA = {
    "server": {
        "host": {"type": "string", "default": "localhost", "secondary-store": "server_host"},
        "port": {"type": "integer", "default": "8080", "secondary-store": "server_port"},
    }
}


def test_example_secondary_seeding(tmp_path, fake):
    fake.secondary["server_host"] = "10.0.0.5"
    fake.secondary["server_port"] = "9090"
    proc = run(tmp_path, SEC_SCHEMA, flags=secondary(fake.url))
    assert ok_json(proc) == {"server": {"host": "10.0.0.5", "port": 9090}}
    # Checkpoint 25: two or more secondary keys are seeded with one batch-read.
    assert fake.secondary_kv_keys() == []
    assert fake.batch_bodies() == [{"keys": ["server_host", "server_port"]}]


def test_secondary_missing_key_falls_through(tmp_path, fake):
    fake.secondary["server_host"] = "10.0.0.5"
    proc = run(tmp_path, SEC_SCHEMA, flags=secondary(fake.url))
    assert ok_json(proc) == {"server": {"host": "10.0.0.5", "port": 8080}}


def test_secondary_key_url_encoded(tmp_path, fake):
    key = "a b/c&d=e?f%g+h"
    fake.secondary[key] = "val"
    schema = {"s": {"type": "string", "secondary-store": key}}
    assert ok_json(run(tmp_path, schema, flags=secondary(fake.url))) == {"s": "val"}
    assert fake.secondary_kv_keys() == [key]


def test_secondary_overrides_primary_env_file(tmp_path, fake):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    fake.primary["pk"] = ("from-primary", 3)
    fake.secondary["sk"] = "from-secondary"
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "file": str(f),
                    "primary-store": "pk", "secondary-store": "sk"}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + secondary(fake.url),
               env={P + "V": "from-env"})
    assert ok_json(proc) == {"v": "from-secondary"}


def test_secondary_missing_falls_through_to_primary(tmp_path, fake):
    fake.primary["pk"] = ("from-primary", 3)
    schema = {"v": {"type": "string", "default": "d", "primary-store": "pk", "secondary-store": "sk"}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + secondary(fake.url))
    assert ok_json(proc) == {"v": "from-primary"}


def test_arg_overrides_secondary(tmp_path, fake):
    fake.secondary["sk"] = "9090"
    schema = {"port": {"type": "port", "default": "1", "secondary-store": "sk", "arg": "port"}}
    proc = run(tmp_path, schema, flags=secondary(fake.url), args=["--port=7070"])
    assert ok_json(proc) == {"port": "7070"}


def test_secondary_value_normalized(tmp_path, fake):
    fake.secondary["b"] = "YES"
    fake.secondary["p"] = "0080"
    schema = {"b": {"type": "boolean", "secondary-store": "b"},
              "p": {"type": "port", "secondary-store": "p"}}
    assert ok_json(run(tmp_path, schema, flags=secondary(fake.url))) == {"b": True, "p": "80"}


def test_secondary_parse_failure_is_fatal(tmp_path, fake):
    fake.secondary["server_port"] = "not-a-number"
    err = fails_clean(run(tmp_path, SEC_SCHEMA, flags=secondary(fake.url)))
    assert "server.port" in err
    assert "secondary-store" in err


def test_secondary_parse_failure_not_rescued_by_arg(tmp_path, fake):
    fake.secondary["sk"] = "99999"
    schema = {"port": {"type": "port", "default": "1", "secondary-store": "sk", "arg": "port"}}
    err = fails_clean(run(tmp_path, schema, flags=secondary(fake.url), args=["--port=80"]))
    assert "port" in err and "secondary-store" in err


def test_same_key_in_primary_and_secondary_namespaces_ok(tmp_path, fake):
    fake.primary["same"] = ("p", 1)
    fake.secondary["same"] = "s"
    schema = {
        "a": {"type": "string", "primary-store": "same"},
        "b": {"type": "string", "secondary-store": "same"},
    }
    proc = run(tmp_path, schema, flags=primary(fake.url) + secondary(fake.url))
    assert ok_json(proc) == {"a": "p", "b": "s"}


def test_poll_interval_ignored_without_watch(tmp_path, fake):
    fake.secondary["server_host"] = "h"
    proc = run(tmp_path, SEC_SCHEMA,
               flags=secondary(fake.url) + ["--secondary-store-poll-interval", "0s"])
    assert ok_json(proc) == {"server": {"host": "h", "port": 8080}}
    # Checkpoint 25: the two secondary keys are seeded with one batch-read;
    # no poll request follows it.
    assert fake.batch_bodies() == [{"keys": ["server_host", "server_port"]}]


# ================================================================ watch setup errors


def test_watch_zero_poll_interval_fails_before_resolution(tmp_path, fake):
    flags = secondary(fake.url) + ["--secondary-store-poll-interval", "0s", "--watch"]
    fails_clean(run(tmp_path, SEC_SCHEMA, flags=flags))
    assert fake.all_requests() == []


def test_watch_secondary_without_declared_keys_fails(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "x"}}
    flags = secondary(fake.url) + ["--secondary-store-poll-interval", "1s", "--watch"]
    fails_clean(run(tmp_path, schema, flags=flags))
    assert fake.all_requests() == []


def test_watch_secondary_referenced_but_not_configured_fails(tmp_path, fake):
    flags = ["--secondary-store-poll-interval", "1s", "--watch"]
    err = fails_clean(run(tmp_path, SEC_SCHEMA, flags=flags))
    assert "server.host" in err or "server.port" in err or "secondary" in err


# ================================================================ secondary polling


def _start_poll(tmp_path, fake, watchers, schema=SEC_SCHEMA, interval="1s"):
    flags = secondary(fake.url) + ["--secondary-store-poll-interval", interval, "--watch"]
    w = Watcher(tmp_path, schema, flags)
    watchers.append(w)
    return w


def _runtime_after(fake, w, calls):
    reached = w.wait_until(lambda: fake.batch_calls >= calls)
    out = w.stop()
    assert reached, f"only {fake.batch_calls} batch-read calls; stderr={''.join(w.err)!r}"
    return split_output(lines(out))


def _drop_baselines(runtime, baselines):
    """Remove optional initial-baseline events (previous "" and current equal
    to the first observed value) - one per path at most."""
    seen = set()
    out = []
    for e in runtime:
        if (e["path"] not in seen and e["previous"] == ""
                and baselines.get(e["path"]) == e["current"]):
            seen.add(e["path"])
            continue
        out.append(e)
    return out


def test_example_secondary_polling(tmp_path, fake, watchers):
    fake.secondary["server_host"] = "10.0.0.5"
    fake.secondary["server_port"] = "9090"
    fake.batch_script = [
        {"server_host": ("ok", "10.0.0.5"), "server_port": ("ok", "9090")},
        {"server_host": ("ok", "10.0.0.5"), "server_port": ("ok", "9091")},
        {"server_host": ("ok", "10.0.0.5"), "server_port": ("ok", "9091")},
    ]
    w = _start_poll(tmp_path, fake, watchers)
    seed, config, runtime = _runtime_after(fake, w, 5)
    assert_same_events(seed, [
        ev("server.host", "string", "", "10.0.0.5"),
        ev("server.port", "integer", "", "9090"),
    ])
    assert config == {"server": {"host": "10.0.0.5", "port": 9090}}
    rest = _drop_baselines(runtime, {"server.host": "10.0.0.5", "server.port": "9090"})
    assert [key_of(e) for e in rest] == [
        key_of(ev("server.port", "integer", "9090", "9091")),
    ]


def test_secondary_poll_request_shape(tmp_path, fake, watchers):
    fake.secondary["server_host"] = "h"
    w = _start_poll(tmp_path, fake, watchers)
    _runtime_after(fake, w, 2)
    bodies = fake.batch_bodies()
    assert bodies
    for b in bodies:
        assert isinstance(b, dict)
        assert sorted(b["keys"]) == ["server_host", "server_port"]


def test_secondary_poll_change_from_baseline_differs_from_seed(tmp_path, fake, watchers):
    # seed says 9090, first poll says 9095 (baseline), then 9096
    fake.secondary["server_port"] = "9090"
    fake.batch_script = [
        {"server_port": ("ok", "9095")},
        {"server_port": ("ok", "9096")},
    ]
    w = _start_poll(tmp_path, fake, watchers)
    _, config, runtime = _runtime_after(fake, w, 4)
    assert config == {"server": {"host": "localhost", "port": 9090}}
    port_events = [e for e in runtime if e["path"] == "server.port"]
    rest = _drop_baselines(port_events, {"server.port": "9095"})
    # last event must be the 9095 -> 9096 change; nothing else besides an
    # optional baseline event
    assert [key_of(e) for e in rest][-1:] == [
        key_of(ev("server.port", "integer", "9095", "9096")),
    ]
    assert len(rest) <= 2
    if len(rest) == 2:
        assert rest[0]["current"] == "9095"


def test_secondary_poll_normalized_values_compare_by_representation(tmp_path, fake, watchers):
    fake.secondary["server_port"] = "9090"
    fake.batch_script = [
        {"server_port": ("ok", "9090")},
        {"server_port": ("ok", "+09090")},  # same representation -> no event
        {"server_port": ("ok", "9091")},
    ]
    w = _start_poll(tmp_path, fake, watchers)
    _, _, runtime = _runtime_after(fake, w, 5)
    rest = _drop_baselines([e for e in runtime if e["path"] == "server.port"],
                           {"server.port": "9090"})
    assert [key_of(e) for e in rest] == [
        key_of(ev("server.port", "integer", "9090", "9091")),
    ]


def test_secondary_poll_parse_failure_skipped(tmp_path, fake, watchers):
    fake.secondary["server_port"] = "9090"
    fake.batch_script = [
        {"server_port": ("ok", "9090")},
        {"server_port": ("ok", "garbage")},
        {"server_port": ("ok", "9092")},
    ]
    w = _start_poll(tmp_path, fake, watchers)
    _, _, runtime = _runtime_after(fake, w, 5)
    rest = _drop_baselines([e for e in runtime if e["path"] == "server.port"],
                           {"server.port": "9090"})
    assert [key_of(e) for e in rest] == [
        key_of(ev("server.port", "integer", "9090", "9092")),
    ]


def test_secondary_poll_keeps_running(tmp_path, fake, watchers):
    fake.secondary["server_port"] = "1"
    w = _start_poll(tmp_path, fake, watchers)
    reached = w.wait_until(lambda: fake.batch_calls >= 3)
    alive = w.proc.poll() is None
    w.stop()
    assert reached and alive, f"stderr={''.join(w.err)!r}"
