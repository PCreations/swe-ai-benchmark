"""Acceptance tests for cfgpipe checkpoint 11: --explain / --explain-path.

Store-backed tests reuse the fake HTTP stores of the checkpoint 4 tests
(127.0.0.1, ephemeral port; no external network).
"""
import json

import pytest

from test_watch_secondary import (  # noqa: F401  (fixture re-exported)
    P,
    fails,
    fails_clean,
    fake,
    run,
)

MEMBERS = {"type", "source", "value", "consulted", "provided", "values", "keys"}


def explain(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    assert proc.stdout.endswith("\n"), repr(proc.stdout)
    body = proc.stdout[:-1]
    assert "\n" not in body, f"report must be on one line: {proc.stdout!r}"
    report = json.loads(body)
    assert isinstance(report, dict)
    for name, entry in report.items():
        assert set(entry.keys()) == MEMBERS, (name, entry)
    return report


def entry(type_, source, value, consulted, provided, values, keys=None):
    return {"type": type_, "source": source, "value": value,
            "consulted": consulted, "provided": provided,
            "values": values, "keys": keys or {}}


# ------------------------------------------------------------------ example

def example_schema(tmp_path):
    f = tmp_path / "port"
    f.write_text("08080")
    return {
        "server": {
            "port": {"type": "integer", "default": "80", "file": str(f),
                     "env": P + "APP_PORT", "arg": "port"},
        },
        "api_key": {"type": "redacted", "primary-store": "app/key"},
        "region": {"type": "string", "env": P + "REGION", "required": False},
    }


EX_ENV = {P + "APP_PORT": "9000"}


def ex_flags(fake, *extra):
    return ["--primary-store", fake.url, "--primary-store-prefix", "prod",
            "--explain", *extra]


def test_example_explain(tmp_path, fake):
    fake.primary["prod/app/key"] = ("s3cret", 1)
    report = explain(run(tmp_path, example_schema(tmp_path),
                         flags=ex_flags(fake), env=EX_ENV))
    assert report == {
        "server.port": entry(
            "integer", "env", "9000",
            ["default", "file", "env", "arg"],
            ["default", "file", "env"],
            {"default": "80", "file": "8080", "env": "9000"}),
        "api_key": entry(
            "redacted", "primary-store", "<masked>",
            ["primary-store"], ["primary-store"],
            {"primary-store": "<masked>"},
            {"primary-store": "prod/app/key"}),
        "region": entry("string", None, None, ["env"], [], {}),
    }


def test_example_explain_legacy_priority(tmp_path, fake):
    fake.primary["prod/app/key"] = ("s3cret", 1)
    report = explain(run(tmp_path, example_schema(tmp_path),
                         flags=ex_flags(fake, "--legacy-priority"), env=EX_ENV))
    assert report["server.port"] == entry(
        "integer", "file", "8080",
        ["default", "env", "file", "arg"],
        ["default", "env", "file"],
        {"default": "80", "file": "8080", "env": "9000"})


def test_example_explain_path_group(tmp_path, fake):
    fake.primary["prod/app/key"] = ("s3cret", 1)
    report = explain(run(tmp_path, example_schema(tmp_path),
                         flags=ex_flags(fake, "--explain-path", "server"),
                         env=EX_ENV))
    assert list(report.keys()) == ["server.port"]
    assert report["server.port"]["source"] == "env"


def test_example_secret_never_printed(tmp_path, fake):
    fake.primary["prod/app/key"] = ("s3cret", 1)
    proc = run(tmp_path, example_schema(tmp_path), flags=ex_flags(fake), env=EX_ENV)
    explain(proc)
    assert "s3cret" not in proc.stdout


# ------------------------------------------------------------------ provided

def test_arg_wins_and_unmatched_arg_not_provided(tmp_path):
    schema = {"a": {"type": "integer", "default": "1", "arg": "a"},
              "b": {"type": "integer", "default": "2", "arg": "b"}}
    report = explain(run(tmp_path, schema, flags=["--explain"], args=["--a=5"]))
    assert report["a"] == entry("integer", "arg", "5", ["default", "arg"],
                                ["default", "arg"], {"default": "1", "arg": "5"})
    assert report["b"] == entry("integer", "default", "2", ["default", "arg"],
                                ["default"], {"default": "2"})


def test_unset_env_missing_and_empty_file_not_provided(tmp_path):
    empty = tmp_path / "empty"
    empty.write_text("  \n")
    schema = {
        "x": {"type": "string", "default": "d", "env": P + "UNSET",
              "file": str(tmp_path / "missing")},
        "y": {"type": "string", "default": "e", "file": str(empty)},
    }
    report = explain(run(tmp_path, schema, flags=["--explain"]))
    assert report["x"] == entry("string", "default", "d",
                                ["default", "file", "env"], ["default"],
                                {"default": "d"})
    assert report["y"] == entry("string", "default", "e",
                                ["default", "file"], ["default"], {"default": "e"})


def test_values_are_change_event_representations(tmp_path):
    schema = {
        "f": {"type": "float", "default": "1.5", "env": P + "F"},
        "b": {"type": "boolean", "default": "yes"},
        "m": {"type": "map", "default": "z:1,a:2"},
        "l": {"type": "list", "default": "x,y"},
        "d": {"type": "duration", "default": "90s"},
    }
    proc = run(tmp_path, schema, flags=["--explain"], env={P + "F": "2"})
    report = explain(proc)
    assert report["f"]["value"] == "2.000000"
    assert report["f"]["values"] == {"default": "1.500000", "env": "2.000000"}
    assert report["b"]["value"] == "true"
    assert report["m"]["value"] == "a:2,z:1"
    assert report["l"]["value"] == "x,y"
    # duration rendering matches change events (checked via watch seed events)
    seed = run(tmp_path, {"d": schema["d"]}, flags=["--watch"])
    assert seed.returncode == 0, seed.stderr
    first = json.loads(seed.stdout.splitlines()[0])
    assert report["d"]["value"] == first["current"]
    assert report["d"]["values"] == {"default": first["current"]}


def test_all_member_types(tmp_path):
    schema = {"g": {"h": {"p": {"type": "port", "default": "8080"}}}}
    report = explain(run(tmp_path, schema, flags=["--explain"]))
    assert report == {"g.h.p": entry("port", "default", "8080", ["default"],
                                     ["default"], {"default": "8080"})}


def test_redacted_from_env_masked(tmp_path):
    schema = {"tok": {"type": "redacted", "default": "dflt-secret", "env": P + "TOK"}}
    proc = run(tmp_path, schema, flags=["--explain"], env={P + "TOK": "topsecret"})
    report = explain(proc)
    assert report["tok"] == entry("redacted", "env", "<masked>",
                                  ["default", "env"], ["default", "env"],
                                  {"default": "<masked>", "env": "<masked>"})
    assert "topsecret" not in proc.stdout and "dflt-secret" not in proc.stdout


# ------------------------------------------------------------------ priority

def test_priority_field_order(tmp_path):
    schema = {"v": {"type": "string", "default": "d", "env": P + "V", "arg": "v",
                    "priority": ["arg", "secondary-store", "primary-store",
                                 "file", "env", "default"]}}
    report = explain(run(tmp_path, schema, flags=["--explain"], args=["--v=a"],
                         env={P + "V": "e"}))
    assert report["v"] == entry("string", "default", "d",
                                ["arg", "env", "default"],
                                ["arg", "env", "default"],
                                {"arg": "a", "env": "e", "default": "d"})


def test_consulted_matches_print_priority(tmp_path):
    f = tmp_path / "f"
    f.write_text("x")
    schema = {"v": {"type": "string", "default": "d", "env": P + "V",
                    "file": str(f), "arg": "v"}}
    flags = ["--priority", "arg,secondary-store,primary-store,file,env,default"]
    pp = run(tmp_path, schema, flags=[*flags, "--print-priority"])
    assert pp.returncode == 0, pp.stderr
    order = json.loads(pp.stdout)["v"]
    rep = explain(run(tmp_path, schema, flags=[*flags, "--explain"]))
    assert rep["v"]["consulted"] == [s for s in order if s in
                                     ("default", "env", "file", "arg")]
    assert rep["v"]["consulted"] == ["arg", "file", "env", "default"]
    assert rep["v"]["provided"] == ["file", "default"]
    assert rep["v"]["source"] == "default"


# ------------------------------------------------------------------ stores

def test_store_keys_with_prefixes(tmp_path, fake):
    fake.primary["env/a/k1"] = ("v1", 1)
    fake.secondary["app:k2"] = "v2"
    schema = {
        "both": {"type": "string", "primary-store": "/a/k1",
                 "secondary-store": "k2"},
        "plain": {"type": "string", "default": "z"},
    }
    flags = ["--primary-store", fake.url, "--primary-store-prefix", "/env/",
             "--secondary-store", fake.url,
             "--secondary-store-key-prefix", "app",
             "--secondary-store-key-separator", ":", "--explain"]
    report = explain(run(tmp_path, schema, flags=flags))
    assert report["both"] == entry(
        "string", "secondary-store", "v2",
        ["primary-store", "secondary-store"],
        ["primary-store", "secondary-store"],
        {"primary-store": "v1", "secondary-store": "v2"},
        {"primary-store": "env/a/k1", "secondary-store": "app:k2"})
    assert report["plain"]["keys"] == {}


def test_store_miss_not_provided_but_key_listed(tmp_path, fake):
    schema = {"s": {"type": "string", "default": "d", "primary-store": "k/s"}}
    report = explain(run(tmp_path, schema,
                         flags=["--primary-store", fake.url, "--explain"]))
    assert report["s"] == entry("string", "default", "d",
                                ["default", "primary-store"], ["default"],
                                {"default": "d"}, {"primary-store": "k/s"})


# ------------------------------------------------------------------ left out

def test_allow_unresolved_left_out(tmp_path):
    schema = {"a": {"type": "string", "env": P + "A"},
              "b": {"type": "string", "default": "x"}}
    report = explain(run(tmp_path, schema, flags=["--explain", "--allow-unresolved"]))
    assert report["a"] == entry("string", None, None, ["env"], [], {})
    assert report["b"]["source"] == "default"


def test_optional_flag_left_out(tmp_path):
    schema = {"g": {"a": {"type": "integer", "env": P + "A"}}}
    report = explain(run(tmp_path, schema, flags=["--explain", "--optional", "g"]))
    assert report == {"g.a": entry("integer", None, None, ["env"], [], {})}


def test_prune_empty_groups_changes_nothing(tmp_path):
    schema = {"g": {"a": {"type": "string", "env": P + "A", "required": False}},
              "b": {"type": "string", "default": "x"}}
    r1 = explain(run(tmp_path, schema, flags=["--explain"]))
    r2 = explain(run(tmp_path, schema, flags=["--explain", "--prune-empty-groups"]))
    assert r1 == r2
    assert set(r1) == {"g.a", "b"}


# ------------------------------------------------------------------ failures

def test_unresolved_required_fails(tmp_path):
    schema = {"need_me": {"type": "string", "env": P + "NEED"}}
    err = fails_clean(run(tmp_path, schema, flags=["--explain"]))
    assert "need_me" in err


def test_require_flag_still_enforced(tmp_path):
    schema = {"opt_x": {"type": "string", "env": P + "A", "required": False}}
    err = fails_clean(run(tmp_path, schema, flags=["--explain", "--require", "opt_x"]))
    assert "opt_x" in err


def test_parse_failure_fails(tmp_path):
    schema = {"n": {"type": "integer", "default": "1", "env": P + "N"}}
    fails_clean(run(tmp_path, schema, flags=["--explain"], env={P + "N": "abc"}))


def test_constraint_failure_fails(tmp_path):
    schema = {"n": {"type": "integer", "env": P + "N", "min": "10"}}
    fails_clean(run(tmp_path, schema, flags=["--explain"], env={P + "N": "5"}))


def test_store_failure_fails(tmp_path, fake):
    schema = {"s": {"type": "string", "default": "d", "primary-store": "k"}}
    orig = fake._get

    def broken(path, query):
        if path == "/v1/primary/kv":
            return 500, json.dumps({"error": "boom"})
        return orig(path, query)

    fake._get = broken
    fails_clean(run(tmp_path, schema,
                    flags=["--primary-store", fake.url, "--explain"]))


def test_deprecation_warning_still_emitted(tmp_path):
    schema = {"old": {"type": "string", "env": P + "OLD", "deprecated": "use new"}}
    proc = run(tmp_path, schema, flags=["--explain"], env={P + "OLD": "v"})
    report = explain(proc)
    assert report["old"]["source"] == "env"
    assert "use new" in proc.stderr


# ------------------------------------------------------------------ explain-path

TREE = {
    "db": {"host": {"type": "string", "default": "h"},
           "port": {"type": "port", "default": "5432"}},
    "dbx": {"type": "string", "default": "x"},
    "app": {"name": {"type": "string", "default": "n"}},
}


def test_explain_path_leaf(tmp_path):
    report = explain(run(tmp_path, TREE, flags=["--explain", "--explain-path", "db.port"]))
    assert set(report) == {"db.port"}


def test_explain_path_is_component_prefix(tmp_path):
    report = explain(run(tmp_path, TREE, flags=["--explain", "--explain-path", "db"]))
    assert set(report) == {"db.host", "db.port"}


def test_explain_path_repeated(tmp_path):
    report = explain(run(tmp_path, TREE, flags=["--explain", "--explain-path", "dbx",
                                                "--explain-path", "app"]))
    assert set(report) == {"dbx", "app.name"}


def test_explain_path_overlapping(tmp_path):
    report = explain(run(tmp_path, TREE, flags=["--explain", "--explain-path", "db",
                                                "--explain-path", "db.host"]))
    assert set(report) == {"db.host", "db.port"}


def test_explain_path_resolution_still_covers_all(tmp_path):
    schema = {"a": {"type": "string", "default": "x"},
              "b": {"type": "string", "env": P + "B"}}
    err = fails_clean(run(tmp_path, schema,
                          flags=["--explain", "--explain-path", "a"]))
    assert "b" in err


def test_explain_path_selects_nothing(tmp_path):
    err = fails_clean(run(tmp_path, TREE,
                          flags=["--explain", "--explain-path", "nosuchthing"]))
    assert "nosuchthing" in err


def test_explain_path_partial_component_selects_nothing(tmp_path):
    err = fails_clean(run(tmp_path, {"dbx": {"type": "string", "default": "x"}},
                          flags=["--explain", "--explain-path", "db"]))
    assert "db" in err


def test_explain_path_without_explain(tmp_path):
    fails_clean(run(tmp_path, TREE, flags=["--explain-path", "db"]))


def test_explain_path_without_value(tmp_path):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(TREE))
    import subprocess
    import sys
    from test_watch_secondary import PROGRAM, _env
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), "--explain", "--explain-path"],
        cwd=str(tmp_path), env=_env(None), capture_output=True, text=True,
        timeout=30, stdin=subprocess.DEVNULL)
    fails_clean(proc)


# ------------------------------------------------------------------ combinations

SIMPLE = {"a": {"type": "string", "default": "x"}}


@pytest.mark.parametrize("extra", [
    ["--watch"],
    ["--print-priority"],
    ["--format", "env"],
    ["--format", "flat"],
])
def test_incompatible_combinations(tmp_path, extra):
    fails_clean(run(tmp_path, SIMPLE, flags=["--explain", *extra]))


def test_format_json_explicit_ok(tmp_path):
    report = explain(run(tmp_path, SIMPLE, flags=["--explain", "--format", "json"]))
    assert report == {"a": entry("string", "default", "x", ["default"],
                                 ["default"], {"default": "x"})}


def test_output_file_receives_report(tmp_path):
    out = tmp_path / "report.json"
    proc = run(tmp_path, SIMPLE, flags=["--explain", "--output", str(out)])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""
    text = out.read_text()
    assert text.endswith("\n") and "\n" not in text[:-1]
    assert json.loads(text) == {"a": entry("string", "default", "x", ["default"],
                                           ["default"], {"default": "x"})}


def test_without_explain_output_unchanged(tmp_path):
    proc = run(tmp_path, SIMPLE)
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {"a": "x"}
