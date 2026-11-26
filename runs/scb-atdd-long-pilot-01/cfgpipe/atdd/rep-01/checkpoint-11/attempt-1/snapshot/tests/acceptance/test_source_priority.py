"""Acceptance tests for cfgpipe: configurable source priority.

Covers the new default order (env above file), --priority,
--legacy-priority, the per-parameter `priority` field, --print-priority and
seed-time behaviour in watch mode. Driven only through `python cfgpipe.py`.
"""
import json
import os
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
P = "CFGPIPE_AT9_"

DEFAULT_ORDER = ["default", "file", "env", "primary-store", "secondary-store", "arg"]
LEGACY_ORDER = ["default", "env", "file", "primary-store", "secondary-store", "arg"]


# ---------------------------------------------------------------- fake stores


class FakeStores:
    """Primary (kv + scripted watch) and secondary (kv + batch-read) store."""

    def __init__(self):
        self.primary = {}  # key -> (value, version)
        self.secondary = {}  # key -> value
        self.watch_script = {}  # cursor -> events; missing cursor -> 500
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
                    fake.requests.append(("GET", parts.path))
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
                    fake.requests.append(("POST", parts.path))
                self._send(*fake._post(parts.path, body))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _get(self, path, query):
        keys = query.get("key", [])
        if path == "/v1/primary/kv":
            if len(keys) == 1 and keys[0] in self.primary:
                value, version = self.primary[keys[0]]
                return 200, json.dumps({"found": True, "value": value, "version": version})
            return 404, json.dumps({"found": False})
        if path == "/v1/primary/watch":
            try:
                cursor = int(query.get("cursor", [""])[0])
            except ValueError:
                return 400, json.dumps({"error": "bad cursor"})
            if cursor not in self.watch_script:
                return 500, json.dumps({"error": "script exhausted"})
            return 200, json.dumps({"cursor": cursor + 1, "events": self.watch_script[cursor]})
        if path == "/v1/secondary/kv":
            if len(keys) == 1 and keys[0] in self.secondary:
                return 200, json.dumps({"found": True, "value": self.secondary[keys[0]]})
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


def run(tmp_path, schema, flags=(), args=(), env=None, raw_schema=None):
    path = tmp_path / "schema.json"
    path.write_text(raw_schema if raw_schema is not None else json.dumps(schema))
    base = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    if env:
        base.update(env)
    return subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(path), *args],
        cwd=str(tmp_path), env=base, capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    return json.loads(proc.stdout)


def fails(proc):
    assert proc.returncode != 0, f"expected failure, stdout={proc.stdout!r}"
    assert proc.stdout.strip() == "", f"stdout must be empty on failure: {proc.stdout!r}"
    assert proc.stderr.strip() != "", "expected an error message on stderr"
    return proc.stderr


def primary(url):
    return ["--primary-store", url]


def secondary(url):
    return ["--secondary-store", url]


def example_setup(tmp_path):
    f = tmp_path / "port"
    f.write_text("7000")
    schema = {
        "port": {"type": "integer", "default": "80", "env": P + "APP_PORT", "file": str(f)},
        "mode": {"type": "string", "default": "safe", "arg": "mode",
                 "priority": ["arg", "env", "file", "primary-store", "secondary-store", "default"]},
    }
    return schema, {P + "APP_PORT": "9000"}


# ================================================================ spec examples


def test_example_default_order_env_beats_file(tmp_path):
    schema, env = example_setup(tmp_path)
    proc = run(tmp_path, schema, args=["--mode=fast"], env=env)
    assert ok(proc) == {"port": 9000, "mode": "safe"}


def test_example_legacy_priority(tmp_path):
    schema, env = example_setup(tmp_path)
    proc = run(tmp_path, schema, flags=["--legacy-priority"], args=["--mode=fast"], env=env)
    assert ok(proc) == {"port": 7000, "mode": "safe"}


def test_example_global_priority(tmp_path):
    schema, env = example_setup(tmp_path)
    proc = run(tmp_path, schema,
               flags=["--priority", "env,file,arg,primary-store,secondary-store,default"],
               args=["--mode=fast"], env=env)
    assert ok(proc) == {"port": 80, "mode": "safe"}


def test_example_print_priority_legacy(tmp_path):
    schema, env = example_setup(tmp_path)
    proc = run(tmp_path, schema, flags=["--legacy-priority", "--print-priority"], env=env)
    assert proc.returncode == 0, proc.stderr
    assert len(proc.stdout.strip().splitlines()) == 1
    assert json.loads(proc.stdout) == {
        "port": LEGACY_ORDER,
        "mode": ["arg", "env", "file", "primary-store", "secondary-store", "default"],
    }


def test_example_priority_missing_store_names(tmp_path):
    schema, env = example_setup(tmp_path)
    err = fails(run(tmp_path, schema, flags=["--priority", "default,env,file,arg"], env=env))
    assert "primary-store" in err or "secondary-store" in err


def test_example_priority_unknown_name(tmp_path):
    schema, env = example_setup(tmp_path)
    err = fails(run(tmp_path, schema,
                    flags=["--priority", "default,env,file,primary-store,secondary-store,args"],
                    env=env))
    assert "arg" in err  # "args" or "arg"


# ================================================================ new default order


def test_default_order_full_stack_without_stores(tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "file": str(f), "arg": "v"}}
    assert ok(run(tmp_path, schema, env={P + "V": "e"})) == {"v": "e"}
    assert ok(run(tmp_path, schema, args=["--v=a"], env={P + "V": "e"})) == {"v": "a"}


def test_default_order_invalid_file_still_fatal_when_env_wins(tmp_path):
    f = tmp_path / "n.txt"
    f.write_text("not-a-number")
    schema = {"n": {"type": "integer", "default": "1", "env": P + "N", "file": str(f)}}
    err = fails(run(tmp_path, schema, env={P + "N": "5"}))
    assert "n" in err


def test_primary_store_still_above_env(tmp_path, fake):
    fake.primary["k"] = ("from-store", 3)
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "primary-store": "k"}}
    proc = run(tmp_path, schema, flags=primary(fake.url), env={P + "V": "e"})
    assert ok(proc) == {"v": "from-store"}


# ================================================================ --priority


def test_priority_flag_file_above_env(tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "file": str(f)}}
    proc = run(tmp_path, schema,
               flags=["--priority", ",".join(LEGACY_ORDER)], env={P + "V": "e"})
    assert ok(proc) == {"v": "from-file"}


def test_priority_flag_default_highest(tmp_path):
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "arg": "v"}}
    proc = run(tmp_path, schema,
               flags=["--priority", "arg,env,file,primary-store,secondary-store,default"],
               args=["--v=a"], env={P + "V": "e"})
    assert ok(proc) == {"v": "d"}


def test_priority_flag_applies_to_all_parameters(tmp_path):
    schema = {
        "a": {"type": "string", "default": "da", "arg": "a"},
        "grp": {"b": {"type": "integer", "default": "1", "arg": "b"}},
    }
    proc = run(tmp_path, schema,
               flags=["--priority", "arg,env,file,primary-store,secondary-store,default"],
               args=["--a=x", "--b=2"])
    assert ok(proc) == {"a": "da", "grp": {"b": 1}}


def test_undeclared_sources_skipped(tmp_path):
    # arg is highest but not declared; env is next and provides a value.
    schema = {"v": {"type": "string", "default": "d", "env": P + "V"}}
    proc = run(tmp_path, schema,
               flags=["--priority", "default,file,primary-store,secondary-store,env,arg"],
               env={P + "V": "e"})
    assert ok(proc) == {"v": "e"}


def test_unset_higher_source_falls_through(tmp_path):
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "arg": "v"}}
    proc = run(tmp_path, schema,
               flags=["--priority", "file,primary-store,secondary-store,arg,env,default"],
               args=["--v=a"])
    # default is highest and always provides a value
    assert ok(proc) == {"v": "d"}
    schema2 = {"v": {"type": "string", "env": P + "V", "arg": "v"}}
    proc = run(tmp_path, schema2,
               flags=["--priority", "default,file,primary-store,secondary-store,arg,env"],
               args=["--v=a"])
    # env (highest) is unset -> arg
    assert ok(proc) == {"v": "a"}


def test_lower_ranked_invalid_source_still_fatal(tmp_path):
    # default ranked highest, but an invalid env value is still fatal.
    schema = {"n": {"type": "integer", "default": "1", "env": P + "N"}}
    err = fails(run(tmp_path, schema,
                    flags=["--priority", "env,file,primary-store,secondary-store,arg,default"],
                    env={P + "N": "oops"}))
    assert "n" in err


def test_lower_ranked_constraint_violation_still_fatal(tmp_path):
    schema = {"p": {"type": "port", "default": "80", "arg": "p"}}
    fails(run(tmp_path, schema,
              flags=["--priority", "arg,env,file,primary-store,secondary-store,default"],
              args=["--p=70000"]))


def test_priority_flag_reorders_stores(tmp_path, fake):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    fake.primary["pk"] = ("from-primary", 3)
    fake.secondary["sk"] = "from-secondary"
    schema = {"v": {"type": "string", "default": "d", "file": str(f),
                    "primary-store": "pk", "secondary-store": "sk"}}
    flags = primary(fake.url) + secondary(fake.url)
    proc = run(tmp_path, schema,
               flags=flags + ["--priority", "default,secondary-store,primary-store,env,arg,file"])
    assert ok(proc) == {"v": "from-file"}
    proc = run(tmp_path, schema,
               flags=flags + ["--priority", "default,secondary-store,env,arg,file,primary-store"])
    assert ok(proc) == {"v": "from-primary"}


def test_lower_ranked_store_still_consulted(tmp_path, fake):
    # primary-store ranked lowest but still contacted; its missing-flag is fatal.
    schema = {"v": {"type": "string", "default": "d", "primary-store": "pk", "arg": "v"}}
    err = fails(run(tmp_path, schema,
                    flags=["--priority", "primary-store,default,env,file,secondary-store,arg"],
                    args=["--v=a"]))
    assert "v" in err


def test_legacy_priority_with_stores_and_arg(tmp_path, fake):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    fake.primary["pk"] = ("from-primary", 3)
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "file": str(f),
                    "primary-store": "pk", "arg": "v"}}
    flags = primary(fake.url) + ["--legacy-priority"]
    assert ok(run(tmp_path, schema, flags=flags, env={P + "V": "e"})) == {"v": "from-primary"}
    assert ok(run(tmp_path, schema, flags=flags, args=["--v=a"])) == {"v": "a"}


# ---------------------------------------------------------------- invalid orders


@pytest.mark.parametrize("value,names", [
    ("default,file,env,primary-store,secondary-store", ["arg"]),
    ("default,file,env,primary-store,secondary-store,arg,arg", ["arg"]),
    ("default,file,env,env,secondary-store,arg", ["env", "primary-store"]),
    ("default,file,env,primary-store,secondary-store,Arg", ["Arg", "arg"]),
    ("default,file,env,primary-store,secondary-store, arg", [" arg", "arg"]),
    ("default,file,env,primary-store,secondary-store,arg,cli", ["cli"]),
    ("default,file,env,primary_store,secondary-store,arg", ["primary_store", "primary-store"]),
    ("", ["default"]),
])
def test_invalid_priority_flag(tmp_path, value, names):
    schema = {"v": {"type": "string", "default": "d"}}
    err = fails(run(tmp_path, schema, flags=["--priority", value]))
    assert any(n in err for n in names), err


def test_priority_flag_missing_value(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--priority"],
        cwd=str(tmp_path), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )
    fails(proc)


def test_priority_and_legacy_priority_conflict(tmp_path):
    schema = {"v": {"type": "string", "default": "d"}}
    fails(run(tmp_path, schema,
              flags=["--legacy-priority", "--priority", ",".join(DEFAULT_ORDER)]))
    fails(run(tmp_path, schema,
              flags=["--priority", ",".join(DEFAULT_ORDER), "--legacy-priority"]))


def test_invalid_priority_flag_contacts_no_store(tmp_path, fake):
    fake.primary["pk"] = ("x", 1)
    fake.secondary["sk"] = "y"
    schema = {"v": {"type": "string", "primary-store": "pk"},
              "w": {"type": "string", "secondary-store": "sk"}}
    fails(run(tmp_path, schema,
              flags=primary(fake.url) + secondary(fake.url) + ["--priority", "default,env"]))
    assert fake.all_requests() == []


def test_priority_conflict_contacts_no_store(tmp_path, fake):
    fake.primary["pk"] = ("x", 1)
    schema = {"v": {"type": "string", "primary-store": "pk"}}
    fails(run(tmp_path, schema,
              flags=primary(fake.url) + ["--legacy-priority", "--priority", ",".join(DEFAULT_ORDER)]))
    assert fake.all_requests() == []


def test_invalid_priority_flag_with_invalid_schema_still_fails(tmp_path):
    fails(run(tmp_path, None, flags=["--priority", "x"], raw_schema="{not json"))


# ================================================================ per-parameter priority


def test_param_priority_wins_over_priority_flag(tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {
        "a": {"type": "string", "default": "d", "env": P + "A", "file": str(f),
              "priority": DEFAULT_ORDER},
        "b": {"type": "string", "default": "d", "env": P + "B", "file": str(f)},
    }
    proc = run(tmp_path, schema, flags=["--priority", ",".join(LEGACY_ORDER)],
               env={P + "A": "ea", P + "B": "eb"})
    assert ok(proc) == {"a": "ea", "b": "from-file"}


def test_param_priority_wins_over_legacy_flag(tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {
        "a": {"type": "string", "default": "d", "env": P + "A", "file": str(f),
              "priority": DEFAULT_ORDER},
        "b": {"type": "string", "default": "d", "env": P + "B", "file": str(f)},
    }
    proc = run(tmp_path, schema, flags=["--legacy-priority"],
               env={P + "A": "ea", P + "B": "eb"})
    assert ok(proc) == {"a": "ea", "b": "from-file"}


def test_param_priority_without_flags(tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"grp": {"v": {"type": "string", "default": "d", "env": P + "V", "file": str(f),
                            "priority": LEGACY_ORDER}}}
    assert ok(run(tmp_path, schema, env={P + "V": "e"})) == {"grp": {"v": "from-file"}}


def test_param_priority_with_store(tmp_path, fake):
    fake.primary["pk"] = ("from-primary", 2)
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "primary-store": "pk",
                    "priority": ["primary-store", "default", "file", "secondary-store", "arg", "env"]}}
    proc = run(tmp_path, schema, flags=primary(fake.url), env={P + "V": "e"})
    assert ok(proc) == {"v": "e"}
    proc = run(tmp_path, schema, flags=primary(fake.url))
    assert ok(proc) == {"v": "d"}


@pytest.mark.parametrize("value,names", [
    ("default,file,env,primary-store,secondary-store,arg", None),
    ({"order": DEFAULT_ORDER}, None),
    (None, None),
    (5, None),
    ([], ["default"]),
    (["default", "file", "env", "primary-store", "secondary-store"], ["arg"]),
    (DEFAULT_ORDER + ["env"], ["env"]),
    (["default", "file", "env", "primary-store", "secondary-store", "ARG"], ["ARG", "arg"]),
    (["default", "file", "env", "primary-store", "secondary-store", "arg "], ["arg"]),
    (["default", "file", "env", "primary-store", "secondary-store", 1], None),
    (["default", "file", "env", "primary-store", "secondary-store", None], None),
])
def test_invalid_param_priority_is_schema_error(tmp_path, fake, value, names):
    fake.primary["pk"] = ("x", 1)
    schema = {
        "ok": {"type": "string", "primary-store": "pk"},
        "outer": {"inner": {"type": "string", "default": "d", "priority": value}},
    }
    err = fails(run(tmp_path, schema, flags=primary(fake.url)))
    assert "outer.inner" in err, err
    if names:
        assert any(n in err for n in names), err
    assert fake.all_requests() == [], "schema error must precede resolution"


@pytest.mark.parametrize("value", [DEFAULT_ORDER, "default", 3, True, None])
def test_group_priority_non_object_is_schema_error(tmp_path, value):
    schema = {"outer": {"grp": {"priority": value, "x": {"type": "string", "default": "x"}}}}
    err = fails(run(tmp_path, schema))
    assert "outer.grp" in err, err


def test_group_entry_named_priority_with_object_value_is_parameter(tmp_path):
    schema = {"grp": {"priority": {"type": "string", "default": "high"}}}
    assert ok(run(tmp_path, schema)) == {"grp": {"priority": "high"}}


# ================================================================ --print-priority


def test_print_priority_default_order_and_paths(tmp_path):
    schema = {
        "a": {"type": "string", "default": "x"},
        "outer": {"inner": {"leaf": {"type": "integer", "default": "1"}},
                  "other": {"type": "boolean", "default": "false",
                            "priority": LEGACY_ORDER}},
    }
    proc = run(tmp_path, schema, flags=["--print-priority"])
    assert proc.returncode == 0, proc.stderr
    assert len(proc.stdout.strip().splitlines()) == 1
    assert json.loads(proc.stdout) == {
        "a": DEFAULT_ORDER,
        "outer.inner.leaf": DEFAULT_ORDER,
        "outer.other": LEGACY_ORDER,
    }


def test_print_priority_with_priority_flag(tmp_path):
    order = ["arg", "secondary-store", "primary-store", "env", "file", "default"]
    schema = {"a": {"type": "string", "default": "x"},
              "b": {"type": "string", "default": "y", "priority": DEFAULT_ORDER}}
    proc = run(tmp_path, schema, flags=["--priority", ",".join(order), "--print-priority"])
    assert ok(proc) == {"a": order, "b": DEFAULT_ORDER}


def test_print_priority_flag_order_irrelevant(tmp_path):
    schema = {"a": {"type": "string", "default": "x"}}
    proc = run(tmp_path, schema, flags=["--print-priority", "--legacy-priority"])
    assert ok(proc) == {"a": LEGACY_ORDER}


def test_print_priority_resolves_nothing(tmp_path, fake):
    bad = tmp_path / "bad.txt"
    bad.write_text("not-an-int")
    schema = {
        "f": {"type": "integer", "file": str(bad)},
        "e": {"type": "integer", "env": P + "E"},
        "d": {"type": "port", "default": "99999"},
        "u": {"type": "string", "arg": "u"},  # unresolved
        "p": {"type": "string", "primary-store": "pk"},
        "s": {"type": "string", "secondary-store": "sk"},
    }
    proc = run(tmp_path, schema, flags=primary(fake.url) + secondary(fake.url) + ["--print-priority"],
               env={P + "E": "oops"})
    assert ok(proc) == {k: DEFAULT_ORDER for k in ["f", "e", "d", "u", "p", "s"]}
    assert fake.all_requests() == []


def test_print_priority_store_flags_not_required(tmp_path):
    schema = {"p": {"type": "string", "primary-store": "pk"},
              "s": {"type": "string", "secondary-store": "sk"}}
    proc = run(tmp_path, schema, flags=["--print-priority"])
    assert ok(proc) == {"p": DEFAULT_ORDER, "s": DEFAULT_ORDER}


def test_print_priority_empty_schema(tmp_path):
    # An empty schema root is a schema error (earlier checkpoints); the spec
    # says schema errors are reported as usual under --print-priority.
    fails(run(tmp_path, {}, flags=["--print-priority"]))


def test_print_priority_format_json_allowed(tmp_path):
    schema = {"a": {"type": "string", "default": "x"}}
    proc = run(tmp_path, schema, flags=["--format", "json", "--print-priority"])
    assert ok(proc) == {"a": DEFAULT_ORDER}


@pytest.mark.parametrize("extra", [
    ["--watch"],
    ["--format", "env"],
    ["--format", "flat"],
    ["--output", "out.json"],
])
def test_print_priority_incompatible_flags(tmp_path, extra):
    schema = {"a": {"type": "string", "default": "x"}}
    fails(run(tmp_path, schema, flags=["--print-priority"] + extra))
    assert not (tmp_path / "out.json").exists()


@pytest.mark.parametrize("schema,needle", [
    ({"a": {"type": "nosuchtype", "default": "x"}}, "a"),
    ({"g": {"a": {"type": "string", "priority": ["default"]}}}, "g.a"),
    ({"g": {"env": "X", "a": {"type": "string", "default": "x"}}}, "g"),
])
def test_print_priority_schema_errors(tmp_path, schema, needle):
    err = fails(run(tmp_path, schema, flags=["--print-priority"]))
    assert needle in err


def test_print_priority_invalid_schema_json(tmp_path):
    fails(run(tmp_path, None, flags=["--print-priority"], raw_schema="[1, 2"))


def test_print_priority_with_invalid_priority_flag(tmp_path):
    schema = {"a": {"type": "string", "default": "x"}}
    fails(run(tmp_path, schema, flags=["--print-priority", "--priority", "default,env"]))
    fails(run(tmp_path, schema, flags=["--print-priority", "--legacy-priority",
                                       "--priority", ",".join(DEFAULT_ORDER)]))


# ================================================================ watch mode


def _lines(stdout):
    return [json.loads(l) for l in stdout.splitlines() if l.strip()]


def _is_event(obj):
    return set(obj) == {"path", "type", "previous", "current"}


def _split(objs):
    idx = next(i for i, o in enumerate(objs) if not _is_event(o))
    return objs[:idx], objs[idx], objs[idx + 1:]


def _k(e):
    return (e["path"], e["type"], e["previous"], e["current"])


def test_watch_seed_uses_effective_order(tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("from-file")
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "file": str(f)},
              "w": {"type": "string", "default": "dw", "arg": "w",
                    "priority": ["arg", "env", "file", "primary-store", "secondary-store", "default"]}}
    proc = run(tmp_path, schema, flags=["--watch"], args=["--w=a"], env={P + "V": "e"})
    assert proc.returncode == 0, proc.stderr
    seed, config, runtime = _split(_lines(proc.stdout))
    assert sorted(map(_k, seed)) == sorted([("v", "string", "", "e"), ("w", "string", "", "dw")])
    assert config == {"v": "e", "w": "dw"}
    assert runtime == []

    proc = run(tmp_path, schema, flags=["--watch", "--legacy-priority"], args=["--w=a"],
               env={P + "V": "e"})
    assert proc.returncode == 0, proc.stderr
    seed, config, _ = _split(_lines(proc.stdout))
    assert sorted(map(_k, seed)) == sorted([("v", "string", "", "from-file"),
                                            ("w", "string", "", "dw")])
    assert config == {"v": "from-file", "w": "dw"}


def test_watch_primary_ranked_lowest_still_takes_runtime_update(tmp_path, fake):
    fake.primary["pk"] = ("seeded-store", 10)
    fake.watch_script[0] = [{"key": "pk", "value": "runtime", "version": 15}]
    schema = {"v": {"type": "string", "default": "d", "primary-store": "pk"}}
    proc = run(tmp_path, schema,
               flags=primary(fake.url) + ["--watch", "--priority",
                                          "primary-store,default,file,env,secondary-store,arg"])
    assert proc.returncode != 0  # watch script exhausted -> fatal
    seed, config, runtime = _split(_lines(proc.stdout))
    assert [_k(e) for e in seed] == [("v", "string", "", "d")]
    assert config == {"v": "d"}
    assert [_k(e) for e in runtime] == [("v", "string", "d", "runtime")]


def test_watch_invalid_priority_is_setup_error(tmp_path, fake):
    schema = {"v": {"type": "string", "default": "d", "primary-store": "pk"}}
    fails(run(tmp_path, schema, flags=primary(fake.url) + ["--watch", "--priority", "nope"]))
    assert fake.all_requests() == []
