"""Checkpoint 5: extended type system (duration, pattern, map, list, redacted)
and type-native JSON serialization of the resolved configuration."""

import json
import re

import pytest

from test_watch_mode import (  # noqa: F401  (fixtures re-exported for pytest)
    POLL,
    _sorted,
    _strip_baseline,
    cfg,
    ev,
    split_output,
    stores,
    watch_until,
)


def assert_failure(r):
    assert r.returncode != 0
    assert r.stdout.strip() == ""
    assert r.stderr.strip() != ""


# ====================================================================== example 4.1

EXAMPLE_41_SCHEMA = {
    "server": {
        "timeout": {"type": "duration", "default": "90s", "env": "CFGT_SERVER_TIMEOUT"},
        "allowed_origins": {"type": "pattern", "default": "^https://.*\\.example\\.com$"},
    },
    "labels": {"type": "map", "default": "region:us-east,env:prod"},
    "features": {"type": "list", "default": "auth,logging,metrics"},
    "api_key": {"type": "redacted", "env": "CFGT_API_KEY"},
}


def test_example_41_new_types_in_resolved_output(run):
    r = run(EXAMPLE_41_SCHEMA, env={"CFGT_SERVER_TIMEOUT": "2h1m30s",
                                    "CFGT_API_KEY": "sk-secret-12345"})
    assert r.returncode == 0, r.stderr
    out = r.json()
    assert out["server"] == {"timeout": "2h1m30s",
                             "allowed_origins": "^https://.*\\.example\\.com$"}
    assert out["labels"] == {"region": "us-east", "env": "prod"}
    assert out["features"] == ["auth", "logging", "metrics"]
    assert isinstance(out["api_key"], str) and out["api_key"] != ""
    assert "sk-secret-12345" not in out["api_key"]
    assert "sk-secret-12345" not in r.stdout
    assert "sk-secret-12345" not in r.stderr
    assert set(out) == {"server", "labels", "features", "api_key"}


# ====================================================================== duration

@pytest.mark.parametrize("raw,expected", [
    ("5s", "5s"), ("90s", "1m30s"), ("1h90m", "2h30m"), ("3661s", "1h1m1s"),
    ("0s", "0s"), ("2h0m30s", "2h30s"), ("2h", "2h"), ("1m30s", "1m30s"),
    ("2h1m30s", "2h1m30s"), ("60s", "1m"), ("3600s", "1h"), ("120m", "2h"),
    ("0h0m0s", "0s"), ("0m", "0s"), ("1h0m0s", "1h"), ("59m60s", "1h"),
    ("100h", "100h"),
])
def test_duration_normalized_in_resolved_output(run, raw, expected):
    r = run({"t": {"type": "duration", "env": "CFGT_T"}}, env={"CFGT_T": raw})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"t": expected}


@pytest.mark.parametrize("raw", ["5x", "5", "1h-2m", "1h2", "h", "s5", "-5s",
                                 "1.5s", "5ms", "1d", "abc", "5 s"])
def test_duration_invalid_is_fatal(run, raw):
    schema = {"server": {"timeout": {"type": "duration", "default": "1s",
                                     "env": "CFGT_TIMEOUT"}}}
    r = run(schema, env={"CFGT_TIMEOUT": raw})
    assert_failure(r)
    assert "server.timeout" in r.stderr
    assert "env" in r.stderr


def test_duration_empty_string_is_fatal(run):
    r = run({"t": {"type": "duration", "default": ""}})
    assert_failure(r)
    assert "t" in r.stderr
    assert "default" in r.stderr


def test_duration_example_45_env_rejects_5x(run):
    schema = {"server": {"timeout": {"type": "duration", "env": "CFGT_SERVER_TIMEOUT"}}}
    r = run(schema, env={"CFGT_SERVER_TIMEOUT": "5x"})
    assert_failure(r)
    assert "server.timeout" in r.stderr
    assert "env" in r.stderr


def test_duration_invalid_default_not_rescued_by_arg(run):
    r = run({"t": {"type": "duration", "default": "10", "arg": "t"}}, "--t=5s")
    assert_failure(r)
    assert "default" in r.stderr


def test_duration_priority_arg_wins(run):
    r = run({"t": {"type": "duration", "default": "1s", "arg": "t"}}, "--t=7200s")
    assert r.returncode == 0, r.stderr
    assert r.json() == {"t": "2h"}


# ====================================================================== pattern

@pytest.mark.parametrize("pat", [
    "^https://.*\\.example\\.com$", "\\d+\\s*$", "a|b", "(?i)abc", "[a-z]{2,3}",
    "  spaced  ", "x", "^$",
])
def test_pattern_preserved_exactly(run, pat):
    r = run({"p": {"type": "pattern", "env": "CFGT_P"}}, env={"CFGT_P": pat})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": pat}


def test_pattern_example_45_invalid_default(run):
    r = run({"filter": {"type": "pattern", "default": "[unclosed"}})
    assert_failure(r)
    assert "filter" in r.stderr
    assert "default" in r.stderr
    assert "[unclosed" in r.stderr


@pytest.mark.parametrize("pat", ["(abc", "*abc", "[z-a]", "a)"])
def test_pattern_invalid_syntax_is_fatal(run, pat):
    schema = {"g": {"re": {"type": "pattern", "default": "ok", "env": "CFGT_RE"}}}
    r = run(schema, env={"CFGT_RE": pat})
    assert_failure(r)
    assert "g.re" in r.stderr
    assert "env" in r.stderr
    assert pat in r.stderr


# ====================================================================== map

def test_map_basic(run):
    r = run({"labels": {"type": "map", "default": "region:us-east,env:prod"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"labels": {"region": "us-east", "env": "prod"}}


def test_map_splits_on_first_colon(run):
    r = run({"m": {"type": "map", "env": "CFGT_M"}},
            env={"CFGT_M": "url:http://host:8080/x,k:a:b:c"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"m": {"url": "http://host:8080/x", "k": "a:b:c"}}


def test_map_empty_input_is_empty_object(run):
    r = run({"g": {"m": {"type": "map", "default": ""}}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"g": {"m": {}}}


def test_map_empty_value_allowed(run):
    r = run({"m": {"type": "map", "default": "k:,j:v"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"m": {"k": "", "j": "v"}}


def test_map_values_are_strings(run):
    r = run({"m": {"type": "map", "default": "a:1,b:true,c:1.5"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"m": {"a": "1", "b": "true", "c": "1.5"}}


def test_map_example_45_env_rejects_badentry(run):
    r = run({"tags": {"type": "map", "env": "CFGT_TAGS"}}, env={"CFGT_TAGS": "badentry"})
    assert_failure(r)
    assert "tags" in r.stderr
    assert "env" in r.stderr


@pytest.mark.parametrize("raw", ["a:1,bad", "bad,a:1", "a:1,,b:2"])
def test_map_segment_without_colon_is_fatal(run, raw):
    r = run({"tags": {"type": "map", "default": "x:y", "arg": "tags"}}, f"--tags={raw}")
    assert_failure(r)
    assert "tags" in r.stderr
    assert "arg" in r.stderr


# ====================================================================== list

def test_list_basic(run):
    r = run({"features": {"type": "list", "default": "auth,logging,metrics"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"features": ["auth", "logging", "metrics"]}


def test_list_preserves_order_and_duplicates(run):
    r = run({"l": {"type": "list", "env": "CFGT_L"}}, env={"CFGT_L": "z,a,m,a"})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"l": ["z", "a", "m", "a"]}


def test_list_no_trimming(run):
    r = run({"l": {"type": "list", "default": " a , b ,c"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"l": [" a ", " b ", "c"]}


def test_list_empty_segments_kept(run):
    r = run({"l": {"type": "list", "default": "a,,b"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"l": ["a", "", "b"]}


def test_list_single_element(run):
    r = run({"l": {"type": "list", "default": "only"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"l": ["only"]}


def test_list_empty_input_is_empty_array(run):
    r = run({"g": {"l": {"type": "list", "default": ""}}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"g": {"l": []}}


def test_list_elements_are_strings(run):
    r = run({"l": {"type": "list", "default": "1,true,2.5"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"l": ["1", "true", "2.5"]}


# ====================================================================== redacted

def test_redacted_masks_value(run, tmp_path):
    f = tmp_path / "pw.txt"
    f.write_text("hunter2-TOPSECRET\n")
    r = run({"db": {"password": {"type": "redacted", "default": "d", "file": str(f)}}})
    assert r.returncode == 0, r.stderr
    out = r.json()
    masked = out["db"]["password"]
    assert isinstance(masked, str) and masked != ""
    assert "hunter2-TOPSECRET" not in r.stdout
    assert "hunter2-TOPSECRET" not in r.stderr


def test_redacted_accepts_any_input_including_empty(run):
    r = run({"s": {"type": "redacted", "default": ""}})
    assert r.returncode == 0, r.stderr
    out = r.json()
    assert isinstance(out["s"], str) and out["s"] != ""


def test_redacted_accepts_arbitrary_text(run):
    secret = "p@ss:w,ord [unclosed 5x"
    r = run({"s": {"type": "redacted", "arg": "s"}}, f"--s={secret}")
    assert r.returncode == 0, r.stderr
    assert isinstance(r.json()["s"], str) and r.json()["s"] != ""
    assert secret not in r.stdout


def test_redacted_unresolved_still_reported(run):
    r = run({"api_key": {"type": "redacted", "env": "CFGT_API_KEY"}})
    assert_failure(r)
    assert "api_key" in r.stderr


# ====================================================================== native scalars

def test_integer_is_plain_json_number(run):
    r = run({"i": {"type": "integer", "default": "1000000000000000000000"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"i": 1000000000000000000000}
    assert re.search(r'"i"\s*:\s*1000000000000000000000(?![0-9.eE])', r.stdout), r.stdout


@pytest.mark.parametrize("raw,text", [
    ("1.5", "1.500000"), ("3", "3.000000"), ("-2.25", "-2.250000"),
    ("0.1234567", "0.123457"), ("100000000000000000000", "100000000000000000000.000000"),
    ("0.0000001", "0.000000"),
])
def test_float_json_number_six_decimals(run, raw, text):
    r = run({"f": {"type": "float", "env": "CFGT_F"}}, env={"CFGT_F": raw})
    assert r.returncode == 0, r.stderr
    assert isinstance(r.json()["f"], float)
    assert re.search(r'"f"\s*:\s*' + re.escape(text) + r'(?![0-9eE])', r.stdout), r.stdout
    assert "e" not in r.stdout.lower().replace('"f"', "")


@pytest.mark.parametrize("raw,lit", [("yes", "true"), ("off", "false")])
def test_boolean_json_literal(run, raw, lit):
    r = run({"b": {"type": "boolean", "default": raw}})
    assert r.returncode == 0, r.stderr
    assert re.search(r'"b"\s*:\s*' + lit + r'\b', r.stdout), r.stdout


def test_port_stays_json_string(run):
    r = run({"p": {"type": "port", "default": "0080"}})
    assert r.returncode == 0, r.stderr
    assert r.json() == {"p": "80"}


def test_all_types_mixed_in_groups(run):
    schema = {
        "svc": {
            "name": {"type": "string", "default": "api"},
            "workers": {"type": "integer", "default": "+4"},
            "ratio": {"type": "float", "default": "0.25"},
            "debug": {"type": "boolean", "default": "no"},
            "port": {"type": "port", "default": "443"},
            "timeout": {"type": "duration", "default": "150s"},
            "match": {"type": "pattern", "default": "^a+$"},
            "labels": {"type": "map", "default": "b:2,a:1"},
            "tags": {"type": "list", "default": "x,y"},
        }
    }
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"svc": {
        "name": "api", "workers": 4, "ratio": 0.25, "debug": False, "port": "443",
        "timeout": "2m30s", "match": "^a+$", "labels": {"a": "1", "b": "2"},
        "tags": ["x", "y"],
    }}


def test_unrecognized_type_still_rejected(run):
    r = run({"x": {"type": "set", "default": "a"}})
    assert_failure(r)
    assert "set" in r.stderr


# ====================================================================== watch: seed events

def test_watch_seed_events_use_string_representations(cfg):
    schema = {
        "timeout": {"type": "duration", "default": "90s"},
        "re": {"type": "pattern", "default": "^https://.*\\.example\\.com$"},
        "labels": {"type": "map", "default": "region:us-east,env:prod"},
        "features": {"type": "list", "default": "auth,logging"},
        "empty_map": {"type": "map", "default": ""},
        "empty_list": {"type": "list", "default": ""},
        "i": {"type": "integer", "default": "-007"},
        "f": {"type": "float", "default": "2"},
        "b": {"type": "boolean", "default": "on"},
    }
    r = cfg(schema, flags=["--watch"])
    assert r.returncode == 0, r.stderr
    seed, config, runtime = split_output(r.lines)
    assert _sorted(seed) == _sorted([
        ev("timeout", "duration", "", "1m30s"),
        ev("re", "pattern", "", "^https://.*\\.example\\.com$"),
        ev("labels", "map", "", "env:prod,region:us-east"),
        ev("features", "list", "", "auth,logging"),
        ev("empty_map", "map", "", ""),
        ev("empty_list", "list", "", ""),
        ev("i", "integer", "", "-7"),
        ev("f", "float", "", "2.000000"),
        ev("b", "boolean", "", "true"),
    ])
    assert config == {
        "timeout": "1m30s", "re": "^https://.*\\.example\\.com$",
        "labels": {"region": "us-east", "env": "prod"},
        "features": ["auth", "logging"], "empty_map": {}, "empty_list": [],
        "i": -7, "f": 2.0, "b": True,
    }
    assert runtime == []


def test_watch_seed_redacted_event(cfg):
    secret = "db-pass-XYZZY-987"
    schema = {"db": {"password": {"type": "redacted", "env": "CFGT_DB_PASSWORD"}}}
    r = cfg(schema, flags=["--watch"], env={"CFGT_DB_PASSWORD": secret})
    assert r.returncode == 0, r.stderr
    seed, config, runtime = split_output(r.lines)
    assert len(seed) == 1
    e = seed[0]
    assert e["path"] == "db.password"
    assert e["type"] == "redacted"
    assert e["previous"] == ""
    assert isinstance(e["current"], str) and e["current"] != ""
    assert isinstance(config["db"]["password"], str) and config["db"]["password"] != ""
    assert secret not in r.stdout
    assert secret not in r.stderr
    assert runtime == []


# ====================================================================== watch: runtime events

def test_watch_list_runtime_event_example_44(stores, watch_until):
    schema = {"features": {"type": "list", "default": "x", "secondary-store": "features"}}
    stores.secondary["features"] = "auth,logging"
    stores.batch_script = [
        {"features": ("ok", "auth,logging")},
        {"features": ("ok", "auth,logging,metrics")},
        {"features": ("ok", "auth,logging,metrics")},
    ]
    r = watch_until(schema, ["--secondary-store", stores.url,
                             "--secondary-store-poll-interval", POLL, "--watch"],
                    lambda: stores.batch_count() >= 4)
    assert r.reached, (r.stdout, r.stderr)
    seed, config, runtime = split_output(r.lines)
    assert seed == [ev("features", "list", "", "auth,logging")]
    assert config == {"features": ["auth", "logging"]}
    assert _strip_baseline(runtime, {"features": "auth,logging"}) == [
        ev("features", "list", "auth,logging", "auth,logging,metrics"),
    ]


def test_watch_map_runtime_events_use_sorted_representation(stores, watch_until):
    schema = {"labels": {"type": "map", "default": "a:b", "secondary-store": "labels"}}
    stores.secondary["labels"] = "region:us-east,env:prod"
    stores.batch_script = [
        {"labels": ("ok", "region:us-east,env:prod")},
        {"labels": ("ok", "env:prod,region:us-east")},   # same representation
        {"labels": ("ok", "region:eu-west,env:prod")},
        {"labels": ("ok", "region:eu-west,env:prod")},
    ]
    r = watch_until(schema, ["--secondary-store", stores.url,
                             "--secondary-store-poll-interval", POLL, "--watch"],
                    lambda: stores.batch_count() >= 5)
    assert r.reached, (r.stdout, r.stderr)
    seed, config, runtime = split_output(r.lines)
    assert seed == [ev("labels", "map", "", "env:prod,region:us-east")]
    assert config == {"labels": {"region": "us-east", "env": "prod"}}
    assert _strip_baseline(runtime, {"labels": "env:prod,region:us-east"}) == [
        ev("labels", "map", "env:prod,region:us-east", "env:prod,region:eu-west"),
    ]


def test_watch_duration_runtime_events_use_normalized_form(stores, watch_until):
    schema = {"t": {"type": "duration", "default": "1s", "secondary-store": "t"}}
    stores.secondary["t"] = "90s"
    stores.batch_script = [
        {"t": ("ok", "90s")},
        {"t": ("ok", "1m30s")},      # same normalized form: no event
        {"t": ("ok", "120s")},
        {"t": ("ok", "2m")},
    ]
    r = watch_until(schema, ["--secondary-store", stores.url,
                             "--secondary-store-poll-interval", POLL, "--watch"],
                    lambda: stores.batch_count() >= 5)
    assert r.reached, (r.stdout, r.stderr)
    seed, config, runtime = split_output(r.lines)
    assert seed == [ev("t", "duration", "", "1m30s")]
    assert config == {"t": "1m30s"}
    assert _strip_baseline(runtime, {"t": "1m30s"}) == [
        ev("t", "duration", "1m30s", "2m"),
    ]


def test_watch_redacted_runtime_event_is_masked(stores, watch_until):
    old, new = "old-SECRET-aaa111", "new-SECRET-bbb222"
    schema = {"db": {"password": {"type": "redacted", "secondary-store": "db_pw"}}}
    stores.secondary["db_pw"] = old
    stores.batch_script = [
        {"db_pw": ("ok", old)},
        {"db_pw": ("ok", new)},
        {"db_pw": ("ok", new)},
    ]
    r = watch_until(schema, ["--secondary-store", stores.url,
                             "--secondary-store-poll-interval", POLL, "--watch"],
                    lambda: stores.batch_count() >= 4)
    assert r.reached, (r.stdout, r.stderr)
    for secret in (old, new):
        assert secret not in r.stdout
        assert secret not in r.stderr
    seed, config, runtime = split_output(r.lines)
    assert len(seed) == 1
    assert seed[0]["previous"] == "" and seed[0]["current"] != ""
    for e in runtime:
        assert e["path"] == "db.password"
        assert e["type"] == "redacted"
        assert isinstance(e["current"], str) and e["current"] != ""
        if e["previous"] == "":
            continue  # optional baseline event
        assert isinstance(e["previous"], str) and e["previous"] != ""
