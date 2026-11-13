"""Acceptance tests for the extended type system and type-native JSON output."""

import json

import pytest

from conftest import assert_failure
from test_watch_mode import (MockStores, by_path, ev, run_to_end, split_output,
                             upd)


@pytest.fixture
def stores():
    s = MockStores()
    try:
        yield s
    finally:
        s.close()


def watch_flags(stores):
    return ("--primary-store", stores.url, "--watch")


# ---------------------------------------------------------------- spec examples


def test_example_new_types_resolved_output(run):
    schema = {
        "server": {
            "timeout": {"type": "duration", "default": "90s", "env": "SERVER_TIMEOUT"},
            "allowed_origins": {"type": "pattern", "default": "^https://.*\\.example\\.com$"},
        },
        "labels": {"type": "map", "default": "region:us-east,env:prod"},
        "features": {"type": "list", "default": "auth,logging,metrics"},
        "api_key": {"type": "redacted", "env": "API_KEY"},
    }
    res = run(schema, env={"SERVER_TIMEOUT": "2h1m30s", "API_KEY": "sk-secret-12345"})
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert list(out) == ["server", "labels", "features", "api_key"]
    assert out["server"] == {"timeout": "2h1m30s",
                             "allowed_origins": "^https://.*\\.example\\.com$"}
    assert out["labels"] == {"region": "us-east", "env": "prod"}
    assert out["features"] == ["auth", "logging", "metrics"]
    assert isinstance(out["api_key"], str) and out["api_key"] != ""
    assert "sk-secret-12345" not in res.stdout
    assert "sk-secret-12345" not in res.stderr


@pytest.mark.parametrize(
    "schema,env,path,source,bad",
    [
        ({"server": {"timeout": {"type": "duration", "env": "CFGT_T"}}},
         {"CFGT_T": "5x"}, "server.timeout", "env", "5x"),
        ({"filter": {"type": "pattern", "default": "[unclosed"}},
         {}, "filter", "default", "[unclosed"),
        ({"tags": {"type": "map", "env": "CFGT_TAGS"}},
         {"CFGT_TAGS": "badentry"}, "tags", "env", "badentry"),
    ],
)
def test_example_parse_failures(run, schema, env, path, source, bad):
    res = run(schema, env=env)
    assert_failure(res)
    assert path in res.stderr
    assert source in res.stderr


def test_pattern_error_names_path_and_pattern(run):
    res = run({"filter": {"type": "pattern", "default": "[unclosed"}})
    assert_failure(res)
    assert "filter" in res.stderr
    assert "[unclosed" in res.stderr


# ---------------------------------------------------------------- duration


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
        ("60s", "1m"),
        ("3600s", "1h"),
        ("120m", "2h"),
        ("0h0m0s", "0s"),
        ("0m", "0s"),
        ("1h0m0s", "1h"),
        ("59m60s", "1h"),
    ],
)
def test_duration_normalized(run, raw, expected):
    res = run({"t": {"type": "duration", "env": "CFGT_T"}}, env={"CFGT_T": raw})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"t": expected}


@pytest.mark.parametrize(
    "raw", ["5", "", "5x", "1h-2m", "1h2", "1.5h", "-5s", "h", "s5", "1d", "5ms", "1h 2m"]
)
def test_duration_invalid(run, raw):
    res = run({"sess": {"timeout": {"type": "duration", "arg": "t"}}}, f"--t={raw}")
    assert_failure(res)
    assert "sess.timeout" in res.stderr
    assert "arg" in res.stderr


def test_duration_invalid_does_not_fall_back(run):
    schema = {"t": {"type": "duration", "default": "5s", "env": "CFGT_T"}}
    res = run(schema, env={"CFGT_T": "10"})
    assert_failure(res)
    assert "env" in res.stderr


def test_duration_from_file(run, tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("  150s\n")
    res = run({"t": {"type": "duration", "default": "1s", "file": str(f)}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"t": "2m30s"}


# ---------------------------------------------------------------- pattern


@pytest.mark.parametrize(
    "raw",
    ["^https://.*\\.example\\.com$", "(a|b)+", "[a-z]{2,4}", " spaced ", "a.b", "^\\d+$", "x*"],
)
def test_pattern_preserved_exactly(run, raw):
    res = run({"p": {"type": "pattern", "env": "CFGT_P"}}, env={"CFGT_P": raw})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"p": raw}


@pytest.mark.parametrize("raw", ["[unclosed", "(abc", "*a", "a)", "a**"])
def test_pattern_invalid(run, raw):
    res = run({"rules": {"filter": {"type": "pattern", "arg": "f"}}}, f"--f={raw}")
    assert_failure(res)
    assert "rules.filter" in res.stderr
    assert "arg" in res.stderr
    assert raw in res.stderr


# ---------------------------------------------------------------- map


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("region:us-east,env:prod", {"region": "us-east", "env": "prod"}),
        ("a:1", {"a": "1"}),
        ("url:http://x:80,b:c", {"url": "http://x:80", "b": "c"}),
        ("k:", {"k": ""}),
        ("", {}),
    ],
)
def test_map_valid(run, raw, expected):
    res = run({"m": {"type": "map", "default": raw}})
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert out == {"m": expected}
    assert isinstance(out["m"], dict)
    assert all(isinstance(v, str) for v in out["m"].values())


@pytest.mark.parametrize("raw", ["badentry", "a:1,badentry", "a:1,"])
def test_map_invalid(run, raw):
    res = run({"tags": {"type": "map", "env": "CFGT_TAGS"}}, env={"CFGT_TAGS": raw})
    assert_failure(res)
    assert "tags" in res.stderr
    assert "env" in res.stderr


def test_map_values_that_look_typed_stay_strings(run):
    res = run({"m": {"type": "map", "default": "n:5,b:true,f:1.5"}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"m": {"n": "5", "b": "true", "f": "1.5"}}


# ---------------------------------------------------------------- list


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("auth,logging,metrics", ["auth", "logging", "metrics"]),
        ("c,a,b", ["c", "a", "b"]),
        ("a, b ,c", ["a", " b ", "c"]),
        ("single", ["single"]),
        ("x,,y", ["x", "", "y"]),
        ("", []),
        ("1,2", ["1", "2"]),
    ],
)
def test_list_valid(run, raw, expected):
    res = run({"l": {"type": "list", "default": raw}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"l": expected}


def test_list_from_arg(run):
    schema = {"features": {"type": "list", "default": "a", "arg": "features"}}
    res = run(schema, "--features=z,y:1,x")
    assert res.returncode == 0, res.stderr
    assert res.json() == {"features": ["z", "y:1", "x"]}


# ---------------------------------------------------------------- redacted


@pytest.mark.parametrize("raw", ["sk-secret-12345", "hunter2-PASSWORD", "x y=z,a:b"])
def test_redacted_hides_value(run, raw):
    schema = {"db": {"password": {"type": "redacted", "env": "CFGT_PW"}}}
    res = run(schema, env={"CFGT_PW": raw})
    assert res.returncode == 0, res.stderr
    out = res.json()
    masked = out["db"]["password"]
    assert isinstance(masked, str) and masked != ""
    assert raw not in res.stdout
    assert raw not in res.stderr


def test_redacted_accepts_any_input_from_default(run):
    res = run({"s": {"type": "redacted", "default": "[unclosed:,1e3"}})
    assert res.returncode == 0, res.stderr
    masked = res.json()["s"]
    assert isinstance(masked, str) and masked != ""
    assert "[unclosed:,1e3" not in res.stdout


def test_redacted_follows_precedence(run, tmp_path):
    f = tmp_path / "pw.txt"
    f.write_text("file-secret-value\n")
    schema = {"pw": {"type": "redacted", "default": "default-secret-value", "file": str(f)}}
    res = run(schema)
    assert res.returncode == 0, res.stderr
    assert "file-secret-value" not in res.stdout
    assert "default-secret-value" not in res.stdout
    assert res.json()["pw"] != ""


def test_redacted_unresolved_is_reported(run):
    res = run({"db": {"password": {"type": "redacted", "env": "CFGT_UNSET_PW"}}})
    assert_failure(res)
    assert "db.password" in res.stderr


# ---------------------------------------------------------------- native JSON


def test_native_json_shapes_for_all_types(run):
    schema = {
        "s": {"type": "string", "default": "8080"},
        "i": {"type": "integer", "default": "-0042"},
        "f": {"type": "float", "default": "2.5"},
        "b": {"type": "boolean", "default": "off"},
        "d": {"type": "duration", "default": "90s"},
        "pt": {"type": "pattern", "default": "^a+$"},
        "m": {"type": "map", "default": "b:2,a:1"},
        "l": {"type": "list", "default": "b,a"},
        "r": {"type": "redacted", "default": "topsecretvalue"},
        "p": {"type": "port", "default": "0443"},
    }
    res = run(schema)
    assert res.returncode == 0, res.stderr
    out = res.json()
    assert list(out) == list(schema)
    assert out["s"] == "8080"
    assert out["i"] == -42 and isinstance(out["i"], int)
    assert out["f"] == 2.5 and isinstance(out["f"], float)
    assert out["b"] is False
    assert out["d"] == "1m30s"
    assert out["pt"] == "^a+$"
    assert out["m"] == {"a": "1", "b": "2"}
    assert out["l"] == ["b", "a"]
    assert isinstance(out["r"], str) and out["r"] != ""
    assert "topsecretvalue" not in res.stdout
    assert out["p"] == "443"
    assert "2.500000" in res.stdout


@pytest.mark.parametrize(
    "raw,text",
    [
        ("1e3", "1000.000000"),
        ("0.1", "0.100000"),
        ("12345678901234567890.5", "12345678901234567890.500000"),
        ("1.2345678", "1.234568"),
    ],
)
def test_float_json_number_six_digits_no_exponent(run, raw, text):
    res = run({"f": {"type": "float", "default": raw}})
    assert res.returncode == 0, res.stderr
    value = res.json()["f"]
    assert isinstance(value, float)
    assert text in res.stdout
    assert "e" not in res.stdout.replace('"f"', "").lower()


def test_integer_json_number_plain_decimal(run):
    res = run({"n": {"type": "integer", "default": "-12345678901234567890123"}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"n": -12345678901234567890123}
    assert "-12345678901234567890123" in res.stdout
    assert "e" not in res.stdout.replace('"n"', "").lower()


def test_boolean_json_literals(run):
    res = run({"a": {"type": "boolean", "default": "yes"}, "b": {"type": "boolean", "default": "0"}})
    assert res.returncode == 0, res.stderr
    assert res.json() == {"a": True, "b": False}
    assert "true" in res.stdout and "false" in res.stdout
    assert '"true"' not in res.stdout and '"false"' not in res.stdout


def test_unknown_type_still_rejected(run):
    res = run({"g": {"x": {"type": "secret", "default": "v"}}})
    assert_failure(res)
    assert "g.x" in res.stderr


# ---------------------------------------------------------------- watch mode


def test_watch_seed_events_use_string_forms(tmp_path):
    schema = {
        "d": {"type": "duration", "default": "3661s"},
        "pt": {"type": "pattern", "default": "^x\\.y$"},
        "m": {"type": "map", "default": "region:us-east,env:prod"},
        "l": {"type": "list", "default": "c,a,b"},
        "em": {"type": "map", "default": ""},
        "el": {"type": "list", "default": ""},
        "i": {"type": "integer", "default": "7"},
        "f": {"type": "float", "default": "1.5"},
        "b": {"type": "boolean", "default": "on"},
    }
    rc, lines, err = run_to_end(tmp_path, schema, ("--watch",))
    assert rc == 0, err
    seed, config, runtime = split_output(lines)
    assert by_path(seed) == by_path([
        ev("d", "duration", "", "1h1m1s"),
        ev("pt", "pattern", "", "^x\\.y$"),
        ev("m", "map", "", "env:prod,region:us-east"),
        ev("l", "list", "", "c,a,b"),
        ev("em", "map", "", ""),
        ev("el", "list", "", ""),
        ev("i", "integer", "", "7"),
        ev("f", "float", "", "1.500000"),
        ev("b", "boolean", "", "true"),
    ])
    assert config == {
        "d": "1h1m1s",
        "pt": "^x\\.y$",
        "m": {"region": "us-east", "env": "prod"},
        "l": ["c", "a", "b"],
        "em": {},
        "el": [],
        "i": 7,
        "f": 1.5,
        "b": True,
    }
    assert runtime == []


def test_watch_redacted_seed_event(tmp_path):
    schema = {"db": {"password": {"type": "redacted", "default": "pa55w0rd-secret"}}}
    rc, lines, err = run_to_end(tmp_path, schema, ("--watch",))
    assert rc == 0, err
    seed, config, runtime = split_output(lines)
    assert len(seed) == 1
    e = seed[0]
    assert e["path"] == "db.password" and e["type"] == "redacted"
    assert e["previous"] == ""
    assert isinstance(e["current"], str) and e["current"] != ""
    assert isinstance(config["db"]["password"], str) and config["db"]["password"] != ""
    assert "pa55w0rd-secret" not in json.dumps(lines)
    assert "pa55w0rd-secret" not in err


def test_watch_redacted_runtime_events_are_masked(tmp_path, stores):
    stores.primary_entries["db/pw"] = ("first-secret-aaa", 1)
    stores.primary_watch_script = [
        {"cursor": 1, "events": [upd("db/pw", "second-secret-bbb", 2)]},
        {"cursor": 2, "events": [upd("db/pw", "third-secret-ccc", 3)]},
    ]
    schema = {"db": {"password": {"type": "redacted", "primary-store": "db/pw"}}}
    rc, lines, err = run_to_end(tmp_path, schema, watch_flags(stores))
    seed, config, runtime = split_output(lines)
    assert seed[0]["previous"] == ""
    assert seed[0]["current"] != ""
    for e in runtime:
        assert e["path"] == "db.password" and e["type"] == "redacted"
        assert isinstance(e["previous"], str) and e["previous"] != ""
        assert isinstance(e["current"], str) and e["current"] != ""
    dumped = json.dumps(lines)
    for secret in ("first-secret-aaa", "second-secret-bbb", "third-secret-ccc"):
        assert secret not in dumped
        assert secret not in err


def test_example_list_change_event(tmp_path, stores):
    stores.primary_entries["app/features"] = ("auth,logging", 1)
    stores.primary_watch_script = [
        {"cursor": 1, "events": [upd("app/features", "auth,logging,metrics", 2)]},
    ]
    schema = {"features": {"type": "list", "primary-store": "app/features"}}
    rc, lines, err = run_to_end(tmp_path, schema, watch_flags(stores))
    seed, config, runtime = split_output(lines)
    assert seed == [ev("features", "list", "", "auth,logging")]
    assert config == {"features": ["auth", "logging"]}
    assert runtime == [ev("features", "list", "auth,logging", "auth,logging,metrics")]


def test_map_change_events_use_sorted_form(tmp_path, stores):
    stores.primary_entries["app/labels"] = ("region:us-east,env:prod", 1)
    stores.primary_watch_script = [
        # Same map in a different order: same representation, no event.
        {"cursor": 1, "events": [upd("app/labels", "env:prod,region:us-east", 2)]},
        {"cursor": 2, "events": [upd("app/labels", "zone:a,env:prod,region:us-east", 3)]},
    ]
    schema = {"labels": {"type": "map", "primary-store": "app/labels"}}
    rc, lines, err = run_to_end(tmp_path, schema, watch_flags(stores))
    seed, config, runtime = split_output(lines)
    assert seed == [ev("labels", "map", "", "env:prod,region:us-east")]
    assert config == {"labels": {"region": "us-east", "env": "prod"}}
    assert runtime == [ev("labels", "map", "env:prod,region:us-east",
                          "env:prod,region:us-east,zone:a")]


def test_duration_change_events_use_normalized_form(tmp_path, stores):
    stores.primary_entries["app/t"] = ("90s", 1)
    stores.primary_watch_script = [
        {"cursor": 1, "events": [upd("app/t", "1m30s", 2)]},
        {"cursor": 2, "events": [upd("app/t", "bogus", 3)]},
        {"cursor": 3, "events": [upd("app/t", "7200s", 4)]},
    ]
    schema = {"t": {"type": "duration", "primary-store": "app/t"}}
    rc, lines, err = run_to_end(tmp_path, schema, watch_flags(stores))
    seed, config, runtime = split_output(lines)
    assert seed == [ev("t", "duration", "", "1m30s")]
    assert config == {"t": "1m30s"}
    assert runtime == [ev("t", "duration", "1m30s", "2h")]


def test_pattern_change_event_preserves_original(tmp_path, stores):
    stores.primary_entries["app/p"] = ("^a+$", 1)
    stores.primary_watch_script = [
        {"cursor": 1, "events": [upd("app/p", "[broken", 2)]},
        {"cursor": 2, "events": [upd("app/p", "(x|y)\\d*", 3)]},
    ]
    schema = {"p": {"type": "pattern", "primary-store": "app/p"}}
    rc, lines, err = run_to_end(tmp_path, schema, watch_flags(stores))
    seed, config, runtime = split_output(lines)
    assert seed == [ev("p", "pattern", "", "^a+$")]
    assert runtime == [ev("p", "pattern", "^a+$", "(x|y)\\d*")]
