"""Checkpoint 6: store refinements.

* primary-store folder prefix (--primary-store-prefix)
* secondary-store dynamic key prefixing (--secondary-store-key-prefix /
  --secondary-store-key-separator)
* resilient secondary reads during monitoring

Reuses the in-process fake stores from test_watch_mode (loopback only).
Watch runs terminate deterministically: primary monitoring ends when the
scripted watch responses are exhausted (HTTP 500 -> fatal), secondary polling
is stopped after the fake store has served a given number of batch reads.
"""

from test_watch_mode import (  # noqa: F401
    _sorted, _strip_baseline, assert_setup_failure, cfg, ev, split_output,
    stores, watch_until,
)

POLL = "200ms"


def primary_kv_keys(st):
    return [k for p, k in st.kv_requests if p == "/v1/primary/kv"]


def secondary_kv_keys(st):
    return [k for p, k in st.kv_requests if p == "/v1/secondary/kv"]


# ================================================================ primary prefix

SERVER_SCHEMA = {
    "server": {
        "port": {"type": "integer", "default": "1", "primary-store": "port"},
        "host": {"type": "string", "default": "localhost", "primary-store": "host"},
    }
}


def test_example_5_1_primary_prefix_seed(stores, cfg):
    stores.primary["staging/port"] = ("8080", 3)
    stores.primary["staging/host"] = ("api.example.com", 3)
    # decoys: un-prefixed keys must not be used
    stores.primary["port"] = ("1111", 1)
    stores.primary["host"] = ("wrong.example.com", 1)
    r = cfg(SERVER_SCHEMA, flags=["--primary-store", stores.url,
                                  "--primary-store-prefix", "staging"])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"server": {"port": 8080, "host": "api.example.com"}}]
    assert sorted(set(primary_kv_keys(stores))) == ["staging/host", "staging/port"]


def test_primary_without_prefix_uses_key_as_is(stores, cfg):
    schema = {"p": {"type": "string", "default": "d", "primary-store": "/lead/key"}}
    stores.primary["/lead/key"] = ("as-is", 1)
    stores.primary["lead/key"] = ("stripped", 1)
    r = cfg(schema, flags=["--primary-store", stores.url])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"p": "as-is"}]
    assert primary_kv_keys(stores) == ["/lead/key"]


def test_primary_prefix_slashes_are_normalized(stores, cfg):
    schema = {"p": {"type": "string", "default": "d", "primary-store": "/port"}}
    stores.primary["staging/port"] = ("composed", 1)
    r = cfg(schema, flags=["--primary-store", stores.url,
                           "--primary-store-prefix", "/staging/"])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"p": "composed"}]
    assert primary_kv_keys(stores) == ["staging/port"]


def test_primary_multi_segment_prefix(stores, cfg):
    schema = {"p": {"type": "string", "default": "d", "primary-store": "db/url"}}
    stores.primary["env/prod/db/url"] = ("pg://x", 1)
    r = cfg(schema, flags=["--primary-store", stores.url,
                           "--primary-store-prefix", "env/prod/"])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"p": "pg://x"}]
    assert primary_kv_keys(stores) == ["env/prod/db/url"]


def test_primary_prefix_of_only_slashes_inserts_no_separator(stores, cfg):
    schema = {"p": {"type": "string", "default": "d", "primary-store": "/port"}}
    stores.primary["port"] = ("bare", 1)
    r = cfg(schema, flags=["--primary-store", stores.url,
                           "--primary-store-prefix", "//"])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"p": "bare"}]
    assert primary_kv_keys(stores) == ["port"]


def test_primary_prefix_missing_composed_key_falls_back(stores, cfg):
    stores.primary["port"] = ("1111", 1)  # un-prefixed key exists, composed one not
    r = cfg(SERVER_SCHEMA, flags=["--primary-store", stores.url,
                                  "--primary-store-prefix", "staging"])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"server": {"port": 1, "host": "localhost"}}]


def test_primary_prefix_equals_form(stores, cfg):
    stores.primary["staging/port"] = ("8080", 3)
    r = cfg(SERVER_SCHEMA, flags=["--primary-store", stores.url,
                                  "--primary-store-prefix=staging"])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"server": {"port": 8080, "host": "localhost"}}]


def test_primary_prefix_does_not_affect_secondary_keys(stores, cfg):
    schema = {"a": {"type": "string", "default": "d", "primary-store": "k"},
              "b": {"type": "string", "default": "d", "secondary-store": "k"}}
    stores.primary["staging/k"] = ("P", 1)
    stores.secondary["k"] = "S"
    r = cfg(schema, flags=["--primary-store", stores.url,
                           "--primary-store-prefix", "staging",
                           "--secondary-store", stores.url])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"a": "P", "b": "S"}]
    assert secondary_kv_keys(stores) == ["k"]


# ================================================================ primary prefix watch

def test_example_5_3_prefixed_primary_monitoring(stores, cfg):
    stores.primary["staging/port"] = ("8080", 3)
    stores.primary["staging/host"] = ("api.example.com", 3)
    stores.add_watch(1, [("staging/port", "9090", 5)])
    r = cfg(SERVER_SCHEMA, flags=["--primary-store", stores.url,
                                  "--primary-store-prefix", "staging", "--watch"])
    assert r.returncode != 0  # watch script exhausted -> fatal
    seed, config, runtime = split_output(r.lines)
    assert _sorted(seed) == _sorted([
        ev("server.port", "integer", "", "8080"),
        ev("server.host", "string", "", "api.example.com"),
    ])
    assert config == {"server": {"port": 8080, "host": "api.example.com"}}
    assert runtime == [ev("server.port", "integer", "8080", "9090")]


def test_prefixed_watch_request_uses_composed_keys(stores, cfg):
    stores.add_watch(1, [])
    r = cfg(SERVER_SCHEMA, flags=["--primary-store", stores.url,
                                  "--primary-store-prefix", "/staging/", "--watch"])
    assert r.returncode != 0
    assert len(stores.watch_requests) >= 1
    for q in stores.watch_requests:
        assert sorted(q["key"]) == ["staging/host", "staging/port"]


def test_prefixed_watch_ignores_unrelated_and_uncomposed_keys(stores, cfg):
    stores.primary["staging/port"] = ("8080", 3)
    stores.add_watch(1, [("staging/other", "x", 9),
                         ("port", "7070", 10),
                         ("staging/host", "h2", 4)])
    r = cfg(SERVER_SCHEMA, flags=["--primary-store", stores.url,
                                  "--primary-store-prefix", "staging", "--watch"])
    assert r.returncode != 0
    _, config, runtime = split_output(r.lines)
    assert config == {"server": {"port": 8080, "host": "localhost"}}
    assert runtime == [ev("server.host", "string", "localhost", "h2")]


def test_prefixed_watch_version_enforcement(stores, cfg):
    stores.primary["staging/port"] = ("8080", 3)
    stores.add_watch(1, [("staging/port", "7000", 3)])   # not newer: discarded
    stores.add_watch(2, [("staging/port", "9090", 5)])
    stores.add_watch(3, [("staging/port", "6000", 4)])   # older: discarded
    r = cfg(SERVER_SCHEMA, flags=["--primary-store", stores.url,
                                  "--primary-store-prefix", "staging", "--watch"])
    assert r.returncode != 0
    _, _, runtime = split_output(r.lines)
    assert runtime == [ev("server.port", "integer", "8080", "9090")]


# ================================================================ secondary prefix seed

CACHE_SCHEMA = {
    "cache": {
        "ttl": {"type": "integer", "default": "1", "secondary-store": "ttl"},
        "max_size": {"type": "integer", "default": "2", "secondary-store": "max_size"},
    }
}


def _secondary_seed(stores, cfg, prefix, sep, composed_ttl, composed_max):
    stores.secondary[composed_ttl] = "300"
    stores.secondary[composed_max] = "1000"
    stores.secondary["ttl"] = "11"        # decoys
    stores.secondary["max_size"] = "22"
    flags = ["--secondary-store", stores.url,
             "--secondary-store-key-prefix", prefix,
             "--secondary-store-key-separator", sep]
    r = cfg(CACHE_SCHEMA, flags=flags)
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"cache": {"ttl": 300, "max_size": 1000}}]
    assert sorted(set(secondary_kv_keys(stores))) == sorted([composed_ttl, composed_max])


def test_example_5_2_secondary_prefix_colon(stores, cfg):
    _secondary_seed(stores, cfg, "myapp", ":", "myapp:ttl", "myapp:max_size")


def test_example_5_2_secondary_prefix_dot(stores, cfg):
    _secondary_seed(stores, cfg, "myapp", ".", "myapp.ttl", "myapp.max_size")


def test_secondary_multichar_separator_used_exactly(stores, cfg):
    _secondary_seed(stores, cfg, "myapp", " :: ", "myapp :: ttl", "myapp :: max_size")


def test_secondary_empty_separator_concatenates(stores, cfg):
    _secondary_seed(stores, cfg, "myapp", "", "myappttl", "myappmax_size")


def test_secondary_empty_prefix_uses_keys_as_is(stores, cfg):
    stores.secondary["ttl"] = "300"
    stores.secondary["max_size"] = "1000"
    r = cfg(CACHE_SCHEMA, flags=["--secondary-store", stores.url,
                                 "--secondary-store-key-prefix", "",
                                 "--secondary-store-key-separator", ":"])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"cache": {"ttl": 300, "max_size": 1000}}]
    assert sorted(set(secondary_kv_keys(stores))) == ["max_size", "ttl"]


def test_secondary_separator_without_prefix_uses_keys_as_is(stores, cfg):
    stores.secondary["ttl"] = "300"
    stores.secondary["max_size"] = "1000"
    r = cfg(CACHE_SCHEMA, flags=["--secondary-store", stores.url,
                                 "--secondary-store-key-separator", ":"])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"cache": {"ttl": 300, "max_size": 1000}}]
    assert sorted(set(secondary_kv_keys(stores))) == ["max_size", "ttl"]


def test_secondary_prefix_without_separator_fails_setup(stores, cfg):
    stores.secondary["myapp:ttl"] = "300"
    r = cfg(CACHE_SCHEMA, flags=["--secondary-store", stores.url,
                                 "--secondary-store-key-prefix", "myapp"])
    assert_setup_failure(r, stores)


def test_secondary_prefix_without_separator_fails_setup_in_watch(stores, cfg):
    r = cfg(CACHE_SCHEMA, flags=["--secondary-store", stores.url,
                                 "--secondary-store-key-prefix", "myapp",
                                 "--secondary-store-poll-interval", POLL, "--watch"])
    assert_setup_failure(r, stores)


def test_secondary_prefix_does_not_affect_primary_keys(stores, cfg):
    schema = {"a": {"type": "string", "default": "d", "primary-store": "k"},
              "b": {"type": "string", "default": "d", "secondary-store": "k"}}
    stores.primary["k"] = ("P", 1)
    stores.secondary["myapp:k"] = "S"
    r = cfg(schema, flags=["--primary-store", stores.url,
                           "--secondary-store", stores.url,
                           "--secondary-store-key-prefix", "myapp",
                           "--secondary-store-key-separator", ":"])
    assert r.returncode == 0, r.stderr
    assert r.lines == [{"a": "P", "b": "S"}]
    assert primary_kv_keys(stores) == ["k"]


# ================================================================ secondary prefix watch

PREFIX_FLAGS = ["--secondary-store-key-prefix", "myapp",
                "--secondary-store-key-separator", ":"]


def _watch_cache(stores, watch_until, extra_polls=2):
    n = len(stores.batch_script) + extra_polls
    return watch_until(CACHE_SCHEMA,
                       ["--secondary-store", stores.url, *PREFIX_FLAGS,
                        "--secondary-store-poll-interval", POLL, "--watch"],
                       lambda: stores.batch_count() >= n)


FIRST = {"cache.ttl": "300", "cache.max_size": "1000"}


def _seed_cache(stores):
    stores.secondary["myapp:ttl"] = "300"
    stores.secondary["myapp:max_size"] = "1000"


def test_prefixed_secondary_polling_uses_composed_keys(stores, watch_until):
    _seed_cache(stores)
    stores.batch_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("ok", "450"), "myapp:max_size": ("ok", "1000")},
    ]
    r = _watch_cache(stores, watch_until)
    assert r.reached, (r.stdout, r.stderr)
    for body in stores.batch_requests:
        assert sorted(body["keys"]) == ["myapp:max_size", "myapp:ttl"]
    seed, config, runtime = split_output(r.lines)
    assert config == {"cache": {"ttl": 300, "max_size": 1000}}
    assert _strip_baseline(runtime, FIRST) == [ev("cache.ttl", "integer", "300", "450")]


# ================================================================ resilient reads

def test_example_5_4_resilient_secondary_reads(stores, watch_until):
    _seed_cache(stores)
    stores.batch_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("ok", "2000")},
    ]
    r = _watch_cache(stores, watch_until)
    assert r.reached, (r.stdout, r.stderr)
    assert r.returncode is not None
    _, config, runtime = split_output(r.lines)
    assert config == {"cache": {"ttl": 300, "max_size": 1000}}
    assert _strip_baseline(runtime, FIRST) == [
        ev("cache.ttl", "integer", "300", "600"),
        ev("cache.max_size", "integer", "1000", "2000"),
    ]


def test_failed_cycles_preserve_last_successful_value(stores, watch_until):
    _seed_cache(stores)
    stores.batch_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("error", "timeout")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},  # same: no event
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("error", "timeout")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1500")},
    ]
    r = _watch_cache(stores, watch_until)
    assert r.reached, (r.stdout, r.stderr)
    _, _, runtime = split_output(r.lines)
    assert _strip_baseline(runtime, FIRST) == [
        ev("cache.max_size", "integer", "1000", "1500"),
    ]


def test_first_key_failure_does_not_block_later_keys(stores, watch_until):
    _seed_cache(stores)
    stores.batch_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("error", "network error"), "myapp:max_size": ("ok", "4000")},
        {"myapp:ttl": ("ok", "700"), "myapp:max_size": ("ok", "4000")},
    ]
    r = _watch_cache(stores, watch_until)
    assert r.reached, (r.stdout, r.stderr)
    _, _, runtime = split_output(r.lines)
    assert _strip_baseline(runtime, FIRST) == [
        ev("cache.max_size", "integer", "1000", "4000"),
        ev("cache.ttl", "integer", "300", "700"),
    ]


def test_all_keys_failing_for_a_cycle_does_not_stop_monitoring(stores, watch_until):
    _seed_cache(stores)
    stores.batch_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("error", "down"), "myapp:max_size": ("error", "down")},
        {"myapp:ttl": ("error", "down"), "myapp:max_size": ("error", "down")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1001")},
    ]
    r = _watch_cache(stores, watch_until)
    assert r.reached, (r.stdout, r.stderr)
    _, _, runtime = split_output(r.lines)
    assert _strip_baseline(runtime, FIRST) == [
        ev("cache.max_size", "integer", "1000", "1001"),
    ]


def test_parse_failure_during_monitoring_still_skipped(stores, watch_until):
    _seed_cache(stores)
    stores.batch_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("ok", "not-int"), "myapp:max_size": ("ok", "1200")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1200")},
    ]
    r = _watch_cache(stores, watch_until)
    assert r.reached, (r.stdout, r.stderr)
    _, _, runtime = split_output(r.lines)
    assert _strip_baseline(runtime, FIRST) == [
        ev("cache.max_size", "integer", "1000", "1200"),
    ]
