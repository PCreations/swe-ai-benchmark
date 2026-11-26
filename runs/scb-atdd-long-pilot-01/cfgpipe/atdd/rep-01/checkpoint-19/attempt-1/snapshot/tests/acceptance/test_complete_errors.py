"""Acceptance tests for cfgpipe checkpoint 16: complete error reports.

JSON error lines carry exactly `code`, `message` and the situation-specific
members (path/paths/field/value/flag/source/key/type/constraint/status);
text errors contain the same strings.

A small fake HTTP server on 127.0.0.1 (ephemeral port, no external network)
implements the primary store (kv + watch) and the secondary store (kv).
The watch endpoint answers a fixed scripted response for every request, so
watch-mode runs fail on the first monitoring request and end on their own.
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
P = "CFGPIPE_AT16_"
JSON = ["--error-format", "json"]
EXIT = {"USAGE": 2, "SCHEMA": 3, "UNRESOLVED": 4, "PARSE": 4,
        "CONSTRAINT": 4, "STORE": 5}


# ---------------------------------------------------------------- fake stores


class Stores:
    def __init__(self):
        self.primary = {}        # key -> (value, version)
        self.primary_raw = {}    # key -> (status, body)
        self.secondary = {}      # key -> value
        self.secondary_raw = {}  # key -> (status, body)
        self.watch = (500, json.dumps({"error": "unavailable"}))
        self.requests = []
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
                    fake.requests.append((parts.path, query))
                self._send(*fake._get(parts.path, query))

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:
                    body = None
                keys = body.get("keys", []) if isinstance(body, dict) else []
                items = []
                for k in keys:
                    if k in fake.secondary:
                        items.append({"key": k, "status": "ok", "value": fake.secondary[k]})
                    else:
                        items.append({"key": k, "status": "missing"})
                self._send(200, json.dumps({"items": items}))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _get(self, path, query):
        key = (query.get("key") or [None])[0]
        if path == "/v1/primary/kv":
            if key in self.primary_raw:
                return self.primary_raw[key]
            if key in self.primary:
                value, version = self.primary[key]
                return 200, json.dumps({"found": True, "value": value, "version": version})
            return 404, json.dumps({"found": False})
        if path == "/v1/primary/watch":
            return self.watch
        if path == "/v1/secondary/kv":
            if key in self.secondary_raw:
                return self.secondary_raw[key]
            if key in self.secondary:
                return 200, json.dumps({"found": True, "value": self.secondary[key]})
            return 404, json.dumps({"found": False})
        return 404, json.dumps({"error": "no route"})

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


def closed_port_url():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return "http://127.0.0.1:%d" % port


# ---------------------------------------------------------------- helpers


def _env(env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    if env:
        base.update(env)
    return base


def invoke(tmp_path, argv, env=None):
    return subprocess.run(
        [sys.executable, str(PROGRAM), *argv],
        cwd=str(tmp_path), env=_env(env), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )


def schema_file(tmp_path, schema):
    path = tmp_path / "schema.json"
    path.write_text(schema if isinstance(schema, str) else json.dumps(schema))
    return str(path)


def run(tmp_path, schema, flags=(), args=(), env=None):
    return invoke(tmp_path, [*flags, schema_file(tmp_path, schema), *args], env)


def jerr(proc, code, members):
    """Assert a JSON error of `code` whose members are exactly
    {code, message} | members; return the error object."""
    assert proc.returncode == EXIT[code], (
        f"exit={proc.returncode} expected {EXIT[code]} stderr={proc.stderr!r}")
    objs = []
    for line in proc.stderr.splitlines():
        if line.strip():
            try:
                objs.append(json.loads(line))
            except ValueError:
                pytest.fail(f"stderr line is not JSON: {line!r}")
    errors = [o for o in objs if isinstance(o, dict) and "code" in o]
    assert len(errors) == 1, proc.stderr
    err = errors[0]
    assert objs[-1] is err, proc.stderr
    assert err["code"] == code, err
    assert isinstance(err["message"], str) and err["message"], err
    assert set(err) == {"code", "message"} | set(members), err
    for k, v in err.items():
        if k == "paths":
            assert isinstance(v, list) and all(isinstance(x, str) for x in v), err
        elif k == "status":
            assert isinstance(v, int) and not isinstance(v, bool), err
        else:
            assert isinstance(v, str), err
    return err


def terr(proc, code, *needles):
    assert proc.returncode == EXIT[code], (
        f"exit={proc.returncode} expected {EXIT[code]} stderr={proc.stderr!r}")
    text = proc.stderr
    assert text.strip(), "expected an error on stderr"
    for n in needles:
        assert n in text, f"{n!r} missing from text error {text!r}"
    return text


def primary(url, *extra):
    return ["--primary-store", url, *extra]


def secondary(url, *extra):
    return ["--secondary-store", url, *extra]


# ================================================================ §7 example

EX7 = {
    "a": {"type": "string", "primary-store": "app/x"},
    "b": {"type": "string", "primary-store": "/app/x"},
}


def test_example_store_seed_status_json(tmp_path, fake):
    fake.primary_raw["prod/app/x"] = (503, json.dumps({"error": "busy"}))
    proc = run(tmp_path, EX7, flags=JSON + primary(fake.url, "--primary-store-prefix", "prod"))
    err = jerr(proc, "STORE", {"source", "key", "paths", "status"})
    assert err["source"] == "primary-store"
    assert err["key"] == "prod/app/x"
    assert err["paths"] == ["a", "b"]
    assert err["status"] == 503


def test_example_store_seed_status_text(tmp_path, fake):
    fake.primary_raw["prod/app/x"] = (503, json.dumps({"error": "busy"}))
    proc = run(tmp_path, EX7, flags=primary(fake.url, "--primary-store-prefix", "prod"))
    terr(proc, "STORE", "primary-store", "prod/app/x", "a", "b", "503")


# ================================================================ STORE


def test_store_seed_network_error_has_no_status(tmp_path):
    schema = {"g": {"p": {"type": "string", "primary-store": "k/p"}}}
    proc = run(tmp_path, schema, flags=JSON + primary(closed_port_url()))
    err = jerr(proc, "STORE", {"source", "key", "paths"})
    assert err == {"code": "STORE", "message": err["message"], "source": "primary-store",
                   "key": "k/p", "paths": ["g.p"]}


def test_store_seed_malformed_200_has_no_status(tmp_path, fake):
    fake.primary_raw["k/p"] = (200, "this is not json")
    schema = {"p": {"type": "string", "primary-store": "k/p"}}
    err = jerr(run(tmp_path, schema, flags=JSON + primary(fake.url)),
               "STORE", {"source", "key", "paths"})
    assert err["key"] == "k/p" and err["paths"] == ["p"]


def test_store_seed_paths_only_declarers_in_schema_order(tmp_path, fake):
    fake.primary_raw["shared"] = (500, "{}")
    schema = {
        "z": {"type": "string", "primary-store": "shared"},
        "other": {"type": "string", "default": "d", "primary-store": "other"},
        "g": {"a": {"type": "integer", "primary-store": "shared"}},
    }
    proc = run(tmp_path, schema, flags=JSON + primary(fake.url))
    err = jerr(proc, "STORE", {"source", "key", "paths", "status"})
    assert err["paths"] == ["z", "g.a"] and err["key"] == "shared"
    assert err["status"] == 500


def test_store_secondary_seed_status_with_prefix(tmp_path, fake):
    fake.secondary_raw["myapp:ttl"] = (502, "{}")
    schema = {"cache": {"ttl": {"type": "integer", "secondary-store": "ttl"}}}
    flags = JSON + secondary(fake.url, "--secondary-store-key-prefix", "myapp",
                             "--secondary-store-key-separator", ":")
    err = jerr(run(tmp_path, schema, flags=flags),
               "STORE", {"source", "key", "paths", "status"})
    assert err["source"] == "secondary-store"
    assert err["key"] == "myapp:ttl"
    assert err["paths"] == ["cache.ttl"]
    assert err["status"] == 502


def test_store_secondary_seed_text(tmp_path, fake):
    fake.secondary_raw["myapp:ttl"] = (502, "{}")
    schema = {"cache": {"ttl": {"type": "integer", "secondary-store": "ttl"}}}
    flags = secondary(fake.url, "--secondary-store-key-prefix", "myapp",
                      "--secondary-store-key-separator", ":")
    terr(run(tmp_path, schema, flags=flags), "STORE",
         "secondary-store", "myapp:ttl", "cache.ttl", "502")


def test_store_monitoring_status(tmp_path, fake):
    fake.primary["k/a"] = ("v", 1)
    fake.watch = (500, json.dumps({"error": "down"}))
    schema = {"a": {"type": "string", "primary-store": "k/a"}}
    proc = run(tmp_path, schema, flags=JSON + ["--watch"] + primary(fake.url))
    err = jerr(proc, "STORE", {"source", "status"})
    assert err["source"] == "primary-store" and err["status"] == 500


def test_store_monitoring_status_text(tmp_path, fake):
    fake.primary["k/a"] = ("v", 1)
    fake.watch = (503, json.dumps({"error": "down"}))
    schema = {"a": {"type": "string", "primary-store": "k/a"}}
    proc = run(tmp_path, schema, flags=["--watch"] + primary(fake.url))
    terr(proc, "STORE", "primary-store", "503")


def test_store_monitoring_malformed_200_no_status(tmp_path, fake):
    fake.primary["k/a"] = ("v", 1)
    fake.watch = (200, "garbage")
    schema = {"a": {"type": "string", "primary-store": "k/a"}}
    proc = run(tmp_path, schema, flags=JSON + ["--watch"] + primary(fake.url))
    err = jerr(proc, "STORE", {"source"})
    assert err["source"] == "primary-store"


# ================================================================ PARSE / CONSTRAINT


def test_parse_env_members(tmp_path):
    schema = {"server": {"port": {"type": "integer", "env": P + "PORT"}}}
    proc = run(tmp_path, schema, flags=JSON, env={P + "PORT": "8o8o"})
    err = jerr(proc, "PARSE", {"path", "source", "type", "value"})
    assert err["path"] == "server.port" and err["source"] == "env"
    assert err["type"] == "integer" and err["value"] == "8o8o"


def test_parse_arg_members(tmp_path):
    schema = {"ratio": {"type": "float", "arg": "ratio"}}
    proc = run(tmp_path, schema, flags=JSON, args=["--ratio=half"])
    err = jerr(proc, "PARSE", {"path", "source", "type", "value"})
    assert (err["path"], err["source"], err["type"], err["value"]) == \
        ("ratio", "arg", "float", "half")


def test_parse_file_value_is_trimmed_content(tmp_path):
    f = tmp_path / "flag.txt"
    f.write_text("  maybe \n")
    schema = {"on": {"type": "boolean", "file": str(f)}}
    err = jerr(run(tmp_path, schema, flags=JSON), "PARSE",
               {"path", "source", "type", "value"})
    assert err["source"] == "file" and err["type"] == "boolean"
    assert err["value"] == "maybe"


def test_parse_interpolated_default_value_is_expanded(tmp_path):
    schema = {
        "base": {"type": "string", "default": "12"},
        "n": {"type": "integer", "default": "${base}x"},
    }
    err = jerr(run(tmp_path, schema, flags=JSON), "PARSE",
               {"path", "source", "type", "value"})
    assert err["path"] == "n" and err["source"] == "default"
    assert err["type"] == "integer" and err["value"] == "12x"


def test_parse_primary_store_value(tmp_path, fake):
    fake.primary["k/n"] = ("lots", 1)
    schema = {"n": {"type": "integer", "primary-store": "k/n"}}
    err = jerr(run(tmp_path, schema, flags=JSON + primary(fake.url)), "PARSE",
               {"path", "source", "type", "value"})
    assert err["source"] == "primary-store" and err["value"] == "lots"


def test_parse_text_contains_members(tmp_path):
    schema = {"server": {"port": {"type": "integer", "env": P + "PORT"}}}
    proc = run(tmp_path, schema, env={P + "PORT": "8o8o"})
    terr(proc, "PARSE", "server.port", "env", "integer", "8o8o")


def test_constraint_value_before_parsing(tmp_path):
    schema = {"port": {"type": "integer", "env": P + "PORT", "max": "5"}}
    proc = run(tmp_path, schema, flags=JSON, env={P + "PORT": "007"})
    err = jerr(proc, "CONSTRAINT", {"path", "source", "constraint", "type", "value"})
    assert err["path"] == "port" and err["source"] == "env"
    assert err["constraint"] == "max" and err["type"] == "integer"
    assert err["value"] == "007"
    assert "7" in err["message"]


def test_constraint_choices_members(tmp_path):
    schema = {"mode": {"type": "string", "default": "slow", "choices": ["fast", "safe"]}}
    err = jerr(run(tmp_path, schema, flags=JSON), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == "choices" and err["source"] == "default"
    assert err["type"] == "string" and err["value"] == "slow"


def test_constraint_text_contains_members(tmp_path):
    schema = {"port": {"type": "integer", "env": P + "PORT", "min": "100"}}
    proc = run(tmp_path, schema, env={P + "PORT": "0042"})
    terr(proc, "CONSTRAINT", "port", "env", "min", "integer", "0042")


def test_unresolved_unchanged(tmp_path):
    schema = {"b": {"type": "string"}, "a": {"x": {"type": "integer"}}}
    err = jerr(run(tmp_path, schema, flags=JSON), "UNRESOLVED", {"paths"})
    assert err["paths"] == ["b", "a.x"]


# ================================================================ SCHEMA


def test_schema_missing_file_path_empty(tmp_path):
    err = jerr(invoke(tmp_path, JSON + [str(tmp_path / "absent.json")]), "SCHEMA", {"path"})
    assert err["path"] == ""


@pytest.mark.parametrize("text", ["{not json", "[]", "{}", "5"],
                         ids=["invalid-json", "array", "empty-object", "number"])
def test_schema_document_level_path_empty(tmp_path, text):
    err = jerr(run(tmp_path, text, flags=JSON), "SCHEMA", {"path"})
    assert err["path"] == ""


@pytest.mark.parametrize("schema,path", [
    ({"a": 5}, "a"),
    ({"g": {"h": {"x": "str"}}}, "g.h.x"),
], ids=["root", "nested"])
def test_schema_entry_not_object(tmp_path, schema, path):
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path"})
    assert err["path"] == path


@pytest.mark.parametrize("schema,path,field", [
    ({"p": {"default": "x"}}, "p", "default"),
    ({"g": {"h": {"env": "E"}}}, "g.h", "env"),
    ({"g": {"primary-store": "k"}}, "g", "primary-store"),
    ({"g": {"choices": ["a"]}}, "g", "choices"),
    ({"g": {"required": True}}, "g", "required"),
    ({"g": {"priority": ["env"]}}, "g", "priority"),
], ids=["default", "nested-env", "primary-store", "choices", "required", "priority"])
def test_schema_group_with_annotation(tmp_path, schema, path, field):
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == path and err["field"] == field


def test_schema_group_defining_type(tmp_path):
    schema = {"g": {"type": {"type": "string", "default": "x"}}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "g" and err["field"] == "type"


def test_schema_unknown_type(tmp_path):
    schema = {"g": {"p": {"type": "quaternion"}}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field", "value"})
    assert err == {"code": "SCHEMA", "message": err["message"], "path": "g.p",
                   "field": "type", "value": "quaternion"}


def test_schema_unknown_type_text(tmp_path):
    schema = {"g": {"p": {"type": "quaternion"}}}
    terr(run(tmp_path, schema), "SCHEMA", "g.p", "type", "quaternion")


@pytest.mark.parametrize("schema,field", [
    ({"a": {"type": "string", "env": 5}}, "env"),
    ({"a": {"type": "string", "file": ["x"]}}, "file"),
    ({"a": {"type": "string", "arg": True}}, "arg"),
    ({"a": {"type": "string", "primary-store": 1}}, "primary-store"),
    ({"a": {"type": "string", "default": 3}}, "default"),
    ({"a": {"type": "string", "default": "x", "required": "yes"}}, "required"),
    ({"a": {"type": "string", "default": "x", "deprecated": 5}}, "deprecated"),
    ({"a": {"type": "string", "default": "${abc"}}, "default"),
    ({"a": {"type": "integer", "default": "1", "min": "low"}}, "min"),
    ({"a": {"type": "integer", "default": "1", "max": "high"}}, "max"),
    ({"a": {"type": "integer", "default": "5", "min": "10", "max": "1"}}, "min"),
    ({"a": {"type": "string", "default": "x", "priority": "env"}}, "priority"),
], ids=["env", "file", "arg", "primary-store", "default-nonstring", "required",
        "deprecated", "unterminated", "min-unparsable", "max-unparsable",
        "min-gt-max", "priority-not-list"])
def test_schema_invalid_field(tmp_path, schema, field):
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "a" and err["field"] == field


def test_schema_choice_element_does_not_parse(tmp_path):
    schema = {"svc": {"n": {"type": "integer", "default": "1", "choices": ["1", "two"]}}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field", "value"})
    assert err["path"] == "svc.n" and err["field"] == "choices"
    assert err["value"] == "two"


def test_schema_priority_unknown_source(tmp_path):
    schema = {"a": {"type": "string", "default": "x",
                    "priority": ["env", "bogus", "nope", "default"]}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field", "value"})
    assert err["path"] == "a" and err["field"] == "priority"
    assert err["value"] == "bogus"


@pytest.mark.parametrize("ref", ["server", "server.hosts"])
def test_schema_default_bad_reference(tmp_path, ref):
    schema = {"server": {"host": {"type": "string", "default": "h"}},
              "url": {"type": "string", "default": "http://${" + ref + "}/"}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field", "value"})
    assert err["path"] == "url" and err["field"] == "default"
    assert err["value"] == ref


def test_schema_default_bad_reference_text(tmp_path):
    schema = {"url": {"type": "string", "default": "${nowhere.x}"}}
    terr(run(tmp_path, schema), "SCHEMA", "url", "default", "nowhere.x")


def test_schema_redacted_constraint_field(tmp_path):
    schema = {"tok": {"type": "redacted", "default": "s", "choices": ["s"]}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "tok" and err["field"] == "choices"


def test_schema_redacted_min_max_field_is_declared_one(tmp_path):
    schema = {"tok": {"type": "redacted", "default": "s", "min": "1", "max": "9"}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "tok" and err["field"] in ("min", "max")


def test_schema_cycle_paths_in_schema_order(tmp_path):
    schema = {
        "b": {"type": "string", "default": "${a}"},
        "a": {"type": "string", "default": "${c}"},
        "c": {"type": "string", "default": "${b}"},
    }
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"paths", "field"})
    assert err["paths"] == ["b", "a", "c"] and err["field"] == "default"


def test_schema_cycle_text(tmp_path):
    schema = {
        "first": {"type": "string", "default": "${second}"},
        "second": {"type": "string", "default": "${first}"},
    }
    terr(run(tmp_path, schema), "SCHEMA", "first", "second", "default")


def test_schema_env_collision_paths(tmp_path):
    schema = {"a_b": {"type": "string", "default": "1"},
              "a": {"b": {"type": "string", "default": "2"}}}
    err = jerr(run(tmp_path, schema, flags=JSON + ["--format", "env"]), "SCHEMA", {"paths"})
    assert err["paths"] == ["a_b", "a.b"]


def test_schema_env_collision_text(tmp_path):
    schema = {"x_y": {"type": "string", "default": "1"},
              "x": {"y": {"type": "string", "default": "2"}}}
    terr(run(tmp_path, schema, flags=["--format", "env"]), "SCHEMA", "x_y", "x.y")


# ================================================================ USAGE

OK_SCHEMA = {"port": {"type": "integer", "default": "80"}}


def test_usage_missing_schema_argument_no_members(tmp_path):
    jerr(invoke(tmp_path, JSON), "USAGE", set())


def test_usage_unknown_flag(tmp_path):
    proc = invoke(tmp_path, JSON + ["--frobnicate", schema_file(tmp_path, OK_SCHEMA)])
    err = jerr(proc, "USAGE", {"flag"})
    assert err["flag"] == "--frobnicate"


def test_usage_flag_without_value(tmp_path):
    err = jerr(invoke(tmp_path, JSON + ["--format"]), "USAGE", {"flag"})
    assert err["flag"] == "--format"


@pytest.mark.parametrize("flag,value", [
    ("--format", "yaml"),
    ("--priority", "env,arg"),
])
def test_usage_invalid_value(tmp_path, flag, value):
    err = jerr(run(tmp_path, OK_SCHEMA, flags=JSON + [flag, value]), "USAGE", {"flag", "value"})
    assert err["flag"] == flag and err["value"] == value


def test_usage_invalid_value_text(tmp_path):
    terr(run(tmp_path, OK_SCHEMA, flags=["--format", "yaml"]), "USAGE", "--format", "yaml")


@pytest.mark.parametrize("interval", ["0s", "soon"])
def test_usage_invalid_poll_interval_in_watch(tmp_path, fake, interval):
    schema = {"a": {"type": "string", "default": "x", "secondary-store": "k/a"}}
    flags = JSON + ["--watch"] + secondary(fake.url, "--secondary-store-poll-interval", interval)
    err = jerr(run(tmp_path, schema, flags=flags), "USAGE", {"flag", "value"})
    assert err["flag"] == "--secondary-store-poll-interval" and err["value"] == interval


def test_usage_output_directory_missing(tmp_path):
    out = os.path.join("missing-dir", "out.json")
    err = jerr(run(tmp_path, OK_SCHEMA, flags=JSON + ["--output", out]), "USAGE",
               {"flag", "value"})
    assert err["flag"] == "--output" and err["value"] == out


def test_usage_output_is_directory(tmp_path):
    (tmp_path / "adir").mkdir()
    err = jerr(run(tmp_path, OK_SCHEMA, flags=JSON + ["--output", "adir"]), "USAGE",
               {"flag", "value"})
    assert err["flag"] == "--output" and err["value"] == "adir"


@pytest.mark.parametrize("flags,flag,value", [
    (["--require", "nosuch.path"], "--require", "nosuch.path"),
    (["--optional", "zz"], "--optional", "zz"),
    (["--optional", "port", "--require", "gone"], "--require", "gone"),
    (["--explain", "--explain-path", "zzz"], "--explain-path", "zzz"),
], ids=["require", "optional", "second-flag", "explain-path"])
def test_usage_path_selecting_nothing(tmp_path, flags, flag, value):
    err = jerr(run(tmp_path, OK_SCHEMA, flags=JSON + flags), "USAGE", {"flag", "value"})
    assert err["flag"] == flag and err["value"] == value


def test_usage_path_selecting_nothing_text(tmp_path):
    terr(run(tmp_path, OK_SCHEMA, flags=["--require", "nosuch.path"]), "USAGE",
         "--require", "nosuch.path")


@pytest.mark.parametrize("flags,flag", [
    (["--env-export"], "--env-export"),
    (["--explain-path", "port"], "--explain-path"),
    (["--secondary-store-key-prefix", "x"], "--secondary-store-key-prefix"),
], ids=["env-export", "explain-path", "key-prefix"])
def test_usage_flag_needing_another(tmp_path, flags, flag):
    err = jerr(run(tmp_path, OK_SCHEMA, flags=JSON + flags), "USAGE", {"flag"})
    assert err["flag"] == flag


def test_usage_flag_needing_another_text(tmp_path):
    terr(run(tmp_path, OK_SCHEMA, flags=["--env-export"]), "USAGE", "--env-export")


@pytest.mark.parametrize("flags", [
    ["--watch", "--output", "out.json"],
    ["--explain", "--print-priority"],
    ["--legacy-priority", "--priority",
     "arg,env,file,secondary-store,primary-store,default"],
], ids=["watch+output", "explain+print-priority", "legacy+priority"])
def test_usage_exclusive_flags_no_members(tmp_path, flags):
    jerr(run(tmp_path, OK_SCHEMA, flags=JSON + flags), "USAGE", set())


def test_usage_store_not_configured(tmp_path):
    schema = {
        "x": {"type": "string", "default": "x"},
        "g": {"b": {"type": "string", "default": "x", "secondary-store": "k/b"}},
        "a": {"type": "string", "default": "x", "primary-store": "k/a"},
    }
    err = jerr(run(tmp_path, schema, flags=JSON), "USAGE", {"path", "source"})
    assert err["path"] == "g.b" and err["source"] == "secondary-store"


def test_usage_store_not_configured_other_store_configured(tmp_path, fake):
    schema = {
        "a": {"type": "string", "default": "x", "primary-store": "k/a"},
        "b": {"type": "string", "default": "x", "secondary-store": "k/b"},
        "c": {"type": "string", "default": "x", "secondary-store": "k/c"},
    }
    err = jerr(run(tmp_path, schema, flags=JSON + primary(fake.url)), "USAGE",
               {"path", "source"})
    assert err["path"] == "b" and err["source"] == "secondary-store"


def test_usage_store_not_configured_text(tmp_path):
    schema = {"svc": {"a": {"type": "string", "default": "x", "primary-store": "k/a"}}}
    terr(run(tmp_path, schema), "USAGE", "svc.a", "primary-store")


def test_usage_watch_secondary_without_interval_no_members(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "x", "secondary-store": "k/a"}}
    jerr(run(tmp_path, schema, flags=JSON + ["--watch"] + secondary(fake.url)), "USAGE", set())


def test_usage_watch_secondary_without_key_no_members(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "x"}}
    flags = JSON + ["--watch"] + secondary(fake.url, "--secondary-store-poll-interval", "1s")
    jerr(run(tmp_path, schema, flags=flags), "USAGE", set())


def test_invalid_error_format_still_text(tmp_path):
    proc = run(tmp_path, OK_SCHEMA, flags=["--error-format", "xml"])
    assert proc.returncode == 2
    assert "xml" in proc.stderr
    try:
        doc = json.loads(proc.stderr)
    except ValueError:
        doc = None
    assert not isinstance(doc, dict)
