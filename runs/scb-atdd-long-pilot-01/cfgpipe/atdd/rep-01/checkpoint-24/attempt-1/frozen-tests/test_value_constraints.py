"""Acceptance tests for cfgpipe checkpoint 8: value constraints
(`choices`, `min`, `max`).

Driven only through `python cfgpipe.py`.
"""
import json

import pytest

from test_watch_secondary import (  # noqa: F401  (fixtures re-exported)
    Watcher,
    _drop_baselines,
    ev,
    fake,
    fails,
    fails_clean,
    key_of,
    lines,
    ok_json,
    primary,
    run,
    secondary,
    split_output,
    watchers,
)

P = "CFGPIPE_AT8_"


def run_env(tmp_path, schema, env=None, args=(), flags=()):
    env = {(P + k if not k.startswith(P) else k): v for k, v in (env or {}).items()}
    return run(tmp_path, schema, flags=flags, args=args, env=env)


# ================================================================ spec examples


EX_SCHEMA = {
    "log": {"level": {"type": "string", "default": "info", "env": P + "LOG_LEVEL",
                      "choices": ["debug", "info", "warn"]}},
    "workers": {"type": "integer", "default": "4", "env": P + "WORKERS",
                "min": "1", "max": "64"},
}


def test_example_valid_values(tmp_path):
    data = ok_json(run_env(tmp_path, EX_SCHEMA, {"WORKERS": "064"}))
    assert data == {"log": {"level": "info"}, "workers": 64}


def test_example_defaults_satisfy_constraints(tmp_path):
    data = ok_json(run_env(tmp_path, EX_SCHEMA, {"LOG_LEVEL": "warn"}))
    assert data == {"log": {"level": "warn"}, "workers": 4}


def test_example_choices_violation(tmp_path):
    err = fails_clean(run_env(tmp_path, EX_SCHEMA, {"LOG_LEVEL": "verbose"}))
    for part in ("log.level", "env", "choices", "verbose"):
        assert part in err, (part, err)


def test_example_max_violation(tmp_path):
    err = fails_clean(run_env(tmp_path, EX_SCHEMA, {"WORKERS": "65"}))
    for part in ("workers", "env", "max", "65"):
        assert part in err, (part, err)


def test_example_min_violation(tmp_path):
    err = fails_clean(run_env(tmp_path, EX_SCHEMA, {"WORKERS": "0"}))
    for part in ("workers", "env", "min"):
        assert part in err, (part, err)


@pytest.mark.parametrize("schema, extra", [
    ({"p": {"type": "integer", "default": "1", "choices": ["1", "two"]}}, "two"),
    ({"p": {"type": "string", "default": "b", "min": "a"}}, None),
    ({"p": {"type": "port", "default": "8500", "min": "9000", "max": "8000"}}, None),
    ({"p": {"type": "redacted", "default": "x", "choices": ["x"]}}, None),
    ({"p": {"type": "integer", "default": "1", "min": 1}}, None),
])
def test_example_schema_errors(tmp_path, schema, extra):
    err = fails_clean(run_env(tmp_path, schema))
    assert "p" in err
    if extra is not None:
        assert extra in err, err


# ================================================================ choices matching


@pytest.mark.parametrize("ptype, choices, raw, expected", [
    ("string", ["a", "b"], "b", "b"),
    ("integer", ["8", "16"], "08", 8),
    ("integer", ["+8", "16"], "8", 8),
    ("float", ["1.5", "2"], "1.50", 1.5),
    ("float", ["1.5", "2"], "2.0", 2.0),
    ("boolean", ["true"], "yes", True),
    ("port", ["80", "443"], "0443", "443"),
    ("duration", ["1m30s", "5m"], "90s", "1m30s"),
    ("duration", ["90s"], "1m30s", "1m30s"),
    ("list", ["a", "b", "c"], "b,a", ["b", "a"]),  # checkpoint 23: element-wise
    ("map", ["x:1,y:2"], "y:2,x:1", {"x": "1", "y": "2"}),
    ("pattern", ["^a+$", "b"], "b", "b"),
])
def test_choices_match_by_representation(tmp_path, ptype, choices, raw, expected):
    schema = {"v": {"type": ptype, "env": P + "V", "choices": choices}}
    data = ok_json(run_env(tmp_path, schema, {"V": raw}))
    assert data == {"v": expected}


@pytest.mark.parametrize("ptype, choices, raw", [
    ("string", ["a", "b"], "A"),
    ("string", ["a", "b"], "c"),
    ("integer", ["8", "16"], "9"),
    ("float", ["1.5"], "1.25"),
    ("boolean", ["true"], "off"),
    ("port", ["80", "443"], "8080"),
    ("duration", ["1m30s"], "91s"),
    ("list", ["a,b", "c"], "b,a"),
    ("list", ["a,b", "c"], "a"),
    ("map", ["x:1,y:2"], "x:1"),
    ("map", ["x:1,y:2"], "x:1,y:3"),
])
def test_choices_violation_rejected(tmp_path, ptype, choices, raw):
    schema = {"grp": {"v": {"type": ptype, "env": P + "V", "choices": choices}}}
    err = fails_clean(run_env(tmp_path, schema, {"V": raw}))
    for part in ("grp.v", "env", "choices"):
        assert part in err, (part, err)


def test_choices_error_reports_value_representation(tmp_path):
    schema = {"d": {"type": "duration", "env": P + "D", "choices": ["1m", "2m"]}}
    err = fails_clean(run_env(tmp_path, schema, {"D": "100s"}))
    for part in ("d", "env", "choices", "1m40s"):
        assert part in err, (part, err)


# ================================================================ min / max


@pytest.mark.parametrize("ptype, bounds, raw, expected", [
    ("integer", {"min": "-5", "max": "5"}, "-5", -5),
    ("integer", {"min": "-5", "max": "5"}, "5", 5),
    ("integer", {"min": "10"}, "100", 100),
    ("integer", {"max": "10"}, "-100", -100),
    ("integer", {"min": "7", "max": "7"}, "007", 7),
    ("float", {"min": "0.5", "max": "2"}, "2.0", 2.0),
    ("float", {"min": "0.5", "max": "2"}, ".5", 0.5),
    ("port", {"min": "900"}, "1000", "1000"),
    ("port", {"min": "80", "max": "80"}, "080", "80"),
    ("port", {"max": "9000"}, "100", "100"),
    ("duration", {"min": "59s", "max": "1h"}, "2m", "2m"),
    ("duration", {"max": "90s"}, "1m30s", "1m30s"),
    ("duration", {"min": "1m30s"}, "90s", "1m30s"),
    ("duration", {"min": "9m"}, "10m", "10m"),
])
def test_bounds_satisfied(tmp_path, ptype, bounds, raw, expected):
    schema = {"v": {"type": ptype, "env": P + "V", **bounds}}
    data = ok_json(run_env(tmp_path, schema, {"V": raw}))
    assert data == {"v": expected}


@pytest.mark.parametrize("ptype, bounds, raw, constraint, shown", [
    ("integer", {"min": "-5", "max": "5"}, "-6", "min", "-6"),
    ("integer", {"min": "-5", "max": "5"}, "6", "max", "6"),
    ("integer", {"max": "64"}, "0100", "max", "100"),
    ("float", {"max": "9.5"}, "10", "max", "10.0"),
    ("float", {"min": "0.5"}, "0.25", "min", "0.25"),
    ("port", {"min": "900"}, "800", "min", "800"),
    ("port", {"max": "900"}, "1000", "max", "1000"),
    ("duration", {"max": "9m"}, "10m", "max", "10m"),
    ("duration", {"min": "1h"}, "59m", "min", "59m"),
    ("duration", {"max": "1m"}, "90s", "max", "1m30s"),
])
def test_bounds_violated(tmp_path, ptype, bounds, raw, constraint, shown):
    schema = {"grp": {"v": {"type": ptype, "env": P + "V", **bounds}}}
    err = fails_clean(run_env(tmp_path, schema, {"V": raw}))
    for part in ("grp.v", "env", constraint, shown):
        assert part in err, (part, err)


# ================================================================ check order


def test_choices_checked_before_bounds(tmp_path):
    schema = {"n": {"type": "integer", "env": P + "N", "choices": ["1", "2"],
                    "max": "10"}}
    err = fails_clean(run_env(tmp_path, schema, {"N": "99"}))
    assert "choices" in err, err
    assert "max" not in err, err


def test_min_checked_before_max_choice_ok(tmp_path):
    # value satisfies choices but violates min
    schema = {"n": {"type": "integer", "env": P + "N", "choices": ["5", "50"],
                    "min": "6", "max": "40"}}
    err = fails_clean(run_env(tmp_path, schema, {"N": "5"}))
    assert "min" in err, err
    assert "choices" not in err, err
    err = fails_clean(run_env(tmp_path, schema, {"N": "50"}))
    assert "max" in err, err
    assert "choices" not in err, err


# ================================================================ every source checked


def test_violating_default_fatal_even_if_overridden(tmp_path):
    schema = {"w": {"type": "integer", "default": "100", "env": P + "W", "max": "64"}}
    err = fails_clean(run_env(tmp_path, schema, {"W": "8"}))
    for part in ("w", "default", "max", "100"):
        assert part in err, (part, err)


def test_violating_lower_source_fatal_even_if_arg_valid(tmp_path):
    schema = {"lvl": {"type": "string", "env": P + "L", "arg": "lvl",
                      "choices": ["a", "b"]}}
    err = fails_clean(run_env(tmp_path, schema, {"L": "zzz"}, args=["--lvl=a"]))
    for part in ("lvl", "env", "choices", "zzz"):
        assert part in err, (part, err)


def test_violation_from_arg(tmp_path):
    schema = {"n": {"type": "integer", "default": "1", "arg": "n", "min": "0"}}
    err = fails_clean(run_env(tmp_path, schema, args=["--n=-3"]))
    for part in ("n", "arg", "min", "-3"):
        assert part in err, (part, err)


def test_violation_from_file(tmp_path):
    f = tmp_path / "val.txt"
    f.write_text("7200s\n")
    schema = {"t": {"type": "duration", "default": "1s", "file": str(f), "max": "1h"}}
    err = fails_clean(run_env(tmp_path, schema))
    for part in ("t", "file", "max", "2h"):
        assert part in err, (part, err)


def test_violation_from_primary_store(tmp_path, fake):
    fake.primary["k/p"] = ("22", 1)
    schema = {"svc": {"port": {"type": "port", "default": "8080",
                               "primary-store": "k/p", "min": "1024"}}}
    err = fails_clean(run(tmp_path, schema, flags=primary(fake.url)))
    for part in ("svc.port", "primary-store", "min", "22"):
        assert part in err, (part, err)


def test_violation_from_secondary_store(tmp_path, fake):
    fake.secondary["mode"] = "turbo"
    schema = {"mode": {"type": "string", "default": "slow",
                       "secondary-store": "mode", "choices": ["slow", "fast"]}}
    err = fails_clean(run(tmp_path, schema, flags=secondary(fake.url)))
    for part in ("mode", "secondary-store", "choices", "turbo"):
        assert part in err, (part, err)


def test_valid_store_values_accepted(tmp_path, fake):
    fake.primary["k/p"] = ("02048", 1)
    fake.secondary["mode"] = "fast"
    schema = {
        "port": {"type": "port", "default": "8080", "primary-store": "k/p",
                 "min": "1024", "max": "65535"},
        "mode": {"type": "string", "default": "slow", "secondary-store": "mode",
                 "choices": ["slow", "fast"]},
    }
    data = ok_json(run(tmp_path, schema,
                       flags=primary(fake.url) + secondary(fake.url)))
    assert data == {"port": "2048", "mode": "fast"}


def test_unconstrained_parameters_unaffected(tmp_path):
    schema = {
        "a": {"type": "integer", "default": "-999999"},
        "b": {"type": "string", "default": "anything"},
        "c": {"type": "integer", "default": "3", "min": "1"},
    }
    assert ok_json(run_env(tmp_path, schema)) == {"a": -999999, "b": "anything", "c": 3}


# ================================================================ schema errors


@pytest.mark.parametrize("decl, extra", [
    ({"type": "string", "choices": []}, None),
    ({"type": "string", "choices": "a"}, None),
    ({"type": "string", "choices": {"a": "b"}}, None),
    ({"type": "string", "choices": ["a", 1]}, None),
    ({"type": "string", "choices": ["a", None]}, None),
    ({"type": "integer", "choices": ["1", "1.5"]}, "1.5"),
    ({"type": "boolean", "choices": ["true", "maybe"]}, "maybe"),
    ({"type": "port", "choices": ["80", "70000"]}, "70000"),
    ({"type": "duration", "choices": ["1m", "1.5m"]}, "1.5m"),
    ({"type": "float", "choices": ["abc"]}, "abc"),
    ({"type": "map", "choices": ["novalue"]}, "novalue"),
    ({"type": "pattern", "choices": ["(unclosed"]}, "(unclosed"),
    ({"type": "redacted", "choices": ["x"]}, None),
    ({"type": "redacted", "min": "1"}, None),
    ({"type": "redacted", "max": "1"}, None),
    ({"type": "string", "max": "z"}, None),
    ({"type": "boolean", "min": "false"}, None),
    ({"type": "list", "min": "a"}, None),
    ({"type": "map", "max": "a:1"}, None),
    ({"type": "pattern", "min": "a"}, None),
    ({"type": "integer", "min": 1}, None),
    ({"type": "integer", "max": 10}, None),
    ({"type": "float", "max": 1.5}, None),
    ({"type": "integer", "min": None}, None),
    ({"type": "integer", "min": "one"}, None),
    ({"type": "integer", "max": "1.5"}, None),
    ({"type": "float", "min": "x"}, None),
    ({"type": "port", "max": "70000"}, None),
    ({"type": "duration", "min": "10"}, None),
    ({"type": "integer", "min": "10", "max": "9"}, None),
    ({"type": "float", "min": "1.5", "max": "1.25"}, None),
    ({"type": "port", "min": "9000", "max": "8000"}, None),
    ({"type": "duration", "min": "2m", "max": "90s"}, None),
    ({"type": "duration", "min": "61m", "max": "1h"}, None),
])
def test_schema_error_names_parameter(tmp_path, decl, extra):
    defaults = {"map": "a:1", "duration": "1s"}
    decl = dict(decl, default=defaults.get(decl["type"], "1"))
    schema = {"outer": {"bad_param": decl}, "ok": {"type": "string", "default": "x"}}
    err = fails_clean(run_env(tmp_path, schema))
    assert "outer.bad_param" in err, err
    if extra is not None:
        assert extra in err, err


@pytest.mark.parametrize("decl, expected", [
    ({"type": "integer", "default": "5", "min": "5", "max": "5"}, 5),
    ({"type": "duration", "default": "60s", "min": "1m", "max": "60s"}, "1m"),
    ({"type": "duration", "default": "2m", "min": "90s", "max": "1h"}, "2m"),
    ({"type": "port", "default": "1000", "min": "900", "max": "10000"}, "1000"),
    ({"type": "float", "default": "1.5", "min": "1.25", "max": "10"}, 1.5),
    ({"type": "integer", "default": "3", "max": "10"}, 3),
    ({"type": "integer", "default": "3", "min": "-10"}, 3),
    ({"type": "boolean", "default": "true", "choices": ["true", "false"]}, True),
])
def test_valid_constraint_declarations(tmp_path, decl, expected):
    assert ok_json(run_env(tmp_path, {"p": decl})) == {"p": expected}


def test_schema_error_before_store_contacted(tmp_path, fake):
    fake.primary["k/a"] = ("hello", 1)
    fake.secondary["k_b"] = "hello"
    schema = {
        "a": {"type": "string", "primary-store": "k/a"},
        "b": {"type": "string", "secondary-store": "k_b"},
        "conflicted": {"type": "integer", "default": "1", "min": "5", "max": "1"},
    }
    err = fails_clean(run(tmp_path, schema,
                          flags=primary(fake.url) + secondary(fake.url)))
    assert "conflicted" in err
    assert fake.all_requests() == []


def test_schema_error_before_store_contacted_watch(tmp_path, fake):
    fake.primary["k/a"] = ("hello", 1)
    schema = {
        "alpha": {"type": "string", "primary-store": "k/a",
                  "choices": ["hello", "x", 3]},
    }
    err = fails_clean(run(tmp_path, schema, flags=primary(fake.url) + ["--watch"]))
    assert "alpha" in err
    assert fake.all_requests() == []


def test_schema_error_even_when_value_never_checked(tmp_path):
    # the bad choice is a schema error although the parameter resolves to a
    # perfectly fine value
    schema = {"p": {"type": "integer", "default": "1", "choices": ["1", "x2"]}}
    err = fails_clean(run_env(tmp_path, schema))
    assert "p" in err and "x2" in err


# ================================================================ groups


@pytest.mark.parametrize("field, value", [
    ("choices", ["a"]),
    ("choices", "a"),
    ("min", "1"),
    ("max", "1"),
    ("min", 1),
    ("max", None),
])
def test_group_with_constraint_field_is_schema_error(tmp_path, field, value):
    schema = {"svc": {"limits": {field: value,
                                 "n": {"type": "integer", "default": "1"}}}}
    err = fails_clean(run_env(tmp_path, schema))
    assert "svc.limits" in err, err


def test_entries_named_like_constraints_are_fine(tmp_path):
    schema = {
        "limits": {
            "min": {"type": "integer", "default": "1", "max": "5"},
            "max": {"type": "integer", "default": "9", "min": "5"},
            "choices": {"type": "list", "default": "a,b", "choices": ["a", "b"]},  # checkpoint 23
        },
        "min": {"type": "string", "default": "m"},
        "choices": {"inner": {"type": "boolean", "default": "no"}},
    }
    data = ok_json(run_env(tmp_path, schema))
    assert data == {
        "limits": {"min": 1, "max": 9, "choices": ["a", "b"]},
        "min": "m",
        "choices": {"inner": False},
    }


# ================================================================ other formats


def test_violation_fatal_with_flat_format(tmp_path):
    schema = {"n": {"type": "integer", "env": P + "N", "max": "3"}}
    err = fails_clean(run_env(tmp_path, schema, {"N": "4"}, flags=["--format", "flat"]))
    assert "max" in err


def test_violation_does_not_write_output_file(tmp_path):
    schema = {"n": {"type": "integer", "env": P + "N", "max": "3"}}
    out = tmp_path / "out.json"
    fails_clean(run_env(tmp_path, schema, {"N": "4"}, flags=["--output", str(out)]))
    assert not out.exists()


# ================================================================ watch mode


def test_watch_primary_violating_update_skipped(tmp_path, fake):
    schema = {
        "w": {"type": "integer", "default": "4", "primary-store": "k/w",
              "min": "1", "max": "64"},
        "lvl": {"type": "string", "default": "info", "primary-store": "k/l",
                "choices": ["info", "debug"]},
    }
    fake.watch_script[0] = [{"key": "k/w", "value": "65", "version": 2}]
    fake.watch_script[1] = [{"key": "k/l", "value": "verbose", "version": 3}]
    fake.watch_script[2] = [{"key": "k/w", "value": "0", "version": 4}]
    fake.watch_script[3] = [{"key": "k/w", "value": "064", "version": 5}]
    fake.watch_script[4] = [{"key": "k/l", "value": "debug", "version": 6}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails(proc)  # script exhausted -> 500 -> fatal; all output is final
    seed, config, runtime = split_output(lines(proc.stdout))
    assert config == {"w": 4, "lvl": "info"}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("w", "integer", "4", "64")),
        key_of(ev("lvl", "string", "info", "debug")),
    ]
    cursors = [q.get("cursor") for q in fake.watch_requests()]
    assert ["5"] in cursors, cursors  # monitoring continued after violations


def test_watch_primary_violation_keeps_previous_value(tmp_path, fake):
    fake.primary["k/d"] = ("1m", 10)
    schema = {"d": {"type": "duration", "default": "30s", "primary-store": "k/d",
                    "max": "5m"}}
    fake.watch_script[0] = [{"key": "k/d", "value": "6m", "version": 11}]
    fake.watch_script[1] = [{"key": "k/d", "value": "300s", "version": 12}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    _, config, runtime = split_output(lines(proc.stdout))
    assert config == {"d": "1m"}
    assert [key_of(e) for e in runtime] == [key_of(ev("d", "duration", "1m", "5m"))]


def test_watch_seed_violation_fatal(tmp_path, fake):
    fake.primary["k/w"] = ("100", 1)
    schema = {"w": {"type": "integer", "default": "4", "primary-store": "k/w",
                    "max": "64"}}
    fake.watch_script[0] = []
    err = fails_clean(run(tmp_path, schema, flags=primary(fake.url) + ["--watch"]))
    for part in ("w", "primary-store", "max", "100"):
        assert part in err, (part, err)


def test_watch_secondary_violating_observation_skipped(tmp_path, fake, watchers):
    schema = {"port": {"type": "port", "default": "8080", "secondary-store": "sp",
                       "min": "1024"}}
    fake.secondary["sp"] = "9090"
    fake.batch_script = [
        {"sp": ("ok", "9090")},
        {"sp": ("ok", "80")},
        {"sp": ("ok", "9092")},
    ]
    flags = secondary(fake.url) + ["--secondary-store-poll-interval", "1s", "--watch"]
    w = Watcher(tmp_path, schema, flags)
    watchers.append(w)
    reached = w.wait_until(lambda: fake.batch_calls >= 5)
    alive = w.proc.poll() is None
    out = w.stop()
    assert reached, f"only {fake.batch_calls} calls; stderr={''.join(w.err)!r}"
    assert alive, f"process exited; stderr={''.join(w.err)!r}"
    _, config, runtime = split_output(lines(out))
    assert config == {"port": "9090"}
    rest = _drop_baselines(runtime, {"port": "9090"})
    assert [key_of(e) for e in rest] == [key_of(ev("port", "port", "9090", "9092"))]
