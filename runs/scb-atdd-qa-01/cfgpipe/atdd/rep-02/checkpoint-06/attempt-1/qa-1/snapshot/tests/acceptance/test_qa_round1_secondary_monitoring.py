"""QA round 1 (checkpoint 6): secondary-store monitoring change events.

QA observed `previous == ""` where `"300"` was expected: after the seed
events and resolved configuration, the poller re-reported the secondary value
as a *first assignment* (previous "") instead of treating the seed-time value
as the last successful observation. The seed resolution already emitted the
first-assignment event, so the first change observed by monitoring must be
reported with the seeded value as `previous`, and an unchanged first poll must
produce no event at all.

These tests are strict: no baseline events are tolerated. Absence of events is
verified with a later sentinel change (scripted per request, never by time).
"""
from test_watch_secondary import (  # noqa: F401  (fixtures)
    _collect_until,
    ev,
    store,
    watch,
)

CACHE_SCHEMA = {
    "cache": {
        "ttl": {"type": "integer", "default": "1", "secondary-store": "ttl"},
        "max_size": {"type": "integer", "default": "2", "secondary-store": "max_size"},
    }
}

POLL = ["--secondary-store-poll-interval", "1s", "--watch"]
PREFIX = ["--secondary-store-key-prefix", "myapp", "--secondary-store-key-separator", ":"]


def _start(watch, store, *, prefixed):
    flags = ["--secondary-store", store.url, *(PREFIX if prefixed else []), *POLL]
    w = watch(CACHE_SCHEMA, flags=flags)
    seeds, config = w.read_initial(2)
    assert sorted(seeds, key=lambda e: e["path"]) == [
        ev("cache.max_size", "integer", "", "1000"),
        ev("cache.ttl", "integer", "", "300"),
    ]
    assert config == {"cache": {"ttl": 300, "max_size": 1000}}
    return w


def test_secondary_batch_monitoring_previous_is_seed_value(watch, store):
    store.secondary.update({"ttl": "300", "max_size": "1000"})
    store.poll_script = [
        {"ttl": ("ok", "300"), "max_size": ("ok", "1000")},   # unchanged: no event
        {"ttl": ("ok", "600"), "max_size": ("ok", "1000")},
    ]
    w = _start(watch, store, prefixed=False)
    got = _collect_until(w, lambda e: e["path"] == "cache.ttl" and e["current"] == "600")
    assert got == [ev("cache.ttl", "integer", "300", "600")]
    assert w.proc.poll() is None


def test_secondary_first_poll_change_previous_is_seed_value(watch, store):
    store.secondary.update({"ttl": "300", "max_size": "1000"})
    store.poll_script = [
        {"ttl": ("ok", "600"), "max_size": ("ok", "1000")},
    ]
    w = _start(watch, store, prefixed=False)
    got = _collect_until(w, lambda e: e["path"] == "cache.ttl" and e["current"] == "600")
    assert got == [ev("cache.ttl", "integer", "300", "600")]


def test_secondary_parse_skipped_previous_is_seed_value(watch, store):
    store.secondary.update({"ttl": "300", "max_size": "1000"})
    store.poll_script = [
        {"ttl": ("ok", "abc"), "max_size": ("ok", "1000")},   # parse failure: skipped
        {"ttl": ("ok", "600"), "max_size": ("ok", "1000")},
    ]
    w = _start(watch, store, prefixed=False)
    got = _collect_until(w, lambda e: e["path"] == "cache.ttl" and e["current"] == "600")
    assert got == [ev("cache.ttl", "integer", "300", "600")]
    assert w.proc.poll() is None


def test_secondary_partial_failure_previous_is_seed_value(watch, store):
    store.secondary.update({"myapp:ttl": "300", "myapp:max_size": "1000"})
    store.poll_script = [
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("ok", "2000")},
    ]
    w = _start(watch, store, prefixed=True)
    got = _collect_until(w, lambda e: e["path"] == "cache.ttl" and e["current"] == "600")
    assert got == [ev("cache.ttl", "integer", "300", "600")]
    got = _collect_until(w, lambda e: e["path"] == "cache.max_size")
    assert got == [ev("cache.max_size", "integer", "1000", "2000")]
    assert w.proc.poll() is None


def test_secondary_prefix_monitoring_previous_is_seed_value(watch, store):
    store.secondary.update({"myapp:ttl": "300", "myapp:max_size": "1000"})
    store.poll_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "1000")},   # unchanged
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("ok", "1000")},
    ]
    w = _start(watch, store, prefixed=True)
    got = _collect_until(w, lambda e: e["path"] == "cache.ttl" and e["current"] == "600")
    assert got == [ev("cache.ttl", "integer", "300", "600")]
    with store.lock:
        bodies = list(store.poll_bodies)
    assert bodies
    for body in bodies:
        assert sorted(body["keys"]) == ["myapp:max_size", "myapp:ttl"]
