"""Acceptance tests for cfgpipe checkpoint 6: store refinements.

* --primary-store-prefix folder-prefix composition (seed + watch)
* --secondary-store-key-prefix / --secondary-store-key-separator (seed + poll)
* resilient per-key secondary reads during monitoring

Reuses the fake HTTP stores and helpers of the checkpoint 4 tests.
"""
import json

import pytest

from test_watch_secondary import (  # noqa: F401  (fixtures re-exported)
    FakeStores,
    Watcher,
    _drop_baselines,
    assert_same_events,
    ev,
    fails,
    fails_clean,
    key_of,
    lines,
    ok_json,
    run,
    split_output,
    watchers,
)


class FlakyStores(FakeStores):
    """FakeStores whose batch_script entries may be the string "http500",
    meaning the whole batch-read call fails with HTTP 500."""

    def _post(self, path, body):
        if path == "/v1/secondary/batch-read" and self.batch_script:
            with self._lock:
                idx = self.batch_calls
            entry = self.batch_script[min(idx, len(self.batch_script) - 1)]
            if entry == "http500":
                with self._lock:
                    self.batch_calls += 1
                return 500, json.dumps({"error": "boom"})
        return super()._post(path, body)


@pytest.fixture
def fake():
    s = FlakyStores()
    try:
        yield s
    finally:
        s.close()


def primary_keys_requested(fake):
    return [q.get("key", [None])[0] for m, p, q, _ in fake.all_requests()
            if p == "/v1/primary/kv"]


# ================================================================ primary prefix: seed

SERVER_SCHEMA = {
    "server": {
        "port": {"type": "integer", "primary-store": "port"},
        "host": {"type": "string", "primary-store": "host"},
    }
}


def test_example_primary_prefix_seed(tmp_path, fake):
    fake.primary["staging/port"] = ("8080", 3)
    fake.primary["staging/host"] = ("api.example.com", 3)
    fake.primary["port"] = ("1", 1)
    fake.primary["host"] = ("wrong", 1)
    proc = run(tmp_path, SERVER_SCHEMA,
               flags=["--primary-store", fake.url, "--primary-store-prefix", "staging"])
    assert ok_json(proc) == {"server": {"port": 8080, "host": "api.example.com"}}
    keys = primary_keys_requested(fake)
    assert "staging/port" in keys and "staging/host" in keys
    assert "port" not in keys and "host" not in keys


@pytest.mark.parametrize("prefix,decl_key,expected", [
    ("/staging/", "port", "staging/port"),
    ("staging/", "/port", "staging/port"),
    ("//staging//", "//port", "staging/port"),
    ("env/staging", "svc/port", "env/staging/svc/port"),
    ("/env/staging/", "/svc/port", "env/staging/svc/port"),
])
def test_primary_prefix_composition(tmp_path, fake, prefix, decl_key, expected):
    fake.primary[expected] = ("8080", 3)
    schema = {"port": {"type": "integer", "default": "1", "primary-store": decl_key}}
    proc = run(tmp_path, schema,
               flags=["--primary-store", fake.url, "--primary-store-prefix", prefix])
    assert ok_json(proc) == {"port": 8080}
    assert primary_keys_requested(fake) == [expected]


@pytest.mark.parametrize("prefix", ["/", "//", ""])
def test_primary_empty_prefix_uses_key_without_separator(tmp_path, fake, prefix):
    fake.primary["port"] = ("8080", 3)
    schema = {"port": {"type": "integer", "default": "1", "primary-store": "/port"}}
    proc = run(tmp_path, schema,
               flags=["--primary-store", fake.url, "--primary-store-prefix", prefix])
    assert ok_json(proc) == {"port": 8080}
    assert primary_keys_requested(fake) == ["port"]


def test_primary_prefix_missing_composed_key_falls_through(tmp_path, fake):
    fake.primary["port"] = ("9999", 3)  # un-prefixed key must not be used
    schema = {"port": {"type": "integer", "default": "1", "primary-store": "port"}}
    proc = run(tmp_path, schema,
               flags=["--primary-store", fake.url, "--primary-store-prefix", "staging"])
    assert ok_json(proc) == {"port": 1}
    assert primary_keys_requested(fake) == ["staging/port"]


def test_primary_prefix_does_not_affect_secondary_keys(tmp_path, fake):
    fake.primary["staging/a"] = ("pa", 1)
    fake.secondary["b"] = "sb"
    schema = {
        "a": {"type": "string", "primary-store": "a"},
        "b": {"type": "string", "secondary-store": "b"},
    }
    proc = run(tmp_path, schema, flags=[
        "--primary-store", fake.url, "--secondary-store", fake.url,
        "--primary-store-prefix", "staging"])
    assert ok_json(proc) == {"a": "pa", "b": "sb"}
    assert fake.secondary_kv_keys() == ["b"]


# ================================================================ primary prefix: watch


WATCH_SCHEMA = {
    "server": {
        "port": {"type": "integer", "primary-store": "port"},
        "host": {"type": "string", "default": "localhost", "primary-store": "host"},
    }
}


def _watch_primary(tmp_path, fake, prefix="staging"):
    return run(tmp_path, WATCH_SCHEMA, flags=[
        "--primary-store", fake.url, "--primary-store-prefix", prefix, "--watch"])


def test_example_primary_prefix_watch_update(tmp_path, fake):
    fake.primary["staging/port"] = ("8080", 3)
    fake.watch_script[0] = [{"key": "staging/port", "value": "9090", "version": 5}]
    proc = _watch_primary(tmp_path, fake)
    fails(proc)  # script exhausted -> fatal
    seed, config, runtime = split_output(lines(proc.stdout))
    assert_same_events(seed, [
        ev("server.port", "integer", "", "8080"),
        ev("server.host", "string", "", "localhost"),
    ])
    assert config == {"server": {"port": 8080, "host": "localhost"}}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("server.port", "integer", "8080", "9090")),
    ]


def test_primary_prefix_watch_requests_composed_keys(tmp_path, fake):
    fake.primary["staging/port"] = ("8080", 3)
    fake.watch_script[0] = []
    fails(_watch_primary(tmp_path, fake, prefix="/staging/"))
    reqs = fake.watch_requests()
    assert reqs
    for q in reqs:
        assert sorted(q.get("key", [])) == ["staging/host", "staging/port"], q


def test_primary_prefix_watch_version_enforced(tmp_path, fake):
    fake.primary["staging/port"] = ("8080", 3)
    fake.watch_script[0] = [{"key": "staging/port", "value": "7070", "version": 2}]
    fake.watch_script[1] = [{"key": "staging/port", "value": "9090", "version": 5}]
    proc = _watch_primary(tmp_path, fake)
    fails(proc)
    _, _, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in runtime] == [
        key_of(ev("server.port", "integer", "8080", "9090")),
    ]


def test_primary_prefix_watch_unmapped_keys_ignored(tmp_path, fake):
    fake.primary["staging/port"] = ("8080", 3)
    fake.watch_script[0] = [
        {"key": "staging/unknown", "value": "x", "version": 9},
        {"key": "port", "value": "1111", "version": 9},
        {"key": "other/port", "value": "2222", "version": 9},
    ]
    fake.watch_script[1] = [
        {"key": "staging/host", "value": "api.example.com", "version": 4},
    ]
    proc = _watch_primary(tmp_path, fake)
    fails(proc)  # only the final exhausted-script failure is fatal
    _, config, runtime = split_output(lines(proc.stdout))
    assert config == {"server": {"port": 8080, "host": "localhost"}}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("server.host", "string", "localhost", "api.example.com")),
    ]
    # the program kept monitoring after the ignored updates
    cursors = [q.get("cursor") for q in fake.watch_requests()]
    assert ["1"] in cursors and ["2"] in cursors


def test_primary_prefix_watch_nested_declared_key(tmp_path, fake):
    schema = {"svc": {"port": {"type": "integer", "default": "1",
                               "primary-store": "/svc/port"}}}
    fake.watch_script[0] = [{"key": "env/staging/svc/port", "value": "443", "version": 1}]
    proc = run(tmp_path, schema, flags=[
        "--primary-store", fake.url, "--primary-store-prefix", "/env/staging/", "--watch"])
    fails(proc)
    _, config, runtime = split_output(lines(proc.stdout))
    assert config == {"svc": {"port": 1}}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("svc.port", "integer", "1", "443")),
    ]


# ================================================================ secondary prefix: seed


CACHE_SCHEMA = {
    "cache": {
        "ttl": {"type": "integer", "default": "1", "secondary-store": "ttl"},
        "max_size": {"type": "integer", "default": "2", "secondary-store": "max_size"},
    }
}


def _sec_flags(fake, *extra):
    return ["--secondary-store", fake.url, *extra]


@pytest.mark.parametrize("sep,expected", [
    (":", "myapp:ttl"),
    (".", "myapp.ttl"),
    ("::", "myapp::ttl"),
    ("/", "myapp/ttl"),
    ("", "myappttl"),
])
def test_example_secondary_key_prefix_seed(tmp_path, fake, sep, expected):
    fake.secondary[expected] = "300"
    fake.secondary["ttl"] = "999"
    schema = {"cache": {"ttl": {"type": "integer", "default": "1", "secondary-store": "ttl"}}}
    proc = run(tmp_path, schema, flags=_sec_flags(
        fake, "--secondary-store-key-prefix", "myapp",
        "--secondary-store-key-separator", sep))
    assert ok_json(proc) == {"cache": {"ttl": 300}}
    assert fake.secondary_kv_keys() == [expected]


def test_secondary_key_prefix_all_keys_composed(tmp_path, fake):
    fake.secondary["myapp:ttl"] = "300"
    fake.secondary["myapp:max_size"] = "100"
    proc = run(tmp_path, CACHE_SCHEMA, flags=_sec_flags(
        fake, "--secondary-store-key-prefix", "myapp",
        "--secondary-store-key-separator", ":"))
    assert ok_json(proc) == {"cache": {"ttl": 300, "max_size": 100}}
    # Checkpoint 25: two or more secondary keys are seeded with one batch-read.
    assert fake.secondary_kv_keys() == []
    assert fake.batch_bodies() == [{"keys": ["myapp:ttl", "myapp:max_size"]}]


def test_secondary_empty_prefix_uses_keys_as_is(tmp_path, fake):
    fake.secondary["ttl"] = "300"
    schema = {"cache": {"ttl": {"type": "integer", "default": "1", "secondary-store": "ttl"}}}
    proc = run(tmp_path, schema, flags=_sec_flags(
        fake, "--secondary-store-key-prefix", "",
        "--secondary-store-key-separator", ":"))
    assert ok_json(proc) == {"cache": {"ttl": 300}}
    assert fake.secondary_kv_keys() == ["ttl"]


def test_secondary_separator_without_prefix_uses_keys_as_is(tmp_path, fake):
    fake.secondary["ttl"] = "300"
    schema = {"cache": {"ttl": {"type": "integer", "default": "1", "secondary-store": "ttl"}}}
    proc = run(tmp_path, schema, flags=_sec_flags(
        fake, "--secondary-store-key-separator", ":"))
    assert ok_json(proc) == {"cache": {"ttl": 300}}
    assert fake.secondary_kv_keys() == ["ttl"]


def test_secondary_prefix_without_separator_fails_before_resolution(tmp_path, fake):
    fake.secondary["myapp:ttl"] = "300"
    proc = run(tmp_path, CACHE_SCHEMA, flags=_sec_flags(
        fake, "--secondary-store-key-prefix", "myapp"))
    fails_clean(proc)
    assert fake.all_requests() == []


def test_secondary_prefix_without_separator_fails_in_watch_mode(tmp_path, fake):
    proc = run(tmp_path, CACHE_SCHEMA, flags=_sec_flags(
        fake, "--secondary-store-key-prefix", "myapp",
        "--secondary-store-poll-interval", "1s", "--watch"))
    fails_clean(proc)
    assert fake.all_requests() == []


def test_secondary_prefix_does_not_affect_primary_keys(tmp_path, fake):
    fake.primary["a"] = ("pa", 1)
    fake.secondary["myapp:b"] = "sb"
    schema = {
        "a": {"type": "string", "primary-store": "a"},
        "b": {"type": "string", "secondary-store": "b"},
    }
    proc = run(tmp_path, schema, flags=[
        "--primary-store", fake.url, "--secondary-store", fake.url,
        "--secondary-store-key-prefix", "myapp", "--secondary-store-key-separator", ":"])
    assert ok_json(proc) == {"a": "pa", "b": "sb"}
    assert primary_keys_requested(fake) == ["a"]


def test_both_prefixes_together(tmp_path, fake):
    fake.primary["staging/a"] = ("pa", 1)
    fake.secondary["myapp.b"] = "sb"
    schema = {
        "a": {"type": "string", "primary-store": "a"},
        "b": {"type": "string", "secondary-store": "b"},
    }
    proc = run(tmp_path, schema, flags=[
        "--primary-store", fake.url, "--secondary-store", fake.url,
        "--primary-store-prefix", "staging",
        "--secondary-store-key-prefix", "myapp", "--secondary-store-key-separator", "."])
    assert ok_json(proc) == {"a": "pa", "b": "sb"}
    assert primary_keys_requested(fake) == ["staging/a"]
    assert fake.secondary_kv_keys() == ["myapp.b"]


# ================================================================ secondary prefix: polling


def _start(tmp_path, fake, watchers, schema=CACHE_SCHEMA, extra=()):
    flags = ["--secondary-store", fake.url, "--secondary-store-poll-interval", "1s",
             *extra, "--watch"]
    w = Watcher(tmp_path, schema, flags)
    watchers.append(w)
    return w


def _runtime_after(fake, w, calls):
    reached = w.wait_until(lambda: fake.batch_calls >= calls)
    alive = w.proc.poll() is None
    out = w.stop()
    assert reached, f"only {fake.batch_calls} batch-read calls; stderr={''.join(w.err)!r}"
    assert alive, f"monitoring stopped; stderr={''.join(w.err)!r}"
    return split_output(lines(out))


PREFIX_FLAGS = ("--secondary-store-key-prefix", "myapp",
                "--secondary-store-key-separator", ":")


def test_secondary_prefix_poll_uses_composed_keys(tmp_path, fake, watchers):
    fake.secondary["myapp:ttl"] = "300"
    fake.secondary["myapp:max_size"] = "100"
    w = _start(tmp_path, fake, watchers, extra=PREFIX_FLAGS)
    _runtime_after(fake, w, 2)
    bodies = fake.batch_bodies()
    assert bodies
    for b in bodies:
        assert sorted(b["keys"]) == ["myapp:max_size", "myapp:ttl"], b


def test_secondary_prefix_poll_change_event_uses_schema_path(tmp_path, fake, watchers):
    fake.secondary["myapp:ttl"] = "300"
    fake.secondary["myapp:max_size"] = "100"
    fake.batch_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "100")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("ok", "100")},
    ]
    w = _start(tmp_path, fake, watchers, extra=PREFIX_FLAGS)
    seed, config, runtime = _runtime_after(fake, w, 4)
    assert config == {"cache": {"ttl": 300, "max_size": 100}}
    rest = _drop_baselines(runtime, {"cache.ttl": "300", "cache.max_size": "100"})
    assert [key_of(e) for e in rest] == [
        key_of(ev("cache.ttl", "integer", "300", "600")),
    ]


# ================================================================ resilient reads


def test_example_resilient_secondary_reads(tmp_path, fake, watchers):
    fake.secondary["myapp:ttl"] = "300"
    fake.secondary["myapp:max_size"] = "100"
    fake.batch_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "100")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("error", "network error")},
        {"myapp:ttl": ("ok", "600"), "myapp:max_size": ("ok", "200")},
    ]
    w = _start(tmp_path, fake, watchers, extra=PREFIX_FLAGS)
    _, _, runtime = _runtime_after(fake, w, 6)
    rest = _drop_baselines(runtime, {"cache.ttl": "300", "cache.max_size": "100"})
    assert [key_of(e) for e in rest] == [
        key_of(ev("cache.ttl", "integer", "300", "600")),
        key_of(ev("cache.max_size", "integer", "100", "200")),
    ]


def test_resilient_reads_recovered_same_value_no_event(tmp_path, fake, watchers):
    fake.secondary["myapp:ttl"] = "300"
    fake.secondary["myapp:max_size"] = "100"
    fake.batch_script = [
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "100")},
        {"myapp:ttl": ("error", "timeout"), "myapp:max_size": ("error", "timeout")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "100")},
        {"myapp:ttl": ("ok", "300"), "myapp:max_size": ("ok", "101")},
    ]
    w = _start(tmp_path, fake, watchers, extra=PREFIX_FLAGS)
    _, _, runtime = _runtime_after(fake, w, 6)
    rest = _drop_baselines(runtime, {"cache.ttl": "300", "cache.max_size": "100"})
    assert [key_of(e) for e in rest] == [
        key_of(ev("cache.max_size", "integer", "100", "101")),
    ]


def test_resilient_reads_whole_batch_failure_keeps_monitoring(tmp_path, fake, watchers):
    fake.secondary["ttl"] = "300"
    fake.secondary["max_size"] = "100"
    fake.batch_script = [
        {"ttl": ("ok", "300"), "max_size": ("ok", "100")},
        "http500",
        "http500",
        {"ttl": ("ok", "600"), "max_size": ("ok", "100")},
    ]
    w = _start(tmp_path, fake, watchers)
    _, _, runtime = _runtime_after(fake, w, 6)
    rest = _drop_baselines(runtime, {"cache.ttl": "300", "cache.max_size": "100"})
    assert [key_of(e) for e in rest] == [
        key_of(ev("cache.ttl", "integer", "300", "600")),
    ]


def test_resilient_reads_error_does_not_reset_last_value(tmp_path, fake, watchers):
    # change during failure window back to original: no events at all
    fake.secondary["ttl"] = "300"
    fake.secondary["max_size"] = "100"
    fake.batch_script = [
        {"ttl": ("ok", "300"), "max_size": ("ok", "100")},
        {"ttl": ("error", "x"), "max_size": ("ok", "100")},
        {"ttl": ("ok", "300"), "max_size": ("ok", "100")},
    ]
    w = _start(tmp_path, fake, watchers)
    _, _, runtime = _runtime_after(fake, w, 5)
    rest = _drop_baselines(runtime, {"cache.ttl": "300", "cache.max_size": "100"})
    assert rest == []


def test_resilient_reads_parse_failure_and_error_mixed(tmp_path, fake, watchers):
    fake.secondary["ttl"] = "300"
    fake.secondary["max_size"] = "100"
    fake.batch_script = [
        {"ttl": ("ok", "300"), "max_size": ("ok", "100")},
        {"ttl": ("ok", "garbage"), "max_size": ("error", "x")},
        {"ttl": ("ok", "301"), "max_size": ("ok", "102")},
    ]
    w = _start(tmp_path, fake, watchers)
    _, _, runtime = _runtime_after(fake, w, 5)
    rest = _drop_baselines(runtime, {"cache.ttl": "300", "cache.max_size": "100"})
    assert_same_events(rest, [
        ev("cache.ttl", "integer", "300", "301"),
        ev("cache.max_size", "integer", "100", "102"),
    ])
