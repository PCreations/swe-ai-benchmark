"""Acceptance tests for store refinements: primary-store folder prefix,
secondary-store dynamic key prefixing and resilient secondary reads."""

import pytest

from test_watch_mode import (  # noqa: F401  (stores is a fixture)
    MockStores,
    by_path,
    drop_baselines,
    ev,
    run_to_end,
    run_until,
    split_output,
    stores,
    upd,
    _run_setup,
)
from conftest import assert_failure


def primary_lookup_keys(stores):
    with stores.lock:
        return [q["key"][0] for m, p, q, _ in stores.requests
                if p == "/v1/primary/kv" and "key" in q]


def secondary_lookup_keys(stores):
    with stores.lock:
        return [q["key"][0] for m, p, q, _ in stores.requests
                if p == "/v1/secondary/kv" and "key" in q]


# ------------------------------------------------------------ primary prefix

SERVER_SCHEMA = {
    "server": {
        "port": {"type": "integer", "default": "1", "primary-store": "port"},
        "host": {"type": "string", "default": "localhost", "primary-store": "host"},
    }
}


def test_example_primary_prefix_seed(tmp_path, stores):
    stores.primary_entries["staging/port"] = ("8080", 3)
    stores.primary_entries["staging/host"] = ("api.example.com", 3)
    # Un-prefixed keys must not be consulted.
    stores.primary_entries["port"] = ("1111", 1)
    stores.primary_entries["host"] = ("wrong.example.com", 1)
    rc, lines, err = run_to_end(
        tmp_path, SERVER_SCHEMA,
        ("--primary-store", stores.url, "--primary-store-prefix", "staging"))
    assert rc == 0, err
    assert lines == [{"server": {"port": 8080, "host": "api.example.com"}}]
    assert sorted(primary_lookup_keys(stores)) == ["staging/host", "staging/port"]


@pytest.mark.parametrize("prefix,key,composed", [
    ("staging", "port", "staging/port"),
    ("/staging/", "port", "staging/port"),
    ("staging/", "/port", "staging/port"),
    ("//staging//", "//port", "staging/port"),
    ("a/b", "c/d", "a/b/c/d"),
    ("/a/b/", "/c/d", "a/b/c/d"),
    ("", "port", "port"),
    ("", "/port", "port"),
    ("/", "/port", "port"),
    ("///", "port", "port"),
])
def test_primary_prefix_composition(tmp_path, stores, prefix, key, composed):
    schema = {"v": {"type": "string", "default": "dflt", "primary-store": key}}
    stores.primary_entries[composed] = ("found", 1)
    rc, lines, err = run_to_end(
        tmp_path, schema,
        ("--primary-store", stores.url, "--primary-store-prefix", prefix))
    assert rc == 0, err
    assert lines == [{"v": "found"}]
    assert primary_lookup_keys(stores) == [composed]


def test_primary_without_prefix_flag_uses_key_as_is(tmp_path, stores):
    schema = {"v": {"type": "string", "default": "dflt", "primary-store": "/port"}}
    stores.primary_entries["/port"] = ("raw", 1)
    stores.primary_entries["port"] = ("stripped", 1)
    rc, lines, err = run_to_end(tmp_path, schema, ("--primary-store", stores.url))
    assert rc == 0, err
    assert lines == [{"v": "raw"}]
    assert primary_lookup_keys(stores) == ["/port"]


def test_primary_prefix_missing_key_falls_through(tmp_path, stores):
    stores.primary_entries["staging/host"] = ("h", 1)
    stores.primary_entries["port"] = ("9999", 1)  # not under the prefix
    rc, lines, err = run_to_end(
        tmp_path, SERVER_SCHEMA,
        ("--primary-store", stores.url, "--primary-store-prefix", "staging"))
    assert rc == 0, err
    assert lines == [{"server": {"port": 1, "host": "h"}}]


def test_example_primary_prefix_watch(tmp_path, stores):
    stores.primary_entries["staging/port"] = ("8080", 3)
    stores.primary_entries["staging/host"] = ("api.example.com", 3)
    stores.primary_watch_script = [
        {"cursor": 1, "events": [upd("staging/port", "9090", 5)]},
    ]
    rc, lines, err = run_to_end(
        tmp_path, SERVER_SCHEMA,
        ("--primary-store", stores.url, "--primary-store-prefix", "staging",
         "--watch"))
    seed, config, runtime = split_output(lines)
    assert by_path(seed) == [
        ev("server.host", "string", "", "api.example.com"),
        ev("server.port", "integer", "", "8080"),
    ]
    assert config == {"server": {"port": 8080, "host": "api.example.com"}}
    assert runtime == [ev("server.port", "integer", "8080", "9090")]
    reqs = stores.watch_requests()
    assert reqs
    for q in reqs:
        assert sorted(q.get("key", [])) == ["staging/host", "staging/port"]
    assert rc != 0  # script exhausted -> malformed reply -> fatal


def test_primary_prefix_watch_version_and_unknown_keys(tmp_path, stores):
    stores.primary_entries["staging/port"] = ("8080", 3)
    stores.primary_watch_script = [
        # stale version for a composed key: discarded
        {"cursor": 1, "events": [upd("staging/port", "7000", 2)]},
        # under the namespace but no matching parameter: ignored silently
        {"cursor": 2, "events": [upd("staging/unknown", "x", 9)]},
        {"cursor": 3, "events": [upd("staging/host", "new.example.com", 4),
                                 upd("staging/port", "9090", 5)]},
    ]
    rc, lines, err = run_to_end(
        tmp_path, SERVER_SCHEMA,
        ("--primary-store", stores.url, "--primary-store-prefix", "/staging/",
         "--watch"))
    seed, config, runtime = split_output(lines)
    assert config == {"server": {"port": 8080, "host": "localhost"}}
    assert runtime == [
        ev("server.host", "string", "localhost", "new.example.com"),
        ev("server.port", "integer", "8080", "9090"),
    ]
    assert len(stores.watch_requests()) == 4


def test_primary_prefix_watch_nested_group_path(tmp_path, stores):
    schema = {"a": {"b": {"c": {"type": "boolean", "default": "no",
                                "primary-store": "/flags/c"}}}}
    stores.primary_watch_script = [
        {"cursor": 1, "events": [upd("env/prod/flags/c", "yes", 1)]},
    ]
    rc, lines, err = run_to_end(
        tmp_path, schema,
        ("--primary-store", stores.url, "--primary-store-prefix", "env/prod/",
         "--watch"))
    seed, config, runtime = split_output(lines)
    assert config == {"a": {"b": {"c": False}}}
    assert runtime == [ev("a.b.c", "boolean", "false", "true")]
    assert stores.watch_requests()[0].get("key") == ["env/prod/flags/c"]


# ------------------------------------------------------------ secondary prefix

CACHE_SCHEMA = {
    "cache": {
        "ttl": {"type": "integer", "default": "1", "secondary-store": "ttl"},
        "max_size": {"type": "integer", "default": "2", "secondary-store": "max_size"},
    }
}


@pytest.mark.parametrize("sep,composed", [
    (":", "myapp:ttl"),
    (".", "myapp.ttl"),
    ("", "myappttl"),
    ("::", "myapp::ttl"),
    (" / ", "myapp / ttl"),
])
def test_secondary_prefix_seed(tmp_path, stores, sep, composed):
    schema = {"cache": {"ttl": {"type": "integer", "default": "1",
                                "secondary-store": "ttl"}}}
    stores.secondary_entries[composed] = "300"
    stores.secondary_entries["ttl"] = "999"
    rc, lines, err = run_to_end(
        tmp_path, schema,
        ("--secondary-store", stores.url,
         "--secondary-store-key-prefix", "myapp",
         "--secondary-store-key-separator", sep))
    assert rc == 0, err
    assert lines == [{"cache": {"ttl": 300}}]
    assert secondary_lookup_keys(stores) == [composed]


def test_example_secondary_prefix_multiple_keys(tmp_path, stores):
    stores.secondary_entries.update({"myapp:ttl": "300", "myapp:max_size": "50"})
    rc, lines, err = run_to_end(
        tmp_path, CACHE_SCHEMA,
        ("--secondary-store", stores.url,
         "--secondary-store-key-prefix", "myapp",
         "--secondary-store-key-separator", ":"))
    assert rc == 0, err
    assert lines == [{"cache": {"ttl": 300, "max_size": 50}}]
    assert sorted(secondary_lookup_keys(stores)) == ["myapp:max_size", "myapp:ttl"]


def test_secondary_empty_prefix_uses_keys_as_is(tmp_path, stores):
    stores.secondary_entries.update({"ttl": "5", "-ttl": "6"})
    rc, lines, err = run_to_end(
        tmp_path, CACHE_SCHEMA,
        ("--secondary-store", stores.url,
         "--secondary-store-key-prefix", "",
         "--secondary-store-key-separator", "-"))
    assert rc == 0, err
    assert lines == [{"cache": {"ttl": 5, "max_size": 2}}]
    assert sorted(secondary_lookup_keys(stores)) == ["max_size", "ttl"]


def test_secondary_without_prefix_uses_keys_as_is(tmp_path, stores):
    stores.secondary_entries.update({"ttl": "5"})
    rc, lines, err = run_to_end(tmp_path, CACHE_SCHEMA,
                                ("--secondary-store", stores.url))
    assert rc == 0, err
    assert lines == [{"cache": {"ttl": 5, "max_size": 2}}]


def test_secondary_prefix_missing_composed_key_falls_through(tmp_path, stores):
    stores.secondary_entries.update({"ttl": "5", "max_size": "6",
                                     "myapp:ttl": "7"})
    rc, lines, err = run_to_end(
        tmp_path, CACHE_SCHEMA,
        ("--secondary-store", stores.url,
         "--secondary-store-key-prefix", "myapp",
         "--secondary-store-key-separator", ":"))
    assert rc == 0, err
    assert lines == [{"cache": {"ttl": 7, "max_size": 2}}]


def test_secondary_prefix_without_separator_fails_setup(tmp_path, stores):
    stores.secondary_entries.update({"myapp:ttl": "300", "ttl": "300"})
    proc = _run_setup(tmp_path, CACHE_SCHEMA,
                      ("--secondary-store", stores.url,
                       "--secondary-store-key-prefix", "myapp"))
    assert_failure(proc)
    assert proc.stdout.strip() == ""
    with stores.lock:
        assert stores.requests == []


def test_secondary_prefix_without_separator_fails_setup_in_watch(tmp_path, stores):
    proc = _run_setup(tmp_path, CACHE_SCHEMA,
                      ("--secondary-store", stores.url,
                       "--secondary-store-key-prefix", "myapp",
                       "--secondary-store-poll-interval", "1s", "--watch"))
    assert_failure(proc)
    assert proc.stdout.strip() == ""
    with stores.lock:
        assert stores.requests == []


# ------------------------------------------------------------ secondary watch


def _watch(tmp_path, stores, schema, flags, baselines, n_events, extra_polls=2):
    """Watch until n_events non-baseline runtime events arrived and a few
    extra polls completed, then stop the process."""
    target = {}

    def done(lines):
        try:
            _, _, runtime = split_output(lines)
        except AssertionError:
            return False
        if len(drop_baselines(runtime, baselines)) < n_events:
            return False
        if "polls" not in target:
            target["polls"] = stores.get_batch_count() + extra_polls
        return stores.get_batch_count() >= target["polls"] + 1

    full = ("--secondary-store", stores.url,
            "--secondary-store-poll-interval", "1s", *flags, "--watch")
    lines, exited, rc, err = run_until(tmp_path, schema, full, done)
    assert not exited, f"watch mode exited early rc={rc} stderr={err!r}"
    return lines


PREFIX_FLAGS = ("--secondary-store-key-prefix", "myapp",
                "--secondary-store-key-separator", ":")


def test_secondary_prefix_monitoring_uses_composed_keys(tmp_path, stores):
    stores.secondary_entries.update({"myapp:ttl": "300", "myapp:max_size": "100"})
    stores.secondary_polls = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "100"),
         "ttl": ("ok", "1"), "max_size": ("ok", "1")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("ok", "100"),
         "ttl": ("ok", "2"), "max_size": ("ok", "2")},
    ]
    base = {"cache.ttl": "300", "cache.max_size": "100"}
    lines = _watch(tmp_path, stores, CACHE_SCHEMA, PREFIX_FLAGS, base, 1)
    seed, config, runtime = split_output(lines)
    assert config == {"cache": {"ttl": 300, "max_size": 100}}
    assert drop_baselines(runtime, base) == [
        ev("cache.ttl", "integer", "300", "600")]
    bodies = stores.batch_bodies()
    assert bodies
    for b in bodies:
        assert sorted(b["keys"]) == ["myapp:max_size", "myapp:ttl"]


def test_example_resilient_secondary_reads(tmp_path, stores):
    stores.secondary_entries.update({"myapp:ttl": "300", "myapp:max_size": "100"})
    stores.secondary_polls = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "100")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("ok", "200")},
    ]
    base = {"cache.ttl": "300", "cache.max_size": "100"}
    lines = _watch(tmp_path, stores, CACHE_SCHEMA, PREFIX_FLAGS, base, 2)
    seed, config, runtime = split_output(lines)
    assert drop_baselines(runtime, base) == [
        ev("cache.ttl", "integer", "300", "600"),
        ev("cache.max_size", "integer", "100", "200"),
    ]


def test_resilient_reads_recovery_with_same_value_emits_nothing(tmp_path, stores):
    stores.secondary_entries.update({"myapp:ttl": "300", "myapp:max_size": "100"})
    stores.secondary_polls = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "100")},
        {"myapp:ttl": ("error", "timeout"), "myapp:max_size": ("error", "boom")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("error", "boom")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "100")},
        {"myapp:ttl": ("ok", "301"), "myapp:max_size": ("ok", "100")},
    ]
    base = {"cache.ttl": "300", "cache.max_size": "100"}
    lines = _watch(tmp_path, stores, CACHE_SCHEMA, PREFIX_FLAGS, base, 1)
    seed, config, runtime = split_output(lines)
    assert drop_baselines(runtime, base) == [
        ev("cache.ttl", "integer", "300", "301")]


def test_resilient_reads_without_prefix(tmp_path, stores):
    stores.secondary_entries.update({"ttl": "300", "max_size": "100"})
    stores.secondary_polls = [
        {"ttl": ("ok", "300"), "max_size": ("ok", "100")},
        {"ttl": ("error", "x"), "max_size": ("ok", "150")},
        {"ttl": ("ok", "400"), "max_size": ("error", "y")},
        {"ttl": ("ok", "400"), "max_size": ("ok", "150")},
    ]
    base = {"cache.ttl": "300", "cache.max_size": "100"}
    lines = _watch(tmp_path, stores, CACHE_SCHEMA, (), base, 2)
    seed, config, runtime = split_output(lines)
    assert drop_baselines(runtime, base) == [
        ev("cache.max_size", "integer", "100", "150"),
        ev("cache.ttl", "integer", "300", "400"),
    ]


def test_resilient_reads_parse_failure_still_skipped(tmp_path, stores):
    schema = {"p": {"type": "port", "default": "1", "secondary-store": "p"},
              "q": {"type": "integer", "default": "1", "secondary-store": "q"}}
    stores.secondary_polls = [
        {"myapp:p": ("ok", "100"), "myapp:q": ("ok", "1")},
        {"myapp:p": ("ok", "70000"), "myapp:q": ("error", "down")},
        {"myapp:p": ("ok", "0200"), "myapp:q": ("ok", "2")},
    ]
    base = {"p": "100", "q": "1"}
    lines = _watch(tmp_path, stores, schema, PREFIX_FLAGS, base, 2)
    seed, config, runtime = split_output(lines)
    assert by_path(drop_baselines(runtime, base)) == [
        ev("p", "port", "100", "200"),
        ev("q", "integer", "1", "2"),
    ]
