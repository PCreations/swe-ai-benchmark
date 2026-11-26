"""Acceptance tests reproducing QA round 1 findings for checkpoint 2.

1. (Duplicate primary-store key errors: superseded by checkpoint 15 -
   shared store keys are now valid; see test_shared_store_keys.py.)
2. A 200 response lacking an integer 'version' is malformed and fatal; every
   malformed-response error names the parameter, not just the key.
"""
import json

import pytest

from test_primary_store import fails, ok, ps, run, store  # noqa: F401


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
