"""Acceptance tests for checkpoint 2: schema registry, bindings, validation,
and raw (JSON/YAML/TOML) config ingestion."""

import json

import pytest

PROD = {"env": "prod"}
BILLING = {"env": "prod", "app": "billing"}

CFG_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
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


def assert_error(resp, status, code):
    assert resp.status == status, resp
    assert resp.json is not None and "error" in resp.json, resp
    err = resp.json["error"]
    if isinstance(code, (tuple, list)):
        assert err["code"] in code, resp
    else:
        assert err["code"] == code, resp
    assert isinstance(err.get("message"), str)
    assert isinstance(err.get("details"), dict)
    return err


def create_schema(client, name, schema):
    return client.post("/v1/schemas/%s" % name, {"schema": schema})


def bind(client, name, scope, sname, sversion):
    return client.post(
        "/v1/configs/%s:bind" % name,
        {"scope": scope, "schema_ref": {"name": sname, "version": sversion}},
    )


def create_raw(client, name, scope, raw, fmt, **extra):
    body = {"scope": scope, "raw_config": raw, "raw_format": fmt}
    body.update(extra)
    return client.post("/v1/configs/%s" % name, body)


def get_version(client, name, scope, version):
    r = client.post("/v1/configs/%s/%d" % (name, version), {"scope": scope})
    assert r.status == 200, r
    return r.json


def version_numbers(payload):
    items = payload["versions"] if isinstance(payload, dict) else payload
    out = []
    for it in items:
        out.append(it["version"] if isinstance(it, dict) else it)
    return out


def setup_billing(client, uid, pool=8):
    """Example 1 of the spec: schema + binding + YAML-backed config."""
    sname, base, app = uid + "_cfg", uid + "_base", uid + "_billing"
    r = create_schema(client, sname, CFG_SCHEMA)
    assert r.status == 201, r
    r = client.publish(base, PROD, {"db": {"host": "base.db", "pool": 4}})
    assert r.status == 201, r
    r = bind(client, app, BILLING, sname, 1)
    assert r.status == 200, r
    raw = "db:\n  host: prod.db\n  pool: %s\nfeature_flags: [a, b]\n" % pool
    r = create_raw(client, app, BILLING, raw, "yaml", includes=[{"name": base, "scope": PROD}])
    return sname, base, app, r


# ------------------------------------------------------------ schema registry


def test_create_schema_first_version(client, uid):
    r = create_schema(client, uid, CFG_SCHEMA)
    assert r.status == 201, r
    assert r.json == {"name": uid, "version": 1}
    assert r.headers["content-type"].startswith("application/json")


def test_schema_versions_increment_per_name(client, uid):
    a, b = uid + "_a", uid + "_b"
    assert create_schema(client, a, {"type": "object"}).json["version"] == 1
    assert create_schema(client, a, {"type": "object", "title": "x"}).json["version"] == 2
    assert create_schema(client, b, {"type": "object"}).json["version"] == 1
    assert create_schema(client, a, {"type": "object", "title": "y"}).json["version"] == 3


def test_list_schema_versions_ascending(client, uid):
    for i in range(3):
        r = create_schema(client, uid, {"type": "object", "title": "t%d" % i})
        assert r.status == 201, r
    r = client.post("/v1/schemas/%s/versions" % uid, {})
    assert r.status == 200, r
    assert version_numbers(r.json) == [1, 2, 3]


def test_get_schema_version_returns_stored_schema(client, uid):
    create_schema(client, uid, {"type": "object"})
    create_schema(client, uid, CFG_SCHEMA)
    r = client.post("/v1/schemas/%s/2" % uid, {})
    assert r.status == 200, r
    stored = r.json.get("schema", r.json)
    assert stored == CFG_SCHEMA
    r1 = client.post("/v1/schemas/%s/1" % uid, {})
    assert r1.status == 200, r1
    assert r1.json.get("schema", r1.json) == {"type": "object"}


def test_get_missing_schema_version_404(client, uid):
    create_schema(client, uid, {"type": "object"})
    r = client.post("/v1/schemas/%s/5" % uid, {})
    assert_error(r, 404, "not_found")
    r = client.post("/v1/schemas/%s_nope/1" % uid, {})
    assert_error(r, 404, "not_found")


def test_create_schema_from_raw_yaml(client, uid):
    raw = "type: object\nproperties:\n  port:\n    type: integer\nrequired: [port]\n"
    r = client.post("/v1/schemas/%s" % uid, {"raw_schema": raw, "raw_format": "yaml"})
    assert r.status == 201, r
    assert r.json == {"name": uid, "version": 1}
    r = client.post("/v1/schemas/%s/1" % uid, {})
    assert r.status == 200, r
    assert r.json.get("schema", r.json) == {
        "type": "object",
        "properties": {"port": {"type": "integer"}},
        "required": ["port"],
    }


def test_create_schema_from_raw_json(client, uid):
    raw = json.dumps(CFG_SCHEMA)
    r = client.post("/v1/schemas/%s" % uid, {"raw_schema": raw, "raw_format": "json"})
    assert r.status == 201, r
    r = client.post("/v1/schemas/%s/1" % uid, {})
    assert r.json.get("schema", r.json) == CFG_SCHEMA


def test_create_schema_unsupported_raw_format(client, uid):
    r = client.post("/v1/schemas/%s" % uid, {"raw_schema": "a = 1", "raw_format": "xml"})
    assert_error(r, 415, "unsupported_format")


def test_create_schema_invalid_definition(client, uid):
    r = create_schema(client, uid, {"type": 5})
    assert_error(r, 422, "schema_invalid")
    r = create_schema(client, uid, {"type": "object", "required": "host"})
    assert_error(r, 422, "schema_invalid")
    # nothing was created
    r = client.post("/v1/schemas/%s/1" % uid, {})
    assert r.status == 404, r


def test_create_schema_external_ref_rejected(client, uid):
    schema = {"type": "object", "properties": {"a": {"$ref": "https://example.com/s.json"}}}
    r = create_schema(client, uid, schema)
    err = assert_error(r, 422, "schema_invalid")
    assert err["details"].get("reason") == "external_ref_not_allowed"


def test_create_schema_internal_ref_allowed_and_enforced(client, uid):
    schema = {
        "$defs": {"port": {"type": "integer"}},
        "type": "object",
        "properties": {"port": {"$ref": "#/$defs/port"}},
    }
    r = create_schema(client, uid, schema)
    assert r.status == 201, r
    app = uid + "_app"
    r = client.post(
        "/v1/configs/%s" % app,
        {"scope": PROD, "config": {"port": "x"}, "schema_ref": {"name": uid, "version": 1}},
    )
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["path"] == "/port"
    assert err["details"]["rule"] == "type"


def test_raw_schema_too_large(client, uid):
    raw = json.dumps({"type": "object", "description": "x" * (1024 * 1024 + 10)})
    r = client.post("/v1/schemas/%s" % uid, {"raw_schema": raw, "raw_format": "json"})
    assert_error(r, 413, "too_large")


def test_schema_versions_limit_1000(client, uid):
    for i in range(1000):
        r = create_schema(client, uid, {"type": "object", "title": "v%d" % i})
        assert r.status == 201, r
    assert r.json["version"] == 1000
    r = create_schema(client, uid, {"type": "object", "title": "overflow"})
    assert_error(r, 409, "conflict")


# ------------------------------------------------------------ bindings


def test_bind_and_read_binding(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, CFG_SCHEMA)
    create_schema(client, sname, CFG_SCHEMA)
    r = bind(client, "billing_" + uid, {"app": "billing", "env": "prod"}, sname, 2)
    assert r.status == 200, r
    assert r.json == {
        "name": "billing_" + uid,
        "scope": BILLING,
        "schema_ref": {"name": sname, "version": 2},
        "active": True,
    }
    r = client.post("/v1/configs/billing_%s/schema" % uid, {"scope": BILLING})
    assert r.status == 200, r
    assert r.json == {
        "name": "billing_" + uid,
        "scope": BILLING,
        "schema_ref": {"name": sname, "version": 2},
    }


def test_rebind_updates_active_binding(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, CFG_SCHEMA)
    create_schema(client, sname, {"type": "object"})
    assert bind(client, uid, PROD, sname, 2).status == 200
    assert bind(client, uid, PROD, sname, 1).status == 200
    r = client.post("/v1/configs/%s/schema" % uid, {"scope": PROD})
    assert r.status == 200, r
    assert r.json["schema_ref"] == {"name": sname, "version": 1}


def test_binding_is_per_scope(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, CFG_SCHEMA)
    assert bind(client, uid, PROD, sname, 1).status == 200
    r = client.post("/v1/configs/%s/schema" % uid, {"scope": {"env": "dev"}})
    assert r.status == 404, r


def test_read_binding_missing_404(client, uid):
    r = client.post("/v1/configs/%s/schema" % uid, {"scope": PROD})
    assert_error(r, 404, ("not_found", "schema_not_bound"))


def test_bind_missing_schema_404(client, uid):
    r = bind(client, uid, PROD, uid + "_nope", 1)
    assert_error(r, 404, "not_found")


def test_bind_missing_schema_version_409(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, CFG_SCHEMA)
    r = bind(client, uid, PROD, sname, 7)
    assert_error(r, 409, "conflict")


def test_bind_does_not_create_config_versions(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, CFG_SCHEMA)
    client.publish(uid, PROD, {"db": {"host": "h"}})
    assert bind(client, uid, PROD, sname, 1).status == 200
    r = client.post("/v1/configs/%s:versions" % uid, {"scope": PROD})
    assert r.status == 200, r
    assert [v["version"] for v in r.json["versions"]] == [1]
    r = client.post("/v1/configs/%s:active" % uid, {"scope": PROD})
    assert r.json["version"] == 1


# ------------------------------------------------------------ create + validation


def test_create_with_yaml_and_binding_example(client, uid):
    _, base, app, r = setup_billing(client, uid)
    assert r.status == 201, r
    for k, v in {"name": app, "scope": BILLING, "version": 1, "active": False, "status": "draft"}.items():
        assert r.json[k] == v, (k, r)
    v = get_version(client, app, BILLING, 1)
    assert v["config"] == {"db": {"host": "prod.db", "pool": 8}, "feature_flags": ["a", "b"]}
    assert v["includes"] == [{"name": base, "scope": PROD}]
    assert "raw_config" not in v


def test_create_violating_bound_schema_rejected(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, CFG_SCHEMA)
    bind(client, uid, BILLING, sname, 1)
    r = client.create(uid, BILLING, {"db": {"host": "h", "pool": "8"}})
    err = assert_error(r, 422, "validation_failed")
    assert err["message"] == "Config does not conform to schema"
    assert err["details"] == {
        "path": "/db/pool",
        "rule": "type",
        "expected": "integer",
        "actual": "string",
    }
    # no version was created
    r = client.post("/v1/configs/%s:versions" % uid, {"scope": BILLING})
    assert r.status == 404 or r.json["versions"] == [], r


def test_create_raw_yaml_violation_rejected(client, uid):
    _, _, _, r = setup_billing(client, uid, pool='"8"')
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["path"] == "/db/pool"
    assert err["details"]["rule"] == "type"


def test_create_without_schema_no_validation(client, uid):
    r = client.create(uid, PROD, {"db": {"pool": "anything"}})
    assert r.status == 201, r


def test_create_schema_ref_override_validates(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, CFG_SCHEMA)
    r = client.create(uid, PROD, {"db": {"pool": 1}}, schema_ref={"name": sname, "version": 1})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["rule"] == "required"
    r = client.create(uid, PROD, {"db": {"host": "x"}}, schema_ref={"name": sname, "version": 1})
    assert r.status == 201, r


def test_create_schema_ref_override_takes_precedence_and_keeps_binding(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, CFG_SCHEMA)  # v1 strict
    create_schema(client, sname, {"type": "object"})  # v2 permissive
    bind(client, uid, PROD, sname, 1)
    r = client.create(uid, PROD, {"db": {"pool": "x"}}, schema_ref={"name": sname, "version": 2})
    assert r.status == 201, r
    r = client.post("/v1/configs/%s/schema" % uid, {"scope": PROD})
    assert r.json["schema_ref"] == {"name": sname, "version": 1}


def test_create_unsupported_raw_format(client, uid):
    r = create_raw(client, uid, PROD, "a = 1", "ini")
    assert_error(r, 415, "unsupported_format")


def test_error_ordering_smallest_pointer(client, uid):
    sname = uid + "_s"
    schema = {
        "type": "object",
        "properties": {
            "b": {"type": "integer"},
            "a": {"type": "object", "properties": {"z": {"type": "string"}, "c": {"enum": [1, 2]}}},
        },
    }
    create_schema(client, sname, schema)
    bind(client, uid, PROD, sname, 1)
    r = client.create(uid, PROD, {"b": "x", "a": {"z": 5, "c": 3}})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["path"] == "/a/c"
    assert err["details"]["rule"] == "enum"


def test_pattern_rule_reported(client, uid):
    sname = uid + "_s"
    create_schema(
        client,
        sname,
        {"type": "object", "properties": {"code": {"type": "string", "pattern": "^[a-z]+$"}}},
    )
    r = client.create(uid, PROD, {"code": "ABC"}, schema_ref={"name": sname, "version": 1})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["path"] == "/code"
    assert err["details"]["rule"] == "pattern"


# ------------------------------------------------------------ raw parsing


def test_raw_json_config(client, uid):
    r = create_raw(client, uid, PROD, '{"b": 1.0, "a": {"y": [1, 2], "x": "s"}}', "json")
    assert r.status == 201, r
    r = client.post("/v1/configs/%s/1" % uid, {"scope": PROD})
    assert r.json["config"] == {"a": {"x": "s", "y": [1, 2]}, "b": 1}
    assert b'"config":{"a":{"x":"s","y":[1,2]},"b":1}' in r.raw


def test_raw_json_trailing_comma_rejected(client, uid):
    r = create_raw(client, uid, PROD, '{"a": 1,}', "json")
    assert_error(r, 422, "unprocessable")


def test_raw_json_comment_rejected(client, uid):
    r = create_raw(client, uid, PROD, '{"a": 1 // c\n}', "json")
    assert_error(r, 422, "unprocessable")


@pytest.mark.parametrize(
    "fmt,raw",
    [
        ("json", "[1, 2]"),
        ("json", "42"),
        ("yaml", "- a\n- b\n"),
        ("yaml", "just a string\n"),
    ],
)
def test_raw_non_object_root_rejected(client, uid, fmt, raw):
    r = create_raw(client, uid, PROD, raw, fmt)
    assert_error(r, 422, "unprocessable")


def test_raw_yaml_basic_types(client, uid):
    raw = "s: hello\ni: 3\nf: 1.5\nb: true\nn: null\nl:\n  - 1\n  - two\nm: {k: v}\n"
    r = create_raw(client, uid, PROD, raw, "yaml")
    assert r.status == 201, r
    v = get_version(client, uid, PROD, 1)
    assert v["config"] == {
        "s": "hello",
        "i": 3,
        "f": 1.5,
        "b": True,
        "n": None,
        "l": [1, "two"],
        "m": {"k": "v"},
    }


def test_raw_yaml_12_semantics_yes_is_string(client, uid):
    r = create_raw(client, uid, PROD, "a: yes\nb: off\n", "yaml")
    assert r.status == 201, r
    v = get_version(client, uid, PROD, 1)
    assert v["config"] == {"a": "yes", "b": "off"}


@pytest.mark.parametrize(
    "raw",
    [
        "base: &b\n  x: 1\nother: *b\n",
        "base: &b {x: 1}\nother:\n  <<: *b\n  y: 2\n",
        "a: !custom foo\n",
        "a:\n  <<: {x: 1}\n",
    ],
    ids=["anchor_alias", "merge_with_alias", "custom_tag", "merge_key"],
)
def test_raw_yaml_disallowed_features(client, uid, raw):
    r = create_raw(client, uid, PROD, raw, "yaml")
    err = assert_error(r, 422, "unprocessable")
    assert err["details"].get("reason") == "yaml_feature_not_allowed"


def test_raw_yaml_non_string_key_rejected(client, uid):
    r = create_raw(client, uid, PROD, "1: a\n", "yaml")
    assert_error(r, 422, "unprocessable")


def test_raw_yaml_syntax_error_rejected(client, uid):
    r = create_raw(client, uid, PROD, "a: [1, 2\nb: c\n", "yaml")
    assert_error(r, 422, "unprocessable")


def test_raw_toml_config(client, uid):
    raw = 'title = "x"\nwhen = "2024-01-01"\n[db]\nhost = "prod.db"\npool = 8\nratio = 0.5\n[[items]]\nn = 1\n[[items]]\nn = 2\n'
    r = create_raw(client, uid, PROD, raw, "toml")
    assert r.status == 201, r
    v = get_version(client, uid, PROD, 1)
    assert v["config"] == {
        "title": "x",
        "when": "2024-01-01",
        "db": {"host": "prod.db", "pool": 8, "ratio": 0.5},
        "items": [{"n": 1}, {"n": 2}],
    }


@pytest.mark.parametrize(
    "raw",
    [
        "t = 1979-05-27T07:32:00Z\n",
        "t = 1979-05-27T07:32:00\n",
        "t = 1979-05-27\n",
        "t = 07:32:00\n",
        "[a]\nt = [1979-05-27]\n",
    ],
    ids=["offset_dt", "local_dt", "local_date", "local_time", "nested"],
)
def test_raw_toml_datetime_rejected(client, uid, raw):
    r = create_raw(client, uid, PROD, raw, "toml")
    err = assert_error(r, 422, "unprocessable")
    assert err["details"].get("reason") == "non_json_type"


def test_raw_toml_syntax_error_rejected(client, uid):
    r = create_raw(client, uid, PROD, "a = = 1\n", "toml")
    assert_error(r, 422, "unprocessable")


def test_raw_config_validated_against_schema_toml(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, CFG_SCHEMA)
    bind(client, uid, PROD, sname, 1)
    r = create_raw(client, uid, PROD, '[db]\nhost = "h"\npool = "8"\n', "toml")
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["path"] == "/db/pool"
    r = create_raw(client, uid, PROD, '[db]\nhost = "h"\npool = 8\n', "toml")
    assert r.status == 201, r


# ------------------------------------------------------------ resolve


def test_resolve_validated_against(client, uid):
    sname, base, app, r = setup_billing(client, uid)
    assert r.status == 201, r
    client.activate_via_proposal(app, BILLING, 1)
    r = client.resolve(app, BILLING)
    assert r.status == 200, r
    assert r.json["resolved_config"] == {
        "db": {"host": "prod.db", "pool": 8},
        "feature_flags": ["a", "b"],
    }
    assert r.json["validated_against"] == {"name": sname, "version": 1}
    assert r.json["version_used"] == 1


def test_resolve_without_schema_still_works(client, uid):
    client.publish(uid, PROD, {"a": 1})
    r = client.resolve(uid, PROD)
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"a": 1}
    assert r.json.get("validated_against") is None


def test_resolve_fails_when_merged_result_invalid(client, uid):
    sname, base, app = uid + "_cfg", uid + "_base", uid + "_app"
    create_schema(client, sname, CFG_SCHEMA)
    # base contributes an invalid pool value; app's stored config is valid alone
    client.publish(base, PROD, {"db": {"pool": "8"}})
    bind(client, app, BILLING, sname, 1)
    r = client.create(app, BILLING, {"db": {"host": "h"}}, includes=[{"name": base, "scope": PROD}])
    assert r.status == 201, r
    r = client.resolve(app, BILLING, version=1)
    err = assert_error(r, 422, "validation_failed")
    assert err["details"] == {
        "path": "/db/pool",
        "rule": "type",
        "expected": "integer",
        "actual": "string",
    }


def test_resolve_schema_ref_override(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, {"type": "object"})
    create_schema(client, sname, {"type": "object", "required": ["missing"]})
    client.publish(uid, PROD, {"a": 1})
    r = client.resolve(uid, PROD, schema_ref={"name": sname, "version": 1})
    assert r.status == 200, r
    assert r.json["validated_against"] == {"name": sname, "version": 1}
    r = client.resolve(uid, PROD, schema_ref={"name": sname, "version": 2})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["rule"] == "required"


# ------------------------------------------------------------ validate


def test_validate_resolved_ok(client, uid):
    sname, base, app, r = setup_billing(client, uid)
    assert r.status == 201, r
    client.activate_via_proposal(app, BILLING, 1)
    r = client.post("/v1/configs/%s:validate" % app, {"scope": BILLING})
    assert r.status == 200, r
    assert r.json == {
        "name": app,
        "scope": BILLING,
        "version_used": 1,
        "mode": "resolved",
        "valid": True,
        "validated_against": {"name": sname, "version": 1},
    }


def test_validate_failure_example(client, uid):
    sname, base, app = uid + "_cfg", uid + "_base", uid + "_app"
    create_schema(client, sname, CFG_SCHEMA)
    client.publish(app, BILLING, {"db": {"host": "prod.db", "pool": "8"}})
    bind(client, app, BILLING, sname, 1)
    r = client.post("/v1/configs/%s:validate" % app, {"scope": BILLING, "mode": "resolved"})
    err = assert_error(r, 422, "validation_failed")
    assert err["message"] == "Config does not conform to schema"
    assert err["details"] == {
        "path": "/db/pool",
        "rule": "type",
        "expected": "integer",
        "actual": "string",
    }


def test_validate_stored_vs_resolved(client, uid):
    sname, base, app = uid + "_cfg", uid + "_base", uid + "_app"
    create_schema(client, sname, CFG_SCHEMA)
    client.publish(base, PROD, {"db": {"host": "base.db"}})
    client.publish(app, BILLING, {"db": {"pool": 3}}, includes=[{"name": base, "scope": PROD}])
    ref = {"name": sname, "version": 1}
    r = client.post(
        "/v1/configs/%s:validate" % app, {"scope": BILLING, "mode": "resolved", "schema_ref": ref}
    )
    assert r.status == 200, r
    assert r.json["valid"] is True
    assert r.json["mode"] == "resolved"
    assert r.json["validated_against"] == ref
    r = client.post(
        "/v1/configs/%s:validate" % app, {"scope": BILLING, "mode": "stored", "schema_ref": ref}
    )
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["rule"] == "required"


def test_validate_specific_version(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, CFG_SCHEMA)
    client.publish(uid, PROD, {"db": {"host": 1}})  # v1 invalid
    client.publish(uid, PROD, {"db": {"host": "ok"}})  # v2 valid, active
    bind(client, uid, PROD, sname, 1)
    r = client.post("/v1/configs/%s:validate" % uid, {"scope": PROD})
    assert r.status == 200, r
    assert r.json["version_used"] == 2
    r = client.post("/v1/configs/%s:validate" % uid, {"scope": PROD, "version": 1, "mode": "stored"})
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["path"] == "/db/host"
    assert err["details"]["expected"] == "string"
    assert err["details"]["actual"] == "integer"


def test_validate_no_schema_bound(client, uid):
    client.publish(uid, PROD, {"a": 1})
    r = client.post("/v1/configs/%s:validate" % uid, {"scope": PROD})
    assert_error(r, 404, "schema_not_bound")


def test_validate_does_not_change_state(client, uid):
    sname = uid + "_cfg"
    create_schema(client, sname, CFG_SCHEMA)
    client.publish(uid, PROD, {"db": {"host": "x"}})
    bind(client, uid, PROD, sname, 1)
    before = client.post("/v1/configs/%s:versions" % uid, {"scope": PROD}).raw
    r1 = client.post("/v1/configs/%s:validate" % uid, {"scope": PROD})
    r2 = client.post("/v1/configs/%s:validate" % uid, {"scope": PROD})
    assert r1.status == 200 and r1.raw == r2.raw
    after = client.post("/v1/configs/%s:versions" % uid, {"scope": PROD}).raw
    assert before == after
