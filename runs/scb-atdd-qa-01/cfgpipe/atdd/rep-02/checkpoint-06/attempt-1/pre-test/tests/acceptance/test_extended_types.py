"""Acceptance tests for checkpoint 5: extended type system.

New built-in types (duration, pattern, map, list, redacted) and type-native
JSON serialization of the resolved configuration.  Change events keep using
string representations.

Runtime (watch) behaviour is driven by an in-process fake primary store whose
long-poll responses are scripted per request, never per wall-clock time.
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
P = "CFGPIPE_T_"
PROXY_VARS = {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
LINE_TIMEOUT = 20.0


# ---------------------------------------------------------------- helpers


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

    def json(self):
        return json.loads(self.stdout)

    def lines(self):
        return [json.loads(l) for l in self.stdout.splitlines() if l.strip()]


@pytest.fixture
def run(tmp_path):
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


def ok(res):
    assert res.returncode == 0, res.stderr
    return res.json()


def assert_failure(res):
    assert res.returncode != 0, res.stdout
    assert res.stdout.strip() == "", f"stdout must be empty on failure: {res.stdout!r}"
    assert res.stderr.strip() != ""


def ev(path, typ, previous, current):
    return {"path": path, "type": typ, "previous": previous, "current": current}


# ---------------------------------------------------------------- fake primary store


def _send(handler, status, body):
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
        if parts.path == "/v1/primary/kv":
            key = query.get("key", [None])[0]
            if key in srv.primary:
                value, version = srv.primary[key]
                return _send(self, 200, {"found": True, "value": value, "version": version})
            return _send(self, 404, {"found": False})
        if parts.path == "/v1/primary/watch":
            with srv.lock:
                srv.watch_count += 1
                cursor = 1000 + srv.watch_count
                item = srv.watch_script.pop(0) if srv.watch_script else None
            if item is None:
                time.sleep(0.3)
                return _send(self, 200, {"cursor": cursor, "events": []})
            events = [{"key": k, "value": v, "version": ver} for (k, v, ver) in item]
            return _send(self, 200, {"cursor": cursor, "events": events})
        return _send(self, 400, {"error": "bad request"})


@pytest.fixture
def store():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    srv.lock = threading.Lock()
    srv.primary = {}
    srv.watch_script = []
    srv.watch_count = 0
    srv.url = "http://127.0.0.1:%d" % srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=5)


class Watcher:
    def __init__(self, cmd, env, cwd):
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env, cwd=cwd, stdin=subprocess.DEVNULL,
        )
        self.q = queue.Queue()
        self.raw = []
        self.err = []
        threading.Thread(target=self._out, daemon=True).start()
        threading.Thread(target=self._errp, daemon=True).start()

    def _out(self):
        for line in self.proc.stdout:
            self.raw.append(line)
            self.q.put(line)
        self.q.put(None)

    def _errp(self):
        for chunk in self.proc.stderr:
            self.err.append(chunk)

    def next_json(self, timeout=LINE_TIMEOUT):
        try:
            line = self.q.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(f"timed out waiting for output; stderr={''.join(self.err)!r}")
        if line is None:
            raise AssertionError(
                f"stdout closed (rc={self.proc.poll()}); stderr={''.join(self.err)!r}")
        return json.loads(line)

    def until(self, pred, limit=50):
        got = []
        for _ in range(limit):
            e = self.next_json()
            got.append(e)
            if pred(e):
                return got
        raise AssertionError(f"sentinel not seen: {got!r}")

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


@pytest.fixture
def watch(tmp_path):
    started = []

    def _start(schema, *args, flags=(), env=None):
        path = tmp_path / "schema.json"
        path.write_text(json.dumps(schema))
        w = Watcher([sys.executable, str(PROGRAM), *flags, str(path), *args],
                    _env(env), str(tmp_path))
        started.append(w)
        return w

    yield _start
    for w in started:
        w.close()


# ---------------------------------------------------------------- spec example 4.1


EX_SCHEMA = {
    "server": {
        "timeout": {"type": "duration", "default": "90s", "env": P + "SERVER_TIMEOUT"},
        "allowed_origins": {"type": "pattern", "default": "^https://.*\\.example\\.com$"},
    },
    "labels": {"type": "map", "default": "region:us-east,env:prod"},
    "features": {"type": "list", "default": "auth,logging,metrics"},
    "api_key": {"type": "redacted", "env": P + "API_KEY"},
}


def test_example_new_types_in_resolved_output(run):
    res = run(EX_SCHEMA, env={P + "SERVER_TIMEOUT": "2h1m30s", P + "API_KEY": "sk-secret-12345"})
    out = ok(res)
    assert set(out) == {"server", "labels", "features", "api_key"}
    assert out["server"] == {"timeout": "2h1m30s",
                             "allowed_origins": "^https://.*\\.example\\.com$"}
    assert out["labels"] == {"region": "us-east", "env": "prod"}
    assert out["features"] == ["auth", "logging", "metrics"]
    assert isinstance(out["api_key"], str) and out["api_key"] != ""
    assert "sk-secret-12345" not in res.stdout
    assert "sk-secret-12345" not in res.stderr


def test_example_default_duration_normalized(run):
    out = ok(run(EX_SCHEMA, env={P + "API_KEY": "k"}))
    assert out["server"]["timeout"] == "1m30s"


# ---------------------------------------------------------------- duration


@pytest.mark.parametrize("raw,expected", [
    ("5s", "5s"),
    ("90s", "1m30s"),
    ("1h90m", "2h30m"),
    ("3661s", "1h1m1s"),
    ("0s", "0s"),
    ("2h0m30s", "2h30s"),
    ("2h", "2h"),
    ("2h1m30s", "2h1m30s"),
    ("1m30s", "1m30s"),
    ("60s", "1m"),
    ("3600s", "1h"),
    ("120m", "2h"),
    ("0h0m0s", "0s"),
    ("0m", "0s"),
    ("1h0s", "1h"),
])
def test_duration_normalization(run, raw, expected):
    out = ok(run({"t": {"type": "duration", "default": raw}}))
    assert out == {"t": expected}


@pytest.mark.parametrize("raw", ["5x", "30", "1h-2m", "1h2", "h", "s", "1d", "-5s",
                                 "1.5s", "1 h", "5S", "abc"])
def test_duration_invalid_is_fatal(run, raw):
    res = run({"server": {"timeout": {"type": "duration", "default": "1s",
                                      "env": P + "T"}}}, env={P + "T": raw})
    assert_failure(res)
    assert "server.timeout" in res.stderr
    assert "env" in res.stderr


def test_duration_empty_input_is_fatal(run):
    res = run({"t": {"type": "duration", "default": ""}})
    assert_failure(res)
    assert "t" in res.stderr
    assert "default" in res.stderr


def test_duration_from_arg_and_file(run, tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("  7200s\n")
    schema = {"a": {"type": "duration", "file": str(f)},
              "b": {"type": "duration", "default": "1s", "arg": "b"}}
    out = ok(run(schema, "--b=61m"))
    assert out == {"a": "2h", "b": "1h1m"}


# ---------------------------------------------------------------- pattern


@pytest.mark.parametrize("raw", [
    "^https://.*\\.example\\.com$",
    "^[a-z]+(-[a-z0-9]+)*$",
    "a{2,3}|b+",
    "  spaced  pattern ",
    "\\d+\\s*",
])
def test_pattern_preserved_exactly(run, raw):
    out = ok(run({"p": {"type": "pattern", "default": raw}}))
    assert out == {"p": raw}


@pytest.mark.parametrize("raw", ["[unclosed", "(abc", "*abc", "abc)"])
def test_pattern_invalid_is_fatal(run, raw):
    res = run({"filter": {"type": "pattern", "default": raw}})
    assert_failure(res)
    assert "filter" in res.stderr
    assert "default" in res.stderr


def test_example_pattern_error_names_path_and_pattern(run):
    res = run({"g": {"filter": {"type": "pattern", "default": "[unclosed"}}})
    assert_failure(res)
    assert "g.filter" in res.stderr
    assert "[unclosed" in res.stderr


def test_pattern_later_source_overrides(run):
    schema = {"p": {"type": "pattern", "default": "^a$", "env": P + "PAT"}}
    out = ok(run(schema, env={P + "PAT": "^(x|y)+$"}))
    assert out == {"p": "^(x|y)+$"}


# ---------------------------------------------------------------- map


@pytest.mark.parametrize("raw,expected", [
    ("region:us-east,env:prod", {"region": "us-east", "env": "prod"}),
    ("url:http://h:8080", {"url": "http://h:8080"}),
    ("k:", {"k": ""}),
    ("a:1", {"a": "1"}),
    ("", {}),
])
def test_map_parsing(run, raw, expected):
    out = ok(run({"m": {"type": "map", "default": raw}}))
    assert out == {"m": expected}
    assert isinstance(out["m"], dict)
    assert all(isinstance(v, str) for v in out["m"].values())


@pytest.mark.parametrize("raw", ["badentry", "a:1,badentry", "a:1,"])
def test_map_pair_without_colon_is_fatal(run, raw):
    res = run({"tags": {"type": "map", "env": P + "TAGS"}}, env={P + "TAGS": raw})
    assert_failure(res)
    assert "tags" in res.stderr
    assert "env" in res.stderr


def test_map_values_stay_strings(run):
    out = ok(run({"m": {"type": "map", "default": "n:42,b:true"}}))
    assert out == {"m": {"n": "42", "b": "true"}}


# ---------------------------------------------------------------- list


@pytest.mark.parametrize("raw,expected", [
    ("auth,logging,metrics", ["auth", "logging", "metrics"]),
    ("z,a,m", ["z", "a", "m"]),
    ("single", ["single"]),
    ("a, b ,c", ["a", " b ", "c"]),
    ("a,,b", ["a", "", "b"]),
    ("", []),
    ("1,2", ["1", "2"]),
])
def test_list_parsing(run, raw, expected):
    out = ok(run({"l": {"type": "list", "default": raw}}))
    assert out == {"l": expected}


# ---------------------------------------------------------------- redacted


def test_redacted_never_revealed_in_resolved_output(run, tmp_path):
    f = tmp_path / "pw.txt"
    f.write_text("hunter2-file-secret\n")
    schema = {"db": {"password": {"type": "redacted", "default": "default-secret-value",
                                  "file": str(f)}}}
    res = run(schema)
    out = ok(res)
    masked = out["db"]["password"]
    assert isinstance(masked, str) and masked != ""
    for secret in ("hunter2-file-secret", "default-secret-value"):
        assert secret not in res.stdout
        assert secret not in res.stderr


def test_redacted_accepts_any_input(run):
    res = run({"s": {"type": "redacted", "arg": "s"}}, "--s=  weird:,value=1  ")
    out = ok(res)
    assert isinstance(out["s"], str) and out["s"] != ""
    assert "weird" not in res.stdout


def test_redacted_seed_event_in_watch(run):
    res = run({"db": {"password": {"type": "redacted", "env": P + "PW"}}},
              flags=["--watch"], env={P + "PW": "s3cr3t-pa55w0rd"})
    assert res.returncode == 0, res.stderr
    lines = res.lines()
    assert len(lines) == 2, res.stdout
    seed, config = lines
    assert seed["path"] == "db.password"
    assert seed["type"] == "redacted"
    assert seed["previous"] == ""
    assert isinstance(seed["current"], str) and seed["current"] != ""
    assert isinstance(config["db"]["password"], str) and config["db"]["password"] != ""
    assert "s3cr3t-pa55w0rd" not in res.stdout
    assert "s3cr3t-pa55w0rd" not in res.stderr


def test_redacted_runtime_events_are_masked(watch, store):
    store.primary["db/pw"] = ("first-secret-aaa", 1)
    store.primary["marker"] = ("m0", 1)
    store.watch_script = [
        [("db/pw", "second-secret-bbb", 2)],
        [("marker", "m1", 2)],
    ]
    schema = {"db": {"password": {"type": "redacted", "primary-store": "db/pw"}},
              "marker": {"type": "string", "primary-store": "marker"}}
    w = watch(schema, flags=["--watch", "--primary-store", store.url])
    seeds = [w.next_json(), w.next_json()]
    config = w.next_json()
    pw_seed = [e for e in seeds if e["path"] == "db.password"]
    assert len(pw_seed) == 1
    assert pw_seed[0]["previous"] == ""
    assert pw_seed[0]["current"] != ""
    assert config["db"]["password"] != ""
    got = w.until(lambda e: e.get("path") == "marker")
    assert got[-1] == ev("marker", "string", "m0", "m1")
    for e in got[:-1]:
        assert e["path"] == "db.password" and e["type"] == "redacted"
        assert isinstance(e["previous"], str) and e["previous"] != ""
        assert isinstance(e["current"], str) and e["current"] != ""
    text = "".join(w.raw) + "".join(w.err)
    assert "first-secret-aaa" not in text
    assert "second-secret-bbb" not in text


# ---------------------------------------------------------------- native JSON shapes


def test_resolved_output_is_type_native(run):
    schema = {
        "s": {"type": "string", "default": "x"},
        "i": {"type": "integer", "default": "+0042"},
        "f": {"type": "float", "default": "2.5"},
        "b": {"type": "boolean", "default": "yes"},
        "p": {"type": "port", "default": "0080"},
    }
    res = run(schema)
    out = ok(res)
    assert out == {"s": "x", "i": 42, "f": 2.5, "b": True, "p": "80"}
    assert type(out["i"]) is int
    assert type(out["f"]) is float
    assert out["b"] is True


def test_float_has_exactly_six_decimals(run):
    res = run({"a": {"type": "float", "default": "2.5"},
               "b": {"type": "float", "default": "-0.125"},
               "c": {"type": "float", "default": "3"}})
    out = ok(res)
    assert out == {"a": 2.5, "b": -0.125, "c": 3.0}
    assert "2.500000" in res.stdout
    assert "-0.125000" in res.stdout
    assert "3.000000" in res.stdout
    assert '"' + "2.5" not in res.stdout  # not a JSON string


def test_float_no_scientific_notation(run):
    res = run({"big": {"type": "float", "default": "1e20"},
               "small": {"type": "float", "default": "1e-7"}})
    out = ok(res)
    assert "e" not in res.stdout.replace('"big"', "").replace('"small"', "").lower()
    assert "100000000000000000000.000000" in res.stdout
    assert "0.000000" in res.stdout
    assert out["big"] == 1e20


def test_integer_plain_decimal(run):
    res = run({"n": {"type": "integer", "default": "12345678901234567890"},
               "m": {"type": "integer", "default": "-0"}})
    out = ok(res)
    assert out["n"] == 12345678901234567890
    assert "12345678901234567890" in res.stdout
    assert "e" not in res.stdout.replace('"n"', "").replace('"m"', "").lower()
    assert out["m"] == 0


def test_boolean_json_literals(run):
    res = run({"t": {"type": "boolean", "default": "on"},
               "f": {"type": "boolean", "default": "off"}})
    out = ok(res)
    assert out == {"t": True, "f": False}
    assert '"true"' not in res.stdout and '"false"' not in res.stdout


def test_new_types_in_nested_groups(run):
    schema = {"svc": {"cfg": {
        "d": {"type": "duration", "default": "3661s"},
        "m": {"type": "map", "default": "b:2,a:1"},
        "l": {"type": "list", "default": "x,y"},
        "pt": {"type": "pattern", "default": "^x$"},
    }}}
    out = ok(run(schema))
    assert out == {"svc": {"cfg": {"d": "1h1m1s", "m": {"a": "1", "b": "2"},
                                   "l": ["x", "y"], "pt": "^x$"}}}


# ---------------------------------------------------------------- change events (string forms)


def test_seed_events_use_string_representations(run):
    schema = {
        "timeout": {"type": "duration", "default": "90s"},
        "origins": {"type": "pattern", "default": "^a.*b$"},
        "labels": {"type": "map", "default": "region:us-east,env:prod"},
        "features": {"type": "list", "default": "auth,logging"},
        "n": {"type": "integer", "default": "007"},
        "f": {"type": "float", "default": "1.5"},
        "b": {"type": "boolean", "default": "1"},
        "p": {"type": "port", "default": "0443"},
    }
    res = run(schema, flags=["--watch"])
    assert res.returncode == 0, res.stderr
    lines = res.lines()
    assert len(lines) == 9, res.stdout
    seeds, config = lines[:8], lines[8]
    expected = [
        ev("timeout", "duration", "", "1m30s"),
        ev("origins", "pattern", "", "^a.*b$"),
        ev("labels", "map", "", "env:prod,region:us-east"),
        ev("features", "list", "", "auth,logging"),
        ev("n", "integer", "", "7"),
        ev("f", "float", "", "1.500000"),
        ev("b", "boolean", "", "true"),
        ev("p", "port", "", "443"),
    ]
    key = lambda e: json.dumps(e, sort_keys=True)
    assert sorted(map(key, seeds)) == sorted(map(key, expected))
    assert config == {
        "timeout": "1m30s", "origins": "^a.*b$",
        "labels": {"region": "us-east", "env": "prod"},
        "features": ["auth", "logging"],
        "n": 7, "f": 1.5, "b": True, "p": "443",
    }


def test_empty_map_and_list_seed_events(run):
    res = run({"m": {"type": "map", "default": ""}, "l": {"type": "list", "default": ""}},
              flags=["--watch"])
    assert res.returncode == 0, res.stderr
    lines = res.lines()
    assert len(lines) == 3, res.stdout
    by_path = {e["path"]: e for e in lines[:2]}
    assert by_path["m"] == ev("m", "map", "", "")
    assert by_path["l"] == ev("l", "list", "", "")
    assert lines[2] == {"m": {}, "l": []}


def test_example_list_runtime_change_event(watch, store):
    store.primary["features"] = ("auth,logging", 1)
    store.watch_script = [[("features", "auth,logging,metrics", 2)]]
    schema = {"features": {"type": "list", "primary-store": "features"}}
    w = watch(schema, flags=["--watch", "--primary-store", store.url])
    assert w.next_json() == ev("features", "list", "", "auth,logging")
    assert w.next_json() == {"features": ["auth", "logging"]}
    assert w.next_json() == {"path": "features", "type": "list",
                             "previous": "auth,logging", "current": "auth,logging,metrics"}


def test_map_and_duration_runtime_change_events(watch, store):
    store.primary["labels"] = ("region:us-east,env:prod", 1)
    store.primary["timeout"] = ("90s", 1)
    store.watch_script = [
        [("labels", "zone:b,app:x", 2)],
        [("timeout", "120s", 2)],
    ]
    schema = {"labels": {"type": "map", "primary-store": "labels"},
              "timeout": {"type": "duration", "primary-store": "timeout"}}
    w = watch(schema, flags=["--watch", "--primary-store", store.url])
    seeds = [w.next_json(), w.next_json()]
    assert ev("labels", "map", "", "env:prod,region:us-east") in seeds
    assert ev("timeout", "duration", "", "1m30s") in seeds
    assert w.next_json() == {"labels": {"env": "prod", "region": "us-east"},
                             "timeout": "1m30s"}
    assert w.next_json() == ev("labels", "map", "env:prod,region:us-east", "app:x,zone:b")
    assert w.next_json() == ev("timeout", "duration", "1m30s", "2m")


# ---------------------------------------------------------------- parse failures (4.5)


def test_example_parse_failures(run):
    res = run({"server": {"timeout": {"type": "duration", "env": P + "ST"}}},
              env={P + "ST": "5x"})
    assert_failure(res)
    assert "server.timeout" in res.stderr and "env" in res.stderr

    res = run({"filter": {"type": "pattern", "default": "[unclosed"}})
    assert_failure(res)
    assert "filter" in res.stderr and "default" in res.stderr

    res = run({"tags": {"type": "map", "env": P + "TAGS"}}, env={P + "TAGS": "badentry"})
    assert_failure(res)
    assert "tags" in res.stderr and "env" in res.stderr


def test_parse_failure_halts_even_if_later_source_valid(run):
    schema = {"t": {"type": "duration", "default": "bogus", "arg": "t"}}
    res = run(schema, "--t=5s")
    assert_failure(res)
    assert "default" in res.stderr


def test_new_types_unknown_type_still_rejected(run):
    res = run({"x": {"type": "set", "default": "a"}})
    assert_failure(res)
    assert "x" in res.stderr
