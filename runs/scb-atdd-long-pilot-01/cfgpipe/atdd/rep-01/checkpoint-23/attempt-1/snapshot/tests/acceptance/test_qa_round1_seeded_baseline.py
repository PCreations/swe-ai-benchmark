"""QA round 1 (checkpoint 6): secondary-store monitoring must use the
seed-time value as each key's last known value.

QA report: when the store changes before the first poll, the change event
was reported with previous "" (the first poll became the baseline) instead
of the seeded value.  Spec checkpoint_6 §4 / §5.4: the event must be
previous "300" -> current "600".

Determinism: the fake store's batch-read responses are scripted by call
index, so "the store changed right after the config line" is modelled by the
very first poll already returning the new value.  The tests wait until the
program has issued more batch-read calls than there are scripted entries
(so every scripted response has been processed), then stop the process.
"""
from test_store_refinements import (  # noqa: F401  (fixtures re-exported)
    CACHE_SCHEMA,
    PREFIX_FLAGS,
    _drop_baselines,
    _runtime_after,
    _start,
    ev,
    fake,
    key_of,
    watchers,
)

TTL_SCHEMA = {"cache": {"ttl": {"type": "integer", "secondary-store": "ttl"}}}
SEEDED = {"cache.ttl": "300", "cache.max_size": "100"}


def _rest(runtime):
    # Tolerate (only) a redundant "" -> seeded-value event; anything else,
    # in particular previous "" -> "600", is a failure.
    return [key_of(e) for e in _drop_baselines(runtime, SEEDED)]


def test_secondary_first_poll_change_uses_seeded_previous(tmp_path, fake, watchers):
    fake.secondary["ttl"] = "300"
    fake.batch_script = [{"ttl": ("ok", "600")}]
    w = _start(tmp_path, fake, watchers, schema=TTL_SCHEMA)
    _, config, runtime = _runtime_after(fake, w, 3)
    assert config == {"cache": {"ttl": 300}}
    assert _rest(runtime) == [key_of(ev("cache.ttl", "integer", "300", "600"))]


def test_secondary_prefix_first_poll_change_uses_seeded_previous(tmp_path, fake, watchers):
    fake.secondary["myapp:ttl"] = "300"
    fake.batch_script = [{"myapp:ttl": ("ok", "600")}]
    w = _start(tmp_path, fake, watchers, schema=TTL_SCHEMA, extra=PREFIX_FLAGS)
    _, config, runtime = _runtime_after(fake, w, 3)
    assert config == {"cache": {"ttl": 300}}
    assert _rest(runtime) == [key_of(ev("cache.ttl", "integer", "300", "600"))]


def test_secondary_parse_failure_then_change_uses_seeded_previous(tmp_path, fake, watchers):
    fake.secondary["ttl"] = "300"
    fake.batch_script = [
        {"ttl": ("ok", "not-an-int")},
        {"ttl": ("ok", "600")},
    ]
    w = _start(tmp_path, fake, watchers, schema=TTL_SCHEMA)
    _, _, runtime = _runtime_after(fake, w, 4)
    assert _rest(runtime) == [key_of(ev("cache.ttl", "integer", "300", "600"))]


def test_secondary_partial_failure_first_poll_uses_seeded_previous(tmp_path, fake, watchers):
    fake.secondary["myapp:ttl"] = "300"
    fake.secondary["myapp:max_size"] = "100"
    fake.batch_script = [
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("ok", "200")},
    ]
    w = _start(tmp_path, fake, watchers, schema=CACHE_SCHEMA, extra=PREFIX_FLAGS)
    _, config, runtime = _runtime_after(fake, w, 4)
    assert config == {"cache": {"ttl": 300, "max_size": 100}}
    assert _rest(runtime) == [
        key_of(ev("cache.ttl", "integer", "300", "600")),
        key_of(ev("cache.max_size", "integer", "100", "200")),
    ]


def test_secondary_failed_first_poll_then_same_as_seed_no_event(tmp_path, fake, watchers):
    # Key errors on the first poll, then returns its seeded value: the seeded
    # value is the last successful observation, so no change event.
    fake.secondary["ttl"] = "300"
    fake.batch_script = [
        {"ttl": ("error", "timeout")},
        {"ttl": ("ok", "300")},
        {"ttl": ("ok", "600")},
    ]
    w = _start(tmp_path, fake, watchers, schema=TTL_SCHEMA)
    _, _, runtime = _runtime_after(fake, w, 5)
    assert _rest(runtime) == [key_of(ev("cache.ttl", "integer", "300", "600"))]
