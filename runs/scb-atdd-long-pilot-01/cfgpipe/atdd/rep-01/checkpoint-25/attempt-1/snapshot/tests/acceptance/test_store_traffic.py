"""Acceptance tests for cfgpipe checkpoint 25: store traffic.

* seed-time secondary reads are batched (POST /v1/secondary/batch-read, at
  most 100 keys per request) when a schema has two or more secondary keys;
* watch-mode polls send the keys chunk by chunk;
* --store-timeout <duration> bounds every store request;
* --store-retries <n> retries seed-time failed requests.

A scripted fake HTTP server on 127.0.0.1 (ephemeral port) implements both
stores.  Every answer can be scripted per request index, so no test depends
on timing except the timeout tests, which use wide margins (1s timeout
against a 4s hold).
"""
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from test_watch_secondary import Watcher, lines, split_output, watchers  # noqa: F401
from test_error_codes import closed_port_url, json_error

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"
TIMEOUT = 40
P = "CFGPIPE_AT25_"
JSON = ["--error-format", "json"]
BATCH = "/v1/secondary/batch-read"
SKV = "/v1/secondary/kv"
PKV = "/v1/primary/kv"


# ---------------------------------------------------------------- fake stores


class Stores:
    def __init__(self):
        self.primary = {}       # key -> value
        self.secondary = {}     # key -> value | ("error", msg)
        # per-endpoint scripts: list of overrides by request index for that
        # endpoint; an entry is None (normal answer), (status, raw_body), or
        # ("sleep", seconds) (hold, then answer normally).
        self.scripts = {PKV: [], SKV: [], BATCH: []}
        self.counts = {PKV: 0, SKV: 0, BATCH: 0}
        self.requests = []      # (method, path, key-or-body)
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, body):
                data = body.encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def do_GET(self):
                parts = urlsplit(self.path)
                q = parse_qs(parts.query, keep_blank_values=True)
                key = (q.get("key") or [None])[0]
                self._send(*fake._answer("GET", parts.path, key))

            def do_POST(self):
                parts = urlsplit(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:
                    body = None
                self._send(*fake._answer("POST", parts.path, body))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _answer(self, method, path, arg):
        with self._lock:
            self.requests.append((method, path, arg))
            idx = self.counts.get(path, 0)
            self.counts[path] = idx + 1
            script = self.scripts.get(path, [])
            entry = script[idx] if idx < len(script) else None
        if entry is not None and entry[0] == "sleep":
            time.sleep(entry[1])
            entry = None
        if entry is not None:
            return entry
        return self._normal(path, arg)

    def _normal(self, path, arg):
        if path == PKV:
            if arg in self.primary:
                return 200, json.dumps({"found": True, "value": self.primary[arg],
                                        "version": 1})
            return 404, json.dumps({"found": False})
        if path == SKV:
            v = self.secondary.get(arg)
            if isinstance(v, str):
                return 200, json.dumps({"found": True, "value": v})
            return 404, json.dumps({"found": False})
        if path == BATCH:
            if not isinstance(arg, dict) or not isinstance(arg.get("keys"), list):
                return 400, json.dumps({"error": "bad body"})
            items = []
            for k in arg["keys"]:
                v = self.secondary.get(k)
                if isinstance(v, str):
                    items.append({"key": k, "status": "ok", "value": v})
                elif isinstance(v, tuple):
                    items.append({"key": k, "status": "error", "error": v[1]})
                else:
                    items.append({"key": k, "status": "missing"})
            return 200, json.dumps({"items": items})
        if path == "/v1/primary/watch":
            return 500, json.dumps({"error": "unavailable"})
        return 404, json.dumps({"error": "no route"})

    def of(self, path):
        with self._lock:
            return [a for m, p, a in self.requests if p == path]

    def batch_keys(self):
        return [b["keys"] for b in self.of(BATCH)]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake():
    s = Stores()
    try:
        yield s
    finally:
        s.close()


# ---------------------------------------------------------------- helpers


def _env():
    return {k: v for k, v in os.environ.items() if not k.startswith(P)}


def run(tmp_path, schema, flags=(), args=()):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema))
    return subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(path), *args],
        cwd=str(tmp_path), env=_env(), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL)


def ok_json(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    return json.loads(proc.stdout)


def sec(url, *more):
    return ["--secondary-store", url, *more]


def prim(url, *more):
    return ["--primary-store", url, *more]


def big_schema(nkeys, params_per_key=1):
    """nkeys distinct secondary keys k0000..; params p<key>_<j>."""
    schema = {}
    for j in range(params_per_key):
        for i in range(nkeys):
            schema["p%04d_%d" % (i, j)] = {"type": "string", "default": "d",
                                            "secondary-store": "k%04d" % i}
    return schema


def big_keys(nkeys):
    return ["k%04d" % i for i in range(nkeys)]


def chunks(keys):
    return [keys[i:i + 100] for i in range(0, len(keys), 100)]


EX_SCHEMA = {
    "a": {"type": "string", "default": "-", "secondary-store": "cfg/a"},
    "b": {"type": "integer", "default": "0", "secondary-store": "cfg/b"},
    "c": {"type": "string", "default": "-", "secondary-store": "cfg/a"},
}
EX_ANSWER = (200, json.dumps({"items": [
    {"key": "cfg/a", "status": "ok", "value": "x"},
    {"key": "cfg/b", "status": "missing"}]}))
EX_CONFIG = {"a": "x", "b": 0, "c": "x"}
E503 = (503, json.dumps({"error": "unavailable"}))


# ================================================================ §2 batch seed


def test_example_single_batch_request(tmp_path, fake):
    fake.secondary["cfg/a"] = "x"
    proc = run(tmp_path, EX_SCHEMA, flags=sec(fake.url, "--store-retries", "2"))
    assert ok_json(proc) == EX_CONFIG
    assert fake.of(SKV) == []
    assert fake.of(BATCH) == [{"keys": ["cfg/a", "cfg/b"]}]


def test_example_scripted_answer(tmp_path, fake):
    fake.scripts[BATCH] = [EX_ANSWER]
    proc = run(tmp_path, EX_SCHEMA, flags=sec(fake.url))
    assert ok_json(proc) == EX_CONFIG
    assert len(fake.of(BATCH)) == 1 and fake.of(SKV) == []


def test_single_secondary_key_still_uses_get(tmp_path, fake):
    fake.secondary["cfg/a"] = "x"
    schema = {"a": {"type": "string", "secondary-store": "cfg/a"},
              "c": {"type": "string", "secondary-store": "cfg/a"}}
    assert ok_json(run(tmp_path, schema, flags=sec(fake.url))) == {"a": "x", "c": "x"}
    assert fake.of(SKV) == ["cfg/a"]
    assert fake.of(BATCH) == []


def test_keys_in_schema_document_order_with_groups(tmp_path, fake):
    schema = {
        "z": {"type": "string", "default": "1", "secondary-store": "zz"},
        "g": {"m": {"type": "string", "default": "1", "secondary-store": "mm"},
              "a": {"type": "string", "default": "1", "secondary-store": "zz"}},
        "b": {"type": "string", "default": "1", "secondary-store": "aa"},
    }
    ok_json(run(tmp_path, schema, flags=sec(fake.url)))
    assert fake.batch_keys() == [["zz", "mm", "aa"]]


def test_batch_keys_are_composed_keys(tmp_path, fake):
    fake.secondary["app:ttl"] = "5"
    schema = {"ttl": {"type": "integer", "default": "1", "secondary-store": "ttl"},
              "size": {"type": "integer", "default": "2", "secondary-store": "size"}}
    flags = sec(fake.url, "--secondary-store-key-prefix", "app",
                "--secondary-store-key-separator", ":")
    assert ok_json(run(tmp_path, schema, flags=flags)) == {"ttl": 5, "size": 2}
    assert fake.batch_keys() == [["app:ttl", "app:size"]]


def test_batch_ok_values_feed_every_declaring_parameter(tmp_path, fake):
    fake.secondary["cfg/a"] = "x"
    fake.secondary["cfg/b"] = "42"
    assert ok_json(run(tmp_path, EX_SCHEMA, flags=sec(fake.url))) == {
        "a": "x", "b": 42, "c": "x"}


def test_batch_missing_required_is_unresolved(tmp_path, fake):
    schema = {"a": {"type": "string", "secondary-store": "k1"},
              "b": {"type": "string", "default": "d", "secondary-store": "k2"}}
    err = json_error(run(tmp_path, schema, flags=JSON + sec(fake.url)), "UNRESOLVED")
    assert "a" in err["paths"] and "b" not in err["paths"], err


def test_batch_error_item_is_store_error(tmp_path, fake):
    fake.scripts[BATCH] = [(200, json.dumps({"items": [
        {"key": "cfg/a", "status": "ok", "value": "x"},
        {"key": "cfg/b", "status": "error", "error": "io"}]}))]
    proc = run(tmp_path, EX_SCHEMA, flags=JSON + sec(fake.url, "--store-retries", "3"))
    err = json_error(proc, "STORE")
    assert err["source"] == "secondary-store", err
    assert err["key"] == "cfg/b" and err["paths"] == ["b"], err
    assert "status" not in err, err
    assert len(fake.of(BATCH)) == 1  # never retried


def test_batch_error_item_shared_key_lists_all_paths(tmp_path, fake):
    fake.secondary["cfg/a"] = ("error", "io")
    err = json_error(run(tmp_path, EX_SCHEMA, flags=JSON + sec(fake.url)), "STORE")
    assert err["key"] == "cfg/a" and err["paths"] == ["a", "c"], err


def test_batch_http_status_is_failed_request(tmp_path, fake):
    fake.scripts[BATCH] = [E503]
    err = json_error(run(tmp_path, EX_SCHEMA, flags=JSON + sec(fake.url)), "STORE")
    assert err["source"] == "secondary-store" and err["status"] == 503, err
    assert "key" not in err and "paths" not in err, err
    assert len(fake.of(BATCH)) == 1


@pytest.mark.parametrize("body", [
    "not json",
    json.dumps([]),
    json.dumps({}),
    json.dumps({"items": {}}),
    # wrong number of items
    json.dumps({"items": [{"key": "cfg/a", "status": "ok", "value": "x"}]}),
    # wrong order
    json.dumps({"items": [{"key": "cfg/b", "status": "missing"},
                          {"key": "cfg/a", "status": "ok", "value": "x"}]}),
    # wrong key
    json.dumps({"items": [{"key": "cfg/a", "status": "ok", "value": "x"},
                          {"key": "cfg/zzz", "status": "missing"}]}),
    # unknown status
    json.dumps({"items": [{"key": "cfg/a", "status": "ok", "value": "x"},
                          {"key": "cfg/b", "status": "gone"}]}),
    # ok without string value
    json.dumps({"items": [{"key": "cfg/a", "status": "ok", "value": 5},
                          {"key": "cfg/b", "status": "missing"}]}),
    json.dumps({"items": [{"key": "cfg/a", "status": "ok"},
                          {"key": "cfg/b", "status": "missing"}]}),
])
def test_batch_malformed_response_is_failed_request(tmp_path, fake, body):
    fake.scripts[BATCH] = [(200, body)]
    err = json_error(run(tmp_path, EX_SCHEMA, flags=JSON + sec(fake.url)), "STORE")
    assert err["source"] == "secondary-store", err
    assert "key" not in err and "paths" not in err, err


def test_batch_network_error(tmp_path):
    err = json_error(run(tmp_path, EX_SCHEMA, flags=JSON + sec(closed_port_url())),
                     "STORE")
    assert err["source"] == "secondary-store", err
    assert "key" not in err and "paths" not in err and "status" not in err, err


def test_250_keys_three_chunks(tmp_path, fake):
    keys = big_keys(250)
    fake.secondary["k0000"] = "first"
    fake.secondary["k0249"] = "last"
    proc = run(tmp_path, big_schema(250), flags=sec(fake.url))
    cfg = ok_json(proc)
    assert cfg["p0000_0"] == "first" and cfg["p0249_0"] == "last"
    assert cfg["p0100_0"] == "d"
    assert fake.of(SKV) == []
    assert fake.batch_keys() == chunks(keys)
    assert [len(k) for k in fake.batch_keys()] == [100, 100, 50]


def test_exactly_100_keys_one_request(tmp_path, fake):
    ok_json(run(tmp_path, big_schema(100), flags=sec(fake.url)))
    assert fake.batch_keys() == [big_keys(100)]


def test_101_keys_two_requests(tmp_path, fake):
    ok_json(run(tmp_path, big_schema(101), flags=sec(fake.url)))
    assert fake.batch_keys() == chunks(big_keys(101))


def test_example_2000_params_1000_keys_ten_requests(tmp_path, fake):
    fake.secondary["k0999"] = "v"
    cfg = ok_json(run(tmp_path, big_schema(1000, params_per_key=2), flags=sec(fake.url)))
    assert len(cfg) == 2000
    assert cfg["p0999_0"] == "v" and cfg["p0999_1"] == "v"
    assert fake.of(SKV) == []
    assert fake.batch_keys() == chunks(big_keys(1000))


def test_error_in_second_chunk(tmp_path, fake):
    fake.secondary["k0150"] = ("error", "io")
    err = json_error(run(tmp_path, big_schema(250), flags=JSON + sec(fake.url)), "STORE")
    assert err["key"] == "k0150" and err["paths"] == ["p0150_0"], err


def test_failed_second_chunk(tmp_path, fake):
    fake.scripts[BATCH] = [None, (500, "{}")]
    err = json_error(run(tmp_path, big_schema(250), flags=JSON + sec(fake.url)), "STORE")
    assert err["status"] == 500 and "key" not in err, err


# ================================================================ §5 retries


def test_example_retries_recover(tmp_path, fake):
    fake.scripts[BATCH] = [E503, E503, EX_ANSWER]
    proc = run(tmp_path, EX_SCHEMA, flags=sec(fake.url, "--store-retries", "2"))
    assert ok_json(proc) == EX_CONFIG
    assert fake.of(BATCH) == [{"keys": ["cfg/a", "cfg/b"]}] * 3


def test_example_retries_exhausted(tmp_path, fake):
    fake.scripts[BATCH] = [E503, E503, EX_ANSWER]
    proc = run(tmp_path, EX_SCHEMA, flags=JSON + sec(fake.url, "--store-retries", "1"))
    err = json_error(proc, "STORE")
    assert err["source"] == "secondary-store" and err["status"] == 503, err
    assert len(fake.of(BATCH)) == 2


def test_default_no_retry(tmp_path, fake):
    fake.scripts[BATCH] = [E503, EX_ANSWER]
    json_error(run(tmp_path, EX_SCHEMA, flags=JSON + sec(fake.url)), "STORE")
    assert len(fake.of(BATCH)) == 1


def test_retries_zero_explicit(tmp_path, fake):
    fake.scripts[BATCH] = [E503, EX_ANSWER]
    json_error(run(tmp_path, EX_SCHEMA,
                   flags=JSON + sec(fake.url, "--store-retries", "0")), "STORE")
    assert len(fake.of(BATCH)) == 1


def test_last_failure_reported(tmp_path, fake):
    fake.scripts[BATCH] = [E503, (502, "{}")]
    err = json_error(run(tmp_path, EX_SCHEMA,
                         flags=JSON + sec(fake.url, "--store-retries", "1")), "STORE")
    assert err["status"] == 502, err


def test_retry_malformed_batch_then_ok(tmp_path, fake):
    fake.scripts[BATCH] = [(200, "garbage"), EX_ANSWER]
    proc = run(tmp_path, EX_SCHEMA, flags=sec(fake.url, "--store-retries", "1"))
    assert ok_json(proc) == EX_CONFIG
    assert len(fake.of(BATCH)) == 2


def test_retry_applies_per_chunk(tmp_path, fake):
    fake.scripts[BATCH] = [None, E503, None, E503, None]
    ok_json(run(tmp_path, big_schema(250), flags=sec(fake.url, "--store-retries", "1")))
    c = chunks(big_keys(250))
    assert fake.batch_keys() == [c[0], c[1], c[1], c[2], c[2]]


def test_primary_get_retried(tmp_path, fake):
    fake.primary["p/k"] = "v"
    fake.scripts[PKV] = [E503, (200, "{bad"), None]
    schema = {"a": {"type": "string", "primary-store": "p/k"}}
    proc = run(tmp_path, schema, flags=prim(fake.url, "--store-retries", "2"))
    assert ok_json(proc) == {"a": "v"}
    assert fake.of(PKV) == ["p/k"] * 3


def test_primary_get_retries_exhausted(tmp_path, fake):
    fake.primary["p/k"] = "v"
    fake.scripts[PKV] = [E503, (500, "{}"), None]
    schema = {"a": {"type": "string", "primary-store": "p/k"}}
    err = json_error(run(tmp_path, schema,
                         flags=JSON + prim(fake.url, "--store-retries", "1")), "STORE")
    assert err["source"] == "primary-store" and err["status"] == 500, err
    assert len(fake.of(PKV)) == 2


def test_primary_404_not_retried(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "d", "primary-store": "p/k"}}
    proc = run(tmp_path, schema, flags=prim(fake.url, "--store-retries", "3"))
    assert ok_json(proc) == {"a": "d"}
    assert fake.of(PKV) == ["p/k"]


def test_secondary_single_get_retried(tmp_path, fake):
    fake.secondary["s/k"] = "v"
    fake.scripts[SKV] = [E503, None]
    schema = {"a": {"type": "string", "secondary-store": "s/k"}}
    proc = run(tmp_path, schema, flags=sec(fake.url, "--store-retries", "1"))
    assert ok_json(proc) == {"a": "v"}
    assert fake.of(SKV) == ["s/k", "s/k"]


def test_secondary_404_not_retried(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "d", "secondary-store": "s/k"}}
    ok_json(run(tmp_path, schema, flags=sec(fake.url, "--store-retries", "2")))
    assert fake.of(SKV) == ["s/k"]


def test_missing_items_not_retried(tmp_path, fake):
    ok_json(run(tmp_path, EX_SCHEMA, flags=sec(fake.url, "--store-retries", "2")))
    assert len(fake.of(BATCH)) == 1


def test_network_error_retried_all_attempts(tmp_path):
    # Nothing listens: every attempt fails; still a STORE error.
    err = json_error(run(tmp_path, EX_SCHEMA,
                         flags=JSON + sec(closed_port_url(), "--store-retries", "2")),
                     "STORE")
    assert err["source"] == "secondary-store", err


# ================================================================ §3 polls


def _poll_flags(url, *more):
    return sec(url, "--secondary-store-poll-interval", "1s", "--watch", *more)


def test_poll_cycles_chunked(tmp_path, fake, watchers):
    keys = big_keys(250)
    w = Watcher(tmp_path, big_schema(250), _poll_flags(fake.url))
    watchers.append(w)
    # 3 seed requests + 2 full poll cycles
    reached = w.wait_until(lambda: len(fake.of(BATCH)) >= 9)
    w.stop()
    assert reached, f"only {len(fake.of(BATCH))} batch-reads; stderr={''.join(w.err)!r}"
    got = fake.batch_keys()[:9]
    assert got == chunks(keys) * 3
    assert fake.of(SKV) == []
    for body in fake.batch_keys():
        assert len(body) <= 100


def test_poll_two_keys_seed_then_poll(tmp_path, fake, watchers):
    fake.secondary["cfg/a"] = "x"
    w = Watcher(tmp_path, EX_SCHEMA, _poll_flags(fake.url))
    watchers.append(w)
    reached = w.wait_until(lambda: len(fake.of(BATCH)) >= 3)
    out = w.stop()
    assert reached, w.err
    _, config, _ = split_output(lines(out))
    assert config == EX_CONFIG
    assert fake.of(SKV) == []
    assert fake.batch_keys()[:3] == [["cfg/a", "cfg/b"]] * 3


def test_poll_failure_not_retried(tmp_path, fake, watchers):
    # seed ok, first poll fails. A failed poll is handled as before
    # (checkpoint 8 resilient reads: monitoring goes on, see
    # test_store_refinements), and it is never retried: with a 1m poll
    # interval no further batch-read follows the failed one.
    fake.scripts[BATCH] = [None, E503, None, None, None]
    flags = sec(fake.url, "--secondary-store-poll-interval", "1m", "--watch",
                "--store-retries", "3")
    w = Watcher(tmp_path, EX_SCHEMA, flags)
    watchers.append(w)
    reached = w.wait_until(lambda: len(fake.of(BATCH)) >= 2)
    time.sleep(2)
    count = len(fake.of(BATCH))
    w.stop()
    assert reached, w.err
    assert count == 2


def test_watch_seed_retried(tmp_path, fake, watchers):
    fake.secondary["cfg/a"] = "x"
    fake.scripts[BATCH] = [E503]
    w = Watcher(tmp_path, EX_SCHEMA, _poll_flags(fake.url, "--store-retries", "1"))
    watchers.append(w)
    reached = w.wait_until(lambda: len(fake.of(BATCH)) >= 3)
    out = w.stop()
    assert reached, w.err
    _, config, _ = split_output(lines(out))
    assert config == EX_CONFIG


# ================================================================ §4 timeout


def test_timeout_is_network_error(tmp_path, fake):
    fake.scripts[BATCH] = [("sleep", 4)]
    start = time.monotonic()
    proc = run(tmp_path, EX_SCHEMA, flags=JSON + sec(fake.url, "--store-timeout", "1s"))
    err = json_error(proc, "STORE")
    assert err["source"] == "secondary-store" and "status" not in err, err
    assert time.monotonic() - start < 3.9


def test_timeout_then_retry_succeeds(tmp_path, fake):
    fake.secondary["cfg/a"] = "x"
    fake.scripts[BATCH] = [("sleep", 4)]
    proc = run(tmp_path, EX_SCHEMA,
               flags=sec(fake.url, "--store-timeout", "1s", "--store-retries", "1"))
    assert ok_json(proc) == EX_CONFIG
    assert len(fake.of(BATCH)) == 2


def test_timeout_primary_get(tmp_path, fake):
    fake.primary["p/k"] = "v"
    fake.scripts[PKV] = [("sleep", 4)]
    schema = {"a": {"type": "string", "primary-store": "p/k"}}
    err = json_error(run(tmp_path, schema,
                         flags=JSON + prim(fake.url, "--store-timeout", "1s")), "STORE")
    assert err["source"] == "primary-store" and "status" not in err, err


def test_slow_answer_within_timeout(tmp_path, fake):
    fake.secondary["cfg/a"] = "x"
    fake.scripts[BATCH] = [("sleep", 1)]
    proc = run(tmp_path, EX_SCHEMA, flags=sec(fake.url, "--store-timeout", "1m30s"))
    assert ok_json(proc) == EX_CONFIG


def test_default_timeout_five_seconds(tmp_path, fake):
    fake.secondary["cfg/a"] = "x"
    fake.scripts[BATCH] = [("sleep", 1)]
    assert ok_json(run(tmp_path, EX_SCHEMA, flags=sec(fake.url))) == EX_CONFIG


def test_default_timeout_expires(tmp_path, fake):
    fake.scripts[BATCH] = [("sleep", 12)]
    start = time.monotonic()
    err = json_error(run(tmp_path, EX_SCHEMA, flags=JSON + sec(fake.url)), "STORE")
    assert "status" not in err, err
    assert time.monotonic() - start < 11


# ================================================================ §6 flag errors


OK_SCHEMA = {"a": {"type": "string", "default": "x"}}


@pytest.mark.parametrize("flag", ["--store-timeout", "--store-retries"])
def test_flag_without_value(tmp_path, flag):
    proc = subprocess.run([sys.executable, str(PROGRAM), *JSON, flag],
                          cwd=str(tmp_path), env=_env(), capture_output=True,
                          text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    err = json_error(proc, "USAGE")
    assert err["flag"] == flag, err


@pytest.mark.parametrize("flag,value", [
    ("--store-timeout", "5"),
    ("--store-timeout", "0s"),
    ("--store-timeout", "500ms"),
    ("--store-timeout", "1.5s"),
    ("--store-timeout", ""),
    ("--store-retries", "-1"),
    ("--store-retries", "+1"),
    ("--store-retries", "1.5"),
    ("--store-retries", "two"),
    ("--store-retries", ""),
])
def test_flag_invalid_value(tmp_path, flag, value):
    err = json_error(run(tmp_path, OK_SCHEMA, flags=JSON + [flag, value]), "USAGE")
    assert err["flag"] == flag and err["value"] == value, err


@pytest.mark.parametrize("flags", [
    ["--store-timeout", "5s"], ["--store-timeout", "1m30s"],
    ["--store-retries", "0"], ["--store-retries", "3"],
    ["--store-timeout", "2s", "--store-retries", "007"],
])
def test_valid_flags_without_store(tmp_path, flags):
    assert ok_json(run(tmp_path, OK_SCHEMA, flags=flags)) == {"a": "x"}


@pytest.mark.parametrize("mode", [["--check"], ["--print-priority"]])
def test_flags_validated_in_storeless_modes(tmp_path, mode):
    proc = run(tmp_path, OK_SCHEMA, flags=JSON + mode + ["--store-retries", "two"])
    err = json_error(proc, "USAGE")
    assert err["flag"] == "--store-retries", err
    proc = run(tmp_path, OK_SCHEMA, flags=JSON + mode + ["--store-timeout", "0s"])
    assert json_error(proc, "USAGE")["flag"] == "--store-timeout"


@pytest.mark.parametrize("mode", [["--check"], ["--print-priority"]])
def test_valid_flags_in_storeless_modes(tmp_path, mode):
    base = run(tmp_path, OK_SCHEMA, flags=mode)
    proc = run(tmp_path, OK_SCHEMA,
               flags=mode + ["--store-retries", "2", "--store-timeout", "3s"])
    assert proc.returncode == base.returncode == 0, proc.stderr
    assert proc.stdout == base.stdout
