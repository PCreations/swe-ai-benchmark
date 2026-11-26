"""Acceptance tests reproducing QA round 1 findings for checkpoint 3.

1. An object holding object-valued child entries is a group; a string 'type'
   on it is a schema violation (at any depth), detected before resolution.
2. Empty groups appear in the output as empty JSON objects, at any depth.
3. Unknown-type errors use the word 'unrecognized', with full path and type.
"""
import pytest

from test_groups_custom_types import ok
from test_primary_store import fails, ps, run, store  # noqa: F401


# ---------------------------------------------------------------- group with own type


def _check_group_type_error(err, path):
    assert f"'{path}'" in err or path in err, err
    low = err.lower()
    assert "group" in low or "type" in low, err


def test_group_with_own_type_rejected(tmp_path):
    schema = {"server": {"type": "string", "host": {"type": "string", "default": "localhost"}}}
    err = fails(run(tmp_path, schema))
    _check_group_type_error(err, "server")
    assert "unresolved" not in err.lower(), err


def test_group_with_own_type_and_default_rejected(tmp_path):
    schema = {"svc": {"type": "integer", "default": "1", "port": {"type": "port", "default": "80"}}}
    err = fails(run(tmp_path, schema))
    _check_group_type_error(err, "svc")


def test_nested_group_with_own_type_rejected(tmp_path):
    schema = {
        "a": {
            "b": {"type": "string", "default": "x", "c": {"type": "string", "default": "y"}},
            "d": {"type": "string", "default": "z"},
        }
    }
    err = fails(run(tmp_path, schema))
    _check_group_type_error(err, "a.b")


def test_group_with_own_type_halts_before_resolution(tmp_path, store):
    store.entries["k"] = "v"
    schema = {
        "p": {"type": "string", "primary-store": "k"},
        "g": {"type": "string", "default": "1", "x": {"type": "string", "default": "2"}},
    }
    err = fails(run(tmp_path, schema, flags=ps(store.url)))
    _check_group_type_error(err, "g")
    assert store.keys_requested() == [], "must fail before resolution"


# ---------------------------------------------------------------- empty groups


def test_empty_group_at_root_in_output(tmp_path):
    schema = {"empty": {}, "server": {"host": {"type": "string", "default": "localhost"}}}
    data = ok(run(tmp_path, schema))
    assert data == {"empty": {}, "server": {"host": "localhost"}}


def test_nested_empty_group_in_output(tmp_path):
    schema = {"a": {"b": {}, "x": {"type": "integer", "default": "1"}}}
    data = ok(run(tmp_path, schema))
    assert data == {"a": {"b": {}, "x": 1}}


def test_deep_empty_group_chain_in_output(tmp_path):
    schema = {"a": {"b": {"c": {}}}, "p": {"type": "string", "default": "v"}}
    data = ok(run(tmp_path, schema))
    assert data == {"a": {"b": {"c": {}}}, "p": "v"}


# ---------------------------------------------------------------- unrecognized type


def test_unrecognized_type_wording_nested(tmp_path):
    # "url" became a built-in type in checkpoint 17; use a still-unknown name.
    schema = {"metrics": {"endpoint": {"type": "uri", "default": "http://localhost"}}}
    err = fails(run(tmp_path, schema))
    assert "metrics.endpoint" in err, err
    assert "uri" in err, err
    assert "unrecognized" in err.lower(), err


def test_unrecognized_type_wording_root(tmp_path):
    # "duration" became a built-in type in checkpoint 5; use a still-unknown name.
    schema = {"t": {"type": "timespan", "default": "5s"}}
    err = fails(run(tmp_path, schema))
    assert "'t'" in err or " t" in err, err
    assert "timespan" in err, err
    assert "unrecognized" in err.lower(), err
