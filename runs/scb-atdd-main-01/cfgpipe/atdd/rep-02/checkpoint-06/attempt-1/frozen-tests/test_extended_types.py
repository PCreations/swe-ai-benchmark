"""Acceptance tests for the extended type system checkpoint.

New built-in types (duration, pattern, map, list, redacted) and type-native
JSON serialization of the resolved configuration.  Change events keep using
string representations.
"""

import json
import re

import pytest

from conftest import assert_failure
from test_watch_secondary import FakeStores, cli, ev, read_seed, watch  # noqa: F401

P = "CFGPIPE_AT_"


@pytest.fixture
def stores():
    s = FakeStores()
    yield s
    s.close()


def ok(res):
    assert res.returncode == 0, f"rc={res.returncode} stderr={res.stderr!r}"
    data = json.loads(res.stdout)
    assert isinstance(data, dict)
    return data


def raw_tokens(res):
    """Decode stdout keeping the literal text of JSON numbers."""
    assert res.returncode == 0, f"rc={res.returncode} stderr={res.stderr!r}"
    return json.loads(res.stdout, parse_float=lambda s: ("FLOAT", s),
                      parse_int=lambda s: ("INT", s))


def one(cli, ptype, default, **extra):
    decl = {"type": ptype, "default": default, **extra}
    return cli({"v": decl})


# ================================================================ spec example 4.1

def test_example_new_types_resolved_output(cli):
    schema = {
        "server": {
            "timeout": {"type": "duration", "default": "90s", "env": P + "SERVER_TIMEOUT"},
            "allowed_origins": {"type": "pattern", "default": "^https://.*\\.example\\.com$"},
        },
        "labels": {"type": "map", "default": "region:us-east,env:prod"},
        "features": {"type": "list", "default": "auth,logging,metrics"},
        "api_key": {"type": "redacted", "env": P + "API_KEY"},
    }
    res = cli(schema, env={P + "SERVER_TIMEOUT": "2h1m30s", P + "API_KEY": "sk-secret-12345"})
    data = ok(res)
    assert set(data) == {"server", "labels", "features", "api_key"}
    assert data["server"] == {
        "timeout": "2h1m30s",
        "allowed_origins": "^https://.*\\.example\\.com$",
    }
    assert data["labels"] == {"region": "us-east", "env": "prod"}
    assert data["features"] == ["auth", "logging", "metrics"]
    assert isinstance(data["api_key"], str) and data["api_key"] != ""
    assert "sk-secret-12345" not in res.stdout
    assert "sk-secret-12345" not in res.stderr


# ================================================================ duration

@pytest.mark.parametrize(
    "raw, expected",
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
        ("3600s", "1h"),
        ("0h0m0s", "0s"),
        ("0m", "0s"),
        ("30s1m", "1m30s"),
        ("1m1m", "2m"),
    ],
)
def test_duration_normalized(cli, raw, expected):
    assert ok(one(cli, "duration", raw)) == {"v": expected}


@pytest.mark.parametrize(
    "raw",
    ["", "5", "5x", "1h-2m", "1h2", "h", "s", "1d", "1.5s", "-5s", "5ms", "abc", "1h 2m", "5S"],
)
def test_duration_invalid_fatal(cli, raw):
    res = cli({"cfg": {"timeout": {"type": "duration", "default": raw}}})
    assert_failure(res)
    assert "cfg.timeout" in res.stderr
    assert "default" in res.stderr


def test_example_duration_env_parse_failure(cli):
    schema = {"server": {"timeout": {"type": "duration", "default": "90s", "env": P + "T"}}}
    res = cli(schema, env={P + "T": "5x"})
    assert_failure(res)
    assert "server.timeout" in res.stderr
    assert "env" in res.stderr


def test_duration_from_arg_and_file(cli, tmp_path):
    f = tmp_path / "d.txt"
    f.write_text("  180s\n")
    schema = {
        "a": {"type": "duration", "default": "1s", "arg": "a"},
        "b": {"type": "duration", "file": str(f)},
    }
    assert ok(cli(schema, args=["--a=7200s"])) == {"a": "2h", "b": "3m"}


def test_duration_from_primary_store(cli, stores):
    stores.primary["svc/t"] = ("90s", 3)
    schema = {"t": {"type": "duration", "default": "1s", "primary-store": "svc/t"}}
    assert ok(cli(schema, flags=["--primary-store", stores.url])) == {"t": "1m30s"}


# ================================================================ pattern

@pytest.mark.parametrize(
    "raw",
    [
        "^https://.*\\.example\\.com$",
        "^a+b*$",
        "(foo|bar)",
        "[0-9]{3}-[0-9]{4}",
        " spaced  pattern ",
        "",
        "abc",
        "\\d+",
    ],
)
def test_pattern_preserved_exactly(cli, raw):
    assert ok(one(cli, "pattern", raw)) == {"v": raw}


@pytest.mark.parametrize("raw", ["[unclosed", "(abc", "*abc", "abc)", "a**"])
def test_pattern_invalid_fatal(cli, raw):
    res = cli({"filter": {"type": "pattern", "default": raw}})
    assert_failure(res)
    assert "filter" in res.stderr
    assert raw in res.stderr


def test_example_pattern_default_parse_failure(cli):
    res = cli({"filter": {"type": "pattern", "default": "[unclosed"}})
    assert_failure(res)
    assert "filter" in res.stderr
    assert "[unclosed" in res.stderr
    assert "default" in res.stderr


def test_pattern_invalid_higher_priority_fails_despite_valid_default(cli):
    schema = {"g": {"re": {"type": "pattern", "default": "ok", "arg": "re"}}}
    res = cli(schema, args=["--re=(bad"])
    assert_failure(res)
    assert "g.re" in res.stderr
    assert "arg" in res.stderr


# ================================================================ map

def test_map_basic(cli):
    data = ok(one(cli, "map", "region:us-east,env:prod"))
    assert data == {"v": {"region": "us-east", "env": "prod"}}


def test_map_splits_on_first_colon(cli):
    data = ok(one(cli, "map", "url:http://x:80/p,k:v"))
    assert data == {"v": {"url": "http://x:80/p", "k": "v"}}


def test_map_empty_input_is_empty_object(cli):
    assert ok(one(cli, "map", "")) == {"v": {}}


def test_map_values_are_strings(cli):
    data = ok(one(cli, "map", "n:1,b:true,e:"))
    assert data == {"v": {"n": "1", "b": "true", "e": ""}}


def test_map_single_pair(cli):
    assert ok(one(cli, "map", "a:b")) == {"v": {"a": "b"}}


@pytest.mark.parametrize("raw", ["badentry", "a:1,b", "x"])
def test_map_missing_colon_fatal(cli, raw):
    res = cli({"tags": {"type": "map", "default": raw}})
    assert_failure(res)
    assert "tags" in res.stderr


def test_example_map_env_parse_failure(cli):
    schema = {"tags": {"type": "map", "default": "a:b", "env": P + "TAGS"}}
    res = cli(schema, env={P + "TAGS": "badentry"})
    assert_failure(res)
    assert "tags" in res.stderr
    assert "env" in res.stderr


def test_map_nested_in_group(cli):
    schema = {"meta": {"labels": {"type": "map", "default": "z:1,a:2"}}}
    assert ok(cli(schema)) == {"meta": {"labels": {"z": "1", "a": "2"}}}


# ================================================================ list

def test_list_basic_preserves_order(cli):
    assert ok(one(cli, "list", "metrics,auth,logging")) == {"v": ["metrics", "auth", "logging"]}


def test_list_empty_input_is_empty_array(cli):
    assert ok(one(cli, "list", "")) == {"v": []}


def test_list_single_element(cli):
    assert ok(one(cli, "list", "only")) == {"v": ["only"]}


def test_list_no_trimming(cli):
    assert ok(one(cli, "list", " a, b ,c ")) == {"v": [" a", " b ", "c "]}


def test_list_keeps_empty_segments_and_duplicates(cli):
    assert ok(one(cli, "list", "a,,a")) == {"v": ["a", "", "a"]}


def test_list_elements_are_strings(cli):
    assert ok(one(cli, "list", "1,true,2.5")) == {"v": ["1", "true", "2.5"]}


def test_list_from_env_overrides_default(cli):
    schema = {"features": {"type": "list", "default": "a", "env": P + "F"}}
    assert ok(cli(schema, env={P + "F": "x,y"})) == {"features": ["x", "y"]}


# ================================================================ redacted

def test_redacted_masks_value(cli):
    res = cli({"db": {"password": {"type": "redacted", "default": "hunter2-very-secret"}}})
    data = ok(res)
    masked = data["db"]["password"]
    assert isinstance(masked, str) and masked != ""
    assert "hunter2-very-secret" not in res.stdout


def test_redacted_empty_input_accepted_and_masked(cli):
    data = ok(cli({"k": {"type": "redacted", "default": ""}}))
    assert isinstance(data["k"], str) and data["k"] != ""


def test_redacted_accepts_any_input(cli):
    secret = "[unclosed,no:colon 5x é"
    res = cli({"k": {"type": "redacted", "arg": "k"}}, args=["--k=" + secret])
    data = ok(res)
    assert isinstance(data["k"], str) and data["k"] != ""
    assert secret not in res.stdout


def test_redacted_from_primary_store_not_revealed(cli, stores):
    stores.primary["db/pw"] = ("s3cr3t-from-store-xyz", 4)
    schema = {"pw": {"type": "redacted", "default": "dflt-pass-abc", "primary-store": "db/pw"}}
    res = cli(schema, flags=["--primary-store", stores.url])
    data = ok(res)
    assert isinstance(data["pw"], str) and data["pw"] != ""
    assert "s3cr3t-from-store-xyz" not in res.stdout
    assert "dflt-pass-abc" not in res.stdout


def test_redacted_not_revealed_in_error_output(cli):
    schema = {
        "pw": {"type": "redacted", "default": "topsecret-value-777"},
        "missing": {"type": "string", "env": P + "UNSET"},
    }
    res = cli(schema)
    assert_failure(res)
    assert "missing" in res.stderr
    assert "topsecret-value-777" not in res.stderr


# ================================================================ JSON shapes of existing types

def test_integer_is_json_number_plain_decimal(cli):
    res = cli({
        "a": {"type": "integer", "default": "007"},
        "b": {"type": "integer", "default": "-42"},
        "c": {"type": "integer", "default": "123456789012345678901234567890"},
    })
    tok = raw_tokens(res)
    assert tok == {
        "a": ("INT", "7"),
        "b": ("INT", "-42"),
        "c": ("INT", "123456789012345678901234567890"),
    }


@pytest.mark.parametrize(
    "raw, text",
    [
        ("1.25", "1.250000"),
        ("0.5", "0.500000"),
        ("-3.75", "-3.750000"),
        ("2", "2.000000"),
        ("0", "0.000000"),
        ("1e20", "100000000000000000000.000000"),
        ("1.5e-3", "0.001500"),
    ],
)
def test_float_is_json_number_six_decimals(cli, raw, text):
    tok = raw_tokens(one(cli, "float", raw))
    assert tok == {"v": ("FLOAT", text)}


def test_boolean_is_json_literal(cli):
    res = cli({
        "t": {"type": "boolean", "default": "yes"},
        "f": {"type": "boolean", "default": "OFF"},
    })
    assert ok(res) == {"t": True, "f": False}


def test_port_is_json_string(cli):
    assert ok(cli({"p": {"type": "port", "default": "0080"}})) == {"p": "80"}


def test_string_is_json_string(cli):
    assert ok(cli({"s": {"type": "string", "default": "42"}})) == {"s": "42"}


def test_mixed_types_in_groups(cli):
    schema = {
        "svc": {
            "port": {"type": "integer", "default": "8080"},
            "ratio": {"type": "float", "default": "0.25"},
            "debug": {"type": "boolean", "default": "true"},
            "listen": {"type": "port", "default": "443"},
            "inner": {
                "timeout": {"type": "duration", "default": "61s"},
                "tags": {"type": "list", "default": "a,b"},
                "labels": {"type": "map", "default": "k:v"},
            },
        }
    }
    assert ok(cli(schema)) == {
        "svc": {
            "port": 8080,
            "ratio": 0.25,
            "debug": True,
            "listen": "443",
            "inner": {"timeout": "1m1s", "tags": ["a", "b"], "labels": {"k": "v"}},
        }
    }


# ================================================================ schema validation

@pytest.mark.parametrize("t", ["duration", "pattern", "map", "list", "redacted"])
def test_new_types_recognized(cli, t):
    res = cli({"g": {"p": {"type": t, "default": ""}, "q": {"type": "string", "default": "x"}}})
    if t in ("duration",):
        assert_failure(res)  # empty duration is a parse failure, not a schema error
        assert "g.p" in res.stderr
    else:
        ok(res)


@pytest.mark.parametrize("t", ["Duration", "regex", "dict", "array", "secret"])
def test_similar_unknown_types_still_rejected(cli, t):
    res = cli({"g": {"p": {"type": t, "default": "x"}}})
    assert_failure(res)
    assert "g.p" in res.stderr


# ================================================================ watch: seed events

def _wait_seed(wp, n):
    events, config = read_seed(wp, n)
    return {e["path"]: e for e in events}, config


def test_watch_seed_events_new_types(watch):
    schema = {
        "timeout": {"type": "duration", "default": "90s"},
        "re": {"type": "pattern", "default": "^a.*\\.b$"},
        "labels": {"type": "map", "default": "region:us-east,env:prod"},
        "features": {"type": "list", "default": "auth,logging,metrics"},
        "db": {"password": {"type": "redacted", "default": "pa55w0rd-seed"}},
        "n": {"type": "integer", "default": "007"},
        "f": {"type": "float", "default": "1.5"},
        "b": {"type": "boolean", "default": "yes"},
    }
    wp = watch(schema, flags=["--watch"])
    rc, out, err = wp.wait_exit()
    assert rc == 0, err
    assert "pa55w0rd-seed" not in out
    lines = [json.loads(l) for l in out.splitlines() if l.strip()]
    assert len(lines) == 9
    got = {e["path"]: e for e in lines[:8]}
    assert got["timeout"] == ev("timeout", "duration", "", "1m30s")
    assert got["re"] == ev("re", "pattern", "", "^a.*\\.b$")
    assert got["labels"] == ev("labels", "map", "", "env:prod,region:us-east")
    assert got["features"] == ev("features", "list", "", "auth,logging,metrics")
    pw = got["db.password"]
    assert pw["type"] == "redacted"
    assert pw["previous"] == ""
    assert isinstance(pw["current"], str) and pw["current"] != ""
    assert got["n"] == ev("n", "integer", "", "7")
    assert got["f"] == ev("f", "float", "", "1.500000")
    assert got["b"] == ev("b", "boolean", "", "true")
    config = lines[8]
    assert config["timeout"] == "1m30s"
    assert config["re"] == "^a.*\\.b$"
    assert config["labels"] == {"region": "us-east", "env": "prod"}
    assert config["features"] == ["auth", "logging", "metrics"]
    assert isinstance(config["db"]["password"], str) and config["db"]["password"] != ""
    assert config["n"] == 7 and config["f"] == 1.5 and config["b"] is True


def test_watch_seed_config_line_float_six_decimals(watch):
    wp = watch({"f": {"type": "float", "default": "2"}}, flags=["--watch"])
    rc, out, err = wp.wait_exit()
    assert rc == 0, err
    lines = [l for l in out.splitlines() if l.strip()]
    assert len(lines) == 2
    cfg = json.loads(lines[1], parse_float=lambda s: ("FLOAT", s))
    assert cfg == {"f": ("FLOAT", "2.000000")}


def test_watch_seed_empty_map_and_list(watch):
    schema = {
        "m": {"type": "map", "default": ""},
        "l": {"type": "list", "default": ""},
    }
    wp = watch(schema, flags=["--watch"])
    rc, out, err = wp.wait_exit()
    assert rc == 0, err
    lines = [json.loads(l) for l in out.splitlines() if l.strip()]
    got = {e["path"]: e for e in lines[:2]}
    assert got["m"] == ev("m", "map", "", "")
    assert got["l"] == ev("l", "list", "", "")
    assert lines[2] == {"m": {}, "l": []}


# ================================================================ watch: runtime events

def test_example_list_change_event(watch, stores):
    stores.primary["app/features"] = ("auth,logging", 1)
    stores.watch_script = {0: (1, [("app/features", "auth,logging,metrics", 2)])}
    schema = {"features": {"type": "list", "default": "x", "primary-store": "app/features"}}
    wp = watch(schema, flags=["--primary-store", stores.url, "--watch"])
    got, config = _wait_seed(wp, 1)
    assert got["features"] == ev("features", "list", "", "auth,logging")
    assert config == {"features": ["auth", "logging"]}
    assert wp.next_json() == ev("features", "list", "auth,logging", "auth,logging,metrics")


def test_map_change_event_uses_sorted_form(watch, stores):
    stores.primary["m"] = ("b:2,a:1", 1)
    stores.watch_script = {
        0: (1, [("m", "a:1,b:2", 2)]),          # same map, different order: no event
        1: (2, [("m", "c:3,a:1", 3)]),
    }
    schema = {"labels": {"type": "map", "default": "", "primary-store": "m"}}
    wp = watch(schema, flags=["--primary-store", stores.url, "--watch"])
    got, config = _wait_seed(wp, 1)
    assert got["labels"] == ev("labels", "map", "", "a:1,b:2")
    assert config == {"labels": {"a": "1", "b": "2"}}
    assert wp.next_json() == ev("labels", "map", "a:1,b:2", "a:1,c:3")


def test_duration_change_event_normalized(watch, stores):
    stores.primary["t"] = ("90s", 1)
    stores.watch_script = {
        0: (1, [("t", "1m30s", 2)]),            # equivalent value: no event
        1: (2, [("t", "7200s", 3)]),
    }
    schema = {"t": {"type": "duration", "default": "1s", "primary-store": "t"}}
    wp = watch(schema, flags=["--primary-store", stores.url, "--watch"])
    got, config = _wait_seed(wp, 1)
    assert got["t"] == ev("t", "duration", "", "1m30s")
    assert config == {"t": "1m30s"}
    assert wp.next_json() == ev("t", "duration", "1m30s", "2h")


def test_runtime_invalid_new_type_value_skipped(watch, stores):
    stores.watch_script = {
        0: (1, [("t", "5x", 2)]),
        1: (2, [("t", "5s", 3)]),
    }
    schema = {"t": {"type": "duration", "default": "1s", "primary-store": "t"}}
    wp = watch(schema, flags=["--primary-store", stores.url, "--watch"])
    _wait_seed(wp, 1)
    assert wp.next_json() == ev("t", "duration", "1s", "5s")
    assert wp.proc.poll() is None


def test_redacted_runtime_events_masked(watch, stores):
    secrets = ["initial-secret-AAA", "rotated-secret-BBB", "default-secret-CCC"]
    stores.primary["db/pw"] = (secrets[0], 1)
    stores.watch_script = {
        0: (1, [("db/pw", secrets[1], 2)]),
        1: (2, [("marker", "done", 3)]),        # sentinel on another parameter
    }
    schema = {
        "db": {"password": {"type": "redacted", "default": secrets[2], "primary-store": "db/pw"}},
        "mark": {"type": "string", "default": "start", "primary-store": "marker"},
    }
    wp = watch(schema, flags=["--primary-store", stores.url, "--watch"])
    got, config = _wait_seed(wp, 2)
    pw = got["db.password"]
    assert pw["type"] == "redacted" and pw["previous"] == ""
    assert isinstance(pw["current"], str) and pw["current"] != ""
    runtime = []
    while True:
        e = wp.next_json()
        runtime.append(e)
        if e.get("path") == "mark":
            break
        assert len(runtime) <= 3, runtime
    assert runtime[-1] == ev("mark", "string", "start", "done")
    for e in runtime[:-1]:
        assert e["path"] == "db.password" and e["type"] == "redacted"
        assert isinstance(e["previous"], str) and e["previous"] != ""
        assert isinstance(e["current"], str) and e["current"] != ""
    everything = json.dumps([got, config, runtime])
    for s in secrets:
        assert s not in everything
    wp.stop()
    assert not any(s in "".join(wp.err) for s in secrets)


def test_secondary_poll_list_change(watch, stores):
    stores.secondary["feat"] = "a"
    stores.poll_script = [{"feat": "a"}, {"feat": "a,b"}]
    schema = {"features": {"type": "list", "default": "", "secondary-store": "feat"}}
    wp = watch(schema, flags=["--secondary-store", stores.url,
                              "--secondary-store-poll-interval", "1s", "--watch"])
    got, config = _wait_seed(wp, 1)
    assert got["features"] == ev("features", "list", "", "a")
    assert config == {"features": ["a"]}
    runtime = []
    while not (runtime and runtime[-1].get("current") == "a,b"):
        runtime.append(wp.next_json())
        assert len(runtime) <= 3, runtime
    if runtime[0]["current"] == "a" and len(runtime) > 1:
        runtime = runtime[1:]
    assert runtime == [ev("features", "list", "a", "a,b")]
