"""Acceptance tests for cfgpipe: structured errors and exit codes
(--error-format text|json, exit status per error class, JSON warnings).

A small fake HTTP server on 127.0.0.1 (ephemeral port) implements the
primary store (kv + watch) and the secondary store (kv + batch-read). Watch
tests rely on the watch endpoint answering 500 once its script is exhausted,
which terminates monitoring, so every process ends on its own.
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
P = "CFGPIPE_AT12_"
JSON = ["--error-format", "json"]


# ---------------------------------------------------------------- fake stores


class FakeStores:
    def __init__(self):
        self.primary = {}          # key -> (value, version)
        self.primary_raw = {}      # key -> (status, body) override
        self.secondary = {}        # key -> value
        self.secondary_raw = {}    # key -> (status, body) override
        self.watch_script = {}     # cursor -> list of events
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
                self._send(*fake._get(parts.path, query))

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:
                    body = None
                self._send(*fake._post(urlsplit(self.path).path, body))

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
            try:
                cursor = int(query.get("cursor", [""])[0])
            except ValueError:
                return 400, json.dumps({"error": "bad cursor"})
            if cursor not in self.watch_script:
                return 500, json.dumps({"error": "script exhausted"})
            return 200, json.dumps({"cursor": cursor + 1,
                                    "events": self.watch_script[cursor]})
        if path == "/v1/secondary/kv":
            if key in self.secondary_raw:
                return self.secondary_raw[key]
            if key in self.secondary:
                return 200, json.dumps({"found": True, "value": self.secondary[key]})
            return 404, json.dumps({"found": False})
        return 404, json.dumps({"error": "no route"})

    def _post(self, path, body):
        if path != "/v1/secondary/batch-read" or not isinstance(body, dict):
            return 404, json.dumps({"error": "no route"})
        items = []
        for key in body.get("keys", []):
            if key in self.secondary:
                items.append({"key": key, "status": "ok", "value": self.secondary[key]})
            else:
                items.append({"key": key, "status": "missing"})
        return 200, json.dumps({"items": items})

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


def schema_file(tmp_path, schema, name="schema.json"):
    path = tmp_path / name
    path.write_text(schema if isinstance(schema, str) else json.dumps(schema))
    return str(path)


def run(tmp_path, schema, flags=(), args=(), env=None):
    return invoke(tmp_path, [*flags, schema_file(tmp_path, schema), *args], env)


def stderr_objects(proc):
    """Every non-empty stderr line must be a JSON object."""
    objs = []
    for line in proc.stderr.splitlines():
        if line.strip() == "":
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            pytest.fail(f"stderr line is not JSON: {line!r} (stderr={proc.stderr!r})")
        assert isinstance(obj, dict), line
        objs.append(obj)
    return objs


EXTRA = {
    "USAGE": set(), "SCHEMA": set(), "UNRESOLVED": {"paths"},
    "PARSE": {"path", "source"}, "CONSTRAINT": {"path", "source", "constraint"},
    "STORE": {"source"},
}
EXIT = {"USAGE": 2, "SCHEMA": 3, "UNRESOLVED": 4, "PARSE": 4,
        "CONSTRAINT": 4, "STORE": 5}


def json_error(proc, code):
    """Assert a JSON-format failure of class `code`; return the error object."""
    assert proc.returncode == EXIT[code], (
        f"exit={proc.returncode} expected {EXIT[code]} stderr={proc.stderr!r}")
    objs = stderr_objects(proc)
    assert objs, "expected an error line on stderr"
    errors = [o for o in objs if "code" in o]
    assert len(errors) == 1, f"exactly one error line expected: {proc.stderr!r}"
    err = objs[-1]
    assert "code" in err, f"error line must be the last line: {proc.stderr!r}"
    for o in objs[:-1]:
        assert set(o) == {"warning"}, o
        assert isinstance(o["warning"], str)
    assert err["code"] == code, err
    # Checkpoint 16 replaced the "exactly these members" rule: errors now carry
    # situation-specific members (checked in test_complete_errors.py); the
    # checkpoint-12 members remain required.
    assert set(err) >= {"code", "message"} | EXTRA[code], err
    assert isinstance(err["message"], str) and err["message"] != "", err
    return err


def text_error(proc, exit_code):
    assert proc.returncode == exit_code, (
        f"exit={proc.returncode} expected {exit_code} stderr={proc.stderr!r}")
    err = proc.stderr
    assert err.strip() != "", "expected an error message on stderr"
    try:
        doc = json.loads(err)
    except ValueError:
        doc = None
    assert not isinstance(doc, dict), f"text format must not be a JSON document: {err!r}"
    return err


# ---------------------------------------------------------------- spec examples

EX = {
    "port": {"type": "integer", "env": P + "PORT", "max": "9000"},
    "db": {"host": {"type": "string", "env": P + "DB_HOST"}},
    "name": {"type": "string", "env": P + "NAME"},
}


def test_example_unresolved(tmp_path):
    err = json_error(run(tmp_path, EX, flags=JSON), "UNRESOLVED")
    assert err["paths"] == ["port", "db.host", "name"]
    for p in ("port", "db.host", "name"):
        assert p in err["message"]


def test_example_parse(tmp_path):
    proc = run(tmp_path, EX, flags=JSON, env={P + "PORT": "abc"})
    err = json_error(proc, "PARSE")
    assert err["path"] == "port" and err["source"] == "env"
    assert "port" in err["message"] and "env" in err["message"]
    assert proc.stdout.strip() == ""


def test_example_constraint(tmp_path):
    proc = run(tmp_path, EX, flags=JSON, env={P + "PORT": "9001"})
    err = json_error(proc, "CONSTRAINT")
    assert err["path"] == "port" and err["source"] == "env"
    assert err["constraint"] == "max"
    for tok in ("port", "env", "9001", "max"):
        assert tok in err["message"], err
    assert proc.stdout.strip() == ""


def test_example_unknown_format(tmp_path):
    err = json_error(run(tmp_path, EX, flags=["--format", "yaml"] + JSON), "USAGE")
    assert "yaml" in err["message"]


def test_example_invalid_error_format(tmp_path):
    err = text_error(run(tmp_path, EX, flags=["--error-format", "xml"]), 2)
    assert "xml" in err


# ---------------------------------------------------------------- exit codes, text format


def test_text_default_unresolved_exit_4(tmp_path):
    err = text_error(run(tmp_path, EX), 4)
    assert "db.host" in err


def test_text_explicit_parse_exit_4(tmp_path):
    proc = run(tmp_path, EX, flags=["--error-format", "text"], env={P + "PORT": "abc"})
    text_error(proc, 4)


def test_text_constraint_exit_4(tmp_path):
    text_error(run(tmp_path, EX, env={P + "PORT": "9001"}), 4)


def test_text_missing_schema_file_exit_3(tmp_path):
    text_error(invoke(tmp_path, [str(tmp_path / "nope.json")]), 3)


def test_text_unknown_flag_exit_2(tmp_path):
    err = text_error(invoke(tmp_path, ["--bogus-flag", schema_file(tmp_path, EX)]), 2)
    assert "--bogus-flag" in err


def test_text_missing_schema_argument_exit_2(tmp_path):
    text_error(invoke(tmp_path, []), 2)


def test_text_store_failure_exit_5(tmp_path, fake):
    schema = {"a": {"type": "string", "primary-store": "k/a"}}
    fake.primary_raw["k/a"] = (500, json.dumps({"error": "boom"}))
    text_error(run(tmp_path, schema, flags=["--primary-store", fake.url]), 5)


def test_success_still_exits_0(tmp_path):
    proc = run(tmp_path, EX, flags=JSON,
               env={P + "PORT": "80", P + "DB_HOST": "h", P + "NAME": "n"})
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"port": 80, "db": {"host": "h"}, "name": "n"}
    assert proc.stderr.strip() == ""


# ---------------------------------------------------------------- USAGE


def test_usage_missing_schema_argument_json(tmp_path):
    json_error(invoke(tmp_path, JSON), "USAGE")


def test_usage_flag_without_value_json(tmp_path):
    json_error(invoke(tmp_path, JSON + ["--format"]), "USAGE")


def test_usage_unknown_flag_token_in_message(tmp_path):
    proc = invoke(tmp_path, JSON + ["--frobnicate", schema_file(tmp_path, EX)])
    err = json_error(proc, "USAGE")
    assert "--frobnicate" in err["message"]


def test_usage_unknown_flag_with_value_syntax(tmp_path):
    proc = invoke(tmp_path, JSON + ["--frob=1", schema_file(tmp_path, EX)])
    err = json_error(proc, "USAGE")
    assert "--frob" in err["message"]


@pytest.mark.parametrize("flags", [
    ["--priority", "env,arg"],
    ["--priority", "default,file,env,primary-store,secondary-store,arg",
     "--legacy-priority"],
    ["--env-export"],
    ["--explain-path", "port"],
    ["--explain", "--format", "env"],
    ["--print-priority", "--format", "flat"],
    ["--watch", "--format", "env"],
    ["--watch", "--explain"],
    ["--secondary-store-key-prefix", "x"],
], ids=["bad-priority", "priority+legacy", "env-export-no-env",
        "explain-path-no-explain", "explain+env", "print-priority+flat",
        "watch+env", "watch+explain", "key-prefix-no-separator"])
def test_usage_invalid_flags_and_combinations(tmp_path, flags):
    env = {P + "PORT": "80", P + "DB_HOST": "h", P + "NAME": "n"}
    json_error(run(tmp_path, EX, flags=JSON + flags, env=env), "USAGE")


def test_usage_store_not_configured(tmp_path):
    schema = {"a": {"type": "string", "default": "x", "primary-store": "k/a"}}
    json_error(run(tmp_path, schema, flags=JSON), "USAGE")


def test_usage_secondary_not_configured(tmp_path):
    schema = {"a": {"type": "string", "default": "x", "secondary-store": "k/a"}}
    json_error(run(tmp_path, schema, flags=JSON), "USAGE")


def test_usage_watch_secondary_without_secondary_param(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "x"}}
    proc = run(tmp_path, schema,
               flags=JSON + ["--watch", "--secondary-store", fake.url])
    json_error(proc, "USAGE")


@pytest.mark.parametrize("flag", ["--require", "--optional"])
def test_usage_path_selecting_nothing(tmp_path, flag):
    proc = run(tmp_path, EX, flags=JSON + [flag, "nosuch.path"])
    err = json_error(proc, "USAGE")
    assert "nosuch.path" in err["message"]


def test_usage_explain_path_selecting_nothing(tmp_path):
    proc = run(tmp_path, EX, flags=JSON + ["--explain", "--explain-path", "zzz"])
    err = json_error(proc, "USAGE")
    assert "zzz" in err["message"]


def test_usage_output_directory_missing(tmp_path):
    out = str(tmp_path / "missing-dir" / "out.json")
    env = {P + "PORT": "80", P + "DB_HOST": "h", P + "NAME": "n"}
    json_error(run(tmp_path, EX, flags=JSON + ["--output", out], env=env), "USAGE")


def test_usage_output_is_directory(tmp_path):
    (tmp_path / "adir").mkdir()
    env = {P + "PORT": "80", P + "DB_HOST": "h", P + "NAME": "n"}
    proc = run(tmp_path, EX, flags=JSON + ["--output", str(tmp_path / "adir")], env=env)
    json_error(proc, "USAGE")


# ---------------------------------------------------------------- SCHEMA


def test_schema_file_missing(tmp_path):
    json_error(invoke(tmp_path, JSON + [str(tmp_path / "absent.json")]), "SCHEMA")


def test_schema_invalid_json(tmp_path):
    json_error(run(tmp_path, "{not json", flags=JSON), "SCHEMA")


@pytest.mark.parametrize("schema", [
    {"a": {"type": "nosuchtype"}},
    {"a": {"type": "integer", "min": "10", "max": "1"}},
    {"a": {"type": "redacted", "choices": ["x"]}},
    {"a": {"type": "string", "env": 5}},
    [],
], ids=["bad-type", "min>max", "redacted-choices", "non-string-env", "root-array"])
def test_schema_validation_failures(tmp_path, schema):
    json_error(run(tmp_path, schema, flags=JSON), "SCHEMA")


def test_schema_env_key_collision(tmp_path):
    schema = {"a_b": {"type": "string", "default": "1"},
              "a": {"b": {"type": "string", "default": "2"}}}
    json_error(run(tmp_path, schema, flags=JSON + ["--format", "env"]), "SCHEMA")


def test_schema_text_format_exit_3(tmp_path):
    text_error(run(tmp_path, "[1,", flags=[]), 3)


# ---------------------------------------------------------------- UNRESOLVED


def test_unresolved_only_missing_in_document_order(tmp_path):
    schema = {
        "z": {"type": "string", "env": P + "Z"},
        "g": {"y": {"type": "string", "env": P + "Y"},
              "x": {"type": "string", "default": "d"}},
        "a": {"type": "string", "env": P + "A"},
        "opt": {"type": "string", "env": P + "OPT", "required": False},
    }
    err = json_error(run(tmp_path, schema, flags=JSON, env={P + "Z": "1"}), "UNRESOLVED")
    assert err["paths"] == ["g.y", "a"]


def test_unresolved_with_require_flag(tmp_path):
    schema = {"a": {"type": "string", "env": P + "A", "required": False},
              "b": {"type": "string", "default": "x"}}
    err = json_error(run(tmp_path, schema, flags=JSON + ["--require", "a"]), "UNRESOLVED")
    assert err["paths"] == ["a"]


def test_unresolved_with_explain(tmp_path):
    err = json_error(run(tmp_path, EX, flags=JSON + ["--explain"]), "UNRESOLVED")
    assert err["paths"] == ["port", "db.host", "name"]


# ---------------------------------------------------------------- PARSE


def test_parse_from_arg(tmp_path):
    schema = {"g": {"n": {"type": "integer", "arg": "n"}}}
    err = json_error(run(tmp_path, schema, flags=JSON, args=["--n=xyz"]), "PARSE")
    assert err["path"] == "g.n" and err["source"] == "arg"
    assert "g.n" in err["message"] and "arg" in err["message"]


def test_parse_from_file(tmp_path):
    (tmp_path / "val.txt").write_text("notabool\n")
    schema = {"flag": {"type": "boolean", "file": str(tmp_path / "val.txt")}}
    err = json_error(run(tmp_path, schema, flags=JSON), "PARSE")
    assert err["path"] == "flag" and err["source"] == "file"


def test_parse_from_default(tmp_path):
    schema = {"f": {"type": "float", "default": "nan-ish"}}
    err = json_error(run(tmp_path, schema, flags=JSON), "PARSE")
    assert err["path"] == "f" and err["source"] == "default"


def test_parse_from_primary_store(tmp_path, fake):
    fake.primary["k/p"] = ("abc", 1)
    schema = {"svc": {"port": {"type": "integer", "primary-store": "k/p"}}}
    err = json_error(run(tmp_path, schema, flags=JSON + ["--primary-store", fake.url]),
                     "PARSE")
    assert err["path"] == "svc.port" and err["source"] == "primary-store"


def test_parse_from_secondary_store(tmp_path, fake):
    fake.secondary["k/d"] = "10 minutes"
    schema = {"d": {"type": "duration", "secondary-store": "k/d"}}
    err = json_error(run(tmp_path, schema, flags=JSON + ["--secondary-store", fake.url]),
                     "PARSE")
    assert err["path"] == "d" and err["source"] == "secondary-store"


def test_parse_with_format_env(tmp_path):
    proc = run(tmp_path, EX, flags=["--format", "env"] + JSON, env={P + "PORT": "x"})
    json_error(proc, "PARSE")


# ---------------------------------------------------------------- CONSTRAINT


def test_constraint_choices(tmp_path):
    schema = {"lvl": {"type": "string", "env": P + "LVL",
                      "choices": ["debug", "info"]}}
    err = json_error(run(tmp_path, schema, flags=JSON, env={P + "LVL": "loud"}),
                     "CONSTRAINT")
    assert err["constraint"] == "choices"
    assert err["path"] == "lvl" and err["source"] == "env"
    assert "loud" in err["message"] and "choices" in err["message"]


def test_constraint_min_from_arg(tmp_path):
    schema = {"g": {"w": {"type": "integer", "arg": "w", "min": "5"}}}
    err = json_error(run(tmp_path, schema, flags=JSON, args=["--w=2"]), "CONSTRAINT")
    assert err["constraint"] == "min"
    assert err["path"] == "g.w" and err["source"] == "arg"
    assert "g.w" in err["message"] and "2" in err["message"]


def test_constraint_from_primary_store(tmp_path, fake):
    fake.primary["k/w"] = ("100", 3)
    schema = {"w": {"type": "integer", "primary-store": "k/w", "max": "10"}}
    err = json_error(run(tmp_path, schema, flags=JSON + ["--primary-store", fake.url]),
                     "CONSTRAINT")
    assert err["constraint"] == "max" and err["source"] == "primary-store"


# ---------------------------------------------------------------- STORE (seed)


def test_store_primary_http_error(tmp_path, fake):
    fake.primary_raw["k/a"] = (503, json.dumps({"error": "down"}))
    schema = {"a": {"type": "string", "default": "x", "primary-store": "k/a"}}
    err = json_error(run(tmp_path, schema, flags=JSON + ["--primary-store", fake.url]),
                     "STORE")
    assert err["source"] == "primary-store"


def test_store_primary_malformed(tmp_path, fake):
    fake.primary_raw["k/a"] = (200, "this is not json")
    schema = {"a": {"type": "string", "default": "x", "primary-store": "k/a"}}
    err = json_error(run(tmp_path, schema, flags=JSON + ["--primary-store", fake.url]),
                     "STORE")
    assert err["source"] == "primary-store"


def test_store_secondary_http_error(tmp_path, fake):
    fake.secondary_raw["k/a"] = (500, json.dumps({"error": "x"}))
    schema = {"a": {"type": "string", "default": "x", "secondary-store": "k/a"}}
    err = json_error(run(tmp_path, schema, flags=JSON + ["--secondary-store", fake.url]),
                     "STORE")
    assert err["source"] == "secondary-store"


def test_store_secondary_malformed(tmp_path, fake):
    fake.secondary_raw["k/a"] = (200, json.dumps({"found": "yes"}))
    schema = {"a": {"type": "string", "default": "x", "secondary-store": "k/a"}}
    err = json_error(run(tmp_path, schema, flags=JSON + ["--secondary-store", fake.url]),
                     "STORE")
    assert err["source"] == "secondary-store"


def test_store_network_error(tmp_path):
    schema = {"a": {"type": "string", "default": "x", "primary-store": "k/a"}}
    err = json_error(run(tmp_path, schema,
                         flags=JSON + ["--primary-store", closed_port_url()]),
                     "STORE")
    assert err["source"] == "primary-store"


def test_store_missing_key_is_not_failure(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "x", "primary-store": "k/a"},
              "b": {"type": "string", "secondary-store": "k/b"}}
    proc = run(tmp_path, schema, flags=JSON + ["--primary-store", fake.url,
                                               "--secondary-store", fake.url])
    err = json_error(proc, "UNRESOLVED")
    assert err["paths"] == ["b"]


# ---------------------------------------------------------------- --error-format flag


def test_error_format_missing_value_is_text_usage(tmp_path):
    err = text_error(invoke(tmp_path, ["--error-format"]), 2)
    assert err.strip() != ""


def test_error_format_invalid_value_before_valid_schema(tmp_path):
    env = {P + "PORT": "80", P + "DB_HOST": "h", P + "NAME": "n"}
    err = text_error(run(tmp_path, EX, flags=["--error-format", "YAMLISH"], env=env), 2)
    assert "YAMLISH" in err


def test_error_format_invalid_wins_over_schema_error(tmp_path):
    err = text_error(invoke(tmp_path, ["--error-format", "xml",
                                       str(tmp_path / "absent.json")]), 2)
    assert "xml" in err


def test_error_format_equals_syntax(tmp_path):
    json_error(run(tmp_path, EX, flags=["--error-format=json"]), "UNRESOLVED")


def test_error_format_last_occurrence_wins_json(tmp_path):
    proc = run(tmp_path, EX, flags=["--error-format", "text", "--error-format", "json"])
    json_error(proc, "UNRESOLVED")


def test_error_format_last_occurrence_wins_text(tmp_path):
    proc = run(tmp_path, EX, flags=["--error-format", "json", "--error-format", "text"])
    text_error(proc, 4)


def test_error_format_position_after_failing_flag(tmp_path):
    # The flag applies wherever it stands among the global flags.
    proc = run(tmp_path, EX, flags=["--format", "yaml", "--error-format", "json"])
    err = json_error(proc, "USAGE")
    assert "yaml" in err["message"]


def test_error_format_json_applies_to_unknown_flag_before_it(tmp_path):
    proc = invoke(tmp_path, ["--nope", "--error-format", "json", schema_file(tmp_path, EX)])
    assert proc.returncode == 2, proc.stderr
    # Either the JSON error naming the token, or (if the flag is not reached)
    # text; in any case the token must be reported.
    assert "--nope" in proc.stderr


def test_command_line_error_preferred_over_schema_error(tmp_path):
    proc = invoke(tmp_path, JSON + ["--bogus", str(tmp_path / "absent.json")])
    err = json_error(proc, "USAGE")
    assert "--bogus" in err["message"]


def test_unknown_flag_preferred_over_store_and_schema_errors(tmp_path):
    bad = schema_file(tmp_path, "{broken")
    proc = invoke(tmp_path, JSON + ["--primary-store", closed_port_url(),
                                    "--what", bad])
    err = json_error(proc, "USAGE")
    assert "--what" in err["message"]


def test_json_with_print_priority_success_unchanged(tmp_path):
    a = run(tmp_path, EX, flags=["--print-priority"])
    b = run(tmp_path, EX, flags=JSON + ["--print-priority"])
    assert a.returncode == 0 and b.returncode == 0
    assert a.stdout == b.stdout
    assert b.stderr.strip() == ""


def test_json_with_output_success(tmp_path):
    env = {P + "PORT": "80", P + "DB_HOST": "h", P + "NAME": "n"}
    out = tmp_path / "out.json"
    proc = run(tmp_path, EX, flags=JSON + ["--output", str(out)], env=env)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "" and proc.stderr.strip() == ""
    assert json.loads(out.read_text()) == {"port": 80, "db": {"host": "h"}, "name": "n"}


def test_json_with_format_flat_and_explain_success(tmp_path):
    env = {P + "PORT": "80", P + "DB_HOST": "h", P + "NAME": "n"}
    for extra in (["--format", "flat"], ["--explain"]):
        a = run(tmp_path, EX, flags=extra, env=env)
        b = run(tmp_path, EX, flags=JSON + extra, env=env)
        assert a.returncode == 0 and b.returncode == 0, b.stderr
        assert a.stdout == b.stdout


# ---------------------------------------------------------------- warnings


DEP = {
    "old": {"type": "string", "env": P + "OLD", "default": "d",
            "deprecated": "use new_name instead"},
    "keep": {"type": "string", "default": "k"},
}


def test_deprecation_warning_json(tmp_path):
    proc = run(tmp_path, DEP, flags=JSON, env={P + "OLD": "v"})
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"old": "v", "keep": "k"}
    objs = stderr_objects(proc)
    assert len(objs) == 1, proc.stderr
    assert set(objs[0]) == {"warning"}
    assert "old" in objs[0]["warning"]
    assert "use new_name instead" in objs[0]["warning"]


def test_deprecation_warning_text_not_json(tmp_path):
    proc = run(tmp_path, DEP, env={P + "OLD": "v"})
    assert proc.returncode == 0
    assert "use new_name instead" in proc.stderr
    try:
        doc = json.loads(proc.stderr)
    except ValueError:
        doc = None
    assert not isinstance(doc, dict), proc.stderr


def test_deprecation_warning_nested_path_json(tmp_path):
    schema = {"grp": {"inner": {"type": "string", "arg": "inner",
                                "deprecated": "gone soon"}}}
    proc = run(tmp_path, schema, flags=JSON, args=["--inner=z"])
    assert proc.returncode == 0, proc.stderr
    objs = stderr_objects(proc)
    assert len(objs) == 1 and set(objs[0]) == {"warning"}
    assert "grp.inner" in objs[0]["warning"] and "gone soon" in objs[0]["warning"]


# ---------------------------------------------------------------- watch mode


WATCH = {
    "host": {"type": "string", "default": "localhost", "primary-store": "app/host"},
    "n": {"type": "integer", "default": "1", "primary-store": "app/n"},
}


def stdout_objects(proc):
    return [json.loads(l) for l in proc.stdout.splitlines() if l.strip()]


def test_watch_store_failure_exit_5_text(tmp_path, fake):
    fake.primary["app/host"] = ("h1", 2)
    proc = run(tmp_path, WATCH, flags=["--primary-store", fake.url, "--watch"])
    text_error(proc, 5)
    assert stdout_objects(proc)[-1] == {"host": "h1", "n": 1}


def test_watch_store_failure_json_same_stdout(tmp_path, fake):
    fake.primary["app/host"] = ("h1", 2)
    fake.watch_script[0] = [{"key": "app/host", "value": "h2", "version": 3}]
    a = run(tmp_path, WATCH, flags=["--primary-store", fake.url, "--watch"])
    b = run(tmp_path, WATCH, flags=JSON + ["--primary-store", fake.url, "--watch"])
    err = json_error(b, "STORE")
    assert err["source"] == "primary-store"
    assert a.returncode == 5
    assert a.stdout == b.stdout
    objs = stdout_objects(b)
    assert objs[-1] == {"path": "host", "type": "string",
                        "previous": "h1", "current": "h2"}


def test_watch_skipped_runtime_update_diagnostics_are_json(tmp_path, fake):
    fake.watch_script[0] = [{"key": "app/n", "value": "not-a-number", "version": 4}]
    fake.watch_script[1] = [{"key": "app/n", "value": "7", "version": 5}]
    proc = run(tmp_path, WATCH, flags=JSON + ["--primary-store", fake.url, "--watch"])
    err = json_error(proc, "STORE")  # also checks every earlier line is a warning
    assert err["source"] == "primary-store"
    objs = stdout_objects(proc)
    assert objs[-1] == {"path": "n", "type": "integer", "previous": "1", "current": "7"}


def test_watch_deprecation_warning_then_store_error(tmp_path, fake):
    schema = {"host": {"type": "string", "default": "d", "primary-store": "app/host",
                       "deprecated": "host is legacy"}}
    fake.primary["app/host"] = ("h1", 1)
    proc = run(tmp_path, schema, flags=JSON + ["--primary-store", fake.url, "--watch"])
    json_error(proc, "STORE")
    objs = stderr_objects(proc)
    warnings = [o for o in objs if "warning" in o]
    assert len(warnings) == 1, proc.stderr
    assert "host" in warnings[0]["warning"]
    assert "host is legacy" in warnings[0]["warning"]


def test_watch_usage_error_json(tmp_path, fake):
    proc = run(tmp_path, WATCH, flags=JSON + ["--primary-store", fake.url, "--watch",
                                              "--output", str(tmp_path / "o.json")])
    json_error(proc, "USAGE")


def test_watch_seed_parse_error_json(tmp_path, fake):
    fake.primary["app/n"] = ("bad", 1)
    proc = run(tmp_path, WATCH, flags=JSON + ["--primary-store", fake.url, "--watch"])
    err = json_error(proc, "PARSE")
    assert err["path"] == "n" and err["source"] == "primary-store"
    assert proc.stdout.strip() == ""
