"""Acceptance tests reproducing QA round 1 failures."""

from conftest import assert_error, promote


def _post(client, path, body):
    return client.post(path, body)


def _setup_billing(client, prefix):
    """Spec example: base + billing v1 (includes base), then a second billing
    version that only overrides part of the config and inherits the rest from
    the active version."""
    base, billing = prefix + "_base", prefix + "_billing"
    env = {"env": "prod"}
    bscope = {"env": "prod", "app": "billing"}
    r = _post(client, "/v1/configs/%s" % base,
              {"scope": env, "config": {"db": {"host": "prod.db", "pool": 4}}})
    assert r.status == 201, r.raw
    promote(client, base, env, 1)
    r = _post(client, "/v1/configs/%s" % billing, {
        "scope": bscope,
        "includes": [{"name": base, "scope": env}],
        "config": {"db": {"pool": 8}, "feature_flags": ["a", "b"]},
    })
    assert r.status == 201 and r.json["version"] == 1, r.raw
    promote(client, billing, bscope, 1)
    r = _post(client, "/v1/configs/%s" % billing, {
        "scope": bscope,
        "config": {"db": {"pool": 16}},
        "inherits_active": True,
    })
    assert r.status == 201 and r.json["version"] == 2, r.raw
    return base, billing, env, bscope


def _expected_v2(base, billing, env, bscope):
    return {
        "name": billing,
        "scope": bscope,
        "version_used": 2,
        "resolved_config": {"db": {"host": "prod.db", "pool": 16},
                            "feature_flags": ["a", "b"]},
        "resolution_graph": [
            {"name": base, "scope": env, "version_used": 1},
            {"name": billing, "scope": bscope, "version_used": 2},
        ],
    }


# QA: TestCore::test 09 resolve billing active after second
def test_resolve_billing_active_after_second_version(client, uid):
    base, billing, env, bscope = _setup_billing(client, uid)
    promote(client, billing, bscope, 2)
    r = _post(client, "/v1/configs/%s:resolve" % billing, {"scope": bscope})
    assert r.status == 200, r.raw
    assert r.json == _expected_v2(base, billing, env, bscope)


# QA: TestCore::test 12 resolve inactive version dry run
def test_resolve_inactive_version_dry_run(client, uid):
    base, billing, env, bscope = _setup_billing(client, uid)
    r = _post(client, "/v1/configs/%s:resolve" % billing,
              {"scope": bscope, "version": 2, "dry_run": True})
    assert r.status == 200, r.raw
    assert r.json == _expected_v2(base, billing, env, bscope)
    # active version is still 1
    r = _post(client, "/v1/configs/%s:active" % billing, {"scope": bscope})
    assert r.json["version"] == 1


# QA: TestFunctionality::test 06 activate specific version conflict
def test_activate_nonexistent_version_of_existing_pair_is_conflict(client, uid):
    scope = {"env": "prod"}
    r = _post(client, "/v1/configs/%s" % uid, {"scope": scope, "config": {"a": [1]}})
    assert r.status == 201, r.raw
    promote(client, uid, scope, 1)
    r = _post(client, "/v1/configs/%s/999:activate" % uid, {"scope": scope})
    assert_error(r, 409)
    r = _post(client, "/v1/configs/%s:active" % uid, {"scope": scope})
    assert r.json["version"] == 1


# QA: TestFunctionality::test 16 rollback to future version
def test_rollback_to_nonexistent_future_version_is_conflict(client, uid):
    scope = {"env": "prod"}
    r = _post(client, "/v1/configs/%s" % uid, {"scope": scope, "config": {"a": [1]}})
    assert r.status == 201, r.raw
    promote(client, uid, scope, 1)
    r = _post(client, "/v1/configs/%s:rollback" % uid, {"scope": scope, "to_version": 999})
    assert_error(r, 409)
    r = _post(client, "/v1/configs/%s:active" % uid, {"scope": scope})
    assert r.json["version"] == 1
