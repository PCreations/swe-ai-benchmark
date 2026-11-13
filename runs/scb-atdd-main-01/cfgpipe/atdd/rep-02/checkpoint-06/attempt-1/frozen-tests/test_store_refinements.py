"""Acceptance tests for store refinements: primary-store folder prefix,
secondary-store dynamic key prefixing and resilient secondary reads."""

import pytest

from conftest import assert_failure
from test_watch_secondary import (  # noqa: F401
    FakeStores, by_path, cli, ev, read_seed, stores, watch,
    _runtime_without_baseline,
)


def ok(res):
    assert res.returncode == 0, f"rc={res.returncode} stderr={res.stderr!r}"
    import json
    return json.loads(res.stdout)


def primary_get_keys(stores):
    with stores.lock:
        return [qs.get("key", [None])[0] for m, p, qs in stores.requests
                if m == "GET" and p == "/v1/primary/kv"]


def secondary_get_keys(stores):
    with stores.lock:
        return [qs.get("key", [None])[0] for m, p, qs in stores.requests
                if m == "GET" and p == "/v1/secondary/kv"]


SERVER_PRIMARY = {
    "server": {
        "port": {"type": "integer", "primary-store": "port"},
        "host": {"type": "string", "primary-store": "host"},
    }
}


# ================================================================== primary prefix: seed

def test_example_primary_prefix_seed(cli, stores):
    stores.primary["staging/port"] = ("8080", 3)
    stores.primary["staging/host"] = ("api.example.com", 3)
    stores.primary["port"] = ("1", 1)
    stores.primary["host"] = ("wrong", 1)
    res = cli(SERVER_PRIMARY, flags=["--primary-store", stores.url,
                                     "--primary-store-prefix", "staging"])
    assert ok(res) == {"server": {"port": 8080, "host": "api.example.com"}}
    assert sorted(set(primary_get_keys(stores))) == ["staging/host", "staging/port"]


def test_primary_without_prefix_keys_as_is(cli, stores):
    stores.primary["port"] = ("1234", 1)
    stores.primary["host"] = ("h", 1)
    res = cli(SERVER_PRIMARY, flags=["--primary-store", stores.url])
    assert ok(res) == {"server": {"port": 1234, "host": "h"}}
    assert sorted(set(primary_get_keys(stores))) == ["host", "port"]


@pytest.mark.parametrize("prefix", ["/staging/", "staging/", "/staging", "//staging//"])
def test_primary_prefix_slashes_stripped(cli, stores, prefix):
    schema = {"p": {"type": "integer", "primary-store": "/port"}}
    stores.primary["staging/port"] = ("7", 1)
    res = cli(schema, flags=["--primary-store", stores.url, "--primary-store-prefix", prefix])
    assert ok(res) == {"p": 7}
    assert set(primary_get_keys(stores)) == {"staging/port"}


@pytest.mark.parametrize("prefix", ["/", "//", ""])
def test_primary_prefix_empty_after_strip_no_separator(cli, stores, prefix):
    schema = {"p": {"type": "integer", "primary-store": "/svc/port"}}
    stores.primary["svc/port"] = ("9", 1)
    res = cli(schema, flags=["--primary-store", stores.url, "--primary-store-prefix", prefix])
    assert ok(res) == {"p": 9}
    assert set(primary_get_keys(stores)) == {"svc/port"}


def test_primary_prefix_nested_folders(cli, stores):
    schema = {"p": {"type": "string", "primary-store": "db/url"}}
    stores.primary["env/eu/db/url"] = ("pg://x", 1)
    res = cli(schema, flags=["--primary-store", stores.url,
                             "--primary-store-prefix", "/env/eu/"])
    assert ok(res) == {"p": "pg://x"}
    assert set(primary_get_keys(stores)) == {"env/eu/db/url"}


def test_primary_prefix_missing_composed_key_falls_through(cli, stores):
    schema = {"p": {"type": "integer", "default": "5", "primary-store": "port"}}
    stores.primary["port"] = ("1", 1)  # un-prefixed key must not be used
    res = cli(schema, flags=["--primary-store", stores.url, "--primary-store-prefix", "staging"])
    assert ok(res) == {"p": 5}


def test_primary_prefix_does_not_affect_secondary(cli, stores):
    schema = {"s": {"type": "string", "secondary-store": "name"}}
    stores.secondary["name"] = "v"
    res = cli(schema, flags=["--primary-store", stores.url, "--primary-store-prefix", "staging",
                             "--secondary-store", stores.url])
    assert ok(res) == {"s": "v"}
    assert secondary_get_keys(stores) == ["name"]


# ================================================================== primary prefix: watch

def test_example_primary_prefix_watch(watch, stores):
    stores.primary["staging/port"] = ("8080", 3)
    stores.primary["staging/host"] = ("api.example.com", 3)
    stores.watch_script = {
        0: (1, [("staging/port", "9090", 5)]),
    }
    wp = watch(SERVER_PRIMARY, flags=["--primary-store", stores.url,
                                      "--primary-store-prefix", "staging", "--watch"])
    events, config = read_seed(wp, 2)
    assert by_path(events) == [
        ev("server.host", "string", "", "api.example.com"),
        ev("server.port", "integer", "", "8080"),
    ]
    assert config == {"server": {"port": 8080, "host": "api.example.com"}}
    assert wp.next_json() == ev("server.port", "integer", "8080", "9090")
    with stores.lock:
        reqs = list(stores.watch_requests)
    for r in reqs:
        assert sorted(r["keys"]) == ["staging/host", "staging/port"]


def test_primary_prefix_watch_stale_version_discarded(watch, stores):
    stores.primary["staging/port"] = ("8080", 3)
    stores.primary["staging/host"] = ("h", 3)
    stores.watch_script = {
        0: (1, [("staging/port", "1111", 2)]),
        1: (2, [("staging/port", "9090", 5)]),
    }
    wp = watch(SERVER_PRIMARY, flags=["--primary-store", stores.url,
                                      "--primary-store-prefix", "staging", "--watch"])
    read_seed(wp, 2)
    assert wp.next_json() == ev("server.port", "integer", "8080", "9090")


def test_primary_prefix_watch_unrelated_keys_ignored(watch, stores):
    stores.primary["staging/port"] = ("8080", 3)
    stores.primary["staging/host"] = ("h", 3)
    stores.watch_script = {
        0: (1, [("staging/other", "x", 10), ("port", "1", 10), ("prod/port", "2", 10)]),
        1: (2, [("staging/host", "h2", 11)]),
    }
    wp = watch(SERVER_PRIMARY, flags=["--primary-store", stores.url,
                                      "--primary-store-prefix", "staging", "--watch"])
    read_seed(wp, 2)
    assert wp.next_json() == ev("server.host", "string", "h", "h2")
    assert wp.proc.poll() is None


def test_primary_prefix_watch_slash_normalization(watch, stores):
    schema = {"svc": {"port": {"type": "integer", "default": "1", "primary-store": "/svc/port"}}}
    stores.watch_script = {0: (1, [("env/svc/port", "42", 1)])}
    wp = watch(schema, flags=["--primary-store", stores.url,
                              "--primary-store-prefix", "/env/", "--watch"])
    read_seed(wp, 1)
    assert wp.next_json() == ev("svc.port", "integer", "1", "42")


# ================================================================== secondary key prefix: seed

CACHE_SCHEMA = {
    "cache": {
        "ttl": {"type": "integer", "secondary-store": "ttl"},
        "max_size": {"type": "integer", "default": "1", "secondary-store": "max_size"},
    }
}


@pytest.mark.parametrize("sep,composed", [(":", "myapp:ttl"), (".", "myapp.ttl"),
                                          ("::", "myapp::ttl"), ("", "myappttl")])
def test_example_secondary_key_prefix(cli, stores, sep, composed):
    schema = {"cache": {"ttl": {"type": "integer", "secondary-store": "ttl"}}}
    stores.secondary[composed] = "300"
    stores.secondary["ttl"] = "1"
    res = cli(schema, flags=["--secondary-store", stores.url,
                             "--secondary-store-key-prefix", "myapp",
                             "--secondary-store-key-separator", sep])
    assert ok(res) == {"cache": {"ttl": 300}}
    assert secondary_get_keys(stores) == [composed]


def test_secondary_without_prefix_keys_as_is(cli, stores):
    stores.secondary["ttl"] = "5"
    res = cli(CACHE_SCHEMA, flags=["--secondary-store", stores.url])
    assert ok(res) == {"cache": {"ttl": 5, "max_size": 1}}
    assert sorted(secondary_get_keys(stores)) == ["max_size", "ttl"]


def test_secondary_empty_prefix_means_no_prefix(cli, stores):
    stores.secondary["ttl"] = "5"
    res = cli(CACHE_SCHEMA, flags=["--secondary-store", stores.url,
                                   "--secondary-store-key-prefix", "",
                                   "--secondary-store-key-separator", ":"])
    assert ok(res) == {"cache": {"ttl": 5, "max_size": 1}}
    assert sorted(secondary_get_keys(stores)) == ["max_size", "ttl"]


def test_secondary_separator_without_prefix_keys_as_is(cli, stores):
    stores.secondary["ttl"] = "5"
    res = cli(CACHE_SCHEMA, flags=["--secondary-store", stores.url,
                                   "--secondary-store-key-separator", ":"])
    assert ok(res) == {"cache": {"ttl": 5, "max_size": 1}}
    assert sorted(secondary_get_keys(stores)) == ["max_size", "ttl"]


def test_secondary_prefix_without_separator_fails(cli, stores):
    stores.secondary["myapp:ttl"] = "5"
    stores.secondary["ttl"] = "5"
    res = cli(CACHE_SCHEMA, flags=["--secondary-store", stores.url,
                                   "--secondary-store-key-prefix", "myapp"])
    assert_failure(res)
    assert secondary_get_keys(stores) == []


def test_secondary_prefix_missing_composed_falls_through(cli, stores):
    stores.secondary["myapp:ttl"] = "10"
    stores.secondary["max_size"] = "999"  # un-prefixed key must not be used
    res = cli(CACHE_SCHEMA, flags=["--secondary-store", stores.url,
                                   "--secondary-store-key-prefix", "myapp",
                                   "--secondary-store-key-separator", ":"])
    assert ok(res) == {"cache": {"ttl": 10, "max_size": 1}}


def test_secondary_prefix_does_not_affect_primary(cli, stores):
    schema = {"p": {"type": "string", "primary-store": "name"}}
    stores.primary["name"] = ("v", 1)
    res = cli(schema, flags=["--primary-store", stores.url, "--secondary-store", stores.url,
                             "--secondary-store-key-prefix", "myapp",
                             "--secondary-store-key-separator", ":"])
    assert ok(res) == {"p": "v"}
    assert primary_get_keys(stores) == ["name"]


# ================================================================== secondary key prefix: watch

def test_secondary_prefix_watch_polls_composed_keys(watch, stores):
    stores.secondary.update({"myapp:ttl": "300", "myapp:max_size": "100"})
    stores.poll_script = [
        {"myapp:ttl": "300", "myapp:max_size": "100"},
        {"myapp:ttl": "450", "myapp:max_size": "100", "ttl": "1"},
    ]
    wp = watch(CACHE_SCHEMA, flags=["--secondary-store", stores.url,
                                    "--secondary-store-poll-interval", "1s",
                                    "--secondary-store-key-prefix", "myapp",
                                    "--secondary-store-key-separator", ":", "--watch"])
    events, config = read_seed(wp, 2)
    assert config == {"cache": {"ttl": 300, "max_size": 100}}
    runtime = []
    while not (runtime and runtime[-1].get("current") == "450"):
        runtime.append(wp.next_json())
        assert len(runtime) <= 4, runtime
    rest = _runtime_without_baseline(runtime, {"cache.ttl": "300", "cache.max_size": "100"})
    assert rest == [ev("cache.ttl", "integer", "300", "450")]
    with stores.lock:
        polls = list(stores.poll_requests)
    for keys in polls:
        assert sorted(keys) == ["myapp:max_size", "myapp:ttl"]


# ================================================================== resilient secondary reads

def _cache_watch(watch, stores):
    return watch(CACHE_SCHEMA, flags=["--secondary-store", stores.url,
                                      "--secondary-store-poll-interval", "1s",
                                      "--secondary-store-key-prefix", "myapp",
                                      "--secondary-store-key-separator", ":", "--watch"])


def test_example_resilient_secondary_reads(watch, stores):
    stores.secondary.update({"myapp:ttl": "300", "myapp:max_size": "100"})
    stores.poll_script = [
        {"myapp:ttl": "300", "myapp:max_size": "100"},
        {"myapp:ttl": "600", "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": "600", "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": "600", "myapp:max_size": "200"},
    ]
    wp = _cache_watch(watch, stores)
    read_seed(wp, 2)
    runtime = []
    while not (runtime and runtime[-1].get("current") == "200"):
        runtime.append(wp.next_json())
        assert len(runtime) <= 5, runtime
    rest = _runtime_without_baseline(runtime, {"cache.ttl": "300", "cache.max_size": "100"})
    assert rest == [
        ev("cache.ttl", "integer", "300", "600"),
        ev("cache.max_size", "integer", "100", "200"),
    ]
    assert wp.proc.poll() is None


def test_resilient_failed_key_recovers_same_value_no_event(watch, stores):
    stores.secondary.update({"myapp:ttl": "300", "myapp:max_size": "100"})
    stores.poll_script = [
        {"myapp:ttl": "300", "myapp:max_size": "100"},
        {"myapp:ttl": "300", "myapp:max_size": ("error", "timeout")},
        {"myapp:ttl": "300", "myapp:max_size": "100"},
        {"myapp:ttl": "301", "myapp:max_size": "100"},
    ]
    wp = _cache_watch(watch, stores)
    read_seed(wp, 2)
    runtime = []
    while not (runtime and runtime[-1].get("current") == "301"):
        runtime.append(wp.next_json())
        assert len(runtime) <= 4, runtime
    rest = _runtime_without_baseline(runtime, {"cache.ttl": "300", "cache.max_size": "100"})
    assert rest == [ev("cache.ttl", "integer", "300", "301")]


def test_resilient_all_keys_failing_then_recover(watch, stores):
    stores.secondary.update({"myapp:ttl": "300", "myapp:max_size": "100"})
    stores.poll_script = [
        {"myapp:ttl": "300", "myapp:max_size": "100"},
        {"myapp:ttl": ("error", "down"), "myapp:max_size": ("error", "down")},
        {"myapp:ttl": ("error", "down"), "myapp:max_size": ("error", "down")},
        {"myapp:ttl": "700", "myapp:max_size": "100"},
    ]
    wp = _cache_watch(watch, stores)
    read_seed(wp, 2)
    runtime = []
    while not (runtime and runtime[-1].get("current") == "700"):
        runtime.append(wp.next_json())
        assert len(runtime) <= 4, runtime
    rest = _runtime_without_baseline(runtime, {"cache.ttl": "300", "cache.max_size": "100"})
    assert rest == [ev("cache.ttl", "integer", "300", "700")]
    assert wp.proc.poll() is None


def test_resilient_error_before_first_success(watch, stores):
    """A key failing from the very first poll still produces events once it
    succeeds with a value different from the seeded one."""
    stores.secondary.update({"myapp:ttl": "300", "myapp:max_size": "100"})
    stores.poll_script = [
        {"myapp:ttl": "300", "myapp:max_size": ("error", "boom")},
        {"myapp:ttl": "300", "myapp:max_size": ("error", "boom")},
        {"myapp:ttl": "300", "myapp:max_size": "150"},
    ]
    wp = _cache_watch(watch, stores)
    read_seed(wp, 2)
    runtime = []
    while not (runtime and runtime[-1].get("current") == "150"):
        runtime.append(wp.next_json())
        assert len(runtime) <= 3, runtime
    rest = _runtime_without_baseline(runtime, {"cache.ttl": "300"})
    assert rest == [ev("cache.max_size", "integer", "100", "150")]
