"""Acceptance tests for checkpoint 6: store refinements.

- Primary-store folder prefix (--primary-store-prefix), seed + watch.
- Secondary-store dynamic key prefixing (--secondary-store-key-prefix /
  --secondary-store-key-separator), seed + polling.
- Resilient secondary reads: a per-key read failure during polling does not
  block other keys nor stop monitoring; last successful values are preserved.

Fake stores are in-process HTTP servers (see test_watch_secondary). Runtime
behaviour is scripted per request, never per wall-clock time; absence of an
event is verified with a later sentinel event.
"""
import pytest

from test_watch_secondary import (  # noqa: F401  (fixtures)
    _collect_until,
    _drop_baseline,
    _key,
    assert_failure,
    ev,
    run,
    store,
    watch,
)


def _primary_lookup_keys(store):
    with store.lock:
        return sorted(r[2]["key"][0] for r in store.requests
                      if r[1] == "/v1/primary/kv")


def _secondary_lookup_keys(store):
    with store.lock:
        return sorted(r[2]["key"][0] for r in store.requests
                      if r[1] == "/v1/secondary/kv")


PRIMARY_SCHEMA = {
    "server": {
        "port": {"type": "integer", "default": "1", "primary-store": "port"},
        "host": {"type": "string", "default": "localhost", "primary-store": "host"},
    }
}


# ---------------------------------------------------------------- primary prefix: seed


def test_example_primary_store_prefix(run, store):
    store.primary["staging/port"] = ("8080", 3)
    store.primary["staging/host"] = ("api.example.com", 4)
    # Unprefixed keys must not be used.
    store.primary["port"] = ("1111", 1)
    store.primary["host"] = ("wrong.example.com", 1)
    res = run(PRIMARY_SCHEMA, flags=["--primary-store", store.url,
                                     "--primary-store-prefix", "staging"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"server": {"port": 8080, "host": "api.example.com"}}
    assert _primary_lookup_keys(store) == ["staging/host", "staging/port"]


def test_primary_without_prefix_uses_keys_as_is(run, store):
    store.primary["port"] = ("8080", 3)
    store.primary["host"] = ("plain.example.com", 4)
    res = run(PRIMARY_SCHEMA, flags=["--primary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"server": {"port": 8080, "host": "plain.example.com"}}
    assert _primary_lookup_keys(store) == ["host", "port"]


@pytest.mark.parametrize("prefix,key,expected", [
    ("staging", "port", "staging/port"),
    ("/staging", "port", "staging/port"),
    ("staging/", "port", "staging/port"),
    ("/staging/", "/port", "staging/port"),
    ("staging", "/port", "staging/port"),
    ("env/staging", "svc/port", "env/staging/svc/port"),
    ("/env/staging/", "/svc/port", "env/staging/svc/port"),
    ("/", "port", "port"),
    ("/", "/port", "port"),
])
def test_primary_prefix_composition(run, store, prefix, key, expected):
    store.primary[expected] = ("8080", 3)
    schema = {"server": {"port": {"type": "integer", "default": "1", "primary-store": key}}}
    res = run(schema, flags=["--primary-store", store.url, "--primary-store-prefix", prefix])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"server": {"port": 8080}}
    assert _primary_lookup_keys(store) == [expected]


def test_primary_prefix_missing_key_falls_through(run, store):
    store.primary["staging/host"] = ("api.example.com", 4)
    store.primary["port"] = ("1111", 1)   # unprefixed: ignored
    res = run(PRIMARY_SCHEMA, flags=["--primary-store", store.url,
                                     "--primary-store-prefix", "staging"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"server": {"port": 1, "host": "api.example.com"}}


def test_primary_prefix_parse_failure_names_schema_path(run, store):
    store.primary["staging/port"] = ("not-a-number", 3)
    res = run(PRIMARY_SCHEMA, flags=["--primary-store", store.url,
                                     "--primary-store-prefix", "staging"])
    assert_failure(res)
    assert "server.port" in res.stderr


def test_primary_prefix_does_not_affect_secondary_keys(run, store):
    store.secondary["ttl"] = "300"
    store.primary["staging/port"] = ("8080", 3)
    schema = {
        "port": {"type": "integer", "primary-store": "port"},
        "ttl": {"type": "integer", "secondary-store": "ttl"},
    }
    res = run(schema, flags=["--primary-store", store.url, "--primary-store-prefix", "staging",
                             "--secondary-store", store.url])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": 8080, "ttl": 300}
    assert _secondary_lookup_keys(store) == ["ttl"]


# ---------------------------------------------------------------- primary prefix: watch


def test_example_primary_prefix_monitoring(watch, store):
    store.primary["staging/port"] = ("8080", 3)
    store.primary["staging/host"] = ("api.example.com", 3)
    store.watch_script = [[("staging/port", "9090", 5)]]
    w = watch(PRIMARY_SCHEMA, flags=["--primary-store", store.url,
                                     "--primary-store-prefix", "staging", "--watch"])
    seeds, config = w.read_initial(2)
    assert sorted(map(_key, seeds)) == sorted(map(_key, [
        ev("server.port", "integer", "", "8080"),
        ev("server.host", "string", "", "api.example.com"),
    ]))
    assert config == {"server": {"port": 8080, "host": "api.example.com"}}
    assert w.next_json() == ev("server.port", "integer", "8080", "9090")
    with store.lock:
        log = list(store.watch_log)
    assert log
    assert sorted(log[0]["query"]["key"]) == ["staging/host", "staging/port"]


def test_primary_prefix_monitoring_stale_version_ignored(watch, store):
    store.primary["staging/port"] = ("8080", 3)
    store.primary["staging/host"] = ("api.example.com", 3)
    store.watch_script = [
        [("staging/port", "7000", 3)],          # not newer than tracked: ignored
        [("staging/port", "7001", 2)],          # older: ignored
        [("staging/host", "new.example.com", 4)],   # sentinel
    ]
    w = watch(PRIMARY_SCHEMA, flags=["--primary-store", store.url,
                                     "--primary-store-prefix", "staging", "--watch"])
    w.read_initial(2)
    assert w.next_json() == ev("server.host", "string", "api.example.com", "new.example.com")


def test_primary_prefix_monitoring_unknown_key_in_namespace_ignored(watch, store):
    store.primary["staging/port"] = ("8080", 3)
    store.primary["staging/host"] = ("api.example.com", 3)
    store.watch_script = [
        [("staging/other", "x", 10)],           # under namespace, no parameter
        [("staging/other", "y", 11), ("staging/port", "9090", 5)],
    ]
    w = watch(PRIMARY_SCHEMA, flags=["--primary-store", store.url,
                                     "--primary-store-prefix", "staging", "--watch"])
    w.read_initial(2)
    assert w.next_json() == ev("server.port", "integer", "8080", "9090")
    assert w.proc.poll() is None


def test_primary_prefix_monitoring_normalized_prefix_and_key(watch, store):
    store.primary["staging/svc/port"] = ("8080", 3)
    schema = {"server": {"port": {"type": "integer", "primary-store": "/svc/port"}}}
    store.watch_script = [[("staging/svc/port", "9090", 4)]]
    w = watch(schema, flags=["--primary-store", store.url,
                             "--primary-store-prefix", "/staging/", "--watch"])
    seeds, config = w.read_initial(1)
    assert seeds == [ev("server.port", "integer", "", "8080")]
    assert config == {"server": {"port": 8080}}
    assert w.next_json() == ev("server.port", "integer", "8080", "9090")


# ---------------------------------------------------------------- secondary prefix: seed


CACHE_SCHEMA = {
    "cache": {
        "ttl": {"type": "integer", "default": "1", "secondary-store": "ttl"},
        "max_size": {"type": "integer", "default": "2", "secondary-store": "max_size"},
    }
}


@pytest.mark.parametrize("sep", [":", ".", "::", "/", "-"])
def test_secondary_key_prefix_with_separator(run, store, sep):
    store.secondary[f"myapp{sep}ttl"] = "300"
    store.secondary[f"myapp{sep}max_size"] = "1000"
    store.secondary["ttl"] = "9"         # unprefixed: must not be used
    store.secondary["max_size"] = "9"
    res = run(CACHE_SCHEMA, flags=["--secondary-store", store.url,
                                   "--secondary-store-key-prefix", "myapp",
                                   "--secondary-store-key-separator", sep])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"cache": {"ttl": 300, "max_size": 1000}}
    assert _secondary_lookup_keys(store) == sorted([f"myapp{sep}ttl", f"myapp{sep}max_size"])


def test_secondary_key_prefix_empty_separator_concatenates(run, store):
    store.secondary["myappttl"] = "300"
    store.secondary["myappmax_size"] = "1000"
    res = run(CACHE_SCHEMA, flags=["--secondary-store", store.url,
                                   "--secondary-store-key-prefix", "myapp",
                                   "--secondary-store-key-separator", ""])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"cache": {"ttl": 300, "max_size": 1000}}
    assert _secondary_lookup_keys(store) == ["myappmax_size", "myappttl"]


def test_secondary_empty_key_prefix_uses_keys_as_is(run, store):
    store.secondary["ttl"] = "300"
    store.secondary["max_size"] = "1000"
    res = run(CACHE_SCHEMA, flags=["--secondary-store", store.url,
                                   "--secondary-store-key-prefix", "",
                                   "--secondary-store-key-separator", ":"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"cache": {"ttl": 300, "max_size": 1000}}
    assert _secondary_lookup_keys(store) == ["max_size", "ttl"]


def test_secondary_separator_without_prefix_uses_keys_as_is(run, store):
    store.secondary["ttl"] = "300"
    store.secondary["max_size"] = "1000"
    res = run(CACHE_SCHEMA, flags=["--secondary-store", store.url,
                                   "--secondary-store-key-separator", ":"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"cache": {"ttl": 300, "max_size": 1000}}
    assert _secondary_lookup_keys(store) == ["max_size", "ttl"]


def test_secondary_key_prefix_without_separator_fails_before_resolution(run, store):
    store.secondary["myapp:ttl"] = "300"
    res = run(CACHE_SCHEMA, flags=["--secondary-store", store.url,
                                   "--secondary-store-key-prefix", "myapp"])
    assert_failure(res)
    assert store.requests == []


def test_secondary_key_prefix_without_separator_fails_in_watch_mode(run, store):
    res = run(CACHE_SCHEMA, flags=["--secondary-store", store.url,
                                   "--secondary-store-key-prefix", "myapp",
                                   "--secondary-store-poll-interval", "1s", "--watch"])
    assert_failure(res)
    assert store.requests == []


def test_secondary_key_prefix_missing_key_falls_through(run, store):
    store.secondary["myapp:ttl"] = "300"
    store.secondary["max_size"] = "5000"   # unprefixed: ignored
    res = run(CACHE_SCHEMA, flags=["--secondary-store", store.url,
                                   "--secondary-store-key-prefix", "myapp",
                                   "--secondary-store-key-separator", ":"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"cache": {"ttl": 300, "max_size": 2}}


def test_secondary_key_prefix_does_not_affect_primary_keys(run, store):
    store.primary["port"] = ("8080", 1)
    store.secondary["myapp:ttl"] = "300"
    schema = {
        "port": {"type": "integer", "primary-store": "port"},
        "ttl": {"type": "integer", "secondary-store": "ttl"},
    }
    res = run(schema, flags=["--primary-store", store.url, "--secondary-store", store.url,
                             "--secondary-store-key-prefix", "myapp",
                             "--secondary-store-key-separator", ":"])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"port": 8080, "ttl": 300}
    assert _primary_lookup_keys(store) == ["port"]


def test_both_prefixes_combined(run, store):
    store.primary["staging/port"] = ("8080", 1)
    store.secondary["myapp.ttl"] = "300"
    schema = {
        "server": {"port": {"type": "port", "primary-store": "port"}},
        "cache": {"ttl": {"type": "integer", "secondary-store": "ttl"}},
    }
    res = run(schema, flags=["--primary-store", store.url, "--primary-store-prefix", "staging",
                             "--secondary-store", store.url,
                             "--secondary-store-key-prefix", "myapp",
                             "--secondary-store-key-separator", "."])
    assert res.returncode == 0, res.stderr
    assert res.json() == {"server": {"port": "8080"}, "cache": {"ttl": 300}}


# ---------------------------------------------------------------- secondary prefix: polling


SEC_FLAGS = ["--secondary-store-key-prefix", "myapp", "--secondary-store-key-separator", ":",
             "--secondary-store-poll-interval", "1s", "--watch"]


def test_secondary_key_prefix_polling_uses_composed_keys(watch, store):
    store.secondary.update({"myapp:ttl": "300", "myapp:max_size": "1000"})
    base = {"myapp:max_size": ("ok", "1000")}
    store.poll_script = [
        {**base, "myapp:ttl": ("ok", "300")},
        {**base, "myapp:ttl": ("ok", "600")},
    ]
    w = watch(CACHE_SCHEMA, flags=["--secondary-store", store.url, *SEC_FLAGS])
    seeds, config = w.read_initial(2)
    assert config == {"cache": {"ttl": 300, "max_size": 1000}}
    got = _collect_until(w, lambda e: e["path"] == "cache.ttl" and e["current"] == "600")
    ttl = _drop_baseline([e for e in got if e["path"] == "cache.ttl"], "cache.ttl", "300")
    assert ttl == [ev("cache.ttl", "integer", "300", "600")]
    with store.lock:
        bodies = list(store.poll_bodies)
    assert bodies
    for body in bodies:
        assert sorted(body["keys"]) == ["myapp:max_size", "myapp:ttl"]


# ---------------------------------------------------------------- resilient secondary reads


def test_example_resilient_secondary_reads(watch, store):
    store.secondary.update({"myapp:ttl": "300", "myapp:max_size": "1000"})
    store.poll_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("ok", "2000")},
    ]
    w = watch(CACHE_SCHEMA, flags=["--secondary-store", store.url, *SEC_FLAGS])
    w.read_initial(2)
    got = _collect_until(w, lambda e: e["path"] == "cache.max_size" and e["current"] == "2000")
    ttl = _drop_baseline([e for e in got if e["path"] == "cache.ttl"], "cache.ttl", "300")
    size = _drop_baseline([e for e in got if e["path"] == "cache.max_size"],
                          "cache.max_size", "1000")
    assert ttl == [ev("cache.ttl", "integer", "300", "600")]
    assert size == [ev("cache.max_size", "integer", "1000", "2000")]
    assert w.proc.poll() is None


def test_resilient_reads_recovery_with_same_value_emits_nothing(watch, store):
    store.secondary.update({"myapp:ttl": "300", "myapp:max_size": "1000"})
    store.poll_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("error", "timeout")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},   # unchanged
        {"myapp:ttl": ("ok", "301"), "myapp:max_size": ("ok", "1000")},   # sentinel
    ]
    w = watch(CACHE_SCHEMA, flags=["--secondary-store", store.url, *SEC_FLAGS])
    w.read_initial(2)
    got = _collect_until(w, lambda e: e["path"] == "cache.ttl" and e["current"] == "301")
    size = _drop_baseline([e for e in got if e["path"] == "cache.max_size"],
                          "cache.max_size", "1000")
    assert size == []
    ttl = _drop_baseline([e for e in got if e["path"] == "cache.ttl"], "cache.ttl", "300")
    assert ttl == [ev("cache.ttl", "integer", "300", "301")]


def test_resilient_reads_all_keys_failing_then_recovering(watch, store):
    store.secondary.update({"myapp:ttl": "300", "myapp:max_size": "1000"})
    store.poll_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("error", "boom"), "myapp:max_size": ("error", "boom")},
        {"myapp:ttl": ("error", "boom"), "myapp:max_size": ("error", "boom")},
        {"myapp:ttl": ("ok", "450"), "myapp:max_size": ("error", "boom")},
    ]
    w = watch(CACHE_SCHEMA, flags=["--secondary-store", store.url, *SEC_FLAGS])
    w.read_initial(2)
    got = _collect_until(w, lambda e: e["path"] == "cache.ttl" and e["current"] == "450")
    ttl = _drop_baseline([e for e in got if e["path"] == "cache.ttl"], "cache.ttl", "300")
    assert ttl == [ev("cache.ttl", "integer", "300", "450")]
    assert all(e["path"] != "cache.max_size" or e["current"] == "1000" for e in got), got
    assert w.proc.poll() is None


def test_resilient_reads_failure_on_first_poll_preserves_seed(watch, store):
    store.secondary.update({"myapp:ttl": "300", "myapp:max_size": "1000"})
    store.poll_script = [
        {"myapp:ttl": ("error", "boom"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1500")},   # sentinel
    ]
    w = watch(CACHE_SCHEMA, flags=["--secondary-store", store.url, *SEC_FLAGS])
    w.read_initial(2)
    got = _collect_until(w, lambda e: e["path"] == "cache.max_size" and e["current"] == "1500")
    ttl = [e for e in got if e["path"] == "cache.ttl"]
    assert all(e["current"] == "300" and e["previous"] in ("", "300") for e in ttl), got
    size = _drop_baseline([e for e in got if e["path"] == "cache.max_size"],
                          "cache.max_size", "1000")
    assert size == [ev("cache.max_size", "integer", "1000", "1500")]


def test_resilient_reads_parse_failure_and_error_mixed(watch, store):
    store.secondary.update({"myapp:ttl": "300", "myapp:max_size": "1000"})
    store.poll_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},
        {"myapp:ttl": ("ok", "abc"), "myapp:max_size": ("error", "boom")},   # both skipped
        {"myapp:ttl": ("ok", "700"), "myapp:max_size": ("ok", "abc")},       # size skipped
        {"myapp:ttl": ("ok", "700"), "myapp:max_size": ("ok", "1200")},
    ]
    w = watch(CACHE_SCHEMA, flags=["--secondary-store", store.url, *SEC_FLAGS])
    w.read_initial(2)
    got = _collect_until(w, lambda e: e["path"] == "cache.max_size" and e["current"] == "1200")
    ttl = _drop_baseline([e for e in got if e["path"] == "cache.ttl"], "cache.ttl", "300")
    size = _drop_baseline([e for e in got if e["path"] == "cache.max_size"],
                          "cache.max_size", "1000")
    assert ttl == [ev("cache.ttl", "integer", "300", "700")]
    assert size == [ev("cache.max_size", "integer", "1000", "1200")]
