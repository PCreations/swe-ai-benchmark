"""QA round 1 (checkpoint 2, primary store) regressions.

Spec section 3: two or more parameters sharing the same `primary-store` key is
a schema error that fails before resolution, naming both parameters. QA's
scenarios reject the diagnostic "parameters 'a' and 'b' share primary-store key
'k'": the error must explicitly report a *duplicate* primary-store key (and
still name both parameters and the key), and it must be reported first -
before the missing --primary-store setup check, before any store request and
before any resolution error.

Spec section 5: a present key is `200 OK` with body
`{"found": true, "value": "<string>", "version": <int>}`. A 200 body lacking
the integer `version` field is a malformed response, i.e. a connector failure,
which is fatal.
"""
import json

import pytest

from test_primary_store import assert_failure, pc, store  # noqa: F401  (fixtures)

P = "CFGPIPE_T_"


def assert_duplicate_error(res, *names, key):
    assert_failure(res)
    err = res.stderr
    assert "duplicate" in err.lower(), err
    for n in names:
        assert n in err, err
    assert key in err, err


def test_duplicate_store_keys(pc, store):
    store.values["cfg/timeout"] = "5"
    schema = {
        "read_timeout": {"type": "integer", "default": "1", "primary-store": "cfg/timeout"},
        "write_timeout": {"type": "integer", "default": "2", "primary-store": "cfg/timeout"},
    }
    res = pc(schema, flags=["--primary-store", store.url])
    assert_duplicate_error(res, "read_timeout", "write_timeout", key="cfg/timeout")
    assert store.requests == []


def test_duplicate_keys_fail_first(pc, store):
    # Duplicate keys must be reported before the missing-flag setup check and
    # before any resolution (parse/unresolved) error.
    schema = {
        "bad": {"type": "integer", "default": "oops"},
        "read_timeout": {"type": "integer", "primary-store": "cfg/timeout"},
        "unset": {"type": "string", "env": P + "UNSET_X"},
        "write_timeout": {"type": "integer", "primary-store": "cfg/timeout"},
    }
    res = pc(schema)
    assert_duplicate_error(res, "read_timeout", "write_timeout", key="cfg/timeout")
    res = pc(schema, flags=["--primary-store", store.url])
    assert_duplicate_error(res, "read_timeout", "write_timeout", key="cfg/timeout")
    assert store.requests == []


def test_duplicate_failure_output(pc, store):
    store.values["cfg/timeout"] = "5"
    schema = {
        "name": {"type": "string", "default": "myapp"},
        "read_timeout": {"type": "float", "default": "1.5", "primary-store": "cfg/timeout"},
        "write_timeout": {"type": "float", "default": "2.5", "primary-store": "cfg/timeout"},
    }
    res = pc(schema, "--name=x", flags=["--primary-store", store.url])
    assert_duplicate_error(res, "read_timeout", "write_timeout", key="cfg/timeout")
    assert res.stdout == ""


@pytest.mark.parametrize("body", [
    {"found": True, "value": "9090"},
    {"found": True, "value": "9090", "version": "7"},
    {"found": True, "value": "9090", "version": None},
])
def test_missing_version_field(pc, store, body):
    store.responses["config/port"] = (200, json.dumps(body).encode())
    schema = {"port": {"type": "integer", "default": "8080", "primary-store": "config/port"}}
    res = pc(schema, flags=["--primary-store", store.url])
    assert_failure(res)
    assert "port" in res.stderr
