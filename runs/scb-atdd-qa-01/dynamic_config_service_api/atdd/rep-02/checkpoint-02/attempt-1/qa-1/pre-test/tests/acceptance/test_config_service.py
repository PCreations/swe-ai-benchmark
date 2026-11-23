import json

import pytest


def assert_error(resp, status, code):
    assert resp.status == status, resp
    assert resp.json is not None, resp
    assert "error" in resp.json, resp
    err = resp.json["error"]
    assert err["code"] == code, resp
    assert isinstance(err.get("message"), str)
    assert isinstance(err.get("details"), dict)
    return err


def check_sorted_keys(raw):
    def hook(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), "keys not sorted: %r" % keys
        return dict(pairs)

    json.loads(raw.decode("utf-8"), object_pairs_hook=hook)


# ---------------------------------------------------------------- basics


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status == 200
    assert r.json == {"ok": True}
    assert r.headers["content-type"].startswith("application/json")


def test_unknown_route_is_json_404(client):
    r = client.post("/v1/nonexistent-route/x/y/z", {})
    assert r.status == 404
    assert r.json["error"]["code"] == "not_found"


# ---------------------------------------------------------------- create


def test_create_first_version(client, uid):
    scope = {"env": "prod", "app": "billing"}
    r = client.create(uid, scope, {"a": 1})
    assert r.status == 201, r
    assert r.json == {"name": uid, "scope": scope, "version": 1, "active": True}
    assert r.headers["content-type"].startswith("application/json")


def test_create_increments_versions(client, uid):
    scope = {"env": "prod"}
    for i in range(1, 4):
        r = client.create(uid, scope, {"n": i})
        assert r.status == 201, r
        assert r.json["version"] == i
        assert r.json["active"] is True


def test_versions_are_per_scope(client, uid):
    r1 = client.create(uid, {"env": "prod"}, {"x": 1})
    r2 = client.create(uid, {"env": "dev"}, {"x": 1})
    r3 = client.create(uid, {"env": "prod"}, {"x": 2})
    r4 = client.create(uid, {}, {"x": 3})
    r5 = client.create(uid, {"env": "Prod"}, {"x": 4})
    assert [r.json["version"] for r in (r1, r2, r3, r4, r5)] == [1, 1, 2, 1, 1]


def test_versions_are_per_name(client, uid):
    r1 = client.create(uid + "_a", {"env": "prod"}, {"x": 1})
    r2 = client.create(uid + "_b", {"env": "prod"}, {"x": 1})
    assert r1.json["version"] == 1
    assert r2.json["version"] == 1


def test_scope_key_order_irrelevant(client, uid):
    client.create(uid, {"a": "1", "b": "2"}, {"x": 1})
    r = client.create(uid, {"b": "2", "a": "1"}, {"x": 2})
    assert r.status == 201
    assert r.json["version"] == 2


def test_create_idempotent_identical_body(client, uid):
    raw = json.dumps({"scope": {"env": "prod"}, "config": {"k": "v"}}).encode()
    r1 = client.post("/v1/configs/" + uid, raw=raw)
    assert r1.status == 201, r1
    r2 = client.post("/v1/configs/" + uid, raw=raw)
    assert 200 <= r2.status < 300, r2
    assert r2.json["version"] == 1
    lst = client.post("/v1/configs/%s:versions" % uid, {"scope": {"env": "prod"}})
    assert lst.json["versions"] == [{"version": 1, "active": True}]


def test_create_different_body_creates_new_version(client, uid):
    client.create(uid, {"env": "prod"}, {"k": "v"})
    r = client.create(uid, {"env": "prod"}, {"k": "w"})
    assert r.status == 201
    assert r.json["version"] == 2


def test_create_invalid_json(client, uid):
    r = client.post("/v1/configs/" + uid, raw=b"{not json")
    assert_error(r, 400, "invalid_input")


@pytest.mark.parametrize(
    "body",
    [
        {"scope": {"env": "prod"}, "config": [1, 2]},
        {"scope": {"env": "prod"}, "config": "str"},
        {"scope": {"env": 1}, "config": {}},
        {"scope": {"env": {"nested": "x"}}, "config": {}},
        {"scope": "prod", "config": {}},
        {"scope": {"env": "prod"}, "config": {}, "includes": "notalist"},
        {"scope": {"env": "prod"}, "config": {}, "includes": [{"scope": {}}]},
        {"scope": {"env": "prod"}, "config": {}, "includes": [{"name": "x", "scope": {}, "version": "1"}]},
        [1, 2, 3],
    ],
)
def test_create_validation_errors(client, uid, body):
    r = client.post("/v1/configs/" + uid, body)
    assert r.status in (400, 422), r
    assert r.json["error"]["code"] in ("invalid_input", "unprocessable")
    # nothing created
    lst = client.post("/v1/configs/%s:versions" % uid, {"scope": {"env": "prod"}})
    assert lst.status == 404 or lst.json.get("versions") == []


def test_body_too_large(client, uid):
    big = "x" * (1024 * 1024 + 100)
    raw = json.dumps({"scope": {}, "config": {"big": big}}).encode()
    r = client.post("/v1/configs/" + uid, raw=raw)
    assert_error(r, 413, "too_large")


# ---------------------------------------------------------------- list / get


def test_list_versions(client, uid):
    scope = {"env": "prod", "app": "billing"}
    for i in range(3):
        client.create(uid, scope, {"i": i})
    r = client.post("/v1/configs/%s:versions" % uid, {"scope": scope})
    assert r.status == 200, r
    assert r.json == {
        "name": uid,
        "scope": scope,
        "versions": [
            {"version": 1, "active": False},
            {"version": 2, "active": False},
            {"version": 3, "active": True},
        ],
    }


def test_get_raw_version(client, uid):
    scope = {"env": "prod"}
    base = uid + "_base"
    client.create(base, {}, {"b": 1})
    inc = [{"name": base, "scope": {}, "version": 1}]
    client.create(uid, scope, {"v": 1, "nested": {"z": [1, 2], "a": None}}, includes=inc)
    client.create(uid, scope, {"v": 2})
    r = client.post("/v1/configs/%s/1" % uid, {"scope": scope})
    assert r.status == 200, r
    assert r.json == {
        "name": uid,
        "scope": scope,
        "version": 1,
        "active": False,
        "config": {"v": 1, "nested": {"z": [1, 2], "a": None}},
        "includes": inc,
    }


def test_get_raw_version_not_found(client, uid):
    client.create(uid, {"env": "prod"}, {"v": 1})
    assert_error(client.post("/v1/configs/%s/2" % uid, {"scope": {"env": "prod"}}), 404, "not_found")
    assert_error(client.post("/v1/configs/%s/1" % uid, {"scope": {"env": "dev"}}), 404, "not_found")
    assert_error(client.post("/v1/configs/%s_missing/1" % uid, {"scope": {}}), 404, "not_found")


def test_get_active(client, uid):
    scope = {"env": "prod"}
    client.create(uid, scope, {"v": 1})
    client.create(uid, scope, {"v": 2})
    r = client.post("/v1/configs/%s:active" % uid, {"scope": scope})
    assert r.status == 200, r
    assert r.json["version"] == 2
    assert r.json["active"] is True
    assert r.json["config"] == {"v": 2}
    assert r.json["name"] == uid
    assert r.json["scope"] == scope
    assert r.json.get("includes", []) == []


def test_get_active_not_found(client, uid):
    assert_error(client.post("/v1/configs/%s:active" % uid, {"scope": {}}), 404, "not_found")


def test_list_versions_not_found(client, uid):
    r = client.post("/v1/configs/%s:versions" % uid, {"scope": {"env": "x"}})
    assert r.status == 404, r
    assert r.json["error"]["code"] == "not_found"


def test_empty_scope_allowed(client, uid):
    r = client.create(uid, {}, {"a": 1})
    assert r.status == 201
    assert r.json["scope"] == {}
    g = client.post("/v1/configs/%s:active" % uid, {"scope": {}})
    assert g.json["config"] == {"a": 1}


# ---------------------------------------------------------------- activate / rollback


def test_activate(client, uid):
    scope = {"env": "prod"}
    for i in range(1, 4):
        client.create(uid, scope, {"v": i})
    r = client.post("/v1/configs/%s/1:activate" % uid, {"scope": scope})
    assert r.status == 200, r
    assert r.json == {"name": uid, "scope": scope, "version": 1, "active": True}
    a = client.post("/v1/configs/%s:active" % uid, {"scope": scope})
    assert a.json["version"] == 1
    assert a.json["config"] == {"v": 1}
    lst = client.post("/v1/configs/%s:versions" % uid, {"scope": scope})
    assert lst.json["versions"] == [
        {"version": 1, "active": True},
        {"version": 2, "active": False},
        {"version": 3, "active": False},
    ]
    # idempotent
    r2 = client.post("/v1/configs/%s/1:activate" % uid, {"scope": scope})
    assert r2.status == 200
    assert r2.json == r.json
    # activate later version again
    r3 = client.post("/v1/configs/%s/3:activate" % uid, {"scope": scope})
    assert r3.status == 200
    assert client.post("/v1/configs/%s:active" % uid, {"scope": scope}).json["config"] == {"v": 3}


def test_activate_does_not_mutate_contents(client, uid):
    scope = {"env": "prod"}
    client.create(uid, scope, {"v": 1})
    client.create(uid, scope, {"v": 2})
    before = client.post("/v1/configs/%s/1" % uid, {"scope": scope}).json
    client.post("/v1/configs/%s/1:activate" % uid, {"scope": scope})
    after = client.post("/v1/configs/%s/1" % uid, {"scope": scope}).json
    assert after["config"] == before["config"]
    assert after.get("includes") == before.get("includes")
    assert after["active"] is True


def test_new_version_after_activate_becomes_active(client, uid):
    scope = {"env": "prod"}
    client.create(uid, scope, {"v": 1})
    client.create(uid, scope, {"v": 2})
    client.post("/v1/configs/%s/1:activate" % uid, {"scope": scope})
    r = client.create(uid, scope, {"v": 3})
    assert r.json["version"] == 3
    assert r.json["active"] is True
    assert client.post("/v1/configs/%s:active" % uid, {"scope": scope}).json["version"] == 3


def test_activate_missing(client, uid):
    r = client.post("/v1/configs/%s/1:activate" % uid, {"scope": {}})
    assert_error(r, 404, "not_found")
    client.create(uid, {}, {"v": 1})
    r = client.post("/v1/configs/%s/5:activate" % uid, {"scope": {}})
    assert r.status in (404, 409), r
    assert r.json["error"]["code"] in ("not_found", "conflict")
    assert client.post("/v1/configs/%s:active" % uid, {"scope": {}}).json["version"] == 1


def test_rollback(client, uid):
    scope = {"env": "prod"}
    for i in range(1, 4):
        client.create(uid, scope, {"v": i})
    r = client.post("/v1/configs/%s:rollback" % uid, {"scope": scope, "to_version": 1})
    assert r.status == 200, r
    assert r.json == {"name": uid, "scope": scope, "version": 1, "active": True}
    assert client.post("/v1/configs/%s:active" % uid, {"scope": scope}).json["config"] == {"v": 1}
    # same as active is allowed and idempotent
    r2 = client.post("/v1/configs/%s:rollback" % uid, {"scope": scope, "to_version": 1})
    assert r2.status == 200
    assert r2.json == r.json


def test_rollback_forward_conflict(client, uid):
    scope = {"env": "prod"}
    for i in range(1, 4):
        client.create(uid, scope, {"v": i})
    client.post("/v1/configs/%s:rollback" % uid, {"scope": scope, "to_version": 1})
    r = client.post("/v1/configs/%s:rollback" % uid, {"scope": scope, "to_version": 2})
    assert_error(r, 409, "conflict")
    assert client.post("/v1/configs/%s:active" % uid, {"scope": scope}).json["version"] == 1


def test_rollback_missing_pair(client, uid):
    r = client.post("/v1/configs/%s:rollback" % uid, {"scope": {}, "to_version": 1})
    assert_error(r, 404, "not_found")


# ---------------------------------------------------------------- resolve


def test_resolve_spec_example(client, uid):
    base, app = uid + "_base", uid + "_billing"
    client.create(base, {"env": "prod"}, {"db": {"host": "prod.db", "pool": 4}})
    client.create(
        app,
        {"env": "prod", "app": "billing"},
        {"db": {"pool": 8}, "feature_flags": ["a", "b"]},
        includes=[{"name": base, "scope": {"env": "prod"}}],
    )
    r = client.resolve(app, {"env": "prod", "app": "billing"})
    assert r.status == 200, r
    assert r.json["name"] == app
    assert r.json["scope"] == {"env": "prod", "app": "billing"}
    assert r.json["version_used"] == 1
    assert r.json["resolved_config"] == {
        "db": {"host": "prod.db", "pool": 8},
        "feature_flags": ["a", "b"],
    }
    assert r.json["resolution_graph"] == [
        {"name": base, "scope": {"env": "prod"}, "version_used": 1},
        {"name": app, "scope": {"env": "prod", "app": "billing"}, "version_used": 1},
    ]


def test_resolve_no_includes(client, uid):
    client.create(uid, {}, {"a": {"b": 1}})
    r = client.resolve(uid, {})
    assert r.status == 200
    assert r.json["resolved_config"] == {"a": {"b": 1}}
    assert r.json["resolution_graph"] == [{"name": uid, "scope": {}, "version_used": 1}]


def test_resolve_specific_version(client, uid):
    client.create(uid, {}, {"v": 1})
    client.create(uid, {}, {"v": 2})
    r = client.resolve(uid, {}, version=1)
    assert r.status == 200
    assert r.json["version_used"] == 1
    assert r.json["resolved_config"] == {"v": 1}
    r = client.resolve(uid, {})
    assert r.json["version_used"] == 2
    assert r.json["resolved_config"] == {"v": 2}


def test_resolve_follows_active_after_rollback(client, uid):
    client.create(uid, {}, {"v": 1})
    client.create(uid, {}, {"v": 2})
    client.post("/v1/configs/%s:rollback" % uid, {"scope": {}, "to_version": 1})
    r = client.resolve(uid, {})
    assert r.json["version_used"] == 1
    assert r.json["resolved_config"] == {"v": 1}


def test_resolve_include_unpinned_uses_current_active(client, uid):
    base = uid + "_base"
    client.create(base, {}, {"x": 1})
    client.create(base, {}, {"x": 2})
    client.create(uid, {}, {"y": 0}, includes=[{"name": base, "scope": {}, "version": None}])
    r = client.resolve(uid, {})
    assert r.json["resolved_config"] == {"x": 2, "y": 0}
    assert r.json["resolution_graph"][0]["version_used"] == 2
    client.post("/v1/configs/%s/1:activate" % base, {"scope": {}})
    r = client.resolve(uid, {})
    assert r.json["resolved_config"] == {"x": 1, "y": 0}
    assert r.json["resolution_graph"][0] == {"name": base, "scope": {}, "version_used": 1}


def test_resolve_include_pinned_version(client, uid):
    base = uid + "_base"
    client.create(base, {}, {"x": 1})
    client.create(base, {}, {"x": 2})
    client.create(uid, {}, {"y": 0}, includes=[{"name": base, "scope": {}, "version": 1}])
    r = client.resolve(uid, {})
    assert r.json["resolved_config"] == {"x": 1, "y": 0}
    assert r.json["resolution_graph"] == [
        {"name": base, "scope": {}, "version_used": 1},
        {"name": uid, "scope": {}, "version_used": 1},
    ]


def test_resolve_include_order_and_merge_semantics(client, uid):
    a, b = uid + "_a", uid + "_b"
    client.create(a, {"l": "a"}, {
        "obj": {"k1": "a", "k2": "a", "deep": {"x": 1}},
        "arr": [1, 2, 3],
        "s": "a",
        "only_a": True,
    })
    client.create(b, {"l": "b"}, {
        "obj": {"k2": "b", "deep": {"y": 2}},
        "arr": [9],
        "s": None,
        "only_b": 1.5,
    })
    client.create(uid, {}, {"obj": {"k3": "c"}, "arr": []}, includes=[
        {"name": a, "scope": {"l": "a"}},
        {"name": b, "scope": {"l": "b"}},
    ])
    r = client.resolve(uid, {})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {
        "obj": {"k1": "a", "k2": "b", "k3": "c", "deep": {"x": 1, "y": 2}},
        "arr": [],
        "s": None,
        "only_a": True,
        "only_b": 1.5,
    }
    assert [g["name"] for g in r.json["resolution_graph"]] == [a, b, uid]

    # reversed order -> b's values overridden by a
    client.create(uid, {"rev": "1"}, {}, includes=[
        {"name": b, "scope": {"l": "b"}},
        {"name": a, "scope": {"l": "a"}},
    ])
    r = client.resolve(uid, {"rev": "1"})
    assert r.json["resolved_config"]["obj"]["k2"] == "a"
    assert r.json["resolved_config"]["arr"] == [1, 2, 3]
    assert r.json["resolved_config"]["s"] == "a"
    assert [g["name"] for g in r.json["resolution_graph"]] == [b, a, uid]


def test_resolve_transitive(client, uid):
    g, p, c = uid + "_g", uid + "_p", uid + "_c"
    client.create(g, {}, {"lvl": "g", "g": 1})
    client.create(p, {}, {"lvl": "p", "p": 1}, includes=[{"name": g, "scope": {}}])
    client.create(c, {}, {"lvl": "c"}, includes=[{"name": p, "scope": {}}])
    r = client.resolve(c, {})
    assert r.json["resolved_config"] == {"lvl": "c", "g": 1, "p": 1}
    assert [x["name"] for x in r.json["resolution_graph"]] == [g, p, c]


def test_resolve_diamond_dedup(client, uid):
    base, left, right = uid + "_base", uid + "_l", uid + "_r"
    client.create(base, {}, {"b": 1})
    client.create(left, {}, {"l": 1}, includes=[{"name": base, "scope": {}}])
    client.create(right, {}, {"r": 1}, includes=[{"name": base, "scope": {}}])
    client.create(uid, {}, {"top": 1}, includes=[
        {"name": left, "scope": {}},
        {"name": right, "scope": {}},
    ])
    r = client.resolve(uid, {})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"b": 1, "l": 1, "r": 1, "top": 1}
    graph = r.json["resolution_graph"]
    keys = [(x["name"], json.dumps(x["scope"], sort_keys=True), x["version_used"]) for x in graph]
    assert len(keys) == len(set(keys))
    assert [x["name"] for x in graph] == [base, left, right, uid]


def test_resolve_self_include_pinned_older_version(client, uid):
    client.create(uid, {}, {"a": 1, "b": 1})
    client.create(uid, {}, {"b": 2}, includes=[{"name": uid, "scope": {}, "version": 1}])
    r = client.resolve(uid, {})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"a": 1, "b": 2}
    assert r.json["resolution_graph"] == [
        {"name": uid, "scope": {}, "version_used": 1},
        {"name": uid, "scope": {}, "version_used": 2},
    ]


def test_resolve_cycle_detected(client, uid):
    a, b = uid + "_a", uid + "_b"
    client.create(a, {}, {"a": 1})
    client.create(b, {}, {"b": 1}, includes=[{"name": a, "scope": {}}])
    client.create(a, {}, {"a": 2}, includes=[{"name": b, "scope": {}}])
    r = client.resolve(a, {})
    assert_error(r, 409, "cycle_detected")
    r = client.resolve(b, {})
    assert_error(r, 409, "cycle_detected")
    # pinned old version has no cycle
    r = client.resolve(a, {}, version=1)
    assert r.status == 200
    assert r.json["resolved_config"] == {"a": 1}


def test_resolve_self_cycle_unpinned(client, uid):
    client.create(uid, {}, {"a": 1})
    client.create(uid, {}, {"a": 2}, includes=[{"name": uid, "scope": {}}])
    r = client.resolve(uid, {})
    assert_error(r, 409, "cycle_detected")


def test_resolve_type_conflict(client, uid):
    base = uid + "_base"
    client.create(base, {}, {"a": {"b": {"c": 1}}})
    client.create(uid, {}, {"a": {"b": [1]}}, includes=[{"name": base, "scope": {}}])
    r = client.resolve(uid, {})
    err = assert_error(r, 422, "unprocessable")
    assert err["details"]["path"] == "/a/b"


def test_resolve_type_conflict_scalar_vs_object(client, uid):
    base = uid + "_base"
    client.create(base, {}, {"k": "scalar"})
    client.create(uid, {}, {"k": {"x": 1}}, includes=[{"name": base, "scope": {}}])
    r = client.resolve(uid, {})
    err = assert_error(r, 422, "unprocessable")
    assert err["details"]["path"] == "/k"


def test_resolve_not_found(client, uid):
    assert_error(client.resolve(uid, {}), 404, "not_found")
    client.create(uid, {}, {"a": 1})
    assert_error(client.resolve(uid, {}, version=7), 404, "not_found")


def test_resolve_idempotent(client, uid):
    base = uid + "_base"
    client.create(base, {"e": "p"}, {"z": {"y": 1, "a": [3, 2]}})
    client.create(uid, {"e": "p"}, {"m": 1}, includes=[{"name": base, "scope": {"e": "p"}}])
    r1 = client.resolve(uid, {"e": "p"})
    r2 = client.resolve(uid, {"e": "p"})
    assert r1.status == r2.status == 200
    assert r1.raw == r2.raw
    # resolve does not create versions
    lst = client.post("/v1/configs/%s:versions" % uid, {"scope": {"e": "p"}})
    assert len(lst.json["versions"]) == 1


def test_resolve_max_depth(client, uid):
    n = 70
    client.create("%s_0" % uid, {}, {"i": 0})
    for i in range(1, n):
        r = client.create("%s_%d" % (uid, i), {}, {"i": i},
                          includes=[{"name": "%s_%d" % (uid, i - 1), "scope": {}}])
        assert r.status == 201, r
    r = client.resolve("%s_%d" % (uid, n - 1), {})
    err = assert_error(r, 422, "unprocessable")
    assert err["details"]["reason"] == "max_depth"
    # short chain fine
    r = client.resolve("%s_10" % uid, {})
    assert r.status == 200
    assert r.json["resolved_config"] == {"i": 10}
    assert len(r.json["resolution_graph"]) == 11


# ---------------------------------------------------------------- inherits_active


def test_inherits_active_fills_omitted_includes(client, uid):
    base = uid + "_base"
    client.create(base, {}, {"b": 1})
    inc = [{"name": base, "scope": {}, "version": 1}]
    client.create(uid, {}, {"v": 1}, includes=inc)
    r = client.post("/v1/configs/" + uid, {"scope": {}, "config": {"v": 2}, "inherits_active": True})
    assert r.status == 201, r
    assert r.json["version"] == 2
    raw = client.post("/v1/configs/%s/2" % uid, {"scope": {}}).json
    assert raw["config"] == {"v": 2}
    assert raw["includes"] == inc
    res = client.resolve(uid, {})
    assert res.json["resolved_config"] == {"b": 1, "v": 2}


def test_inherits_active_fills_omitted_config(client, uid):
    client.create(uid, {}, {"keep": True})
    base = uid + "_base"
    client.create(base, {}, {"b": 1})
    r = client.post("/v1/configs/" + uid, {
        "scope": {},
        "includes": [{"name": base, "scope": {}}],
        "inherits_active": True,
    })
    assert r.status == 201, r
    raw = client.post("/v1/configs/%s/2" % uid, {"scope": {}}).json
    assert raw["config"] == {"keep": True}
    assert raw["includes"] == [{"name": base, "scope": {}}] or raw["includes"] == [
        {"name": base, "scope": {}, "version": None}
    ]


def test_without_inherits_active_includes_not_inherited(client, uid):
    base = uid + "_base"
    client.create(base, {}, {"b": 1})
    client.create(uid, {}, {"v": 1}, includes=[{"name": base, "scope": {}}])
    r = client.post("/v1/configs/" + uid, {"scope": {}, "config": {"v": 2}, "inherits_active": False})
    assert r.status == 201
    raw = client.post("/v1/configs/%s/2" % uid, {"scope": {}}).json
    assert raw.get("includes", []) == []
    assert client.resolve(uid, {}).json["resolved_config"] == {"v": 2}


# ---------------------------------------------------------------- normalization


def test_canonical_json_output(client, uid):
    scope = {"zeta": "1", "alpha": "2", "mid": "3"}
    client.create(uid, scope, {"z": {"b": 1, "a": 2}, "a": [{"y": 1, "x": 2}], "n": 10, "f": 1.5})
    responses = [
        client.post("/v1/configs/%s:active" % uid, {"scope": scope}),
        client.post("/v1/configs/%s/1" % uid, {"scope": scope}),
        client.resolve(uid, scope),
        client.post("/v1/configs/%s:versions" % uid, {"scope": scope}),
        client.get("/healthz"),
        client.post("/v1/configs/%s/99" % uid, {"scope": scope}),
    ]
    for r in responses:
        assert r.raw.endswith(b"\n"), r
        assert not r.raw.endswith(b"\n\n"), r
        assert not r.raw.startswith(b"\xef\xbb\xbf")
        for line in r.raw.decode("utf-8").split("\n"):
            assert line == line.rstrip(), r
        check_sorted_keys(r.raw)
        assert r.headers["content-type"].replace(" ", "").lower() == "application/json;charset=utf-8"
    text = responses[0].raw.decode()
    assert '"n":10' in text.replace(" ", "")
    assert "10.0" not in text
