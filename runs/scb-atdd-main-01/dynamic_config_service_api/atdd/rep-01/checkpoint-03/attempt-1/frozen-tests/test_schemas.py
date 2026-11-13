"""Acceptance tests for checkpoint 2: schema registry, bindings, validation,
and raw (JSON/YAML/TOML) config ingestion."""

import json

import pytest

from workflow_helpers import publish

DRAFT = "https://json-schema.org/draft/2020-12/schema"

DB_SCHEMA = {
    "$schema": DRAFT,
    "type": "object",
    "properties": {
        "db": {
            "type": "object",
            "properties": {"host": {"type": "string"}, "pool": {"type": "integer"}},
            "required": ["host"],
        },
        "feature_flags": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": True,
}


def assert_error(resp, status, code=None):
    assert resp.status == status, resp
    assert resp.json is not None, resp
    err = resp.json.get("error")
    assert isinstance(err, dict), resp
    assert isinstance(err.get("code"), str)
    assert isinstance(err.get("message"), str)
    assert isinstance(err.get("details"), dict)
    if code is not None:
        assert err["code"] == code, resp
    return err


def create_schema(api, name, schema):
    r = api.post(f"/v1/schemas/{name}", {"schema": schema})
    assert r.status == 201, r
    return r.json


def bind(api, name, scope, sname, sversion):
    r = api.post(
        f"/v1/configs/{name}:bind",
        {"scope": scope, "schema_ref": {"name": sname, "version": sversion}},
    )
    assert r.status == 200, r
    return r.json


def create_cfg(api, name, body):
    r = api.post(f"/v1/configs/{name}", body)
    assert r.status == 201, r
    return r.json


def version_numbers(payload):
    """Extract the list of schema version integers from a list response."""
    if isinstance(payload, dict):
        vs = payload.get("versions")
    else:
        vs = payload
    assert isinstance(vs, list), payload
    out = []
    for v in vs:
        if isinstance(v, dict):
            out.append(v["version"])
        else:
            out.append(v)
    return out


# ---------------------------------------------------------------- schema registry


def test_create_schema_first_version(api, uniq):
    s = uniq("s")
    r = api.post(f"/v1/schemas/{s}", {"schema": DB_SCHEMA})
    assert r.status == 201, r
    assert r.json == {"name": s, "version": 1}


def test_schema_versions_increment_per_name(api, uniq):
    s = uniq("s")
    assert create_schema(api, s, {"type": "object"})["version"] == 1
    assert create_schema(api, s, {"type": "object", "required": ["a"]})["version"] == 2
    assert create_schema(api, s, {"type": "object", "required": ["b"]})["version"] == 3
    assert create_schema(api, s + "X", {"type": "object"})["version"] == 1


def test_list_schema_versions_ascending(api, uniq):
    s = uniq("s")
    for i in range(3):
        create_schema(api, s, {"type": "object", "minProperties": i})
    r = api.post(f"/v1/schemas/{s}/versions", {})
    assert r.status == 200, r
    assert version_numbers(r.json) == [1, 2, 3]


def test_list_schema_versions_missing(api, uniq):
    r = api.post(f"/v1/schemas/{uniq('nope')}/versions", {})
    assert_error(r, 404, "not_found")


def test_get_schema_version_returns_stored_schema(api, uniq):
    s = uniq("s")
    create_schema(api, s, {"type": "object"})
    create_schema(api, s, DB_SCHEMA)
    r = api.post(f"/v1/schemas/{s}/2", {})
    assert r.status == 200, r
    assert r.json["schema"] == DB_SCHEMA
    r1 = api.post(f"/v1/schemas/{s}/1", {})
    assert r1.status == 200, r1
    assert r1.json["schema"] == {"type": "object"}


def test_get_schema_version_missing(api, uniq):
    s = uniq("s")
    create_schema(api, s, {"type": "object"})
    assert_error(api.post(f"/v1/schemas/{s}/2", {}), 404, "not_found")
    assert_error(api.post(f"/v1/schemas/{uniq('none')}/1", {}), 404, "not_found")


def test_create_raw_schema_json(api, uniq):
    s = uniq("s")
    raw = json.dumps({"type": "object", "required": ["a"]})
    r = api.post(f"/v1/schemas/{s}", {"raw_schema": raw, "raw_format": "json"})
    assert r.status == 201, r
    assert r.json == {"name": s, "version": 1}
    g = api.post(f"/v1/schemas/{s}/1", {})
    assert g.status == 200, g
    assert g.json["schema"] == {"type": "object", "required": ["a"]}


def test_create_raw_schema_yaml(api, uniq):
    s = uniq("s")
    raw = "type: object\nproperties:\n  port:\n    type: integer\nrequired:\n  - port\n"
    r = api.post(f"/v1/schemas/{s}", {"raw_schema": raw, "raw_format": "yaml"})
    assert r.status == 201, r
    g = api.post(f"/v1/schemas/{s}/1", {})
    assert g.json["schema"] == {
        "type": "object",
        "properties": {"port": {"type": "integer"}},
        "required": ["port"],
    }


def test_create_raw_schema_unsupported_format(api, uniq):
    r = api.post(f"/v1/schemas/{uniq('s')}", {"raw_schema": "{}", "raw_format": "xml"})
    assert_error(r, 415, "unsupported_format")


@pytest.mark.parametrize(
    "schema",
    [
        {"type": 5},
        {"type": "notatype"},
        {"required": "a"},
        {"properties": []},
        {"minLength": -1},
    ],
)
def test_create_schema_invalid(api, uniq, schema):
    r = api.post(f"/v1/schemas/{uniq('s')}", {"schema": schema})
    assert_error(r, 422, "schema_invalid")


def test_create_schema_external_ref_rejected(api, uniq):
    schema = {"type": "object", "properties": {"a": {"$ref": "https://example.com/x.json"}}}
    r = api.post(f"/v1/schemas/{uniq('s')}", {"schema": schema})
    err = assert_error(r, 422, "schema_invalid")
    assert err["details"].get("reason") == "external_ref_not_allowed"


def test_create_schema_internal_ref_allowed_and_used(api, uniq):
    s, n = uniq("s"), uniq("c")
    schema = {
        "$defs": {"port": {"type": "integer"}},
        "type": "object",
        "properties": {"port": {"$ref": "#/$defs/port"}},
    }
    create_schema(api, s, schema)
    bind(api, n, {}, s, 1)
    r = api.post(f"/v1/configs/{n}", {"scope": {}, "config": {"port": "x"}})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["path"] == "/port"
    assert err["details"]["rule"] == "type"
    create_cfg(api, n, {"scope": {}, "config": {"port": 80}})


def test_create_raw_schema_too_large(api, uniq):
    raw = json.dumps({"type": "object", "description": "x" * (1024 * 1024 + 10)})
    r = api.post(f"/v1/schemas/{uniq('s')}", {"raw_schema": raw, "raw_format": "json"})
    assert_error(r, 413, "too_large")


def test_schema_version_limit(api, uniq):
    s = uniq("s")
    for i in range(1000):
        r = api.post(f"/v1/schemas/{s}", {"schema": {"type": "object", "maxProperties": i}})
        assert r.status == 201, (i, r)
    r = api.post(f"/v1/schemas/{s}", {"schema": {"type": "object", "maxProperties": 5000}})
    assert_error(r, 409, "conflict")


# ---------------------------------------------------------------- bindings


def test_bind_and_read_binding(api, uniq):
    s, n = uniq("s"), uniq("billing")
    create_schema(api, s, {"type": "object"})
    create_schema(api, s, DB_SCHEMA)
    scope = {"env": "prod", "app": "billing"}
    r = api.post(f"/v1/configs/{n}:bind", {"scope": scope, "schema_ref": {"name": s, "version": 2}})
    assert r.status == 200, r
    assert r.json == {"name": n, "scope": scope, "schema_ref": {"name": s, "version": 2}, "active": True}
    g = api.post(f"/v1/configs/{n}/schema", {"scope": {"app": "billing", "env": "prod"}})
    assert g.status == 200, g
    assert g.json["name"] == n
    assert g.json["scope"] == scope
    assert g.json["schema_ref"] == {"name": s, "version": 2}


def test_rebind_updates_binding(api, uniq):
    s, n = uniq("s"), uniq("c")
    create_schema(api, s, {"type": "object"})
    create_schema(api, s, {"type": "object", "required": ["a"]})
    bind(api, n, {}, s, 1)
    bind(api, n, {}, s, 2)
    g = api.post(f"/v1/configs/{n}/schema", {"scope": {}})
    assert g.json["schema_ref"] == {"name": s, "version": 2}


def test_binding_is_per_scope(api, uniq):
    s, n = uniq("s"), uniq("c")
    create_schema(api, s, {"type": "object"})
    bind(api, n, {"env": "prod"}, s, 1)
    assert_error(api.post(f"/v1/configs/{n}/schema", {"scope": {"env": "dev"}}), 404, "not_found")


def test_read_binding_missing(api, uniq):
    r = api.post(f"/v1/configs/{uniq('c')}/schema", {"scope": {"env": "prod"}})
    assert_error(r, 404, "not_found")


def test_bind_missing_schema(api, uniq):
    r = api.post(
        f"/v1/configs/{uniq('c')}:bind",
        {"scope": {}, "schema_ref": {"name": uniq("missing"), "version": 1}},
    )
    assert_error(r, 404, "not_found")


def test_bind_missing_schema_version_conflict(api, uniq):
    s = uniq("s")
    create_schema(api, s, {"type": "object"})
    r = api.post(f"/v1/configs/{uniq('c')}:bind", {"scope": {}, "schema_ref": {"name": s, "version": 7}})
    assert_error(r, 409, "conflict")


def test_bind_does_not_modify_config_versions(api, uniq):
    s, n = uniq("s"), uniq("c")
    create_schema(api, s, {"type": "object"})
    create_cfg(api, n, {"scope": {}, "config": {"a": 1}})
    bind(api, n, {}, s, 1)
    lst = api.post(f"/v1/configs/{n}:versions", {"scope": {}})
    assert lst.status == 200, lst
    assert [(v["version"], v["active"]) for v in lst.json["versions"]] == [(1, False)]


# ---------------------------------------------------------------- create with validation


def test_create_validated_against_binding_ok_and_fail(api, uniq):
    s, n = uniq("s"), uniq("c")
    create_schema(api, s, DB_SCHEMA)
    scope = {"env": "prod"}
    bind(api, n, scope, s, 1)
    create_cfg(api, n, {"scope": scope, "config": {"db": {"host": "h", "pool": 8}}})
    r = api.post(f"/v1/configs/{n}", {"scope": scope, "config": {"db": {"host": "h", "pool": "8"}}})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"] == {"path": "/db/pool", "rule": "type", "expected": "integer", "actual": "string"}
    # failed create did not create a version
    lst = api.post(f"/v1/configs/{n}:versions", {"scope": scope})
    assert [v["version"] for v in lst.json["versions"]] == [1]


def test_create_validation_required_rule(api, uniq):
    s, n = uniq("s"), uniq("c")
    create_schema(api, s, DB_SCHEMA)
    bind(api, n, {}, s, 1)
    r = api.post(f"/v1/configs/{n}", {"scope": {}, "config": {"db": {"pool": 1}}})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["rule"] == "required"
    assert err["details"]["path"] in ("/db", "/db/host")


def test_create_validation_enum_rule(api, uniq):
    s, n = uniq("s"), uniq("c")
    create_schema(api, s, {"type": "object", "properties": {"mode": {"enum": ["a", "b"]}}})
    bind(api, n, {}, s, 1)
    err = assert_error(api.post(f"/v1/configs/{n}", {"scope": {}, "config": {"mode": "c"}}), 422, "validation_failed")
    assert err["details"]["path"] == "/mode"
    assert err["details"]["rule"] == "enum"


def test_create_validation_pattern_rule(api, uniq):
    s, n = uniq("s"), uniq("c")
    create_schema(api, s, {"type": "object", "properties": {"id": {"type": "string", "pattern": "^[a-z]+$"}}})
    bind(api, n, {}, s, 1)
    err = assert_error(api.post(f"/v1/configs/{n}", {"scope": {}, "config": {"id": "AB1"}}), 422, "validation_failed")
    assert err["details"]["path"] == "/id"
    assert err["details"]["rule"] == "pattern"


def test_validation_error_smallest_pointer(api, uniq):
    s, n = uniq("s"), uniq("c")
    schema = {
        "type": "object",
        "properties": {
            "z": {"type": "integer"},
            "b": {"type": "object", "properties": {"y": {"type": "string"}}},
            "a": {"type": "array", "items": {"type": "integer"}},
        },
    }
    create_schema(api, s, schema)
    bind(api, n, {}, s, 1)
    cfg = {"z": "no", "b": {"y": 3}, "a": [1, 2, "x", "y"]}
    for _ in range(2):
        err = assert_error(api.post(f"/v1/configs/{n}", {"scope": {}, "config": cfg}), 422, "validation_failed")
        assert err["details"] == {"path": "/a/2", "rule": "type", "expected": "integer", "actual": "string"}


def test_create_schema_ref_override_does_not_change_binding(api, uniq):
    s1, s2, n = uniq("s1"), uniq("s2"), uniq("c")
    create_schema(api, s1, {"type": "object", "required": ["a"]})
    create_schema(api, s2, {"type": "object", "required": ["b"]})
    bind(api, n, {}, s1, 1)
    # Valid against override s2 even though invalid against binding s1.
    create_cfg(api, n, {"scope": {}, "config": {"b": 1}, "schema_ref": {"name": s2, "version": 1}})
    # Invalid against override.
    r = api.post(f"/v1/configs/{n}", {"scope": {}, "config": {"a": 1}, "schema_ref": {"name": s2, "version": 1}})
    assert_error(r, 422, "validation_failed")
    g = api.post(f"/v1/configs/{n}/schema", {"scope": {}})
    assert g.json["schema_ref"] == {"name": s1, "version": 1}
    # Binding still enforced when no override.
    assert_error(api.post(f"/v1/configs/{n}", {"scope": {}, "config": {"b": 2}}), 422, "validation_failed")


def test_create_without_schema_no_validation(api, uniq):
    n = uniq("c")
    r = api.post(f"/v1/configs/{n}", {"scope": {}, "config": {"anything": [1, "x"]}})
    assert r.status == 201, r


# ---------------------------------------------------------------- raw config ingestion


def get_stored(api, name, scope, version):
    r = api.post(f"/v1/configs/{name}/{version}", {"scope": scope})
    assert r.status == 200, r
    return r.json["config"]


def test_raw_json_config(api, uniq):
    n = uniq("c")
    r = api.post(f"/v1/configs/{n}", {"scope": {}, "raw_config": '{"b": 2, "a": {"x": 1.0}}', "raw_format": "json"})
    assert r.status == 201, r
    assert r.json["version"] == 1
    assert get_stored(api, n, {}, 1) == {"a": {"x": 1}, "b": 2}
    g = api.post(f"/v1/configs/{n}/1", {"scope": {}})
    assert b'"config":{"a":{"x":1},"b":2}' in g.raw
    assert b"raw_config" not in g.raw


def test_raw_yaml_config(api, uniq):
    n = uniq("c")
    raw = "db:\n  host: prod.db\n  pool: 8\nfeature_flags: [a, b]\n"
    create_cfg(api, n, {"scope": {}, "raw_config": raw, "raw_format": "yaml"})
    assert get_stored(api, n, {}, 1) == {"db": {"host": "prod.db", "pool": 8}, "feature_flags": ["a", "b"]}


def test_raw_yaml_scalars_json_types(api, uniq):
    n = uniq("c")
    raw = "s: hello\ni: 42\nf: 1.5\nt: true\nfl: false\nnul: null\nq: \"007\"\nlst:\n  - 1\n  - two\n"
    create_cfg(api, n, {"scope": {}, "raw_config": raw, "raw_format": "yaml"})
    assert get_stored(api, n, {}, 1) == {
        "s": "hello", "i": 42, "f": 1.5, "t": True, "fl": False, "nul": None, "q": "007", "lst": [1, "two"],
    }


def test_raw_yaml_12_semantics_yes_is_string(api, uniq):
    n = uniq("c")
    create_cfg(api, n, {"scope": {}, "raw_config": "a: yes\nb: off\n", "raw_format": "yaml"})
    assert get_stored(api, n, {}, 1) == {"a": "yes", "b": "off"}


def test_raw_toml_config(api, uniq):
    n = uniq("c")
    raw = 'title = "x"\nflags = ["a", "b"]\n[db]\nhost = "h"\npool = 8\nratio = 0.5\nenabled = true\n'
    create_cfg(api, n, {"scope": {}, "raw_config": raw, "raw_format": "toml"})
    assert get_stored(api, n, {}, 1) == {
        "title": "x", "flags": ["a", "b"], "db": {"host": "h", "pool": 8, "ratio": 0.5, "enabled": True},
    }


def test_raw_toml_datetime_as_string_ok(api, uniq):
    n = uniq("c")
    create_cfg(api, n, {"scope": {}, "raw_config": 'when = "1979-05-27T07:32:00Z"\n', "raw_format": "toml"})
    assert get_stored(api, n, {}, 1) == {"when": "1979-05-27T07:32:00Z"}


@pytest.mark.parametrize(
    "raw",
    [
        "when = 1979-05-27T07:32:00Z\n",
        "when = 1979-05-27T07:32:00\n",
        "when = 1979-05-27\n",
        "when = 07:32:00\n",
        "[t]\nwhen = [1979-05-27]\n",
    ],
)
def test_raw_toml_datetime_rejected(api, uniq, raw):
    r = api.post(f"/v1/configs/{uniq('c')}", {"scope": {}, "raw_config": raw, "raw_format": "toml"})
    err = assert_error(r, 422, "unprocessable")
    assert err["details"].get("reason") == "non_json_type"


@pytest.mark.parametrize(
    "raw",
    [
        "base: &b\n  x: 1\nother: *b\n",
        "base: &b\n  x: 1\nother:\n  <<: *b\n  y: 2\n",
        "a: !custom 1\n",
        "a: !!python/object:os.system x\n",
        "<<: {x: 1}\n",
    ],
)
def test_raw_yaml_disallowed_features(api, uniq, raw):
    r = api.post(f"/v1/configs/{uniq('c')}", {"scope": {}, "raw_config": raw, "raw_format": "yaml"})
    err = assert_error(r, 422, "unprocessable")
    assert err["details"].get("reason") == "yaml_feature_not_allowed"


def test_raw_yaml_non_string_key_rejected(api, uniq):
    r = api.post(f"/v1/configs/{uniq('c')}", {"scope": {}, "raw_config": "1: a\n", "raw_format": "yaml"})
    assert_error(r, 422, "unprocessable")


@pytest.mark.parametrize(
    "raw",
    ['{"a": 1,}', '{"a": 1 // c\n}', '{"a": /* c */ 1}', "{'a': 1}", '{"a": NaN}', '{"a": 1'],
)
def test_raw_json_invalid_rejected(api, uniq, raw):
    r = api.post(f"/v1/configs/{uniq('c')}", {"scope": {}, "raw_config": raw, "raw_format": "json"})
    assert_error(r, 422, "unprocessable")


def test_raw_invalid_yaml_and_toml_syntax(api, uniq):
    r = api.post(f"/v1/configs/{uniq('c')}", {"scope": {}, "raw_config": "a: [1, 2\n", "raw_format": "yaml"})
    assert_error(r, 422, "unprocessable")
    r = api.post(f"/v1/configs/{uniq('d')}", {"scope": {}, "raw_config": "a = = 1\n", "raw_format": "toml"})
    assert_error(r, 422, "unprocessable")


@pytest.mark.parametrize(
    "fmt,raw",
    [("json", "[1, 2]"), ("json", "3"), ("json", '"s"'), ("yaml", "- a\n- b\n"), ("yaml", "just a string\n")],
)
def test_raw_root_must_be_object(api, uniq, fmt, raw):
    r = api.post(f"/v1/configs/{uniq('c')}", {"scope": {}, "raw_config": raw, "raw_format": fmt})
    assert_error(r, 422, "unprocessable")


def test_raw_unsupported_format(api, uniq):
    r = api.post(f"/v1/configs/{uniq('c')}", {"scope": {}, "raw_config": "a=1", "raw_format": "ini"})
    assert_error(r, 415, "unsupported_format")


def test_raw_yaml_validated_against_binding(api, uniq):
    s, n = uniq("s"), uniq("c")
    create_schema(api, s, DB_SCHEMA)
    bind(api, n, {}, s, 1)
    r = api.post(f"/v1/configs/{n}", {"scope": {}, "raw_config": "db:\n  host: h\n  pool: '8'\n", "raw_format": "yaml"})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"] == {"path": "/db/pool", "rule": "type", "expected": "integer", "actual": "string"}


# ---------------------------------------------------------------- resolve with validation


def test_spec_example_flow(api, uniq):
    s, base, n = uniq("cfg"), uniq("base"), uniq("billing")
    create_schema(api, s, DB_SCHEMA)
    publish(api, base, {"scope": {"env": "prod"}, "config": {"db": {"host": "base.db", "pool": 4}, "log": "info"}})
    scope = {"env": "prod", "app": "billing"}
    bind(api, n, scope, s, 1)
    publish(api, n, {
        "scope": scope,
        "raw_config": "db:\n  host: prod.db\n  pool: 8\nfeature_flags: [a, b]\n",
        "raw_format": "yaml",
        "includes": [{"name": base, "scope": {"env": "prod"}}],
    })
    r = api.post(f"/v1/configs/{n}:resolve", {"scope": scope})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {
        "db": {"host": "prod.db", "pool": 8}, "feature_flags": ["a", "b"], "log": "info",
    }
    assert r.json["validated_against"] == {"name": s, "version": 1}
    assert r.json["version_used"] == 1


def test_resolve_validation_failure_from_include(api, uniq):
    s, base, n = uniq("s"), uniq("base"), uniq("c")
    create_schema(api, s, DB_SCHEMA)
    publish(api, base, {"scope": {}, "config": {"db": {"pool": "8"}}})
    publish(api, n, {"scope": {}, "config": {"db": {"host": "h"}}, "includes": [{"name": base, "scope": {}}]})
    bind(api, n, {}, s, 1)
    r = api.post(f"/v1/configs/{n}:resolve", {"scope": {}})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"] == {"path": "/db/pool", "rule": "type", "expected": "integer", "actual": "string"}


def test_resolve_with_schema_ref_override(api, uniq):
    s, n = uniq("s"), uniq("c")
    create_schema(api, s, {"type": "object", "required": ["missing"]})
    create_schema(api, s, {"type": "object"})
    publish(api, n, {"scope": {}, "config": {"a": 1}})
    r = api.post(f"/v1/configs/{n}:resolve", {"scope": {}, "schema_ref": {"name": s, "version": 2}})
    assert r.status == 200, r
    assert r.json["validated_against"] == {"name": s, "version": 2}
    r = api.post(f"/v1/configs/{n}:resolve", {"scope": {}, "schema_ref": {"name": s, "version": 1}})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["rule"] == "required"


def test_resolve_without_schema_still_works(api, uniq):
    n = uniq("c")
    publish(api, n, {"scope": {}, "config": {"a": 1}})
    r = api.post(f"/v1/configs/{n}:resolve", {"scope": {}})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"a": 1}


# ---------------------------------------------------------------- validate endpoint


def test_validate_resolved_vs_stored(api, uniq):
    s, base, n = uniq("s"), uniq("base"), uniq("c")
    schema = {"type": "object", "required": ["host", "port"]}
    create_schema(api, s, schema)
    publish(api, base, {"scope": {}, "config": {"port": 5432}})
    publish(api, n, {"scope": {}, "config": {"host": "h"}, "includes": [{"name": base, "scope": {}}]})
    bind(api, n, {}, s, 1)
    r = api.post(f"/v1/configs/{n}:validate", {"scope": {}})
    assert r.status == 200, r
    assert r.json == {
        "name": n, "scope": {}, "version_used": 1, "mode": "resolved", "valid": True,
        "validated_against": {"name": s, "version": 1},
    }
    r = api.post(f"/v1/configs/{n}:validate", {"scope": {}, "mode": "stored"})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["rule"] == "required"


def test_validate_specific_version_and_override(api, uniq):
    s, n = uniq("s"), uniq("c")
    create_schema(api, s, {"type": "object", "properties": {"a": {"type": "integer"}}})
    create_schema(api, s, {"type": "object", "properties": {"a": {"type": "string"}}})
    scope = {"env": "prod", "app": "billing"}
    publish(api, n, {"scope": scope, "config": {"a": 1}})
    publish(api, n, {"scope": scope, "config": {"a": "x"}})
    bind(api, n, scope, s, 1)
    r = api.post(f"/v1/configs/{n}:validate", {"scope": scope, "version": 1, "mode": "stored"})
    assert r.status == 200, r
    assert r.json["version_used"] == 1
    assert r.json["mode"] == "stored"
    assert r.json["valid"] is True
    assert r.json["validated_against"] == {"name": s, "version": 1}
    # active (v2) is invalid against binding
    r = api.post(f"/v1/configs/{n}:validate", {"scope": scope})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"] == {"path": "/a", "rule": "type", "expected": "integer", "actual": "string"}
    # override with schema v2 makes active valid
    r = api.post(f"/v1/configs/{n}:validate", {"scope": scope, "schema_ref": {"name": s, "version": 2}})
    assert r.status == 200, r
    assert r.json["version_used"] == 2
    assert r.json["validated_against"] == {"name": s, "version": 2}


def test_validate_does_not_change_state(api, uniq):
    s, n = uniq("s"), uniq("c")
    create_schema(api, s, {"type": "object"})
    publish(api, n, {"scope": {}, "config": {"a": 1}})
    publish(api, n, {"scope": {}, "config": {"a": 2}})
    bind(api, n, {}, s, 1)
    api.post(f"/v1/configs/{n}:validate", {"scope": {}, "version": 1})
    lst = api.post(f"/v1/configs/{n}:versions", {"scope": {}})
    assert [(v["version"], v["active"]) for v in lst.json["versions"]] == [(1, False), (2, True)]


def test_validate_missing_config(api, uniq):
    s = uniq("s")
    create_schema(api, s, {"type": "object"})
    r = api.post(f"/v1/configs/{uniq('none')}:validate", {"scope": {}, "schema_ref": {"name": s, "version": 1}})
    assert_error(r, 404, "not_found")


def test_validate_after_binding_added_later(api, uniq):
    """Config created before binding; binding later makes validate fail."""
    s, n = uniq("s"), uniq("c")
    publish(api, n, {"scope": {}, "config": {"pool": "8"}})
    create_schema(api, s, {"type": "object", "properties": {"pool": {"type": "integer"}}})
    bind(api, n, {}, s, 1)
    err = assert_error(api.post(f"/v1/configs/{n}:validate", {"scope": {}}), 422, "validation_failed")
    assert err["details"]["path"] == "/pool"
    assert err["message"] == "Config does not conform to schema"
