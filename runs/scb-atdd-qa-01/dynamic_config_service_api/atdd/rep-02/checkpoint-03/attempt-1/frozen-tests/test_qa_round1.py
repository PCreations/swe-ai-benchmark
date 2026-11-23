"""QA round 1 regressions.

QA scenarios "resolve billing active after second" and "resolve inactive
version dry run" both resolve a *second* billing version that was saved with
``inherits_active: true`` and only a partial ``config``. Per the spec,
``inherits_active`` makes the new version inherit any omitted fields from the
active version -- including keys omitted inside ``config`` (deep-merged, the
new body's values winning). The delivered code only inherited whole top-level
body fields, so keys such as ``feature_flags`` were lost.
"""

BILLING_SCOPE = {"env": "prod", "app": "billing"}
BASE_SCOPE = {"env": "prod"}


def _setup(client, uid, publish_second=True):
    base, app = uid + "_base", uid + "_billing"
    r = client.create(base, BASE_SCOPE, {"db": {"host": "prod.db", "pool": 4}})
    assert r.status == 201, r
    r = client.create(
        app,
        BILLING_SCOPE,
        {"db": {"pool": 8}, "feature_flags": ["a", "b"]},
        includes=[{"name": base, "scope": BASE_SCOPE}],
    )
    assert r.status == 201 and r.json["version"] == 1, r
    r = client.post(
        "/v1/configs/" + app,
        {"scope": BILLING_SCOPE, "config": {"db": {"pool": 16}}, "inherits_active": True},
    )
    assert r.status == 201, r
    assert r.json["version"] == 2 and r.json["active"] is False, r
    if publish_second:
        client.publish(app, BILLING_SCOPE, 2)
    return base, app


def _expected(base, app):
    return {
        "name": app,
        "scope": BILLING_SCOPE,
        "version_used": 2,
        "resolved_config": {
            "db": {"host": "prod.db", "pool": 16},
            "feature_flags": ["a", "b"],
        },
        "resolution_graph": [
            {"name": base, "scope": BASE_SCOPE, "version_used": 1},
            {"name": app, "scope": BILLING_SCOPE, "version_used": 2},
        ],
    }


def test_resolve_billing_active_after_second_inherits_active(client, uid):
    base, app = _setup(client, uid)
    r = client.resolve(app, BILLING_SCOPE)
    assert r.status == 200, r
    assert r.json == _expected(base, app)


def test_resolve_inactive_version_dry_run_inherits_active(client, uid):
    base, app = _setup(client, uid, publish_second=False)
    assert client.active_version(app, BILLING_SCOPE) == 1
    r = client.resolve(app, BILLING_SCOPE, version=2, dry_run=True)
    assert r.status == 200, r
    assert r.json == _expected(base, app)
    # idempotent
    r2 = client.resolve(app, BILLING_SCOPE, version=2, dry_run=True)
    assert r2.raw == r.raw
