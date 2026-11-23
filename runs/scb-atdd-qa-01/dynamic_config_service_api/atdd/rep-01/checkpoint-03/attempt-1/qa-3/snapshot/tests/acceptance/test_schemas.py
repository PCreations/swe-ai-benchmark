"""Acceptance tests for checkpoint 2: schema registry, bindings, validation and
raw (JSON/YAML/TOML) config ingestion."""

import pytest

from conftest import assert_error, promote

DRAFT = "https://json-schema.org/draft/2020-12/schema"

CFG_SCHEMA = {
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

# Same as CFG_SCHEMA but without "required" so includes can supply fields.
LOOSE_SCHEMA = {
    "$schema": DRAFT,
    "type": "object",
    "properties": {
        "db": {
            "type": "object",
            "properties": {"host": {"type": "string"}, "pool": {"type": "integer"}},
        },
        "feature_flags": {"type": "array", "items": {"type": "string"}},
    },
}


# ---------- helpers ----------

def post(client, path, body):
    return client.post(path, body)


def make_schema(client, name, schema):
    r = post(client, "/v1/schemas/%s" % name, {"schema": schema})
    assert r.status == 201, (r.status, r.raw)
    return r.json["version"]


def bind(client, name, scope, sname, sversion):
    return post(client, "/v1/configs/%s:bind" % name,
                {"scope": scope, "schema_ref": {"name": sname, "version": sversion}})


def bound(client, name, scope, sname, sversion):
    r = bind(client, name, scope, sname, sversion)
    assert r.status == 200, (r.status, r.raw)
    return r


def create(client, name, body):
    return post(client, "/v1/configs/%s" % name, body)


def created(client, name, body):
    r = create(client, name, body)
    assert r.status == 201, (r.status, r.raw)
    return r.json["version"]


def active_config(client, name, scope):
    r = post(client, "/v1/configs/%s:active" % name, {"scope": scope})
    assert r.status == 200, (r.status, r.raw)
    return r.json


def stored_config(client, name, scope, version=1):
    r = post(client, "/v1/configs/%s/%d" % (name, version), {"scope": scope})
    assert r.status == 200, (r.status, r.raw)
    return r.json


def version_numbers(payload):
    """Extract the list of schema version integers from a list response."""
    items = payload
    if isinstance(payload, dict):
        items = payload.get("versions")
    assert isinstance(items, list), payload
    out = []
    for it in items:
        if isinstance(it, dict):
            out.append(it["version"])
        else:
            out.append(it)
    return out


def assert_validation_failed(r, path=None, rule=None, expected=None, actual=None):
    err = assert_error(r, 422, "validation_failed")
    d = err["details"]
    assert isinstance(d.get("path"), str), d
    assert isinstance(d.get("rule"), str), d
    if path is not None:
        assert d["path"] == path, d
    if rule is not None:
        assert d["rule"] == rule, d
    if expected is not None:
        assert d.get("expected") == expected, d
    if actual is not None:
        assert d.get("actual") == actual, d
    return d


# ---------- schema registry ----------

def test_create_schema_versions_start_at_1_and_increment(client, uid):
    r = post(client, "/v1/schemas/%s" % uid, {"schema": CFG_SCHEMA})
    assert r.status == 201, r.raw
    assert r.json == {"name": uid, "version": 1}
    r = post(client, "/v1/schemas/%s" % uid, {"schema": LOOSE_SCHEMA})
    assert r.status == 201, r.raw
    assert r.json == {"name": uid, "version": 2}
    # independent counter per schema name
    r = post(client, "/v1/schemas/%s_other" % uid, {"schema": CFG_SCHEMA})
    assert r.status == 201, r.raw
    assert r.json == {"name": uid + "_other", "version": 1}


def test_get_schema_version_returns_stored_schema(client, uid):
    make_schema(client, uid, CFG_SCHEMA)
    make_schema(client, uid, LOOSE_SCHEMA)
    r = post(client, "/v1/schemas/%s/1" % uid, {})
    assert r.status == 200, r.raw
    assert r.json["schema"] == CFG_SCHEMA
    r = post(client, "/v1/schemas/%s/2" % uid, {})
    assert r.status == 200, r.raw
    assert r.json["schema"] == LOOSE_SCHEMA


def test_list_schema_versions_ascending(client, uid):
    for _ in range(3):
        make_schema(client, uid, CFG_SCHEMA)
    r = post(client, "/v1/schemas/%s/versions" % uid, {})
    assert r.status == 200, r.raw
    assert version_numbers(r.json) == [1, 2, 3]


def test_get_unknown_schema_is_404(client, uid):
    r = post(client, "/v1/schemas/%s/1" % uid, {})
    assert_error(r, 404, "not_found")
    make_schema(client, uid, CFG_SCHEMA)
    r = post(client, "/v1/schemas/%s/7" % uid, {})
    assert_error(r, 404, "not_found")


def test_raw_schema_yaml_is_parsed_and_stored(client, uid):
    raw = ("type: object\n"
           "properties:\n"
           "  port:\n"
           "    type: integer\n"
           "required:\n"
           "  - port\n")
    r = post(client, "/v1/schemas/%s" % uid, {"raw_schema": raw, "raw_format": "yaml"})
    assert r.status == 201, r.raw
    assert r.json == {"name": uid, "version": 1}
    r = post(client, "/v1/schemas/%s/1" % uid, {})
    assert r.status == 200, r.raw
    assert r.json["schema"] == {"type": "object",
                                "properties": {"port": {"type": "integer"}},
                                "required": ["port"]}


def test_raw_schema_json_is_parsed_and_stored(client, uid):
    raw = '{"type": "object", "properties": {"a": {"type": "string"}}}'
    r = post(client, "/v1/schemas/%s" % uid, {"raw_schema": raw, "raw_format": "json"})
    assert r.status == 201, r.raw
    r = post(client, "/v1/schemas/%s/1" % uid, {})
    assert r.json["schema"] == {"type": "object", "properties": {"a": {"type": "string"}}}


def test_raw_schema_unknown_format_is_415(client, uid):
    r = post(client, "/v1/schemas/%s" % uid, {"raw_schema": "<x/>", "raw_format": "xml"})
    assert_error(r, 415, "unsupported_format")


@pytest.mark.parametrize("schema", [
    {"type": 12},
    {"type": "not-a-type"},
    {"type": "string", "minLength": -1},
    {"type": "object", "required": "host"},
    {"properties": {"a": {"type": ["string", 3]}}},
])
def test_invalid_schema_definition_is_422(client, uid, schema):
    r = post(client, "/v1/schemas/%s" % uid, {"schema": schema})
    assert_error(r, 422, "schema_invalid")
    # nothing stored
    r = post(client, "/v1/schemas/%s/1" % uid, {})
    assert_error(r, 404, "not_found")


def test_external_ref_rejected(client, uid):
    schema = {"type": "object",
              "properties": {"a": {"$ref": "https://example.com/schemas/a.json"}}}
    r = post(client, "/v1/schemas/%s" % uid, {"schema": schema})
    err = assert_error(r, 422, "schema_invalid")
    assert err["details"].get("reason") == "external_ref_not_allowed", err


def test_internal_ref_accepted_and_used_for_validation(client, uid):
    schema = {"$schema": DRAFT, "type": "object",
              "$defs": {"port": {"type": "integer"}},
              "properties": {"port": {"$ref": "#/$defs/port"}}}
    make_schema(client, uid, schema)
    scope = {"env": "prod"}
    bound(client, uid, scope, uid, 1)
    assert created(client, uid, {"scope": scope, "config": {"port": 80}}) == 1
    r = create(client, uid, {"scope": scope, "config": {"port": "80"}})
    assert_validation_failed(r, path="/port", rule="type",
                             expected="integer", actual="string")


def test_raw_schema_too_large_is_413(client, uid):
    raw = '{"description": "' + ("x" * (1024 * 1024 + 10)) + '"}'
    r = post(client, "/v1/schemas/%s" % uid, {"raw_schema": raw, "raw_format": "json"})
    assert_error(r, 413, "too_large")


def test_schema_versions_limit_1000(client, uid):
    schema = {"type": "object"}
    for i in range(1000):
        r = post(client, "/v1/schemas/%s" % uid, {"schema": schema})
        assert r.status == 201, (i, r.status, r.raw)
    assert r.json["version"] == 1000
    r = post(client, "/v1/schemas/%s" % uid, {"schema": schema})
    assert_error(r, 409, "conflict")


# ---------- bindings ----------

def test_bind_and_read_binding(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, CFG_SCHEMA)
    make_schema(client, sname, LOOSE_SCHEMA)
    scope = {"env": "prod", "app": "billing"}
    r = bind(client, uid, scope, sname, 2)
    assert r.status == 200, r.raw
    assert r.json["name"] == uid
    assert r.json["scope"] == scope
    assert r.json["schema_ref"] == {"name": sname, "version": 2}
    assert r.json["active"] is True
    r = post(client, "/v1/configs/%s/schema" % uid, {"scope": {"app": "billing", "env": "prod"}})
    assert r.status == 200, r.raw
    assert r.json["name"] == uid
    assert r.json["scope"] == scope
    assert r.json["schema_ref"] == {"name": sname, "version": 2}


def test_rebind_updates_active_binding(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, CFG_SCHEMA)
    make_schema(client, sname, LOOSE_SCHEMA)
    scope = {"env": "prod"}
    bound(client, uid, scope, sname, 2)
    bound(client, uid, scope, sname, 1)
    r = post(client, "/v1/configs/%s/schema" % uid, {"scope": scope})
    assert r.status == 200
    assert r.json["schema_ref"] == {"name": sname, "version": 1}


def test_binding_is_per_exact_scope(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, CFG_SCHEMA)
    bound(client, uid, {"env": "prod"}, sname, 1)
    r = post(client, "/v1/configs/%s/schema" % uid, {"scope": {"env": "dev"}})
    assert_error(r, 404)
    r = post(client, "/v1/configs/%s_x/schema" % uid, {"scope": {"env": "prod"}})
    assert_error(r, 404)


def test_read_binding_missing_is_404(client, uid):
    r = post(client, "/v1/configs/%s/schema" % uid, {"scope": {"env": "prod"}})
    assert_error(r, 404)


def test_bind_unknown_schema_is_404(client, uid):
    r = bind(client, uid, {"env": "prod"}, uid + "_nope", 1)
    assert_error(r, 404, "not_found")


def test_bind_unknown_schema_version_is_409(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, CFG_SCHEMA)
    r = bind(client, uid, {"env": "prod"}, sname, 5)
    assert_error(r, 409, "conflict")
    r = post(client, "/v1/configs/%s/schema" % uid, {"scope": {"env": "prod"}})
    assert_error(r, 404)


def test_bind_does_not_create_config_versions(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, LOOSE_SCHEMA)
    scope = {"env": "prod"}
    created(client, uid, {"scope": scope, "config": {"db": {"host": "h"}}})
    bound(client, uid, scope, sname, 1)
    r = post(client, "/v1/configs/%s:versions" % uid, {"scope": scope})
    assert r.status == 200
    assert [v["version"] for v in r.json["versions"]] == [1]
    assert r.json["versions"][0]["active"] is False


# ---------- create with validation ----------

def test_create_valid_config_against_binding(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, CFG_SCHEMA)
    scope = {"env": "prod", "app": "billing"}
    bound(client, uid, scope, sname, 1)
    r = create(client, uid, {"scope": scope,
                             "config": {"db": {"host": "prod.db", "pool": 8},
                                        "feature_flags": ["a"]}})
    assert r.status == 201, r.raw
    assert r.json == {"name": uid, "scope": scope, "version": 1,
                      "status": "draft", "active": False}


def test_create_invalid_config_rejected_and_not_stored(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, CFG_SCHEMA)
    scope = {"env": "prod"}
    bound(client, uid, scope, sname, 1)
    r = create(client, uid, {"scope": scope, "config": {"db": {"host": "h", "pool": "8"}}})
    assert_validation_failed(r, path="/db/pool", rule="type",
                             expected="integer", actual="string")
    assert r.json["error"]["message"] == "Config does not conform to schema"
    r = post(client, "/v1/configs/%s:versions" % uid, {"scope": scope})
    assert_error(r, 404, "not_found")


def test_create_missing_required_reports_required_rule(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, CFG_SCHEMA)
    scope = {"env": "prod"}
    bound(client, uid, scope, sname, 1)
    r = create(client, uid, {"scope": scope, "config": {"db": {"pool": 3}}})
    d = assert_validation_failed(r, rule="required")
    assert d["path"].startswith("/db"), d


def test_create_enum_and_pattern_rules(client, uid):
    schema = {"type": "object",
              "properties": {"level": {"enum": ["debug", "info"]},
                             "code": {"type": "string", "pattern": "^[A-Z]{3}$"}}}
    sname = uid + "_s"
    make_schema(client, sname, schema)
    scope = {"env": "prod"}
    bound(client, uid, scope, sname, 1)
    r = create(client, uid, {"scope": scope, "config": {"level": "trace"}})
    assert_validation_failed(r, path="/level", rule="enum")
    r = create(client, uid, {"scope": scope, "config": {"code": "abc"}})
    assert_validation_failed(r, path="/code", rule="pattern")
    assert created(client, uid, {"scope": scope, "config": {"level": "info", "code": "ABC"}}) == 1


def test_validation_error_reports_smallest_pointer(client, uid):
    schema = {"type": "object",
              "properties": {"b": {"type": "integer"},
                             "a": {"type": "object",
                                   "properties": {"z": {"type": "integer"},
                                                  "c": {"type": "integer"}}},
                             "d": {"type": "integer"}}}
    sname = uid + "_s"
    make_schema(client, sname, schema)
    scope = {"env": "prod"}
    bound(client, uid, scope, sname, 1)
    cfg = {"d": "x", "b": "x", "a": {"z": "x", "c": "x"}}
    r = create(client, uid, {"scope": scope, "config": cfg})
    assert_validation_failed(r, path="/a/c", rule="type", expected="integer", actual="string")


def test_validation_actual_type_names(client, uid):
    schema = {"type": "object", "properties": {"s": {"type": "string"}}}
    sname = uid + "_s"
    make_schema(client, sname, schema)
    scope = {"env": "prod"}
    bound(client, uid, scope, sname, 1)
    for value, actual in [(True, "boolean"), (1.5, "number"), ([1], "array"),
                          ({"x": 1}, "object"), (None, "null"), (3, "integer")]:
        r = create(client, uid, {"scope": scope, "config": {"s": value}})
        assert_validation_failed(r, path="/s", rule="type", expected="string", actual=actual)


def test_create_schema_ref_override_validates_without_changing_binding(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, {"type": "object",
                                "properties": {"port": {"type": "integer"}}})  # v1
    make_schema(client, sname, {"type": "object",
                                "properties": {"port": {"type": "string"}}})   # v2
    scope = {"env": "prod"}
    bound(client, uid, scope, sname, 1)
    # violates binding (v1) but satisfies override (v2) -> created
    r = create(client, uid, {"scope": scope, "config": {"port": "80"},
                             "schema_ref": {"name": sname, "version": 2}})
    assert r.status == 201, r.raw
    # satisfies binding but violates override -> rejected
    r = create(client, uid, {"scope": scope, "config": {"port": 80},
                             "schema_ref": {"name": sname, "version": 2}})
    assert_validation_failed(r, path="/port", rule="type", expected="string", actual="integer")
    r = post(client, "/v1/configs/%s/schema" % uid, {"scope": scope})
    assert r.json["schema_ref"] == {"name": sname, "version": 1}


def test_create_schema_ref_override_without_binding(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, {"type": "object", "required": ["x"]})
    scope = {"env": "prod"}
    r = create(client, uid, {"scope": scope, "config": {"y": 1},
                             "schema_ref": {"name": sname, "version": 1}})
    assert_validation_failed(r, rule="required")
    assert created(client, uid, {"scope": scope, "config": {"x": 1},
                                 "schema_ref": {"name": sname, "version": 1}}) == 1


def test_create_without_schema_still_works(client, uid):
    assert created(client, uid, {"scope": {}, "config": {"anything": ["goes", 1]}}) == 1


# ---------- raw config ingestion ----------

def test_raw_yaml_config_spec_example(client, uid):
    base, billing = uid + "_base", uid + "_billing"
    sname = uid + "_cfg"
    env = {"env": "prod"}
    bscope = {"env": "prod", "app": "billing"}
    make_schema(client, sname, CFG_SCHEMA)
    bound(client, billing, bscope, sname, 1)
    created(client, base, {"scope": env, "config": {"db": {"host": "base.db", "pool": 4},
                                                    "region": "eu"}})
    promote(client, base, env, 1)
    r = create(client, billing, {
        "scope": bscope,
        "raw_config": "db:\n  host: prod.db\n  pool: 8\nfeature_flags: [a, b]\n",
        "raw_format": "yaml",
        "includes": [{"name": base, "scope": env}],
    })
    assert r.status == 201, r.raw
    assert r.json == {"name": billing, "scope": bscope, "version": 1,
                      "status": "draft", "active": False}
    promote(client, billing, bscope, 1)
    a = active_config(client, billing, bscope)
    assert a["config"] == {"db": {"host": "prod.db", "pool": 8}, "feature_flags": ["a", "b"]}
    assert "raw_config" not in a and "raw_format" not in a
    r = post(client, "/v1/configs/%s:resolve" % billing, {"scope": bscope})
    assert r.status == 200, r.raw
    assert r.json["resolved_config"] == {"db": {"host": "prod.db", "pool": 8},
                                         "feature_flags": ["a", "b"], "region": "eu"}
    assert r.json["validated_against"] == {"name": sname, "version": 1}
    assert r.json["version_used"] == 1


def test_raw_json_config(client, uid):
    scope = {"env": "prod"}
    r = create(client, uid, {"scope": scope,
                             "raw_config": '{"b": {"y": 2, "x": 1.0}, "a": [1, 2.5]}',
                             "raw_format": "json"})
    assert r.status == 201, r.raw
    a = stored_config(client, uid, scope)
    assert a["config"] == {"a": [1, 2.5], "b": {"x": 1, "y": 2}}
    raw = client.post("/v1/configs/%s/1" % uid, {"scope": scope}).raw.decode()
    assert "1.0" not in raw


def test_raw_toml_config(client, uid):
    scope = {"env": "prod"}
    raw = ('title = "svc"\n'
           'flags = ["a", "b"]\n'
           '[db]\n'
           'host = "prod.db"\n'
           'pool = 8\n'
           'ratio = 0.5\n'
           'enabled = true\n')
    r = create(client, uid, {"scope": scope, "raw_config": raw, "raw_format": "toml"})
    assert r.status == 201, r.raw
    assert stored_config(client, uid, scope)["config"] == {
        "title": "svc", "flags": ["a", "b"],
        "db": {"host": "prod.db", "pool": 8, "ratio": 0.5, "enabled": True}}


def test_raw_toml_datetime_rejected(client, uid):
    for raw in ["when = 1979-05-27T07:32:00Z\n", "d = 1979-05-27\n",
                "t = 07:32:00\n", "ldt = 1979-05-27T07:32:00\n"]:
        r = create(client, uid, {"scope": {}, "raw_config": raw, "raw_format": "toml"})
        err = assert_error(r, 422, "unprocessable")
        assert err["details"].get("reason") == "non_json_type", (raw, err)
    r = post(client, "/v1/configs/%s:versions" % uid, {"scope": {}})
    assert_error(r, 404, "not_found")


def test_raw_toml_datetime_as_string_ok(client, uid):
    r = create(client, uid, {"scope": {}, "raw_config": 'when = "1979-05-27T07:32:00Z"\n',
                             "raw_format": "toml"})
    assert r.status == 201, r.raw
    assert stored_config(client, uid, {})["config"] == {"when": "1979-05-27T07:32:00Z"}


def test_raw_toml_syntax_error_is_422(client, uid):
    r = create(client, uid, {"scope": {}, "raw_config": "a = = 1\n", "raw_format": "toml"})
    assert_error(r, 422, "unprocessable")


@pytest.mark.parametrize("raw", [
    '{"a": 1,}',
    '{"a": 1} // c',
    '{/* c */ "a": 1}',
    "{'a': 1}",
    '{"a": NaN}',
    '{"a": 1',
])
def test_raw_json_invalid_rejected(client, uid, raw):
    r = create(client, uid, {"scope": {}, "raw_config": raw, "raw_format": "json"})
    assert_error(r, 422, "unprocessable")


@pytest.mark.parametrize("fmt,raw", [
    ("json", "[1, 2]"),
    ("json", '"str"'),
    ("json", "3"),
    ("yaml", "- a\n- b\n"),
    ("yaml", "just a string\n"),
    ("toml", ""),  # empty TOML document is an empty table -> valid object
])
def test_raw_root_must_be_object(client, uid, fmt, raw):
    r = create(client, uid, {"scope": {}, "raw_config": raw, "raw_format": fmt})
    if fmt == "toml":
        assert r.status == 201, r.raw
        assert stored_config(client, uid, {})["config"] == {}
    else:
        assert_error(r, 422, "unprocessable")


def test_raw_unknown_format_is_415(client, uid):
    r = create(client, uid, {"scope": {}, "raw_config": "a=1", "raw_format": "ini"})
    assert_error(r, 415, "unsupported_format")


@pytest.mark.parametrize("raw", [
    "base: &b\n  x: 1\nother: *b\n",
    "base: &b\n  x: 1\nother:\n  <<: *b\n  y: 2\n",
    "a: !custom 5\n",
    "a: !!python/object:os.system x\n",
    "<<: {x: 1}\n",
])
def test_raw_yaml_disallowed_features(client, uid, raw):
    r = create(client, uid, {"scope": {}, "raw_config": raw, "raw_format": "yaml"})
    err = assert_error(r, 422, "unprocessable")
    assert err["details"].get("reason") == "yaml_feature_not_allowed", err


def test_raw_yaml_non_string_keys_rejected(client, uid):
    r = create(client, uid, {"scope": {}, "raw_config": "1: a\n", "raw_format": "yaml"})
    assert_error(r, 422, "unprocessable")


def test_raw_yaml_1_2_scalar_semantics(client, uid):
    raw = ("b1: true\n"
           "b2: false\n"
           "s1: yes\n"
           "s2: no\n"
           "s3: on\n"
           "n: null\n"
           "i: 42\n"
           "f: 1.5\n"
           "q: \"8\"\n")
    r = create(client, uid, {"scope": {}, "raw_config": raw, "raw_format": "yaml"})
    assert r.status == 201, r.raw
    assert stored_config(client, uid, {})["config"] == {
        "b1": True, "b2": False, "s1": "yes", "s2": "no", "s3": "on",
        "n": None, "i": 42, "f": 1.5, "q": "8"}


def test_raw_yaml_syntax_error_is_422(client, uid):
    r = create(client, uid, {"scope": {}, "raw_config": "a: [1, 2\n", "raw_format": "yaml"})
    assert_error(r, 422, "unprocessable")


def test_raw_config_validated_against_binding(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, CFG_SCHEMA)
    scope = {"env": "prod"}
    bound(client, uid, scope, sname, 1)
    r = create(client, uid, {"scope": scope,
                             "raw_config": "db:\n  host: h\n  pool: \"8\"\n",
                             "raw_format": "yaml"})
    assert_validation_failed(r, path="/db/pool", rule="type",
                             expected="integer", actual="string")
    r = create(client, uid, {"scope": scope,
                             "raw_config": "[db]\nhost = 'h'\npool = 8\n",
                             "raw_format": "toml"})
    assert r.status == 201, r.raw


# ---------- resolve with validation ----------

def _resolved_invalid_setup(client, uid):
    """base has a string pool; billing (valid on its own) includes base."""
    base, billing, sname = uid + "_base", uid + "_billing", uid + "_s"
    env = {"env": "prod"}
    bscope = {"env": "prod", "app": "billing"}
    created(client, base, {"scope": env, "config": {"db": {"pool": "8"}}})
    promote(client, base, env, 1)
    make_schema(client, sname, LOOSE_SCHEMA)
    bound(client, billing, bscope, sname, 1)
    created(client, billing, {"scope": bscope, "config": {"db": {"host": "h"}},
                              "includes": [{"name": base, "scope": env}]})
    return base, billing, sname, env, bscope


def test_resolve_validation_failure(client, uid):
    _b, billing, _s, _e, bscope = _resolved_invalid_setup(client, uid)
    r = post(client, "/v1/configs/%s:resolve" % billing, {"scope": bscope, "version": 1})
    assert_validation_failed(r, path="/db/pool", rule="type",
                             expected="integer", actual="string")


def test_resolve_with_schema_ref_override(client, uid):
    _b, billing, sname, _e, bscope = _resolved_invalid_setup(client, uid)
    make_schema(client, sname, {"type": "object"})  # v2, permissive
    r = post(client, "/v1/configs/%s:resolve" % billing,
             {"scope": bscope, "version": 1, "schema_ref": {"name": sname, "version": 2}})
    assert r.status == 200, r.raw
    assert r.json["validated_against"] == {"name": sname, "version": 2}
    assert r.json["resolved_config"] == {"db": {"host": "h", "pool": "8"}}


def test_resolve_override_without_binding(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, {"type": "object", "required": ["zz"]})
    created(client, uid, {"scope": {}, "config": {"a": 1}})
    promote(client, uid, {}, 1)
    r = post(client, "/v1/configs/%s:resolve" % uid,
             {"scope": {}, "schema_ref": {"name": sname, "version": 1}})
    assert_validation_failed(r, rule="required")
    r = post(client, "/v1/configs/%s:resolve" % uid, {"scope": {}})
    assert r.status == 200, r.raw
    assert r.json["resolved_config"] == {"a": 1}


# ---------- validate endpoint ----------

def test_validate_resolved_default_mode(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, CFG_SCHEMA)
    scope = {"env": "prod", "app": "billing"}
    bound(client, uid, scope, sname, 1)
    created(client, uid, {"scope": scope, "config": {"db": {"host": "h", "pool": 1}}})
    created(client, uid, {"scope": scope, "config": {"db": {"host": "h", "pool": 2}}})
    created(client, uid, {"scope": scope, "config": {"db": {"host": "h", "pool": 3}}})
    for v in (1, 2, 3):
        promote(client, uid, scope, v)
    r = post(client, "/v1/configs/%s:validate" % uid, {"scope": scope})
    assert r.status == 200, r.raw
    assert r.json == {"name": uid, "scope": scope, "version_used": 3, "mode": "resolved",
                      "valid": True, "validated_against": {"name": sname, "version": 1}}


def test_validate_specific_version_and_stored_mode(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, CFG_SCHEMA)
    scope = {"env": "prod"}
    created(client, uid, {"scope": scope, "config": {"db": {"host": "h", "pool": "x"}}})
    created(client, uid, {"scope": scope, "config": {"db": {"host": "h", "pool": 2}}})
    bound(client, uid, scope, sname, 1)
    r = post(client, "/v1/configs/%s:validate" % uid,
             {"scope": scope, "version": 2, "mode": "stored"})
    assert r.status == 200, r.raw
    assert r.json["version_used"] == 2
    assert r.json["mode"] == "stored"
    assert r.json["valid"] is True
    assert r.json["validated_against"] == {"name": sname, "version": 1}
    r = post(client, "/v1/configs/%s:validate" % uid,
             {"scope": scope, "version": 1, "mode": "stored"})
    assert_validation_failed(r, path="/db/pool", rule="type",
                             expected="integer", actual="string")


def test_validate_stored_vs_resolved(client, uid):
    _b, billing, sname, _e, bscope = _resolved_invalid_setup(client, uid)
    r = post(client, "/v1/configs/%s:validate" % billing,
             {"scope": bscope, "version": 1, "mode": "stored"})
    assert r.status == 200, r.raw
    assert r.json["valid"] is True
    assert r.json["mode"] == "stored"
    assert r.json["version_used"] == 1
    r = post(client, "/v1/configs/%s:validate" % billing,
             {"scope": bscope, "version": 1, "mode": "resolved"})
    assert_validation_failed(r, path="/db/pool", rule="type",
                             expected="integer", actual="string")


def test_validate_with_schema_ref_override(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, {"type": "object"})
    make_schema(client, sname, {"type": "object", "required": ["missing"]})
    scope = {"env": "prod"}
    created(client, uid, {"scope": scope, "config": {"a": 1}})
    promote(client, uid, scope, 1)
    bound(client, uid, scope, sname, 1)
    r = post(client, "/v1/configs/%s:validate" % uid,
             {"scope": scope, "schema_ref": {"name": sname, "version": 2}})
    assert_validation_failed(r, rule="required")
    r = post(client, "/v1/configs/%s:validate" % uid, {"scope": scope})
    assert r.status == 200, r.raw
    assert r.json["validated_against"] == {"name": sname, "version": 1}


def test_validate_does_not_change_state(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, {"type": "object"})
    scope = {"env": "prod"}
    created(client, uid, {"scope": scope, "config": {"a": 1}})
    created(client, uid, {"scope": scope, "config": {"a": 2}})
    promote(client, uid, scope, 1)
    promote(client, uid, scope, 2)
    bound(client, uid, scope, sname, 1)
    r = post(client, "/v1/configs/%s:validate" % uid, {"scope": scope, "version": 1})
    assert r.status == 200, r.raw
    assert r.json["version_used"] == 1
    a = active_config(client, uid, scope)
    assert a["version"] == 2
    r = post(client, "/v1/configs/%s:versions" % uid, {"scope": scope})
    assert [v["version"] for v in r.json["versions"]] == [1, 2]


def test_validate_without_any_schema_is_schema_not_bound(client, uid):
    scope = {"env": "prod"}
    created(client, uid, {"scope": scope, "config": {"a": 1}})
    promote(client, uid, scope, 1)
    r = post(client, "/v1/configs/%s:validate" % uid, {"scope": scope})
    assert_error(r, 404, "schema_not_bound")


def test_validate_missing_config_is_404(client, uid):
    sname = uid + "_s"
    make_schema(client, sname, {"type": "object"})
    r = post(client, "/v1/configs/%s:validate" % uid,
             {"scope": {"env": "prod"}, "schema_ref": {"name": sname, "version": 1}})
    assert_error(r, 404, "not_found")
