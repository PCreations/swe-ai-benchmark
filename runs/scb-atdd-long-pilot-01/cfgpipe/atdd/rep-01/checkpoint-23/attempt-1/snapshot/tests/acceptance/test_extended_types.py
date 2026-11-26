"""Acceptance tests for cfgpipe checkpoint 5: extended type system and
type-native JSON serialization of the resolved configuration.

Driven only through `python cfgpipe.py`.
"""
import json
import re

import pytest

from test_core_resolution import fails, run  # noqa: F401
from test_watch_secondary import (  # noqa: F401
    assert_same_events,
    ev,
    fake,
    key_of,
    lines,
    primary,
    split_output,
)
from test_watch_secondary import fails as fails_watch
from test_watch_secondary import run as run_watch

P = "CFGPIPE_AT_"
SECRET = "sk-secret-12345"


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    data = json.loads(proc.stdout)
    assert isinstance(data, dict)
    return data


def raw_leaf(stdout, name):
    """Return the raw JSON text of a top-level scalar leaf `name`."""
    m = re.search(r'"%s"\s*:\s*([^,}\s]+)' % re.escape(name), stdout)
    assert m, f"leaf {name!r} not found in {stdout!r}"
    return m.group(1)


# ================================================================ spec example 4.1


def test_example_new_types_in_resolved_output(tmp_path):
    schema = {
        "server": {
            "timeout": {"type": "duration", "default": "90s", "env": P + "SERVER_TIMEOUT"},
            "allowed_origins": {"type": "pattern", "default": "^https://.*\\.example\\.com$"},
        },
        "labels": {"type": "map", "default": "region:us-east,env:prod"},
        "features": {"type": "list", "default": "auth,logging,metrics"},
        "api_key": {"type": "redacted", "env": P + "API_KEY"},
    }
    proc = run(tmp_path, schema, env={P + "SERVER_TIMEOUT": "2h1m30s", P + "API_KEY": SECRET})
    data = ok(proc)
    assert data["server"] == {
        "timeout": "2h1m30s",
        "allowed_origins": "^https://.*\\.example\\.com$",
    }
    assert data["labels"] == {"region": "us-east", "env": "prod"}
    assert data["features"] == ["auth", "logging", "metrics"]
    assert isinstance(data["api_key"], str) and data["api_key"] != ""
    assert set(data) == {"server", "labels", "features", "api_key"}
    assert SECRET not in proc.stdout
    assert SECRET not in proc.stderr


# ================================================================ existing types: native JSON


def test_integer_is_json_number(tmp_path):
    schema = {"n": {"type": "integer", "default": "+0042"}}
    proc = run(tmp_path, schema)
    assert ok(proc) == {"n": 42}
    assert raw_leaf(proc.stdout, "n") == "42"


def test_negative_integer_is_json_number(tmp_path):
    schema = {"n": {"type": "integer", "env": P + "N"}}
    proc = run(tmp_path, schema, env={P + "N": "-17"})
    assert ok(proc) == {"n": -17}
    assert raw_leaf(proc.stdout, "n") == "-17"


def test_huge_integer_plain_decimal(tmp_path):
    big = "123456789012345678901234567890"
    schema = {"n": {"type": "integer", "default": big}}
    proc = run(tmp_path, schema)
    assert ok(proc) == {"n": int(big)}
    assert raw_leaf(proc.stdout, "n") == big


@pytest.mark.parametrize(
    "raw,text",
    [
        ("1.25", "1.25"),
        ("0.5", "0.5"),
        ("-3.75", "-3.75"),
        ("2", "2.0"),
        ("0", "0.0"),
        ("123456789.5", "123456789.5"),
        ("0.0000001", "0.0000001"),
    ],
)
def test_float_is_json_number_shortest_form(tmp_path, raw, text):
    schema = {"f": {"type": "float", "arg": "f"}}
    proc = run(tmp_path, schema, [f"--f={raw}"])
    data = ok(proc)
    assert isinstance(data["f"], float)
    assert raw_leaf(proc.stdout, "f") == text
    assert "e" not in raw_leaf(proc.stdout, "f").lower()


@pytest.mark.parametrize("raw,value", [("TRUE", True), ("0", False), ("yes", True), ("false", False)])
def test_boolean_is_json_literal(tmp_path, raw, value):
    schema = {"b": {"type": "boolean", "env": P + "B"}}
    proc = run(tmp_path, schema, env={P + "B": raw})
    assert ok(proc) == {"b": value}
    assert raw_leaf(proc.stdout, "b") == ("true" if value else "false")


def test_string_remains_json_string(tmp_path):
    schema = {"s": {"type": "string", "default": "123"}}
    assert ok(run(tmp_path, schema)) == {"s": "123"}


def test_port_remains_json_string(tmp_path):
    schema = {"net": {"p": {"type": "port", "default": "0080"}}}
    proc = run(tmp_path, schema)
    assert ok(proc) == {"net": {"p": "80"}}


def test_mixed_types_in_groups(tmp_path):
    schema = {
        "svc": {
            "port": {"type": "integer", "default": "8080"},
            "ratio": {"type": "float", "default": "0.25"},
            "debug": {"type": "boolean", "default": "1"},
            "name": {"type": "string", "default": "api"},
            "listen": {"type": "port", "default": "443"},
            "inner": {"tags": {"type": "list", "default": "x,y"}},
        }
    }
    assert ok(run(tmp_path, schema)) == {
        "svc": {
            "port": 8080,
            "ratio": 0.25,
            "debug": True,
            "name": "api",
            "listen": "443",
            "inner": {"tags": ["x", "y"]},
        }
    }


# ================================================================ duration


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("5s", "5s"),
        ("90s", "1m30s"),
        ("1h90m", "2h30m"),
        ("3661s", "1h1m1s"),
        ("0s", "0s"),
        ("2h0m30s", "2h30s"),
        ("2h", "2h"),
        ("1m30s", "1m30s"),
        ("2h1m30s", "2h1m30s"),
        ("60m", "1h"),
        ("120s", "2m"),
        ("0h0m0s", "0s"),
        ("1h60s", "1h1m"),
        ("48h", "48h"),
    ],
)
def test_duration_normalization(tmp_path, raw, expected):
    schema = {"d": {"type": "duration", "env": P + "D"}}
    assert ok(run(tmp_path, schema, env={P + "D": raw})) == {"d": expected}


def test_duration_from_default_and_arg(tmp_path):
    schema = {
        "a": {"type": "duration", "default": "3600s"},
        "b": {"type": "duration", "default": "1s", "arg": "b"},
    }
    assert ok(run(tmp_path, schema, ["--b=75m"])) == {"a": "1h", "b": "1h15m"}


@pytest.mark.parametrize(
    "raw",
    ["5", "5x", "1h-2m", "1h2", "-5s", "1.5s", "h", "s5", "1h 30m", "5ms", "1d"],
)
def test_duration_invalid_is_fatal(tmp_path, raw):
    schema = {"server": {"timeout": {"type": "duration", "env": P + "TIMEOUT"}}}
    err = fails(run(tmp_path, schema, env={P + "TIMEOUT": raw}))
    assert "server.timeout" in err, err
    assert "env" in err, err


def test_duration_empty_default_is_fatal(tmp_path):
    schema = {"d": {"type": "duration", "default": ""}}
    err = fails(run(tmp_path, schema))
    assert "d" in err, err
    assert "default" in err, err


def test_example_duration_parse_failure(tmp_path):
    schema = {"server": {"timeout": {"type": "duration", "default": "1s", "env": P + "T"}}}
    err = fails(run(tmp_path, schema, env={P + "T": "5x"}))
    assert "server.timeout" in err, err
    assert "env" in err, err
    assert "5x" in err, err


# ================================================================ pattern


@pytest.mark.parametrize(
    "pat",
    [
        "^https://.*\\.example\\.com$",
        "a+b*",
        "  spaced  (x|y)  ",
        "[a-z]{2,3}",
        "\\d+\\s*",
    ],
)
def test_pattern_preserved_exactly(tmp_path, pat):
    schema = {"p": {"type": "pattern", "env": P + "PAT"}}
    assert ok(run(tmp_path, schema, env={P + "PAT": pat})) == {"p": pat}


def test_example_pattern_parse_failure(tmp_path):
    schema = {"filter": {"type": "pattern", "default": "[unclosed"}}
    err = fails(run(tmp_path, schema))
    assert "filter" in err, err
    assert "default" in err, err
    assert "[unclosed" in err, err


@pytest.mark.parametrize("pat", ["(abc", "*abc", "[z-a]", "a)"])
def test_pattern_invalid_is_fatal(tmp_path, pat):
    schema = {"g": {"rx": {"type": "pattern", "arg": "rx"}}}
    err = fails(run(tmp_path, schema, [f"--rx={pat}"]))
    assert "g.rx" in err, err
    assert pat in err, err


def test_pattern_invalid_not_rescued_by_higher_source(tmp_path):
    schema = {"rx": {"type": "pattern", "default": "(bad", "arg": "rx"}}
    err = fails(run(tmp_path, schema, ["--rx=good"]))
    assert "rx" in err, err


# ================================================================ map


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("region:us-east,env:prod", {"region": "us-east", "env": "prod"}),
        ("a:1", {"a": "1"}),
        ("url:http://x:8080/p,k:v", {"url": "http://x:8080/p", "k": "v"}),
        ("k:", {"k": ""}),
    ],
)
def test_map_values(tmp_path, raw, expected):
    schema = {"m": {"type": "map", "env": P + "M"}}
    proc = run(tmp_path, schema, env={P + "M": raw})
    data = ok(proc)
    assert data == {"m": expected}
    for v in data["m"].values():
        assert isinstance(v, str)


def test_map_values_are_strings_not_numbers(tmp_path):
    schema = {"m": {"type": "map", "default": "n:1,b:true"}}
    assert ok(run(tmp_path, schema)) == {"m": {"n": "1", "b": "true"}}


def test_empty_map_default(tmp_path):
    schema = {"g": {"m": {"type": "map", "default": ""}}}
    assert ok(run(tmp_path, schema)) == {"g": {"m": {}}}


@pytest.mark.parametrize("raw", ["badentry", "a:1,badentry", "badentry,a:1"])
def test_map_entry_without_colon_is_fatal(tmp_path, raw):
    schema = {"tags": {"type": "map", "env": P + "TAGS"}}
    err = fails(run(tmp_path, schema, env={P + "TAGS": raw}))
    assert "tags" in err, err
    assert "env" in err, err


# ================================================================ list


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("auth,logging,metrics", ["auth", "logging", "metrics"]),
        ("c,a,b", ["c", "a", "b"]),
        ("single", ["single"]),
        ("a,,b", ["a", "b"]),  # checkpoint 23: empty segments dropped
        (" a , b ", ["a", "b"]),  # checkpoint 23: segments trimmed
        ("x,x", ["x", "x"]),
    ],
)
def test_list_values(tmp_path, raw, expected):
    schema = {"l": {"type": "list", "env": P + "L"}}
    assert ok(run(tmp_path, schema, env={P + "L": raw})) == {"l": expected}


def test_list_elements_are_strings(tmp_path):
    schema = {"l": {"type": "list", "default": "1,true,2.5"}}
    assert ok(run(tmp_path, schema)) == {"l": ["1", "true", "2.5"]}


def test_empty_list_default(tmp_path):
    schema = {"l": {"type": "list", "default": ""}}
    assert ok(run(tmp_path, schema)) == {"l": []}


# ================================================================ redacted


def test_redacted_masks_value(tmp_path):
    schema = {"db": {"password": {"type": "redacted", "env": P + "PW"}}}
    proc = run(tmp_path, schema, env={P + "PW": SECRET})
    data = ok(proc)
    masked = data["db"]["password"]
    assert isinstance(masked, str) and masked != ""
    assert SECRET not in proc.stdout
    assert SECRET not in proc.stderr


@pytest.mark.parametrize("raw", ["x", "  spaced secret  ", "1.5", "a:b,c"])
def test_redacted_accepts_any_input(tmp_path, raw):
    schema = {"s": {"type": "redacted", "arg": "s"}}
    proc = run(tmp_path, schema, [f"--s={raw}"])
    data = ok(proc)
    assert isinstance(data["s"], str) and data["s"] != ""
    if len(raw) >= 3:
        assert raw not in proc.stdout


def test_redacted_from_file_and_default(tmp_path):
    f = tmp_path / "secret.txt"
    f.write_text("file-secret-value\n")
    schema = {
        "a": {"type": "redacted", "file": str(f)},
        "b": {"type": "redacted", "default": "default-secret-value"},
    }
    proc = run(tmp_path, schema)
    data = ok(proc)
    assert data["a"] and data["b"]
    assert "file-secret-value" not in proc.stdout
    assert "default-secret-value" not in proc.stdout


def test_redacted_unresolved_still_fatal(tmp_path):
    schema = {"k": {"type": "redacted", "env": P + "UNSET_K"}}
    err = fails(run(tmp_path, schema))
    assert "k" in err


# ================================================================ unknown types still rejected


def test_unrecognized_type_still_fatal(tmp_path):
    schema = {"a": {"type": "set", "default": "x"}}
    err = fails(run(tmp_path, schema))
    assert "a" in err and "set" in err, err


# ================================================================ watch: seed events and config


def test_watch_seed_events_use_string_forms(tmp_path):
    schema = {
        "labels": {"type": "map", "default": "region:us-east,env:prod"},
        "features": {"type": "list", "default": "c,a,b"},
        "timeout": {"type": "duration", "default": "90s"},
        "rx": {"type": "pattern", "default": "^a+$"},
        "n": {"type": "integer", "default": "007"},
        "f": {"type": "float", "default": "0.25"},
        "b": {"type": "boolean", "default": "YES"},
        "p": {"type": "port", "default": "0080"},
        "empty_l": {"type": "list", "default": ""},
        "empty_m": {"type": "map", "default": ""},
    }
    proc = run_watch(tmp_path, schema, flags=["--watch"])
    assert proc.returncode == 0, proc.stderr
    seed, config, runtime = split_output(lines(proc.stdout))
    assert_same_events(seed, [
        ev("labels", "map", "", "env:prod,region:us-east"),
        ev("features", "list", "", "c,a,b"),
        ev("timeout", "duration", "", "1m30s"),
        ev("rx", "pattern", "", "^a+$"),
        ev("n", "integer", "", "7"),
        ev("f", "float", "", "0.25"),
        ev("b", "boolean", "", "true"),
        ev("p", "port", "", "80"),
        ev("empty_l", "list", "", ""),
        ev("empty_m", "map", "", ""),
    ])
    assert config == {
        "labels": {"region": "us-east", "env": "prod"},
        "features": ["c", "a", "b"],
        "timeout": "1m30s",
        "rx": "^a+$",
        "n": 7,
        "f": 0.25,
        "b": True,
        "p": "80",
        "empty_l": [],
        "empty_m": {},
    }
    assert runtime == []


def test_watch_map_event_sorted_by_key(tmp_path):
    schema = {"m": {"type": "map", "default": "zeta:1,alpha:2,mid:3"}}
    proc = run_watch(tmp_path, schema, flags=["--watch"])
    assert proc.returncode == 0, proc.stderr
    seed, config, _ = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [key_of(ev("m", "map", "", "alpha:2,mid:3,zeta:1"))]
    assert config == {"m": {"zeta": "1", "alpha": "2", "mid": "3"}}


def test_example_redacted_seed_event(tmp_path):
    schema = {"db": {"password": {"type": "redacted", "env": P + "PW"}}}
    proc = run_watch(tmp_path, schema, flags=["--watch"], env={P + "PW": SECRET})
    assert proc.returncode == 0, proc.stderr
    seed, config, runtime = split_output(lines(proc.stdout))
    assert len(seed) == 1
    e = seed[0]
    assert e["path"] == "db.password"
    assert e["type"] == "redacted"
    assert e["previous"] == ""
    assert isinstance(e["current"], str) and e["current"] != ""
    assert isinstance(config["db"]["password"], str) and config["db"]["password"] != ""
    assert SECRET not in proc.stdout
    assert SECRET not in proc.stderr


# ================================================================ watch: primary-store runtime events


def test_example_list_runtime_change_event(tmp_path, fake):
    fake.primary["app/features"] = ("auth,logging", 1)
    fake.watch_script[0] = [{"key": "app/features", "value": "auth,logging,metrics", "version": 2}]
    schema = {"features": {"type": "list", "primary-store": "app/features"}}
    proc = run_watch(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails_watch(proc)  # watch script exhausted -> fatal
    seed, config, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [key_of(ev("features", "list", "", "auth,logging"))]
    assert config == {"features": ["auth", "logging"]}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("features", "list", "auth,logging", "auth,logging,metrics")),
    ]


def test_map_runtime_change_event_uses_sorted_form(tmp_path, fake):
    fake.primary["app/labels"] = ("region:us-east,env:prod", 1)
    fake.watch_script[0] = [{"key": "app/labels", "value": "region:eu,env:prod", "version": 2}]
    schema = {"labels": {"type": "map", "primary-store": "app/labels"}}
    proc = run_watch(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails_watch(proc)
    seed, config, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [key_of(ev("labels", "map", "", "env:prod,region:us-east"))]
    assert config == {"labels": {"region": "us-east", "env": "prod"}}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("labels", "map", "env:prod,region:us-east", "env:prod,region:eu")),
    ]


def test_duration_runtime_change_event_normalized(tmp_path, fake):
    fake.primary["app/t"] = ("90s", 1)
    fake.watch_script[0] = [{"key": "app/t", "value": "3661s", "version": 2}]
    schema = {"t": {"type": "duration", "default": "1s", "primary-store": "app/t"}}
    proc = run_watch(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails_watch(proc)
    seed, config, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [key_of(ev("t", "duration", "", "1m30s"))]
    assert config == {"t": "1m30s"}
    assert [key_of(e) for e in runtime] == [key_of(ev("t", "duration", "1m30s", "1h1m1s"))]


def test_duration_runtime_equivalent_value_no_event(tmp_path, fake):
    fake.primary["app/t"] = ("90s", 1)
    fake.watch_script[0] = [{"key": "app/t", "value": "1m30s", "version": 2}]
    fake.watch_script[1] = [{"key": "app/t", "value": "2m", "version": 3}]
    schema = {"t": {"type": "duration", "primary-store": "app/t"}}
    proc = run_watch(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails_watch(proc)
    _, _, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in runtime] == [key_of(ev("t", "duration", "1m30s", "2m"))]


def test_runtime_invalid_new_type_value_skipped(tmp_path, fake):
    fake.primary["app/m"] = ("a:1", 1)
    fake.watch_script[0] = [{"key": "app/m", "value": "badentry", "version": 2}]
    fake.watch_script[1] = [{"key": "app/m", "value": "a:2", "version": 3}]
    schema = {"m": {"type": "map", "primary-store": "app/m"}}
    proc = run_watch(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails_watch(proc)
    _, _, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in runtime] == [key_of(ev("m", "map", "a:1", "a:2"))]


def test_redacted_runtime_events_masked(tmp_path, fake):
    fake.primary["app/pw"] = ("first-secret-aaa", 1)
    fake.watch_script[0] = [{"key": "app/pw", "value": "second-secret-bbb", "version": 2}]
    schema = {"db": {"password": {"type": "redacted", "primary-store": "app/pw"}}}
    proc = run_watch(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails_watch(proc)
    seed, config, runtime = split_output(lines(proc.stdout))
    assert len(seed) == 1 and seed[0]["previous"] == "" and seed[0]["current"] != ""
    for e in runtime:
        assert e["path"] == "db.password" and e["type"] == "redacted"
        assert isinstance(e["previous"], str) and e["previous"] != ""
        assert isinstance(e["current"], str) and e["current"] != ""
    assert "first-secret-aaa" not in proc.stdout
    assert "second-secret-bbb" not in proc.stdout
    assert "first-secret-aaa" not in proc.stderr
    assert "second-secret-bbb" not in proc.stderr


def test_native_types_in_watch_config_with_primary(tmp_path, fake):
    fake.primary["app/n"] = ("12", 1)
    fake.primary["app/b"] = ("0", 1)
    schema = {
        "n": {"type": "integer", "primary-store": "app/n"},
        "b": {"type": "boolean", "primary-store": "app/b"},
    }
    proc = run_watch(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails_watch(proc)
    seed, config, _ = split_output(lines(proc.stdout))
    assert_same_events(seed, [ev("n", "integer", "", "12"), ev("b", "boolean", "", "false")])
    assert config == {"n": 12, "b": False}
