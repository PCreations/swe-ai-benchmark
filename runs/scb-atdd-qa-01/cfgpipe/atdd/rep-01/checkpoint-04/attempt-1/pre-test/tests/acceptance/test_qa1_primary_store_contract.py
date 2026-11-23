"""QA round 1 (checkpoint 2): duplicate primary-store keys and response contract.

Duplicate `primary-store` keys are a *schema error* (spec section 3): the
diagnostic must say so (identify the problem as a duplicate key in the schema),
name both parameters and the shared key, and happen before any resolution or
store access.

A 200 response must carry the full contract body
`{"found": true, "value": <string>, "version": <int>}` (spec section 5); a body
lacking `version` is malformed and therefore a fatal connector failure.
"""

from test_primary_store import assert_failure, cfg, store  # noqa: F401


DUP_SCHEMA = {
    "read_timeout": {"type": "float", "default": "1.5", "primary-store": "cfg/timeout"},
    "write_timeout": {"type": "float", "default": "2.5", "primary-store": "cfg/timeout"},
    "name": {"type": "string", "default": "svc"},
}


def _assert_duplicate_diagnostic(r):
    assert_failure(r)
    err = r.stderr.lower()
    assert "duplicate" in err, r.stderr
    assert "schema" in err, r.stderr
    assert "read_timeout" in r.stderr, r.stderr
    assert "write_timeout" in r.stderr, r.stderr
    assert "cfg/timeout" in r.stderr, r.stderr


def test_duplicate_store_keys_reported_as_duplicate_schema_error(cfg, store):
    store.set("cfg/timeout", "3.0")
    r = cfg(DUP_SCHEMA, flags=["--primary-store", store.url])
    _assert_duplicate_diagnostic(r)


def test_duplicate_store_keys_fail_before_store_access(cfg, store):
    store.set("cfg/timeout", "3.0")
    r = cfg(DUP_SCHEMA, flags=["--primary-store", store.url])
    _assert_duplicate_diagnostic(r)
    assert store.looked_up_keys() == []


def test_duplicate_store_keys_fail_first_without_flag(cfg):
    # Without --primary-store, the duplicate-key schema error still wins over
    # the missing-configuration error and over resolution failures.
    schema = dict(DUP_SCHEMA)
    schema["port"] = {"type": "integer", "default": "not-a-number"}
    schema["missing"] = {"type": "string", "env": "CFGT_DOES_NOT_EXIST"}
    r = cfg(schema)
    _assert_duplicate_diagnostic(r)
    assert "not configured" not in r.stderr.lower()
    assert "unresolved" not in r.stderr.lower()


def test_duplicate_store_keys_output_is_stderr_only(cfg, store):
    store.set("cfg/timeout", "3.0")
    r = cfg(DUP_SCHEMA, flags=["--primary-store", store.url], args=["--name=x"])
    _assert_duplicate_diagnostic(r)
    assert r.stdout == ""


def test_missing_version_field_is_fatal(cfg, store):
    store.respond("app/port", 200, '{"found": true, "value": "9090"}')
    schema = {"port": {"type": "integer", "default": "3000", "primary-store": "app/port"}}
    r = cfg(schema, flags=["--primary-store", store.url])
    assert_failure(r)
    assert "port" in r.stderr


def test_missing_version_field_not_rescued_by_arg(cfg, store):
    store.respond("app/port", 200, '{"found": true, "value": "9090"}')
    schema = {"port": {"type": "integer", "default": "3000",
                       "primary-store": "app/port", "arg": "port"}}
    r = cfg(schema, flags=["--primary-store", store.url], args=["--port=1"])
    assert_failure(r)
