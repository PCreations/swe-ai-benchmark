"""Acceptance tests for cfgpipe: output formats (--format, --output,
--env-export). Driven only through `python cfgpipe.py`.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_watch_secondary import FakeStores, fake  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"
TIMEOUT = 30
P = "CFGPIPE_AT7_"


# ---------------------------------------------------------------- helpers


def _env(env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    if env:
        base.update(env)
    return base


def run(tmp_path, schema, flags=(), args=(), env=None):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema))
    return subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(path), *args],
        cwd=str(tmp_path), env=_env(env), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )


def run_raw(tmp_path, argv, env=None):
    return subprocess.run(
        [sys.executable, str(PROGRAM), *argv],
        cwd=str(tmp_path), env=_env(env), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    return proc.stdout


def fails(proc):
    assert proc.returncode != 0, f"expected failure, stdout={proc.stdout!r}"
    assert proc.stdout == "", f"stdout must be empty on failure: {proc.stdout!r}"
    assert proc.stderr.strip() != "", "expected an error message on stderr"
    return proc.stderr


def flatten(node, prefix="", leaves=()):
    """Flatten groups of a json config; paths in `leaves` (e.g. map-typed
    parameters, whose JSON value is an object) are kept whole."""
    out = {}
    for k, v in node.items():
        path = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict) and path not in leaves:
            out.update(flatten(v, path, leaves))
        else:
            out[path] = v
    return out


def flat_obj(stdout):
    body = stdout[:-1] if stdout.endswith("\n") else stdout
    assert "\n" not in body, f"flat output must be one line: {stdout!r}"
    data = json.loads(body)
    assert isinstance(data, dict)
    return data


EX_ENV = {P + "DB_PASS": "hunter2", P + "TIMEOUT": "90s"}
EX_SCHEMA = {
    "server": {
        "host": {"type": "string", "default": "localhost"},
        "listen-port": {"type": "integer", "default": "08080"},
    },
    "db": {"pass": {"type": "redacted", "env": P + "DB_PASS"}},
    "timeout": {"type": "duration", "env": P + "TIMEOUT"},
    "tags": {"type": "list", "default": "a,b c"},
}
EX_ENV_OUT = (
    "DB_PASS=<masked>\n"
    "SERVER_HOST=localhost\n"
    "SERVER_LISTEN_PORT=8080\n"
    "TAGS=a,b c\n"
    "TIMEOUT=1m30s\n"
)
EX_FLAT = {
    "server.host": "localhost",
    "server.listen-port": 8080,
    "db.pass": "<masked>",
    "timeout": "1m30s",
    "tags": ["a", "b c"],
}


# ---------------------------------------------------------------- spec examples


def test_example_env(tmp_path):
    out = ok(run(tmp_path, EX_SCHEMA, flags=["--format", "env"], env=EX_ENV))
    assert out == EX_ENV_OUT


def test_example_env_export(tmp_path):
    out = ok(run(tmp_path, EX_SCHEMA, flags=["--format", "env", "--env-export"],
                 env=EX_ENV))
    expected = "".join("export " + line + "\n" for line in EX_ENV_OUT.splitlines())
    assert out == expected
    assert out.splitlines()[0] == "export DB_PASS=<masked>"


def test_env_export_flag_before_format(tmp_path):
    out = ok(run(tmp_path, EX_SCHEMA, flags=["--env-export", "--format", "env"],
                 env=EX_ENV))
    expected = "".join("export " + line + "\n" for line in EX_ENV_OUT.splitlines())
    assert out == expected


def test_example_flat(tmp_path):
    out = ok(run(tmp_path, EX_SCHEMA, flags=["--format", "flat"], env=EX_ENV))
    assert flat_obj(out) == EX_FLAT


def test_example_output_file(tmp_path):
    (tmp_path / "out").mkdir()
    proc = run(tmp_path, EX_SCHEMA,
               flags=["--format", "env", "--output", "out/app.env"], env=EX_ENV)
    assert ok(proc) == ""
    assert (tmp_path / "out" / "app.env").read_text() == EX_ENV_OUT


def test_example_output_missing_directory(tmp_path):
    proc = run(tmp_path, EX_SCHEMA,
               flags=["--format", "env", "--output", "out/app.env"], env=EX_ENV)
    fails(proc)
    assert not (tmp_path / "out").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["schema.json"]


COLLIDE = {
    "a": {"b": {"type": "string", "default": "x"}},
    "a_b": {"type": "string", "default": "y"},
}


def test_example_key_collision_env(tmp_path):
    err = fails(run(tmp_path, COLLIDE, flags=["--format", "env"]))
    assert "a.b" in err, err
    assert "a_b" in err, err


def test_example_key_collision_accepted_for_json_and_flat(tmp_path):
    data = json.loads(ok(run(tmp_path, COLLIDE)))
    assert data == {"a": {"b": "x"}, "a_b": "y"}
    data = json.loads(ok(run(tmp_path, COLLIDE, flags=["--format", "json"])))
    assert data == {"a": {"b": "x"}, "a_b": "y"}
    assert flat_obj(ok(run(tmp_path, COLLIDE, flags=["--format", "flat"]))) == {
        "a.b": "x", "a_b": "y"}


# ---------------------------------------------------------------- json format


def test_format_json_explicit_identical_to_default(tmp_path):
    default = ok(run(tmp_path, EX_SCHEMA, env=EX_ENV))
    explicit = ok(run(tmp_path, EX_SCHEMA, flags=["--format", "json"], env=EX_ENV))
    assert explicit == default
    assert json.loads(default) == {
        "server": {"host": "localhost", "listen-port": 8080},
        "db": {"pass": "<masked>"},
        "timeout": "1m30s",
        "tags": ["a", "b c"],
    }


# ---------------------------------------------------------------- env format

ALL_TYPES = {
    "s": {"type": "string", "default": "he said \"hi\" = 'ok' $HOME #x"},
    "i": {"type": "integer", "default": "-007"},
    "f": {"type": "float", "default": "1.5"},
    "b": {"type": "boolean", "default": "YES"},
    "p": {"type": "port", "default": "0443"},
    "d": {"type": "duration", "default": "3661s"},
    "pat": {"type": "pattern", "default": "^a.*b$"},
    "m": {"type": "map", "default": "z:1,a:2"},
    "l": {"type": "list", "default": "x,,y"},
    "el": {"type": "list", "default": ""},
    "es": {"type": "string", "default": ""},
    "r": {"type": "redacted", "default": "topsecret"},
}


def test_env_value_rendering_all_types(tmp_path):
    out = ok(run(tmp_path, ALL_TYPES, flags=["--format", "env"]))
    assert out == (
        "B=true\n"
        "D=1h1m1s\n"
        "EL=\n"
        "ES=\n"
        "F=1.5\n"
        "I=-7\n"
        "L=x,y\n"  # checkpoint 23: empty segments dropped
        "M=a:2,z:1\n"
        "P=443\n"
        "PAT=^a.*b$\n"
        "R=<masked>\n"
        "S=he said \"hi\" = 'ok' $HOME #x\n"
    )
    assert "topsecret" not in out


def test_env_key_normalization(tmp_path):
    schema = {
        "my-app": {
            "Log.Level": {"type": "string", "default": "info"},
        },
        "9lives": {"type": "string", "default": "cat"},
        "a--b": {"type": "string", "default": "dash"},
        "café": {"type": "string", "default": "coffee"},
        "x y@z": {"type": "string", "default": "sym"},
        "mixed_Case9": {"type": "string", "default": "mc"},
    }
    out = ok(run(tmp_path, schema, flags=["--format", "env"]))
    lines = out.splitlines()
    assert out.endswith("\n")
    assert sorted(lines) == sorted([
        "MY_APP_LOG_LEVEL=info",
        "9LIVES=cat",
        "A__B=dash",
        "CAF_=coffee",
        "X_Y_Z=sym",
        "MIXED_CASE9=mc",
    ]), lines


def test_env_lines_sorted_by_byte_order(tmp_path):
    schema = {
        "z": {"type": "string", "default": "1"},
        "_x": {"type": "string", "default": "2"},
        "a_b": {"type": "string", "default": "3"},
        "ab": {"type": "string", "default": "4"},
        "1a": {"type": "string", "default": "5"},
        "a": {"type": "string", "default": "6"},
    }
    out = ok(run(tmp_path, schema, flags=["--format", "env"]))
    assert out == "1A=5\nA=6\nAB=4\nA_B=3\nZ=1\n_X=2\n"


def test_env_groups_produce_no_line(tmp_path):
    schema = {
        "empty": {},
        "outer": {
            "inner": {"leaf": {"type": "integer", "default": "1"}},
            "nothing": {},
        },
    }
    out = ok(run(tmp_path, schema, flags=["--format", "env"]))
    assert out == "OUTER_INNER_LEAF=1\n"


def test_env_values_from_sources(tmp_path):
    schema = {
        "host": {"type": "string", "default": "localhost", "env": P + "HOST"},
        "port": {"type": "port", "default": "1", "arg": "port"},
    }
    out = ok(run(tmp_path, schema, flags=["--format", "env"], args=["--port=9000"],
                 env={P + "HOST": "db.example"}))
    assert out == "HOST=db.example\nPORT=9000\n"


def test_env_values_from_primary_store(tmp_path, fake):
    fake.primary["svc/host"] = ("store.example", 3)
    schema = {"svc": {"host": {"type": "string", "primary-store": "svc/host"}}}
    out = ok(run(tmp_path, schema,
                 flags=["--primary-store", fake.url, "--format", "env"]))
    assert out == "SVC_HOST=store.example\n"


def test_env_collision_case_only(tmp_path):
    schema = {
        "Host": {"type": "string", "default": "a"},
        "host": {"type": "string", "default": "b"},
    }
    err = fails(run(tmp_path, schema, flags=["--format", "env"]))
    assert "Host" in err and "host" in err, err


def test_env_collision_separator_vs_dash(tmp_path):
    schema = {
        "db": {"max-conn": {"type": "integer", "default": "1"}},
        "db.max": {"type": "string", "default": "z"},
        "db_max_conn": {"type": "integer", "default": "2"},
    }
    err = fails(run(tmp_path, schema, flags=["--format", "env"]))
    assert "db.max-conn" in err, err
    assert "db_max_conn" in err, err


def test_env_collision_rejected_before_resolution(tmp_path, fake):
    fake.primary["k/v"] = ("val", 1)
    schema = {
        "a": {"b": {"type": "string", "primary-store": "k/v"}},
        "a_b": {"type": "string", "default": "y"},
        # unresolved parameter: would fail resolution if resolution ran
        "missing": {"type": "string", "env": P + "NOT_SET"},
    }
    err = fails(run(tmp_path, schema,
                    flags=["--primary-store", fake.url, "--format", "env"]))
    assert "a.b" in err, err
    assert "a_b" in err, err
    assert fake.all_requests() == [], "store must not be contacted"


def test_env_collision_accepted_for_flat_with_store(tmp_path, fake):
    fake.primary["k/v"] = ("val", 1)
    schema = {
        "a": {"b": {"type": "string", "primary-store": "k/v"}},
        "a_b": {"type": "string", "default": "y"},
    }
    out = ok(run(tmp_path, schema,
                 flags=["--primary-store", fake.url, "--format", "flat"]))
    assert flat_obj(out) == {"a.b": "val", "a_b": "y"}


# ---------------------------------------------------------------- flat format


def test_flat_matches_json_values_all_types(tmp_path):
    js = json.loads(ok(run(tmp_path, ALL_TYPES)))
    flat = flat_obj(ok(run(tmp_path, ALL_TYPES, flags=["--format", "flat"])))
    assert flat == flatten(js, leaves={"m"})
    assert flat["i"] == -7 and isinstance(flat["i"], int)
    assert flat["f"] == 1.5 and isinstance(flat["f"], float)
    assert flat["b"] is True
    assert flat["m"] == {"z": "1", "a": "2"}
    assert flat["l"] == ["x", "y"]  # checkpoint 23: empty segments dropped
    assert flat["el"] == []
    assert flat["r"] == "<masked>"
    assert flat["d"] == "1h1m1s"


def test_flat_nested_groups_omitted(tmp_path):
    schema = {
        "empty": {},
        "a": {
            "b": {"c": {"type": "boolean", "default": "off"}},
            "d": {"type": "float", "default": "2"},
            "none": {},
        },
    }
    flat = flat_obj(ok(run(tmp_path, schema, flags=["--format", "flat"])))
    assert flat == {"a.b.c": False, "a.d": 2.0}


# ---------------------------------------------------------------- flag handling


@pytest.mark.parametrize("value", ["yaml", "JSON", "", "toml-ish"])
def test_format_invalid_value_is_setup_error(tmp_path, fake, value):
    fake.primary["k"] = ("v", 1)
    schema = {"x": {"type": "string", "primary-store": "k"}}
    err = fails(run(tmp_path, schema,
                    flags=["--primary-store", fake.url, "--format", value]))
    if value:
        assert value in err, err
    assert fake.all_requests() == []


def test_format_without_value(tmp_path):
    fails(run_raw(tmp_path, ["--format"]))


def test_output_without_value(tmp_path):
    fails(run_raw(tmp_path, ["--output"]))
    assert list(tmp_path.iterdir()) == []


def test_format_last_occurrence_wins(tmp_path):
    out = ok(run(tmp_path, EX_SCHEMA, flags=["--format", "env", "--format", "flat"],
                 env=EX_ENV))
    assert flat_obj(out) == EX_FLAT
    out = ok(run(tmp_path, EX_SCHEMA, flags=["--format", "yaml", "--format", "env"],
                 env=EX_ENV))
    assert out == EX_ENV_OUT


def test_output_last_occurrence_wins(tmp_path):
    proc = run(tmp_path, EX_SCHEMA,
               flags=["--format", "env", "--output", "first.env", "--output", "second.env"],
               env=EX_ENV)
    assert ok(proc) == ""
    assert (tmp_path / "second.env").read_text() == EX_ENV_OUT
    assert not (tmp_path / "first.env").exists()


def test_collision_not_checked_when_env_overridden(tmp_path):
    out = ok(run(tmp_path, COLLIDE, flags=["--format", "env", "--format", "json"]))
    assert json.loads(out) == {"a": {"b": "x"}, "a_b": "y"}


@pytest.mark.parametrize("fmt", [None, "json", "flat"])
def test_env_export_with_other_format_is_setup_error(tmp_path, fake, fmt):
    fake.primary["k"] = ("v", 1)
    schema = {"x": {"type": "string", "primary-store": "k"}}
    flags = ["--primary-store", fake.url, "--env-export"]
    if fmt:
        flags += ["--format", fmt]
    fails(run(tmp_path, schema, flags=flags))
    assert fake.all_requests() == []


def test_env_export_with_output_file(tmp_path):
    proc = run(tmp_path, EX_SCHEMA,
               flags=["--env-export", "--format", "env", "--output", "x.env"],
               env=EX_ENV)
    assert ok(proc) == ""
    expected = "".join("export " + line + "\n" for line in EX_ENV_OUT.splitlines())
    assert (tmp_path / "x.env").read_text() == expected


# ---------------------------------------------------------------- --output


@pytest.mark.parametrize("fmt", [None, "json", "env", "flat"])
def test_output_receives_exactly_stdout(tmp_path, fmt):
    flags = ["--format", fmt] if fmt else []
    expected = ok(run(tmp_path, ALL_TYPES, flags=flags))
    proc = run(tmp_path, ALL_TYPES, flags=flags + ["--output", "result.txt"])
    assert ok(proc) == ""
    assert (tmp_path / "result.txt").read_text() == expected


def test_output_absolute_path_and_bytes(tmp_path):
    target = tmp_path / "sub" / "conf.json"
    target.parent.mkdir()
    expected = ok(run(tmp_path, EX_SCHEMA, env=EX_ENV))
    proc = run(tmp_path, EX_SCHEMA, flags=["--output", str(target)], env=EX_ENV)
    assert ok(proc) == ""
    assert target.read_bytes() == expected.encode("utf-8")


def test_output_relative_to_working_directory(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    schema_path = tmp_path / "schema.json"
    schema_path.write_text(json.dumps(EX_SCHEMA))
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--format", "flat", "--output", "o.json",
         str(schema_path)],
        cwd=str(work), env=_env(EX_ENV), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )
    assert ok(proc) == ""
    assert flat_obj((work / "o.json").read_text()) == EX_FLAT
    assert not (tmp_path / "o.json").exists()


def test_output_replaces_existing_file(tmp_path):
    target = tmp_path / "app.env"
    target.write_text("OLD=1\n" * 100)
    proc = run(tmp_path, EX_SCHEMA, flags=["--format", "env", "--output", "app.env"],
               env=EX_ENV)
    assert ok(proc) == ""
    assert target.read_text() == EX_ENV_OUT


def test_output_missing_directory_is_setup_error(tmp_path, fake):
    fake.primary["k"] = ("v", 1)
    schema = {"x": {"type": "string", "primary-store": "k"}}
    fails(run(tmp_path, schema,
              flags=["--primary-store", fake.url, "--output", "nope/deeper/out.json"]))
    assert fake.all_requests() == []
    assert not (tmp_path / "nope").exists()


def test_output_not_created_on_resolution_failure(tmp_path):
    schema = {"x": {"type": "integer", "default": "abc"}}
    fails(run(tmp_path, schema, flags=["--output", "out.json"]))
    assert not (tmp_path / "out.json").exists()
    schema = {"y": {"type": "string", "env": P + "UNSET"}}
    fails(run(tmp_path, schema, flags=["--format", "env", "--output", "out.env"]))
    assert not (tmp_path / "out.env").exists()


def test_output_not_modified_on_resolution_failure(tmp_path):
    target = tmp_path / "out.json"
    target.write_text("previous content\n")
    schema = {"y": {"type": "string", "env": P + "UNSET"}}
    fails(run(tmp_path, schema, flags=["--format", "flat", "--output", "out.json"]))
    assert target.read_text() == "previous content\n"


def test_output_not_modified_on_schema_failure(tmp_path):
    target = tmp_path / "out.env"
    target.write_text("KEEP=1\n")
    fails(run(tmp_path, {"x": {"type": "nosuchtype"}},
              flags=["--format", "env", "--output", "out.env"]))
    assert target.read_text() == "KEEP=1\n"
    fails(run(tmp_path, COLLIDE, flags=["--format", "env", "--output", "out.env"]))
    assert target.read_text() == "KEEP=1\n"


def test_output_not_created_on_setup_error(tmp_path):
    fails(run(tmp_path, EX_SCHEMA, flags=["--format", "xml", "--output", "a.out"],
              env=EX_ENV))
    assert not (tmp_path / "a.out").exists()
    fails(run(tmp_path, EX_SCHEMA, flags=["--env-export", "--output", "b.out"],
              env=EX_ENV))
    assert not (tmp_path / "b.out").exists()


# ---------------------------------------------------------------- watch mode


WATCH_SCHEMA = {
    "server": {
        "host": {"type": "string", "default": "localhost", "primary-store": "app/host"},
        "port": {"type": "integer", "default": "8080"},
    },
}


@pytest.mark.parametrize("extra", [
    ["--format", "env"],
    ["--format", "flat"],
    ["--output", "w.out"],
    ["--format", "json", "--output", "w.out"],
])
def test_watch_rejects_formats_and_output(tmp_path, fake, extra):
    fake.primary["app/host"] = ("prod", 10)
    proc = run(tmp_path, WATCH_SCHEMA,
               flags=["--primary-store", fake.url, "--watch", *extra])
    fails(proc)
    assert fake.all_requests() == []
    assert not (tmp_path / "w.out").exists()


def test_watch_format_json_same_as_watch(tmp_path, fake):
    fake.primary["app/host"] = ("prod", 10)
    # empty watch script -> first watch request fails -> program terminates
    base = run(tmp_path, WATCH_SCHEMA, flags=["--primary-store", fake.url, "--watch"])
    withfmt = run(tmp_path, WATCH_SCHEMA,
                  flags=["--primary-store", fake.url, "--watch", "--format", "json"])
    assert base.stdout != ""
    assert withfmt.returncode == base.returncode
    assert sorted(withfmt.stdout.splitlines()) == sorted(base.stdout.splitlines())
