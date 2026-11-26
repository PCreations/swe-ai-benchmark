"""Acceptance tests for cfgpipe checkpoint 15: shared store keys.

Several parameters may declare the same primary-store / secondary-store key.
The store gets one seed lookup per distinct (composed) key, every declaring
parameter uses the result independently, and in watch mode each update is
applied to every declaring parameter in schema document order.

Reuses the fake HTTP stores of the checkpoint 4 tests (127.0.0.1, ephemeral
port; no external network). Primary watch scripts end with a 500 answer, so
the program terminates on its own; secondary polls are scripted per call.
"""
import json
from collections import Counter

import pytest

from test_watch_secondary import (  # noqa: F401  (fixtures re-exported)
    Watcher,
    _drop_baselines,
    ev,
    fails,
    fake,
    key_of,
    lines,
    ok_json,
    primary,
    run,
    secondary,
    split_output,
    watchers,
)
from test_error_codes import closed_port_url, json_error

JSON = ["--error-format", "json"]


def primary_kv_keys(fake):
    return [q.get("key", [None])[0] for m, p, q, _ in fake.all_requests()
            if p == "/v1/primary/kv"]


EX_SCHEMA = {
    "api": {"max": {"type": "integer", "default": "1", "primary-store": "limits/max",
                    "max": "50"}},
    "worker": {"max": {"type": "string", "default": "none", "primary-store": "limits/max"}},
    "summary": {"type": "string", "default": "${api.max}/${worker.max}"},
    "a": {"type": "string", "default": "x", "primary-store": "limits/name"},
    "b": {"type": "string", "default": "y", "primary-store": "limits/name"},
}
EX_CONFIG = {"api": {"max": 8}, "worker": {"max": "08"}, "summary": "8/08",
             "a": "x", "b": "y"}


# ================================================================ seed: primary


def test_example_shared_primary_keys_seed(tmp_path, fake):
    fake.primary["limits/max"] = ("08", 4)
    proc = run(tmp_path, EX_SCHEMA, flags=primary(fake.url))
    assert ok_json(proc) == EX_CONFIG
    assert proc.stderr.strip() == "", proc.stderr


def test_example_one_lookup_per_distinct_key(tmp_path, fake):
    fake.primary["limits/max"] = ("08", 4)
    ok_json(run(tmp_path, EX_SCHEMA, flags=primary(fake.url)))
    assert Counter(primary_kv_keys(fake)) == {"limits/max": 1, "limits/name": 1}


def test_example_seed_parse_failure_names_failing_parameter(tmp_path, fake):
    fake.primary["limits/max"] = ("abc", 4)
    err = json_error(run(tmp_path, EX_SCHEMA, flags=JSON + primary(fake.url)), "PARSE")
    assert err["path"] == "api.max" and err["source"] == "primary-store", err


def test_seed_constraint_failure_names_failing_parameter(tmp_path, fake):
    fake.primary["limits/max"] = ("60", 4)
    err = json_error(run(tmp_path, EX_SCHEMA, flags=JSON + primary(fake.url)),
                     "CONSTRAINT")
    assert err["path"] == "api.max", err
    assert err["source"] == "primary-store" and err["constraint"] == "max", err


def test_shared_key_across_groups_root_and_deep(tmp_path, fake):
    fake.primary["service/timeout"] = ("5", 1)
    schema = {
        "top": {"type": "string", "primary-store": "service/timeout"},
        "frontend": {"timeout": {"type": "integer", "primary-store": "service/timeout"}},
        "x": {"y": {"z": {"type": "float", "primary-store": "service/timeout"}}},
    }
    proc = run(tmp_path, schema, flags=primary(fake.url))
    assert ok_json(proc) == {"top": "5", "frontend": {"timeout": 5},
                             "x": {"y": {"z": 5.0}}}
    assert primary_kv_keys(fake) == ["service/timeout"]


def test_shared_missing_key_each_falls_through(tmp_path, fake):
    schema = {
        "p": {"type": "integer", "default": "1", "primary-store": "k/miss"},
        "q": {"type": "string", "env": "CFGPIPE_AT15_Q", "primary-store": "k/miss"},
        "r": {"type": "string", "default": "r0", "primary-store": "k/miss"},
    }
    proc = run(tmp_path, schema, flags=primary(fake.url),
               env={"CFGPIPE_AT15_Q": "fromenv"})
    assert ok_json(proc) == {"p": 1, "q": "fromenv", "r": "r0"}
    assert primary_kv_keys(fake) == ["k/miss"]


def test_shared_key_keeps_own_priority(tmp_path, fake):
    fake.primary["k/v"] = ("store", 1)
    schema = {
        "p": {"type": "string", "default": "d", "arg": "p", "primary-store": "k/v"},
        "q": {"type": "string", "default": "d", "arg": "q", "primary-store": "k/v"},
    }
    proc = run(tmp_path, schema, flags=primary(fake.url), args=["--p=cli"])
    assert ok_json(proc) == {"p": "cli", "q": "store"}


def test_shared_missing_key_required_parameter_unresolved(tmp_path, fake):
    schema = {
        "d": {"type": "string", "default": "x", "primary-store": "k/miss"},
        "r": {"type": "string", "primary-store": "k/miss"},
    }
    err = json_error(run(tmp_path, schema, flags=JSON + primary(fake.url)), "UNRESOLVED")
    assert "r" in err["paths"] and "d" not in err["paths"], err


def test_shared_key_store_not_configured_is_usage(tmp_path):
    schema = {
        "read_timeout": {"type": "float", "primary-store": "cfg/timeout"},
        "write_timeout": {"type": "float", "primary-store": "cfg/timeout"},
    }
    json_error(run(tmp_path, schema, flags=JSON), "USAGE")


def test_shared_secondary_key_store_not_configured_is_usage(tmp_path):
    schema = {
        "alpha": {"x": {"type": "string", "default": "1", "secondary-store": "shared"}},
        "beta_param": {"type": "string", "default": "2", "secondary-store": "shared"},
    }
    json_error(run(tmp_path, schema, flags=JSON), "USAGE")


def test_shared_key_connector_failure_is_store_error(tmp_path):
    schema = {
        "p": {"type": "string", "default": "1", "primary-store": "k/s"},
        "q": {"type": "string", "default": "2", "primary-store": "k/s"},
    }
    err = json_error(run(tmp_path, schema, flags=JSON + primary(closed_port_url())),
                     "STORE")
    assert err["source"] == "primary-store", err


# ================================================================ same key = composed key


PREFIX_SCHEMA = {
    "p": {"type": "integer", "default": "1", "primary-store": "port"},
    "q": {"type": "string", "default": "x", "primary-store": "/port"},
}


def test_prefix_makes_declared_keys_the_same_key(tmp_path, fake):
    fake.primary["staging/port"] = ("0080", 3)
    flags = primary(fake.url) + ["--primary-store-prefix", "staging"]
    assert ok_json(run(tmp_path, PREFIX_SCHEMA, flags=flags)) == {"p": 80, "q": "0080"}
    assert primary_kv_keys(fake) == ["staging/port"]


def test_without_prefix_declared_keys_are_distinct(tmp_path, fake):
    fake.primary["port"] = ("81", 3)
    fake.primary["/port"] = ("other", 3)
    proc = run(tmp_path, PREFIX_SCHEMA, flags=primary(fake.url))
    assert ok_json(proc) == {"p": 81, "q": "other"}
    assert Counter(primary_kv_keys(fake)) == {"port": 1, "/port": 1}


def test_explain_reports_shared_composed_key(tmp_path, fake):
    fake.primary["staging/port"] = ("80", 3)
    flags = primary(fake.url) + ["--primary-store-prefix", "staging", "--explain"]
    proc = run(tmp_path, PREFIX_SCHEMA, flags=flags)
    report = ok_json(proc)
    assert report["p"]["keys"] == {"primary-store": "staging/port"}, report
    assert report["q"]["keys"] == {"primary-store": "staging/port"}, report
    assert report["p"]["value"] == "80" and report["q"]["value"] == "80", report
    assert report["p"]["source"] == "primary-store", report
    assert report["q"]["source"] == "primary-store", report
    assert primary_kv_keys(fake) == ["staging/port"]


# ================================================================ seed: secondary


SEC_SCHEMA = {
    "a": {"type": "integer", "default": "1", "secondary-store": "s/k", "max": "50"},
    "b": {"type": "string", "default": "z", "secondary-store": "s/k"},
    "c": {"type": "string", "default": "${a}-${b}"},
}


def test_shared_secondary_key_seed(tmp_path, fake):
    fake.secondary["s/k"] = "007"
    proc = run(tmp_path, SEC_SCHEMA, flags=secondary(fake.url))
    assert ok_json(proc) == {"a": 7, "b": "007", "c": "7-007"}
    assert fake.secondary_kv_keys() == ["s/k"]


def test_shared_secondary_key_missing_falls_through(tmp_path, fake):
    proc = run(tmp_path, SEC_SCHEMA, flags=secondary(fake.url))
    assert ok_json(proc) == {"a": 1, "b": "z", "c": "1-z"}
    assert fake.secondary_kv_keys() == ["s/k"]


def test_shared_secondary_key_parse_failure(tmp_path, fake):
    fake.secondary["s/k"] = "nope"
    err = json_error(run(tmp_path, SEC_SCHEMA, flags=JSON + secondary(fake.url)), "PARSE")
    assert err["path"] == "a" and err["source"] == "secondary-store", err


def test_shared_secondary_key_constraint_failure(tmp_path, fake):
    fake.secondary["s/k"] = "99"
    err = json_error(run(tmp_path, SEC_SCHEMA, flags=JSON + secondary(fake.url)),
                     "CONSTRAINT")
    assert err["path"] == "a" and err["source"] == "secondary-store", err


def test_same_key_shared_in_both_namespaces(tmp_path, fake):
    fake.primary["same"] = ("p", 1)
    fake.secondary["same"] = "s"
    schema = {
        "a1": {"type": "string", "primary-store": "same"},
        "a2": {"type": "string", "primary-store": "same"},
        "b1": {"type": "string", "secondary-store": "same"},
        "b2": {"type": "string", "secondary-store": "same"},
    }
    proc = run(tmp_path, schema, flags=primary(fake.url) + secondary(fake.url))
    assert ok_json(proc) == {"a1": "p", "a2": "p", "b1": "s", "b2": "s"}
    assert primary_kv_keys(fake) == ["same"]
    assert fake.secondary_kv_keys() == ["same"]


# ================================================================ watch: primary


def test_example_shared_key_watch_updates(tmp_path, fake):
    fake.primary["limits/max"] = ("08", 4)
    fake.watch_script[0] = [{"key": "limits/max", "value": "20", "version": 5}]
    fake.watch_script[1] = [{"key": "limits/max", "value": "many", "version": 6}]
    fake.watch_script[2] = [{"key": "limits/max", "value": "60", "version": 7}]
    proc = run(tmp_path, EX_SCHEMA, flags=primary(fake.url) + ["--watch"])
    fails(proc)  # script exhausted -> fatal monitoring failure
    _, config, runtime = split_output(lines(proc.stdout))
    assert config == EX_CONFIG
    assert [key_of(e) for e in runtime] == [key_of(e) for e in [
        ev("api.max", "integer", "8", "20"),
        ev("summary", "string", "8/08", "20/08"),
        ev("worker.max", "string", "08", "20"),
        ev("summary", "string", "20/08", "20/20"),
        ev("worker.max", "string", "20", "many"),
        ev("summary", "string", "20/20", "20/many"),
        ev("worker.max", "string", "many", "60"),
        ev("summary", "string", "20/many", "20/60"),
    ]]


def test_watch_requests_list_shared_key_once(tmp_path, fake):
    fake.primary["limits/max"] = ("08", 4)
    fake.watch_script[0] = []
    fails(run(tmp_path, EX_SCHEMA, flags=primary(fake.url) + ["--watch"]))
    reqs = fake.watch_requests()
    assert reqs
    for q in reqs:
        assert sorted(q.get("key", [])) == ["limits/max", "limits/name"], q
    assert Counter(primary_kv_keys(fake)) == {"limits/max": 1, "limits/name": 1}


def test_watch_shared_key_stale_update_ignored_for_all(tmp_path, fake):
    schema = {
        "p": {"type": "string", "default": "d", "primary-store": "k/s"},
        "q": {"type": "string", "default": "d", "primary-store": "k/s"},
    }
    fake.primary["k/s"] = ("v4", 4)
    fake.watch_script[0] = [{"key": "k/s", "value": "old", "version": 4}]
    fake.watch_script[1] = [{"key": "k/s", "value": "v5", "version": 5}]
    fake.watch_script[2] = [{"key": "k/s", "value": "v5b", "version": 5}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    _, config, runtime = split_output(lines(proc.stdout))
    assert config == {"p": "v4", "q": "v4"}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("p", "string", "v4", "v5")),
        key_of(ev("q", "string", "v4", "v5")),
    ]


def test_watch_shared_key_same_value_no_event_for_unchanged_param(tmp_path, fake):
    # "+7" normalizes to 7 for p (no change), but is a new string for q
    schema = {
        "p": {"type": "integer", "default": "0", "primary-store": "k/n"},
        "q": {"type": "string", "default": "0", "primary-store": "k/n"},
    }
    fake.primary["k/n"] = ("7", 1)
    fake.watch_script[0] = [{"key": "k/n", "value": "+7", "version": 2}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    _, config, runtime = split_output(lines(proc.stdout))
    assert config == {"p": 7, "q": "7"}
    assert [key_of(e) for e in runtime] == [key_of(ev("q", "string", "7", "+7"))]


def test_watch_prefix_shared_key_applied_to_both(tmp_path, fake):
    fake.primary["staging/port"] = ("80", 3)
    fake.watch_script[0] = [{"key": "staging/port", "value": "81", "version": 4}]
    flags = primary(fake.url) + ["--primary-store-prefix", "staging", "--watch"]
    proc = run(tmp_path, PREFIX_SCHEMA, flags=flags)
    fails(proc)
    _, config, runtime = split_output(lines(proc.stdout))
    assert config == {"p": 80, "q": "80"}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("p", "integer", "80", "81")),
        key_of(ev("q", "string", "80", "81")),
    ]
    for q in fake.watch_requests():
        assert q.get("key", []) == ["staging/port"], q


def test_watch_shared_key_left_out_parameter_gets_first_value(tmp_path, fake):
    schema = {
        "o": {"type": "string", "primary-store": "k/m", "required": False},
        "d": {"type": "string", "default": "x", "primary-store": "k/m"},
    }
    fake.watch_script[0] = [{"key": "k/m", "value": "v", "version": 2}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails(proc)
    _, config, runtime = split_output(lines(proc.stdout))
    assert config == {"d": "x"}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("o", "string", "", "v")),
        key_of(ev("d", "string", "x", "v")),
    ]


# ================================================================ watch: secondary


def test_secondary_poll_shared_key_applied_in_document_order(tmp_path, fake, watchers):
    fake.secondary["s/k"] = "5"
    fake.batch_script = [
        {"s/k": ("ok", "5")},
        {"s/k": ("ok", "7")},
        {"s/k": ("ok", "oops")},
        {"s/k": ("ok", "8")},
        {"s/k": ("ok", "99")},
        {"s/k": ("ok", "99")},
    ]
    flags = secondary(fake.url) + ["--secondary-store-poll-interval", "1s", "--watch"]
    w = Watcher(tmp_path, SEC_SCHEMA, flags)
    watchers.append(w)
    reached = w.wait_until(lambda: fake.batch_calls >= 7)
    out = w.stop()
    assert reached, f"only {fake.batch_calls} batch calls; stderr={''.join(w.err)!r}"
    _, config, runtime = split_output(lines(out))
    assert config == {"a": 5, "b": "5", "c": "5-5"}
    rest = _drop_baselines(runtime, {"a": "5", "b": "5", "c": "5-5"})
    assert [key_of(e) for e in rest] == [key_of(e) for e in [
        ev("a", "integer", "5", "7"),
        ev("c", "string", "5-5", "7-5"),
        ev("b", "string", "5", "7"),
        ev("c", "string", "7-5", "7-7"),
        ev("b", "string", "7", "oops"),
        ev("c", "string", "7-7", "7-oops"),
        ev("a", "integer", "7", "8"),
        ev("c", "string", "7-oops", "8-oops"),
        ev("b", "string", "oops", "8"),
        ev("c", "string", "8-oops", "8-8"),
        ev("b", "string", "8", "99"),
        ev("c", "string", "8-8", "8-99"),
    ]]
    bodies = fake.batch_bodies()
    assert bodies
    for body in bodies:
        assert body["keys"] == ["s/k"], body
    assert fake.secondary_kv_keys() == ["s/k"]
