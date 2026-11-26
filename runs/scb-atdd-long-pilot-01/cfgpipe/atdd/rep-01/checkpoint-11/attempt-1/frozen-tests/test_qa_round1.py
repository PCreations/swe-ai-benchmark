"""Acceptance tests reproducing QA round 1 findings for checkpoint 2.

1. Duplicate primary-store key errors must say 'duplicate', mention
   'primary-store', both parameter names and the shared key, and must win
   over the missing-store-configuration check.
2. A 200 response lacking an integer 'version' is malformed and fatal; every
   malformed-response error names the parameter, not just the key.
"""
import json

import pytest

from test_primary_store import fails, ok, ps, run, store  # noqa: F401


# ---------------------------------------------------------------- duplicates

DUP_SCHEMA = {
    "read_timeout": {"type": "float", "primary-store": "cfg/timeout"},
    "write_timeout": {"type": "float", "primary-store": "cfg/timeout"},
}


def _check_duplicate_message(err):
    low = err.lower()
    assert "duplicate" in low, err
    assert "primary-store" in err, err
    assert "read_timeout" in err, err
    assert "write_timeout" in err, err
    assert "cfg/timeout" in err, err


def test_duplicate_key_message_with_store_flag(tmp_path, store):
    store.entries["cfg/timeout"] = "1.5"
    err = fails(run(tmp_path, DUP_SCHEMA, flags=ps(store.url)))
    _check_duplicate_message(err)
    assert store.keys_requested() == [], "must fail before resolution"


def test_duplicate_key_wins_over_missing_store_flag(tmp_path):
    err = fails(run(tmp_path, DUP_SCHEMA))
    _check_duplicate_message(err)
    assert "configured" not in err.lower(), err


def test_duplicate_key_among_other_params(tmp_path, store):
    schema = {
        "plain": {"type": "string", "default": "x"},
        "alpha_param": {"type": "integer", "default": "1", "primary-store": "shared/key"},
        "other": {"type": "integer", "default": "1", "primary-store": "unique/key"},
        "beta_param": {"type": "integer", "default": "2", "primary-store": "shared/key"},
    }
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    low = err.lower()
    assert "duplicate" in low, err
    assert "primary-store" in err, err
    assert "alpha_param" in err and "beta_param" in err, err
    assert "shared/key" in err, err
    assert store.keys_requested() == []


# ---------------------------------------------------------------- malformed 200


def _check_malformed_message(err, param):
    low = err.lower()
    assert "primary-store" in low or "primary store" in low, err
    assert param in err, err
    assert "malformed" in low or "invalid" in low, err


def test_missing_version_is_fatal(tmp_path, store):
    store.responses["cfg/name"] = (200, json.dumps({"found": True, "value": "store-name"}))
    schema = {"name": {"type": "string", "primary-store": "cfg/name"}}
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    _check_malformed_message(err, "name")


def test_missing_version_does_not_fall_through(tmp_path, store):
    store.responses["k/x"] = (200, json.dumps({"found": True, "value": "v"}))
    schema = {"svc_label": {"type": "string", "default": "d", "primary-store": "k/x"}}
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    _check_malformed_message(err, "svc_label")


@pytest.mark.parametrize("version", ["7", 1.5, None, [1], {"v": 1}])
def test_non_integer_version_is_fatal(tmp_path, store, version):
    body = json.dumps({"found": True, "value": "v", "version": version})
    store.responses["k/x"] = (200, body)
    schema = {"svc_label": {"type": "string", "default": "d", "primary-store": "k/x"}}
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    _check_malformed_message(err, "svc_label")


@pytest.mark.parametrize(
    "body",
    [
        "this is not json",
        "",
        "[]",
        json.dumps({"found": True}),
        json.dumps({"found": True, "value": 9090, "version": 1}),
        json.dumps({"value": "x", "version": 1}),
    ],
)
def test_malformed_response_error_names_parameter(tmp_path, store, body):
    store.responses["k/x"] = (200, body)
    schema = {"svc_label": {"type": "string", "default": "d", "primary-store": "k/x"}}
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    _check_malformed_message(err, "svc_label")


def test_valid_response_with_version_still_works(tmp_path, store):
    store.responses["cfg/name"] = (
        200,
        json.dumps({"found": True, "value": "store-name", "version": 3}),
    )
    schema = {"name": {"type": "string", "primary-store": "cfg/name"}}
    assert ok(run(tmp_path, schema, flags=ps(store.url))) == {"name": "store-name"}
