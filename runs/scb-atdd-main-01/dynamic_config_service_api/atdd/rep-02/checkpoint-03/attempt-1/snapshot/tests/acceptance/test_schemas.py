"""Acceptance tests for checkpoint 2: schema registry, bindings, validation and
raw (JSON/YAML/TOML) config ingestion."""

import json

import pytest

PROD = {"env": "prod"}
APP = {"env": "prod", "app": "billing"}
DRAFT = "https://json-schema.org/draft/2020-12/schema"

EXAMPLE_SCHEMA = {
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

POOL_INT_SCHEMA = {
    "$schema": DRAFT,
    "type": "object",
    "properties": {
        "db": {"type": "object", "properties": {"pool": {"type": "integer"}}},
    },
}


def assert_error(resp, status, code=None):
    assert resp.status == status, resp
    assert resp.json is not None, resp
    assert isinstance(resp.json.get("error"), dict), resp
    err = resp.json["error"]
    assert isinstance(err.get("code"), str)
    assert isinstance(err.get("message"), str)
    if code is not None:
        if isinstance(code, (tuple, list)):
            assert err["code"] in code, resp
        else:
            assert err["code"] == code, resp
    return err


def details(err):
    d = err.get("details")
    assert isinstance(d, dict), err
    return d


# ------------------------------------------------------------------ helpers


def create_schema(c, name, schema):
    return c.post("/v1/schemas/%s" % name, {"schema": schema})


def create_raw_schema(c, name, raw, fmt):
    return c.post("/v1/schemas/%s" % name, {"raw_schema": raw, "raw_format": fmt})


def list_schema_versions(c, name):
    return c.post("/v1/schemas/%s/versions" % name, {})


def get_schema(c, name, version):
    return c.post("/v1/schemas/%s/%s" % (name, version), {})


def bind(c, name, scope, schema_name, version):
    return c.post(
        "/v1/configs/%s:bind" % name,
        {"scope": scope, "schema_ref": {"name": schema_name, "version": version}},
    )


def read_binding(c, name, scope):
    return c.post("/v1/configs/%s/schema" % name, {"scope": scope})


def create_raw(c, name, scope, raw, fmt, **extra):
    body = {"scope": scope, "raw_config": raw, "raw_format": fmt}
    body.update(extra)
    return c.post("/v1/configs/%s" % name, body)


def validate(c, name, scope, **extra):
    body = {"scope": scope}
    body.update(extra)
    return c.post("/v1/configs/%s:validate" % name, body)


def version_numbers(resp_json):
    """Extract the list of version integers from a schema version listing."""
    items = resp_json["versions"] if isinstance(resp_json, dict) else resp_json
    out = []
    for it in items:
        out.append(it["version"] if isinstance(it, dict) else it)
    return out


def stored_config(c, name, scope, version=1):
    r = c.get_version(name, version, scope)
    assert r.status == 200, r
    return r.json["config"]


# ------------------------------------------------------------- schema registry


def test_create_schema_first_version(c, uniq):
    s = uniq("cfg")
    r = create_schema(c, s, EXAMPLE_SCHEMA)
    assert r.status == 201, r
    assert r.json == {"name": s, "version": 1}


def test_create_schema_versions_increment_per_name(c, uniq):
    s1 = uniq("a")
    s2 = uniq("b")
    assert create_schema(c, s1, {"type": "object"}).json == {"name": s1, "version": 1}
    assert create_schema(c, s1, {"type": "object"}).json == {"name": s1, "version": 2}
    assert create_schema(c, s2, {"type": "object"}).json == {"name": s2, "version": 1}
    assert create_schema(c, s1, {"type": "object", "required": ["x"]}).json == {
        "name": s1, "version": 3}


def test_get_schema_returns_stored_schema(c, uniq):
    s = uniq("cfg")
    assert create_schema(c, s, EXAMPLE_SCHEMA).status == 201
    other = {"type": "object", "properties": {"x": {"type": "string"}}}
    assert create_schema(c, s, other).status == 201
    r = get_schema(c, s, 1)
    assert r.status == 200, r
    assert r.json["schema"] == EXAMPLE_SCHEMA
    r = get_schema(c, s, 2)
    assert r.status == 200, r
    assert r.json["schema"] == other


def test_get_schema_canonical_sorted_keys(c, uniq):
    s = uniq("cfg")
    assert create_schema(c, s, EXAMPLE_SCHEMA).status == 201
    r = get_schema(c, s, 1)
    assert r.status == 200

    def check(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), keys
        return dict(pairs)

    json.loads(r.raw.decode("utf-8"), object_pairs_hook=check)
    assert r.raw.endswith(b"\n") and not r.raw.endswith(b"\n\n")


def test_list_schema_versions_ascending(c, uniq):
    s = uniq("cfg")
    for _ in range(3):
        assert create_schema(c, s, {"type": "object"}).status == 201
    r = list_schema_versions(c, s)
    assert r.status == 200, r
    assert version_numbers(r.json) == [1, 2, 3]


def test_get_schema_missing(c, uniq):
    s = uniq("cfg")
    assert_error(get_schema(c, s, 1), 404, "not_found")
    assert create_schema(c, s, {"type": "object"}).status == 201
    assert_error(get_schema(c, s, 2), 404, "not_found")


def test_list_schema_versions_missing(c, uniq):
    assert_error(list_schema_versions(c, uniq("nope")), 404, "not_found")


def test_create_schema_raw_json(c, uniq):
    s = uniq("cfg")
    r = create_raw_schema(c, s, json.dumps(EXAMPLE_SCHEMA), "json")
    assert r.status == 201, r
    assert r.json == {"name": s, "version": 1}
    assert get_schema(c, s, 1).json["schema"] == EXAMPLE_SCHEMA


def test_create_schema_raw_yaml(c, uniq):
    s = uniq("cfg")
    raw = (
        "type: object\n"
        "properties:\n"
        "  port:\n"
        "    type: integer\n"
        "required:\n"
        "  - port\n"
    )
    r = create_raw_schema(c, s, raw, "yaml")
    assert r.status == 201, r
    assert get_schema(c, s, 1).json["schema"] == {
        "type": "object",
        "properties": {"port": {"type": "integer"}},
        "required": ["port"],
    }


def test_create_schema_unsupported_raw_format(c, uniq):
    s = uniq("cfg")
    r = create_raw_schema(c, s, "<schema/>", "xml")
    assert_error(r, 415, "unsupported_format")
    assert_error(list_schema_versions(c, s), 404, "not_found")


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "notatype"},
        {"type": 5},
        {"properties": {"a": {"type": "bogus"}}},
        {"required": "a"},
        {"minimum": "zero"},
    ],
)
def test_create_schema_invalid(c, uniq, schema):
    s = uniq("cfg")
    r = create_schema(c, s, schema)
    assert_error(r, 422, "schema_invalid")
    assert_error(list_schema_versions(c, s), 404, "not_found")


def test_create_schema_raw_unparseable(c, uniq):
    s = uniq("cfg")
    r = create_raw_schema(c, s, '{"type": "object",}', "json")
    assert r.status == 422, r
    assert_error(r, 422, ("schema_invalid", "unprocessable"))


def test_create_schema_external_ref_rejected(c, uniq):
    s = uniq("cfg")
    schema = {"type": "object", "properties": {"a": {"$ref": "https://example.com/s.json"}}}
    err = assert_error(create_schema(c, s, schema), 422, "schema_invalid")
    assert details(err).get("reason") == "external_ref_not_allowed"


def test_create_schema_internal_ref_allowed_and_used(c, uniq):
    s = uniq("cfg")
    name = uniq("app")
    schema = {
        "$schema": DRAFT,
        "type": "object",
        "$defs": {"port": {"type": "integer"}},
        "properties": {"port": {"$ref": "#/$defs/port"}},
    }
    assert create_schema(c, s, schema).status == 201
    assert c.create(name, PROD, {"port": 80}, schema_ref={"name": s, "version": 1}).status == 201
    r = c.create(name, PROD, {"port": "80"}, schema_ref={"name": s, "version": 1})
    err = assert_error(r, 422, "validation_failed")
    assert details(err)["path"] == "/port"


def test_raw_schema_too_large(c, uniq):
    s = uniq("cfg")
    raw = json.dumps({"type": "object", "description": "x" * (1024 * 1024 + 10)})
    r = create_raw_schema(c, s, raw, "json")
    assert_error(r, 413, "too_large")


def test_schema_version_limit(c, uniq):
    s = uniq("cfg")
    for i in range(1000):
        r = create_schema(c, s, {"type": "object"})
        assert r.status == 201, (i, r)
    assert r.json["version"] == 1000
    assert_error(create_schema(c, s, {"type": "object"}), 409, "conflict")


# ---------------------------------------------------------------- bindings


def test_bind_and_read_binding(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    assert create_schema(c, s, EXAMPLE_SCHEMA).status == 201
    r = bind(c, name, APP, s, 1)
    assert r.status == 200, r
    assert r.json == {
        "name": name, "scope": APP, "schema_ref": {"name": s, "version": 1}, "active": True}
    r = read_binding(c, name, APP)
    assert r.status == 200, r
    assert r.json["name"] == name
    assert r.json["scope"] == APP
    assert r.json["schema_ref"] == {"name": s, "version": 1}


def test_bind_update_replaces_binding(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, {"type": "object"})
    create_schema(c, s, {"type": "object"})
    assert bind(c, name, APP, s, 1).status == 200
    r = bind(c, name, APP, s, 2)
    assert r.status == 200
    assert r.json["schema_ref"] == {"name": s, "version": 2}
    assert read_binding(c, name, APP).json["schema_ref"] == {"name": s, "version": 2}


def test_bind_does_not_modify_config_versions(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, {"type": "object"})
    assert c.create(name, APP, {"a": 1}).status == 201
    assert bind(c, name, APP, s, 1).status == 200
    r = c.versions(name, APP)
    assert r.status == 200
    assert [v["version"] for v in r.json["versions"]] == [1]
    assert c.active(name, APP).json["version"] == 1


def test_bind_missing_schema(c, uniq):
    r = bind(c, uniq("app"), APP, uniq("nope"), 1)
    assert_error(r, 404, "not_found")


def test_bind_missing_schema_version(c, uniq):
    s = uniq("cfg")
    name = uniq("app")
    create_schema(c, s, {"type": "object"})
    assert_error(bind(c, name, APP, s, 7), 409, "conflict")
    assert read_binding(c, name, APP).status == 404


def test_read_binding_missing(c, uniq):
    r = read_binding(c, uniq("app"), APP)
    assert_error(r, 404, ("not_found", "schema_not_bound"))


def test_binding_is_scope_exact(c, uniq):
    s = uniq("cfg")
    name = uniq("app")
    create_schema(c, s, {"type": "object"})
    assert bind(c, name, APP, s, 1).status == 200
    assert read_binding(c, name, PROD).status == 404
    assert read_binding(c, name, {"app": "billing", "env": "prod"}).status == 200


# ------------------------------------------------- create with validation


def test_create_validated_against_binding_ok(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, EXAMPLE_SCHEMA)
    bind(c, name, APP, s, 1)
    r = c.create(name, APP, {"db": {"host": "h", "pool": 8}})
    assert r.status == 201, r
    assert r.json["version"] == 1


def test_create_violating_binding_rejected(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, EXAMPLE_SCHEMA)
    bind(c, name, APP, s, 1)
    r = c.create(name, APP, {"db": {"host": "h", "pool": "8"}})
    err = assert_error(r, 422, "validation_failed")
    assert err["message"] == "Config does not conform to schema"
    assert details(err) == {
        "path": "/db/pool", "rule": "type", "expected": "integer", "actual": "string"}
    # nothing created
    assert c.active(name, APP).status == 404


def test_create_violation_does_not_create_new_version(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, EXAMPLE_SCHEMA)
    assert c.create(name, APP, {"db": {"host": "h"}}).status == 201
    bind(c, name, APP, s, 1)
    assert_error(c.create(name, APP, {"db": {"pool": 1}}), 422, "validation_failed")
    r = c.versions(name, APP)
    assert [v["version"] for v in r.json["versions"]] == [1]


def test_create_no_schema_no_validation(c, uniq):
    name = uniq("billing")
    assert c.create(name, APP, {"db": {"pool": "anything"}}).status == 201


def test_create_schema_ref_override(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, {"type": "object"})  # v1 permissive
    create_schema(c, s, {"type": "object", "required": ["must"]})  # v2 strict
    bind(c, name, APP, s, 1)
    r = c.create(name, APP, {"a": 1}, schema_ref={"name": s, "version": 2})
    err = assert_error(r, 422, "validation_failed")
    assert details(err)["rule"] == "required"
    r = c.create(name, APP, {"must": 1}, schema_ref={"name": s, "version": 2})
    assert r.status == 201, r
    # binding is unchanged by override
    assert read_binding(c, name, APP).json["schema_ref"] == {"name": s, "version": 1}


def test_create_schema_ref_override_without_binding(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, POOL_INT_SCHEMA)
    r = c.create(name, APP, {"db": {"pool": "x"}}, schema_ref={"name": s, "version": 1})
    assert_error(r, 422, "validation_failed")
    assert c.create(name, APP, {"db": {"pool": "x"}}).status == 201
    assert read_binding(c, name, APP).status == 404


def test_create_validation_rules_enum_pattern(c, uniq):
    s = uniq("cfg")
    name = uniq("app")
    create_schema(c, s, {
        "type": "object",
        "properties": {
            "level": {"enum": ["debug", "info"]},
            "code": {"type": "string", "pattern": "^[A-Z]+$"},
        },
    })
    ref = {"name": s, "version": 1}
    err = assert_error(c.create(name, PROD, {"level": "loud"}, schema_ref=ref), 422,
                       "validation_failed")
    assert details(err)["path"] == "/level"
    assert details(err)["rule"] == "enum"
    err = assert_error(c.create(name, PROD, {"code": "abc"}, schema_ref=ref), 422,
                       "validation_failed")
    assert details(err)["path"] == "/code"
    assert details(err)["rule"] == "pattern"


def test_validation_error_smallest_pointer(c, uniq):
    s = uniq("cfg")
    name = uniq("app")
    create_schema(c, s, {
        "type": "object",
        "properties": {
            "b": {"type": "integer"},
            "a": {"type": "object", "properties": {"z": {"type": "integer"}}},
            "c": {"type": "string"},
        },
    })
    ref = {"name": s, "version": 1}
    for _ in range(2):
        r = c.create(name, PROD, {"c": 1, "b": "x", "a": {"z": "q"}}, schema_ref=ref)
        err = assert_error(r, 422, "validation_failed")
        assert details(err) == {
            "path": "/a/z", "rule": "type", "expected": "integer", "actual": "string"}


def test_validation_array_item_path(c, uniq):
    s = uniq("cfg")
    name = uniq("app")
    create_schema(c, s, EXAMPLE_SCHEMA)
    r = c.create(name, PROD, {"feature_flags": ["a", 2]},
                 schema_ref={"name": s, "version": 1})
    err = assert_error(r, 422, "validation_failed")
    assert details(err)["path"] == "/feature_flags/1"
    assert details(err)["rule"] == "type"
    assert details(err)["expected"] == "string"
    assert details(err)["actual"] == "integer"


def test_create_schema_ref_missing_schema(c, uniq):
    name = uniq("app")
    r = c.create(name, PROD, {"a": 1}, schema_ref={"name": uniq("nope"), "version": 1})
    assert r.status in (404, 409), r
    assert_error(r, r.status, ("not_found", "conflict"))
    assert c.active(name, PROD).status == 404


# ----------------------------------------------------------- raw ingestion


def test_raw_yaml_spec_example(c, uniq):
    s = uniq("cfg")
    base = uniq("base")
    app = uniq("billing")
    create_schema(c, s, EXAMPLE_SCHEMA)
    assert c.create(base, PROD, {"db": {"host": "prod.db", "pool": 4}}).status == 201
    assert bind(c, app, APP, s, 1).status == 200
    r = create_raw(
        c, app, APP,
        "db:\n  host: prod.db\n  pool: 8\nfeature_flags: [a, b]\n", "yaml",
        includes=[{"name": base, "scope": PROD}],
    )
    assert r.status == 201, r
    assert r.json == {"name": app, "scope": APP, "version": 1, "status": "draft", "active": False}
    assert c.publish(app, 1, APP).status == 200
    got = c.get_version(app, 1, APP)
    assert got.json["config"] == {"db": {"host": "prod.db", "pool": 8}, "feature_flags": ["a", "b"]}
    assert "raw_config" not in got.json
    r = c.resolve(app, APP)
    assert r.status == 200, r
    assert r.json["resolved_config"] == {
        "db": {"host": "prod.db", "pool": 8}, "feature_flags": ["a", "b"]}
    assert r.json["validated_against"] == {"name": s, "version": 1}


def test_raw_json_config(c, uniq):
    name = uniq()
    r = create_raw(c, name, PROD, '{"z": 1, "a": {"b": [1, 2.5, null, true]}}', "json")
    assert r.status == 201, r
    assert stored_config(c, name, PROD) == {"z": 1, "a": {"b": [1, 2.5, None, True]}}


def test_raw_toml_config(c, uniq):
    name = uniq()
    raw = (
        'title = "svc"\n'
        "flags = [\"a\", \"b\"]\n"
        "[db]\n"
        'host = "prod.db"\n'
        "pool = 8\n"
        "ratio = 0.5\n"
        "on = true\n"
    )
    r = create_raw(c, name, PROD, raw, "toml")
    assert r.status == 201, r
    cfg = stored_config(c, name, PROD)
    assert cfg == {"title": "svc", "flags": ["a", "b"],
                   "db": {"host": "prod.db", "pool": 8, "ratio": 0.5, "on": True}}
    assert isinstance(cfg["db"]["pool"], int)


def test_raw_toml_datetime_rejected(c, uniq):
    name = uniq()
    r = create_raw(c, name, PROD, "when = 1979-05-27T07:32:00Z\n", "toml")
    err = assert_error(r, 422, "unprocessable")
    assert details(err).get("reason") == "non_json_type"
    assert c.active(name, PROD).status == 404


@pytest.mark.parametrize("raw", [
    "d = 1979-05-27\n",
    "t = 07:32:00\n",
    "ldt = 1979-05-27T07:32:00\n",
])
def test_raw_toml_other_date_types_rejected(c, uniq, raw):
    err = assert_error(create_raw(c, uniq(), PROD, raw, "toml"), 422, "unprocessable")
    assert details(err).get("reason") == "non_json_type"


def test_raw_toml_datetime_as_string_ok(c, uniq):
    name = uniq()
    r = create_raw(c, name, PROD, 'when = "1979-05-27T07:32:00Z"\n', "toml")
    assert r.status == 201, r
    assert stored_config(c, name, PROD) == {"when": "1979-05-27T07:32:00Z"}


def test_raw_toml_syntax_error(c, uniq):
    r = create_raw(c, uniq(), PROD, "a = = 1\n", "toml")
    assert_error(r, 422, "unprocessable")


def test_raw_unsupported_format(c, uniq):
    name = uniq()
    r = create_raw(c, name, PROD, "a=1", "ini")
    assert_error(r, 415, "unsupported_format")
    assert c.active(name, PROD).status == 404


@pytest.mark.parametrize("raw", [
    '{"a": 1,}',
    '{"a": 1 // comment\n}',
    '{"a": 1 /* c */}',
    "{'a': 1}",
    '{"a": 1',
])
def test_raw_json_invalid_rejected(c, uniq, raw):
    name = uniq()
    assert_error(create_raw(c, name, PROD, raw, "json"), 422, "unprocessable")
    assert c.active(name, PROD).status == 404


@pytest.mark.parametrize("raw,fmt", [
    ("[1, 2, 3]", "json"),
    ('"str"', "json"),
    ("42", "json"),
    ("null", "json"),
    ("- a\n- b\n", "yaml"),
    ("just a string\n", "yaml"),
    ("7\n", "yaml"),
])
def test_raw_root_must_be_object(c, uniq, raw, fmt):
    name = uniq()
    assert_error(create_raw(c, name, PROD, raw, fmt), 422, "unprocessable")
    assert c.active(name, PROD).status == 404


@pytest.mark.parametrize("raw", [
    "base: &b\n  x: 1\nother: *b\n",
    "a: !custom 5\n",
    "base:\n  x: 1\nother:\n  <<: {x: 1}\n  y: 2\n",
])
def test_raw_yaml_disallowed_features(c, uniq, raw):
    name = uniq()
    err = assert_error(create_raw(c, name, PROD, raw, "yaml"), 422, "unprocessable")
    assert details(err).get("reason") == "yaml_feature_not_allowed"
    assert c.active(name, PROD).status == 404


@pytest.mark.parametrize("raw", [
    "1: a\n",
    "? [a, b]\n: c\n",
    "true: x\n",
])
def test_raw_yaml_non_string_keys_rejected(c, uniq, raw):
    name = uniq()
    assert_error(create_raw(c, name, PROD, raw, "yaml"), 422, "unprocessable")
    assert c.active(name, PROD).status == 404


def test_raw_yaml_syntax_error(c, uniq):
    r = create_raw(c, uniq(), PROD, "a: [1, 2\nb: : :\n", "yaml")
    assert_error(r, 422, "unprocessable")


def test_raw_yaml_12_scalars(c, uniq):
    name = uniq()
    raw = (
        "s1: yes\n"
        "s2: on\n"
        "s3: no\n"
        "b1: true\n"
        "b2: false\n"
        "n: null\n"
        "i: 42\n"
        "f: 1.5\n"
        "q: \"8\"\n"
        "neg: -3\n"
    )
    r = create_raw(c, name, PROD, raw, "yaml")
    assert r.status == 201, r
    cfg = stored_config(c, name, PROD)
    assert cfg == {"s1": "yes", "s2": "on", "s3": "no", "b1": True, "b2": False,
                   "n": None, "i": 42, "f": 1.5, "q": "8", "neg": -3}
    assert isinstance(cfg["i"], int)


def test_raw_config_canonical_output(c, uniq):
    name = uniq()
    r = create_raw(c, name, PROD, "zeta: 1\nalpha:\n  y: 2\n  b: 3\n", "yaml")
    assert r.status == 201
    g = c.get_version(name, 1, PROD)

    def check(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), keys
        return dict(pairs)

    parsed = json.loads(g.raw.decode("utf-8"), object_pairs_hook=check)
    assert parsed["config"] == {"zeta": 1, "alpha": {"y": 2, "b": 3}}
    assert "1.0" not in g.raw.decode("utf-8")


def test_raw_yaml_validated_against_binding(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, EXAMPLE_SCHEMA)
    bind(c, name, APP, s, 1)
    r = create_raw(c, name, APP, "db:\n  host: h\n  pool: \"8\"\n", "yaml")
    err = assert_error(r, 422, "validation_failed")
    assert details(err) == {
        "path": "/db/pool", "rule": "type", "expected": "integer", "actual": "string"}


def test_raw_toml_with_schema_ref(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, EXAMPLE_SCHEMA)
    ref = {"name": s, "version": 1}
    r = create_raw(c, name, APP, '[db]\nhost = "h"\npool = 3\n', "toml", schema_ref=ref)
    assert r.status == 201, r
    r = create_raw(c, name, APP, '[db]\npool = 3\n', "toml", schema_ref=ref)
    err = assert_error(r, 422, "validation_failed")
    assert details(err)["rule"] == "required"


def test_raw_config_identical_to_structured_is_idempotent(c, uniq):
    name = uniq()
    assert c.create(name, PROD, {"a": 1, "b": [1, 2]}).status == 201
    # Same content, same body semantics -> Part 1 idempotency is not required
    # for differing body shapes, but stored content must equal the parsed object.
    r = create_raw(c, name, PROD, "b: [1, 2]\na: 1\n", "yaml")
    assert r.status in (200, 201), r
    assert stored_config(c, name, PROD, r.json["version"]) == {"a": 1, "b": [1, 2]}


# ------------------------------------------------------------- resolve


def test_resolve_without_schema_has_no_validated_against(c, uniq):
    name = uniq()
    c.create(name, PROD, {"a": 1})
    r = c.resolve(name, PROD)
    assert r.status == 200
    assert r.json.get("validated_against") is None


def test_resolve_validated_against_binding(c, uniq):
    s = uniq("cfg")
    name = uniq("app")
    create_schema(c, s, EXAMPLE_SCHEMA)
    bind(c, name, APP, s, 1)
    c.create(name, APP, {"db": {"host": "h"}})
    r = c.resolve(name, APP)
    assert r.status == 200, r
    assert r.json["validated_against"] == {"name": s, "version": 1}
    assert r.json["resolved_config"] == {"db": {"host": "h"}}


def test_resolve_merged_result_fails_validation(c, uniq):
    s = uniq("cfg")
    base = uniq("base")
    app = uniq("app")
    create_schema(c, s, POOL_INT_SCHEMA)
    c.create(base, PROD, {"db": {"pool": "8"}})  # base itself unbound
    assert c.create(app, APP, {"db": {"host": "h"}},
                    includes=[{"name": base, "scope": PROD}]).status == 201
    bind(c, app, APP, s, 1)
    r = c.resolve(app, APP)
    err = assert_error(r, 422, "validation_failed")
    assert err["message"] == "Config does not conform to schema"
    assert details(err) == {
        "path": "/db/pool", "rule": "type", "expected": "integer", "actual": "string"}


def test_resolve_schema_ref_override(c, uniq):
    s = uniq("cfg")
    name = uniq("app")
    create_schema(c, s, {"type": "object"})
    create_schema(c, s, {"type": "object", "required": ["must"]})
    bind(c, name, APP, s, 1)
    c.create(name, APP, {"a": 1})
    r = c.resolve(name, APP, schema_ref={"name": s, "version": 2})
    err = assert_error(r, 422, "validation_failed")
    assert details(err)["rule"] == "required"
    r = c.resolve(name, APP)
    assert r.status == 200
    assert r.json["validated_against"] == {"name": s, "version": 1}


def test_resolve_override_without_binding(c, uniq):
    s = uniq("cfg")
    name = uniq("app")
    create_schema(c, s, {"type": "object"})
    c.create(name, APP, {"a": 1})
    r = c.resolve(name, APP, schema_ref={"name": s, "version": 1})
    assert r.status == 200, r
    assert r.json["validated_against"] == {"name": s, "version": 1}


def test_binding_after_create_affects_resolve(c, uniq):
    s = uniq("cfg")
    name = uniq("app")
    create_schema(c, s, POOL_INT_SCHEMA)
    c.create(name, APP, {"db": {"pool": "bad"}})
    assert c.resolve(name, APP).status == 200
    bind(c, name, APP, s, 1)
    assert_error(c.resolve(name, APP), 422, "validation_failed")


# ------------------------------------------------------------- validate


def test_validate_spec_example_failure(c, uniq):
    s = uniq("cfg")
    base = uniq("base")
    app = uniq("billing")
    create_schema(c, s, POOL_INT_SCHEMA)
    c.create(base, PROD, {"db": {"host": "prod.db", "pool": "8"}})
    c.create(app, APP, {"x": 1}, includes=[{"name": base, "scope": PROD}])
    bind(c, app, APP, s, 1)
    r = validate(c, app, APP, mode="resolved")
    err = assert_error(r, 422, "validation_failed")
    assert err["message"] == "Config does not conform to schema"
    assert details(err) == {
        "path": "/db/pool", "rule": "type", "expected": "integer", "actual": "string"}
    # default mode is resolved
    err = assert_error(validate(c, app, APP), 422, "validation_failed")
    assert details(err)["path"] == "/db/pool"
    # stored mode only looks at the stored config, which is valid
    r = validate(c, app, APP, mode="stored")
    assert r.status == 200, r
    assert r.json == {"name": app, "scope": APP, "version_used": 1, "mode": "stored",
                      "valid": True, "validated_against": {"name": s, "version": 1}}


def test_validate_success_default_mode(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, EXAMPLE_SCHEMA)
    bind(c, name, APP, s, 1)
    c.create(name, APP, {"db": {"host": "h", "pool": 1}})
    c.create(name, APP, {"db": {"host": "h2", "pool": 2}})
    r = validate(c, name, APP)
    assert r.status == 200, r
    assert r.json == {"name": name, "scope": APP, "version_used": 2, "mode": "resolved",
                      "valid": True, "validated_against": {"name": s, "version": 1}}


def test_validate_specific_version_and_override(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, {"type": "object"})
    create_schema(c, s, POOL_INT_SCHEMA)
    c.create(name, APP, {"db": {"pool": "x"}})
    c.create(name, APP, {"db": {"pool": 3}})
    bind(c, name, APP, s, 1)
    r = validate(c, name, APP, version=1)
    assert r.status == 200, r
    assert r.json["version_used"] == 1
    assert r.json["validated_against"] == {"name": s, "version": 1}
    ref2 = {"name": s, "version": 2}
    err = assert_error(validate(c, name, APP, version=1, schema_ref=ref2), 422,
                       "validation_failed")
    assert details(err)["path"] == "/db/pool"
    r = validate(c, name, APP, version=2, schema_ref=ref2, mode="stored")
    assert r.status == 200, r
    assert r.json == {"name": name, "scope": APP, "version_used": 2, "mode": "stored",
                      "valid": True, "validated_against": ref2}


def test_validate_does_not_change_state(c, uniq):
    s = uniq("cfg")
    name = uniq("billing")
    create_schema(c, s, {"type": "object"})
    c.create(name, APP, {"a": 1})
    c.create_draft(name, APP, {"a": 2})
    validate(c, name, APP, version=2, schema_ref={"name": s, "version": 1})
    assert c.active(name, APP).json["version"] == 1
    assert read_binding(c, name, APP).status == 404


def test_validate_missing_config(c, uniq):
    s = uniq("cfg")
    create_schema(c, s, {"type": "object"})
    r = validate(c, uniq("nope"), APP, schema_ref={"name": s, "version": 1})
    assert_error(r, 404, "not_found")


def test_validate_missing_version(c, uniq):
    s = uniq("cfg")
    name = uniq()
    create_schema(c, s, {"type": "object"})
    c.create(name, APP, {"a": 1})
    r = validate(c, name, APP, version=5, schema_ref={"name": s, "version": 1})
    assert_error(r, 404, "not_found")


def test_validate_without_any_schema(c, uniq):
    name = uniq()
    c.create(name, APP, {"a": 1})
    r = validate(c, name, APP)
    assert_error(r, 404, "schema_not_bound")


def test_validate_invalid_mode(c, uniq):
    s = uniq("cfg")
    name = uniq()
    create_schema(c, s, {"type": "object"})
    c.create(name, APP, {"a": 1})
    r = validate(c, name, APP, mode="sideways", schema_ref={"name": s, "version": 1})
    assert r.status in (400, 422), r
    assert_error(r, r.status, ("invalid_input", "unprocessable"))
