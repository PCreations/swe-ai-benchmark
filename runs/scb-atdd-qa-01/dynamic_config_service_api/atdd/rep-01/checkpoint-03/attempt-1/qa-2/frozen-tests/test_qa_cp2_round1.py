"""QA round 1 (checkpoint 2): a `required` violation must report the JSON
Pointer of the *instance location* that failed (the object missing the
property, e.g. "/db"), not a pointer to the non-existent child property."""

from conftest import assert_error, promote

SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {
        "db": {
            "type": "object",
            "properties": {"host": {"type": "string"}, "pool": {"type": "integer"}},
            "required": ["host"],
        },
    },
}


def _setup(client, uid):
    sname = uid + "_s"
    r = client.post("/v1/schemas/%s" % sname, {"schema": SCHEMA})
    assert r.status == 201, r.raw
    scope = {"env": "prod", "app": "billing"}
    r = client.post("/v1/configs/%s:bind" % uid,
                    {"scope": scope, "schema_ref": {"name": sname, "version": 1}})
    assert r.status == 200, r.raw
    return sname, scope


def _assert_required_at_db(r):
    err = assert_error(r, 422, "validation_failed")
    assert err["details"]["rule"] == "required", err
    assert err["details"]["path"] == "/db", err


def test_create_missing_required_path_is_parent_object(client, uid):
    _s, scope = _setup(client, uid)
    r = client.post("/v1/configs/%s" % uid, {"scope": scope, "config": {"db": {"pool": 8}}})
    _assert_required_at_db(r)


def test_create_raw_yaml_missing_required_path_is_parent_object(client, uid):
    _s, scope = _setup(client, uid)
    r = client.post("/v1/configs/%s" % uid, {
        "scope": scope, "raw_config": "db:\n  pool: 8\n", "raw_format": "yaml"})
    _assert_required_at_db(r)


def test_validate_and_resolve_missing_required_path_is_parent_object(client, uid):
    sname, scope = _setup(client, uid)
    # Store a version without a schema in force, then validate via override.
    other = uid + "_nobind"
    r = client.post("/v1/configs/%s" % other, {"scope": scope, "config": {"db": {"pool": 8}}})
    assert r.status == 201, r.raw
    # checkpoint 3: new versions are drafts; activate through the proposal workflow
    promote(client, other, scope, 1)
    ref = {"name": sname, "version": 1}
    for mode in ("stored", "resolved"):
        r = client.post("/v1/configs/%s:validate" % other,
                        {"scope": scope, "schema_ref": ref, "mode": mode})
        _assert_required_at_db(r)
    r = client.post("/v1/configs/%s:resolve" % other, {"scope": scope, "schema_ref": ref})
    _assert_required_at_db(r)
