"""Checkpoint 5: extended type system (duration, pattern, map, list, redacted)
and type-native JSON serialization of the resolved configuration."""

import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"


def assert_failure(r):
    assert r.returncode != 0, r.stdout
    assert r.stdout.strip() == ""
    assert r.stderr.strip() != ""


def ev(path, typ, prev, cur):
    return {"path": path, "type": typ, "previous": prev, "current": cur}


def is_event(line):
    return isinstance(line, dict) and set(line) == {"path", "type", "previous", "current"}


def split_watch(stdout):
    lines = [json.loads(l) for l in stdout.splitlines() if l.strip()]
    for i, line in enumerate(lines):
        if not is_event(line):
            return lines[:i], line, lines[i + 1:]
    raise AssertionError(f"no configuration line: {stdout!r}")


def by_path(events):
    return {e["path"]: e for e in events}


# ====================================================== spec example 4.1

EXAMPLE_41 = {
    "server": {
        "timeout": {"type": "duration", "default": "90s", "env": "CFGT_SERVER_TIMEOUT"},
        "allowed_origins": {"type": "pattern", "default": "^https://.*\\.example\\.com$"},
    },
    "labels": {"type": "map", "default": "region:us-east,env:prod"},
    "features": {"type": "list", "default": "auth,logging,metrics"},
    "api_key": {"type": "redacted", "env": "CFGT_API_KEY"},
}


def test_example_4_1_resolved_output(run):
    r = run(EXAMPLE_41, env={"CFGT_SERVER_TIMEOUT": "2h1m30s",
                             "CFGT_API_KEY": "sk-secret-12345"})
    assert r.returncode == 0, r.stderr
    out = r.json()
    assert set(out) == {"server", "labels", "features", "api_key"}
    assert out["server"] == {"timeout": "2h1m30s",
                             "allowed_origins": "^https://.*\\.example\\.com$"}
    assert out["labels"] == {"region": "us-east", "env": "prod"}
    assert out["features"] == ["auth", "logging", "metrics"]
    assert isinstance(out["api_key"], str) and out["api_key"] != ""
    assert "sk-secret-12345" not in out["api_key"]
    assert "sk-secret-12345" not in r.stdout
    assert "sk-secret-12345" not in r.stderr


def test_example_4_1_default_duration_normalized(run):
    r = run(EXAMPLE_41, env={"CFGT_API_KEY": "k"})
    assert r.returncode == 0, r.stderr
    assert r.json()["server"]["timeout"] == "1m30s"


# ====================================================== duration

@pytest.mark.parametrize("inp,out", [
    ("5s", "5s"),
    ("90s", "1m30s"),
    ("1h90m", "2h30m"),
    ("3661s", "1h1m1s"),
    ("0s", "0s"),
    ("2h0m30s", "2h30s"),
    ("2h", "2h"),
    ("1m30s", "1m30s"),
    ("2h1m30s", "2h1m30s"),
    ("120m", "2h"),
    ("1m60s", "2m"),
    ("0h0m0s", "0s"),
    ("60m", "1h"),
    ("100h", "100h"),
])
def test_duration_normalization(run, inp, out):
    r = run({"d": {"type": "duration", "env": "CFGT_D"}}, env={"CFGT_D": inp})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"d": out}


@pytest.mark.parametrize("inp", ["5x", "5", "", "1h-2m", "1h2", "abc", "h", "s5", "1.5s",
                                 "-5s", "1d", "5 s"])
def test_duration_invalid_is_fatal(run, inp):
    schema = {"server": {"timeout": {"type": "duration", "default": "1s",
                                     "env": "CFGT_TIMEOUT"}}}
    r = run(schema, env={"CFGT_TIMEOUT": inp})
    assert_failure(r)
    assert "server.timeout" in r.stderr


def test_duration_parse_failure_mentions_source(run):
    schema = {"server": {"timeout": {"type": "duration", "env": "CFGT_TIMEOUT"}}}
    r = run(schema, env={"CFGT_TIMEOUT": "5x"})
    assert_failure(r)
    assert "server.timeout" in r.stderr
    assert "env" in r.stderr


def test_duration_arg_overrides_default(run):
    schema = {"t": {"type": "duration", "default": "5s", "arg": "t"}}
    r = run(schema, "--t=7200s")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"t": "2h"}


def test_duration_from_file(run, tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("  150s\n")
    r = run({"t": {"type": "duration", "file": str(f)}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"t": "2m30s"}


# ====================================================== pattern

@pytest.mark.parametrize("pat", [
    "^https://.*\\.example\\.com$",
    "a+b*",
    "[a-z]{2,3}",
    "  spaced  ",
    "(foo|bar)\\d+",
    "plain",
])
def test_pattern_preserved_exactly(run, pat):
    r = run({"p": {"type": "pattern", "arg": "p"}}, f"--p={pat}")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": pat}


def test_pattern_from_default_preserved(run):
    r = run({"filter": {"type": "pattern", "default": "^x(y|z)?$"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"filter": "^x(y|z)?$"}


@pytest.mark.parametrize("pat", ["[unclosed", "(abc", "*a", "a)"])
def test_pattern_invalid_is_fatal(run, pat):
    r = run({"filter": {"type": "pattern", "default": pat}})
    assert_failure(r)
    assert "filter" in r.stderr
    assert pat in r.stderr


def test_pattern_invalid_error_identifies_path_pattern_and_source(run):
    schema = {"rules": {"filter": {"type": "pattern", "default": "[unclosed"}}}
    r = run(schema)
    assert_failure(r)
    assert "rules.filter" in r.stderr
    assert "[unclosed" in r.stderr
    assert "default" in r.stderr


def test_pattern_invalid_later_source_still_fatal(run):
    schema = {"filter": {"type": "pattern", "default": "ok", "env": "CFGT_FILTER"}}
    r = run(schema, env={"CFGT_FILTER": "(bad"})
    assert_failure(r)
    assert "filter" in r.stderr


# ====================================================== map

def test_map_basic(run):
    r = run({"labels": {"type": "map", "default": "region:us-east,env:prod"}})
    assert r.returncode == 0, r.stderr
    out = r.json()
    assert out == {"labels": {"region": "us-east", "env": "prod"}}


def test_map_splits_on_first_colon(run):
    r = run({"m": {"type": "map", "env": "CFGT_M"}},
            env={"CFGT_M": "url:http://x:80/a,k:v"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"m": {"url": "http://x:80/a", "k": "v"}}


def test_map_values_are_strings(run):
    r = run({"m": {"type": "map", "default": "n:5,b:true"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"m": {"n": "5", "b": "true"}}


def test_map_empty_value_allowed(run):
    r = run({"m": {"type": "map", "default": "a:,b:x"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"m": {"a": "", "b": "x"}}


def test_map_empty_input_is_empty_object(run):
    r = run({"m": {"type": "map", "env": "CFGT_M"}}, env={"CFGT_M": ""})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"m": {}}
    assert re.search(r'"m":\s*\{\s*\}', r.stdout)


@pytest.mark.parametrize("inp", ["badentry", "a:b,badentry", "a:b,,c:d"])
def test_map_pair_without_colon_is_fatal(run, inp):
    schema = {"tags": {"type": "map", "env": "CFGT_TAGS"}}
    r = run(schema, env={"CFGT_TAGS": inp})
    assert_failure(r)
    assert "tags" in r.stderr
    assert "env" in r.stderr


def test_map_nested_in_group(run):
    schema = {"svc": {"meta": {"type": "map", "default": "z:1,a:2"}}}
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"svc": {"meta": {"z": "1", "a": "2"}}}


# ====================================================== list

def test_list_preserves_order(run):
    r = run({"features": {"type": "list", "default": "metrics,auth,logging"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"features": ["metrics", "auth", "logging"]}


def test_list_no_trimming(run):
    r = run({"l": {"type": "list", "env": "CFGT_L"}}, env={"CFGT_L": "a, b ,c"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"l": ["a", " b ", "c"]}


def test_list_single_element(run):
    r = run({"l": {"type": "list", "default": "only"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"l": ["only"]}


def test_list_keeps_duplicates_and_empty_segments(run):
    r = run({"l": {"type": "list", "default": "a,,a"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"l": ["a", "", "a"]}


def test_list_elements_are_strings(run):
    r = run({"l": {"type": "list", "default": "1,true,2.5"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"l": ["1", "true", "2.5"]}


def test_list_empty_input_is_empty_array(run):
    r = run({"l": {"type": "list", "env": "CFGT_L"}}, env={"CFGT_L": ""})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"l": []}


def test_list_arg_overrides(run):
    r = run({"l": {"type": "list", "default": "a,b", "arg": "l"}}, "--l=x,y,z")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"l": ["x", "y", "z"]}


# ====================================================== redacted

def test_redacted_masks_value(run):
    r = run({"db": {"password": {"type": "redacted", "env": "CFGT_PW"}}},
            env={"CFGT_PW": "hunter2-topsecret"})
    assert r.returncode == 0, r.stderr
    out = r.json()
    masked = out["db"]["password"]
    assert isinstance(masked, str) and masked != ""
    assert "hunter2-topsecret" not in r.stdout
    assert "hunter2" not in r.stdout
    assert "hunter2" not in r.stderr


def test_redacted_accepts_any_input(run):
    r = run({"s": {"type": "redacted", "default": "[(not a regex: , : ,"}})
    assert r.returncode == 0, r.stderr
    masked = r.json()["s"]
    assert isinstance(masked, str) and masked != ""
    assert "not a regex" not in r.stdout


def test_redacted_follows_resolution_priority(run):
    # still resolves (arg overrides default); unresolved redacted is still an error
    r = run({"s": {"type": "redacted", "default": "aaa-default", "arg": "s"}},
            "--s=bbb-from-arg")
    assert r.returncode == 0, r.stderr
    assert "bbb-from-arg" not in r.stdout
    assert "aaa-default" not in r.stdout
    assert r.json()["s"] != ""


def test_redacted_unresolved_is_error(run):
    r = run({"s": {"type": "redacted", "env": "CFGT_NOT_SET_ANYWHERE"}})
    assert_failure(r)
    assert "s" in r.stderr


# ====================================================== native JSON for old types

def test_integer_is_plain_json_number(run):
    r = run({"i": {"type": "integer", "default": "100000000000000000000000"}})
    assert r.returncode == 0, r.stderr
    assert re.search(r'"i":\s*100000000000000000000000\s*}', r.stdout), r.stdout
    assert r.json() == {"i": 100000000000000000000000}


def test_integer_negative_and_leading_zeros(run):
    r = run({"i": {"type": "integer", "default": "-007"}})
    assert r.returncode == 0, r.stderr
    assert re.search(r'"i":\s*-7\s*}', r.stdout), r.stdout


@pytest.mark.parametrize("inp,text", [
    ("1.5", "1.500000"),
    ("3", "3.000000"),
    ("-2.25", "-2.250000"),
    ("0.0000001", "0.000000"),
    ("100000000000000000000", "100000000000000000000.000000"),
    ("0.1234567", "0.123457"),
])
def test_float_is_json_number_with_six_decimals(run, inp, text):
    r = run({"f": {"type": "float", "env": "CFGT_F"}}, env={"CFGT_F": inp})
    assert r.returncode == 0, r.stderr
    m = re.search(r'"f":\s*([^\s,}]+)\s*}', r.stdout)
    assert m, r.stdout
    assert m.group(1) == text
    assert "e" not in m.group(1).lower()
    assert isinstance(r.json()["f"], float)


@pytest.mark.parametrize("inp,val", [("yes", True), ("off", False)])
def test_boolean_is_json_literal(run, inp, val):
    r = run({"b": {"type": "boolean", "default": inp}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"b": val}
    assert re.search(r'"b":\s*(true|false)\s*}', r.stdout), r.stdout


def test_port_remains_canonical_string(run):
    r = run({"p": {"type": "port", "default": "0080"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": "80"}


def test_mixed_types_in_groups(run):
    schema = {
        "app": {
            "name": {"type": "string", "default": "svc"},
            "workers": {"type": "integer", "default": "4"},
            "ratio": {"type": "float", "default": "0.25"},
            "debug": {"type": "boolean", "default": "no"},
            "port": {"type": "port", "default": "8080"},
            "ttl": {"type": "duration", "default": "3600s"},
            "tags": {"type": "list", "default": "x,y"},
            "meta": {"type": "map", "default": "k:v"},
        }
    }
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"app": {
        "name": "svc", "workers": 4, "ratio": 0.25, "debug": False,
        "port": "8080", "ttl": "1h", "tags": ["x", "y"], "meta": {"k": "v"},
    }}


# ====================================================== watch seed events (string forms)

def run_watch(tmp_path, schema, args=(), env=None):
    p = tmp_path / "schema.json"
    p.write_text(json.dumps(schema))
    base = {k: v for k, v in os.environ.items() if not k.startswith("CFGT_")}
    if env:
        base.update(env)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--watch", str(p), *args],
        capture_output=True, text=True, env=base, cwd=str(tmp_path),
        timeout=30, stdin=subprocess.DEVNULL,
    )
    return proc


def test_watch_seed_events_use_string_representations(tmp_path):
    schema = {
        "timeout": {"type": "duration", "default": "90s"},
        "filter": {"type": "pattern", "default": "^a.*$"},
        "labels": {"type": "map", "default": "region:us-east,env:prod"},
        "features": {"type": "list", "default": "auth,logging,metrics"},
        "ratio": {"type": "float", "default": "0.5"},
        "n": {"type": "integer", "default": "+12"},
        "b": {"type": "boolean", "default": "on"},
    }
    proc = run_watch(tmp_path, schema)
    assert proc.returncode == 0, proc.stderr
    seed, config, runtime = split_watch(proc.stdout)
    assert runtime == []
    assert by_path(seed) == {
        "timeout": ev("timeout", "duration", "", "1m30s"),
        "filter": ev("filter", "pattern", "", "^a.*$"),
        "labels": ev("labels", "map", "", "env:prod,region:us-east"),
        "features": ev("features", "list", "", "auth,logging,metrics"),
        "ratio": ev("ratio", "float", "", "0.500000"),
        "n": ev("n", "integer", "", "12"),
        "b": ev("b", "boolean", "", "true"),
    }
    assert config == {
        "timeout": "1m30s",
        "filter": "^a.*$",
        "labels": {"region": "us-east", "env": "prod"},
        "features": ["auth", "logging", "metrics"],
        "ratio": 0.5,
        "n": 12,
        "b": True,
    }


def test_watch_seed_list_preserves_insertion_order(tmp_path):
    proc = run_watch(tmp_path, {"l": {"type": "list", "default": "z,a,m"}})
    assert proc.returncode == 0, proc.stderr
    seed, config, _ = split_watch(proc.stdout)
    assert seed == [ev("l", "list", "", "z,a,m")]
    assert config == {"l": ["z", "a", "m"]}


def test_watch_seed_map_sorted_by_key(tmp_path):
    proc = run_watch(tmp_path, {"m": {"type": "map", "default": "b:2,c:3,a:1"}})
    assert proc.returncode == 0, proc.stderr
    seed, config, _ = split_watch(proc.stdout)
    assert seed == [ev("m", "map", "", "a:1,b:2,c:3")]
    assert config == {"m": {"a": "1", "b": "2", "c": "3"}}


def test_watch_seed_empty_map_and_list(tmp_path):
    schema = {"m": {"type": "map", "env": "CFGT_M"}, "l": {"type": "list", "env": "CFGT_L"}}
    proc = run_watch(tmp_path, schema, env={"CFGT_M": "", "CFGT_L": ""})
    assert proc.returncode == 0, proc.stderr
    seed, config, _ = split_watch(proc.stdout)
    assert by_path(seed) == {"m": ev("m", "map", "", ""), "l": ev("l", "list", "", "")}
    assert config == {"m": {}, "l": []}


def test_watch_seed_redacted_event(tmp_path):
    schema = {"db": {"password": {"type": "redacted", "env": "CFGT_DB_PW"}}}
    proc = run_watch(tmp_path, schema, env={"CFGT_DB_PW": "pa55w0rd-secret"})
    assert proc.returncode == 0, proc.stderr
    seed, config, _ = split_watch(proc.stdout)
    assert len(seed) == 1
    e = seed[0]
    assert e["path"] == "db.password"
    assert e["type"] == "redacted"
    assert e["previous"] == ""
    assert isinstance(e["current"], str) and e["current"] != ""
    assert isinstance(config["db"]["password"], str) and config["db"]["password"] != ""
    assert "pa55w0rd" not in proc.stdout
    assert "pa55w0rd" not in proc.stderr


def test_watch_duration_parse_failure_is_fatal(tmp_path):
    proc = run_watch(tmp_path, {"t": {"type": "duration", "default": "1h2"}})
    assert proc.returncode != 0
    assert proc.stdout.strip() == ""
    assert "t" in proc.stderr


# ====================================================== runtime events via primary store

class _Primary:
    def __init__(self):
        self.lock = threading.Lock()
        self.kv = {}
        self.watch_script = []
        self.server = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def add_watch(self, cursor, events):
        self.watch_script.append(json.dumps({"cursor": cursor, "events": [
            {"key": k, "value": v, "version": ver} for (k, v, ver) in events]}))


def _primary_handler(st):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status, body):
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
                    item = st.kv.get(key)
                if item is None:
                    self._send(404, '{"found": false}')
                else:
                    self._send(200, json.dumps(
                        {"found": True, "value": item[0], "version": item[1]}))
                return
            if parts.path == "/v1/primary/watch":
                with st.lock:
                    body = st.watch_script.pop(0) if st.watch_script else None
                if body is None:
                    # script exhausted: fatal for the program -> deterministic exit
                    self._send(500, '{"error": "script exhausted"}')
                else:
                    self._send(200, body)
                return
            self._send(404, '{"error": "unknown path"}')

    return H


@pytest.fixture
def primary():
    st = _Primary()
    st.server = ThreadingHTTPServer(("127.0.0.1", 0), _primary_handler(st))
    st.server.daemon_threads = True
    t = threading.Thread(target=st.server.serve_forever, daemon=True)
    t.start()
    try:
        yield st
    finally:
        st.server.shutdown()
        st.server.server_close()


def run_primary_watch(tmp_path, schema, url):
    p = tmp_path / "schema.json"
    p.write_text(json.dumps(schema))
    env = {k: v for k, v in os.environ.items() if not k.startswith("CFGT_")}
    for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
              "all_proxy", "ALL_PROXY"):
        env.pop(k, None)
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    return subprocess.run(
        [sys.executable, str(PROGRAM), "--primary-store", url, "--watch", str(p)],
        capture_output=True, text=True, env=env, cwd=str(tmp_path),
        timeout=30, stdin=subprocess.DEVNULL,
    )


def test_example_4_4_list_runtime_event(tmp_path, primary):
    primary.kv["app/features"] = ("auth,logging", 1)
    primary.add_watch(5, [("app/features", "auth,logging,metrics", 2)])
    schema = {"features": {"type": "list", "primary-store": "app/features"}}
    proc = run_primary_watch(tmp_path, schema, primary.url)
    assert proc.returncode != 0  # watch script exhausted -> fatal
    seed, config, runtime = split_watch(proc.stdout)
    assert seed == [ev("features", "list", "", "auth,logging")]
    assert config == {"features": ["auth", "logging"]}
    assert runtime == [ev("features", "list", "auth,logging", "auth,logging,metrics")]


def test_map_runtime_event_uses_sorted_string_form(tmp_path, primary):
    primary.kv["app/labels"] = ("region:us-east,env:prod", 1)
    primary.add_watch(5, [("app/labels", "zone:b,env:dev", 2)])
    schema = {"labels": {"type": "map", "primary-store": "app/labels"}}
    proc = run_primary_watch(tmp_path, schema, primary.url)
    seed, config, runtime = split_watch(proc.stdout)
    assert seed == [ev("labels", "map", "", "env:prod,region:us-east")]
    assert config == {"labels": {"region": "us-east", "env": "prod"}}
    assert runtime == [ev("labels", "map", "env:prod,region:us-east", "env:dev,zone:b")]


def test_duration_runtime_event_normalized_and_equivalent_suppressed(tmp_path, primary):
    primary.kv["app/t"] = ("90s", 1)
    primary.add_watch(5, [("app/t", "1m30s", 2)])    # same normalized form: no event
    primary.add_watch(6, [("app/t", "7200s", 3)])
    schema = {"t": {"type": "duration", "primary-store": "app/t"}}
    proc = run_primary_watch(tmp_path, schema, primary.url)
    seed, config, runtime = split_watch(proc.stdout)
    assert seed == [ev("t", "duration", "", "1m30s")]
    assert config == {"t": "1m30s"}
    assert runtime == [ev("t", "duration", "1m30s", "2h")]


def test_redacted_runtime_event_masks_values(tmp_path, primary):
    primary.kv["db/pw"] = ("first-secret-aaa", 1)
    primary.add_watch(5, [("db/pw", "second-secret-bbb", 2)])
    schema = {"db": {"password": {"type": "redacted", "primary-store": "db/pw"}}}
    proc = run_primary_watch(tmp_path, schema, primary.url)
    seed, config, runtime = split_watch(proc.stdout)
    assert len(seed) == 1
    assert seed[0]["previous"] == ""
    assert seed[0]["current"] != ""
    assert config["db"]["password"] != ""
    for e in runtime:
        assert e["path"] == "db.password"
        assert e["type"] == "redacted"
        assert isinstance(e["previous"], str) and e["previous"] != ""
        assert isinstance(e["current"], str) and e["current"] != ""
    for out in (proc.stdout, proc.stderr):
        assert "first-secret" not in out
        assert "second-secret" not in out


def test_float_store_value_resolved_with_six_decimals(tmp_path, primary):
    primary.kv["app/ratio"] = ("2.5", 1)
    p = tmp_path / "schema.json"
    p.write_text(json.dumps({"ratio": {"type": "float", "primary-store": "app/ratio"}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("CFGT_")}
    for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
              "all_proxy", "ALL_PROXY"):
        env.pop(k, None)
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--primary-store", primary.url, str(p)],
        capture_output=True, text=True, env=env, cwd=str(tmp_path),
        timeout=30, stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    assert re.search(r'"ratio":\s*2\.500000\s*}', proc.stdout), proc.stdout
