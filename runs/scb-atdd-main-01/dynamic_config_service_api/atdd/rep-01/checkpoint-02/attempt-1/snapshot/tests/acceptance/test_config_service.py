import json

import pytest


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


def create(api, name, scope, config, includes=None, **extra):
    body = {"scope": scope, "config": config}
    if includes is not None:
        body["includes"] = includes
    body.update(extra)
    r = api.post(f"/v1/configs/{name}", body)
    assert r.status == 201, r
    return r.json


def resolve(api, name, scope, **extra):
    body = {"scope": scope}
    body.update(extra)
    return api.post(f"/v1/configs/{name}:resolve", body)


# ---------------------------------------------------------------- health


def test_healthz(api):
    r = api.get("/healthz")
    assert r.status == 200
    assert r.json == {"ok": True}


def test_response_content_type_and_trailing_newline(api):
    r = api.get("/healthz")
    assert r.headers.get("Content-Type", "").lower().startswith("application/json")
    assert r.raw.endswith(b"\n")
    assert not r.raw.endswith(b"\n\n")


# ---------------------------------------------------------------- create


def test_create_first_version(api, uniq):
    n = uniq("cfg")
    scope = {"env": "prod", "app": "billing"}
    r = api.post(f"/v1/configs/{n}", {"scope": scope, "config": {"a": 1}})
    assert r.status == 201, r
    assert r.json == {"name": n, "scope": scope, "version": 1, "active": True}


def test_create_increments_versions(api, uniq):
    n = uniq("cfg")
    scope = {"env": "prod"}
    assert create(api, n, scope, {"a": 1})["version"] == 1
    assert create(api, n, scope, {"a": 2})["version"] == 2
    v3 = create(api, n, scope, {"a": 3})
    assert v3["version"] == 3
    assert v3["active"] is True


def test_versions_are_per_name_and_scope(api, uniq):
    n = uniq("cfg")
    assert create(api, n, {"env": "prod"}, {"a": 1})["version"] == 1
    assert create(api, n, {"env": "prod"}, {"a": 2})["version"] == 2
    assert create(api, n, {"env": "dev"}, {"a": 1})["version"] == 1
    assert create(api, n, {}, {"a": 1})["version"] == 1
    assert create(api, n, {"env": "prod", "app": "x"}, {"a": 1})["version"] == 1
    # case-sensitive scope values and names
    assert create(api, n, {"env": "PROD"}, {"a": 1})["version"] == 1
    assert create(api, n + "X", {"env": "prod"}, {"a": 1})["version"] == 1


def test_scope_key_order_does_not_matter(api, uniq):
    n = uniq("cfg")
    create(api, n, {"a": "1", "b": "2"}, {"x": 1})
    r = api.post(f"/v1/configs/{n}", raw=b'{"scope":{"b":"2","a":"1"},"config":{"x":2}}')
    assert r.status == 201, r
    assert r.json["version"] == 2


def test_create_identical_body_is_idempotent(api, uniq):
    n = uniq("cfg")
    raw = json.dumps({"scope": {"env": "prod"}, "config": {"a": 1}}).encode()
    r1 = api.post(f"/v1/configs/{n}", raw=raw)
    assert r1.status == 201, r1
    r2 = api.post(f"/v1/configs/{n}", raw=raw)
    assert r2.status in (200, 201), r2
    assert r2.json["version"] == 1
    lst = api.post(f"/v1/configs/{n}:versions", {"scope": {"env": "prod"}})
    assert lst.status == 200
    assert lst.json["versions"] == [{"version": 1, "active": True}]


def test_create_different_body_creates_new_version(api, uniq):
    n = uniq("cfg")
    create(api, n, {}, {"a": 1})
    assert create(api, n, {}, {"a": 2})["version"] == 2


@pytest.mark.parametrize(
    "body",
    [
        {"scope": {"env": "prod"}, "config": [1, 2]},
        {"scope": {"env": "prod"}, "config": "str"},
        {"scope": {"env": 1}, "config": {}},
        {"scope": {"env": {"nested": "x"}}, "config": {}},
        {"scope": ["env"], "config": {}},
        {"scope": {}, "config": {}, "includes": "nope"},
        {"scope": {}, "config": {}, "includes": [{"scope": {}}]},
        {"scope": {}, "config": {}, "includes": [{"name": "x", "scope": {}, "version": "1"}]},
        {"scope": {}, "config": {}, "includes": [{"name": "x", "scope": {"k": 3}}]},
    ],
)
def test_create_invalid_input(api, uniq, body):
    r = api.post(f"/v1/configs/{uniq('cfg')}", body)
    assert r.status in (400, 422), r
    assert_error(r, r.status)
    assert r.json["error"]["code"] in ("invalid_input", "unprocessable")


def test_create_malformed_json(api, uniq):
    r = api.post(f"/v1/configs/{uniq('cfg')}", raw=b'{"scope": {}, "config": ')
    assert_error(r, 400, "invalid_input")


def test_body_too_large(api, uniq):
    import http.client
    from urllib.parse import urlparse

    from conftest import Response

    big = b'{"scope":{},"config":{"x":"' + b"a" * (1024 * 1024 + 10) + b'"}}'
    u = urlparse(api.base)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=20)
    try:
        conn.putrequest("POST", f"/v1/configs/{uniq('cfg')}")
        conn.putheader("Content-Type", "application/json; charset=utf-8")
        conn.putheader("Content-Length", str(len(big)))
        conn.endheaders()
        try:
            conn.send(big)
        except (BrokenPipeError, ConnectionResetError):
            pass  # server may reply early and stop reading
        resp = conn.getresponse()
        r = Response(resp.status, resp.headers, resp.read())
    finally:
        conn.close()
    assert_error(r, 413, "too_large")


# ---------------------------------------------------------------- list / get


def test_list_versions(api, uniq):
    n = uniq("cfg")
    scope = {"env": "prod", "app": "billing"}
    for i in range(3):
        create(api, n, scope, {"i": i})
    r = api.post(f"/v1/configs/{n}:versions", {"scope": scope})
    assert r.status == 200, r
    assert r.json == {
        "name": n,
        "scope": scope,
        "versions": [
            {"version": 1, "active": False},
            {"version": 2, "active": False},
            {"version": 3, "active": True},
        ],
    }


def test_list_versions_missing_pair(api, uniq):
    r = api.post(f"/v1/configs/{uniq('nope')}:versions", {"scope": {"env": "prod"}})
    assert_error(r, 404, "not_found")


def test_get_raw_version(api, uniq):
    n = uniq("cfg")
    scope = {"env": "prod"}
    incs = [{"name": uniq("base"), "scope": {"env": "prod"}, "version": 1}]
    create(api, uniq("base"), {"env": "prod"}, {"z": 1})
    create(api, n, scope, {"a": {"b": [1, 2]}, "s": "x"}, includes=incs)
    create(api, n, scope, {"a": 2})
    r = api.post(f"/v1/configs/{n}/1", {"scope": scope})
    assert r.status == 200, r
    assert r.json["name"] == n
    assert r.json["scope"] == scope
    assert r.json["version"] == 1
    assert r.json["active"] is False
    assert r.json["config"] == {"a": {"b": [1, 2]}, "s": "x"}
    assert r.json["includes"] == incs
    r2 = api.post(f"/v1/configs/{n}/2", {"scope": scope})
    assert r2.json["version"] == 2
    assert r2.json["active"] is True
    assert r2.json["config"] == {"a": 2}


def test_get_raw_version_missing(api, uniq):
    n = uniq("cfg")
    create(api, n, {}, {"a": 1})
    assert_error(api.post(f"/v1/configs/{n}/2", {"scope": {}}), 404, "not_found")
    assert_error(api.post(f"/v1/configs/{n}/1", {"scope": {"x": "y"}}), 404, "not_found")
    assert_error(api.post(f"/v1/configs/{uniq('none')}/1", {"scope": {}}), 404, "not_found")


def test_get_active(api, uniq):
    n = uniq("cfg")
    scope = {"tenant": "acme"}
    create(api, n, scope, {"a": 1})
    create(api, n, scope, {"a": 2})
    r = api.post(f"/v1/configs/{n}:active", {"scope": scope})
    assert r.status == 200, r
    assert r.json["version"] == 2
    assert r.json["active"] is True
    assert r.json["config"] == {"a": 2}
    assert r.json["name"] == n
    assert r.json["scope"] == scope


def test_get_active_missing(api, uniq):
    r = api.post(f"/v1/configs/{uniq('none')}:active", {"scope": {}})
    assert_error(r, 404, "not_found")


# ---------------------------------------------------------------- activate / rollback


def test_activate_earlier_version(api, uniq):
    n = uniq("cfg")
    scope = {"env": "prod"}
    create(api, n, scope, {"a": 1})
    create(api, n, scope, {"a": 2})
    create(api, n, scope, {"a": 3})
    r = api.post(f"/v1/configs/{n}/2:activate", {"scope": scope})
    assert r.status == 200, r
    assert r.json == {"name": n, "scope": scope, "version": 2, "active": True}
    a = api.post(f"/v1/configs/{n}:active", {"scope": scope})
    assert a.json["version"] == 2
    assert a.json["config"] == {"a": 2}
    lst = api.post(f"/v1/configs/{n}:versions", {"scope": scope}).json["versions"]
    assert lst == [
        {"version": 1, "active": False},
        {"version": 2, "active": True},
        {"version": 3, "active": False},
    ]
    # contents unchanged
    assert api.post(f"/v1/configs/{n}/3", {"scope": scope}).json["config"] == {"a": 3}


def test_activate_is_idempotent(api, uniq):
    n = uniq("cfg")
    create(api, n, {}, {"a": 1})
    create(api, n, {}, {"a": 2})
    r1 = api.post(f"/v1/configs/{n}/1:activate", {"scope": {}})
    r2 = api.post(f"/v1/configs/{n}/1:activate", {"scope": {}})
    assert r1.status == r2.status == 200
    assert r1.raw == r2.raw
    assert api.post(f"/v1/configs/{n}:active", {"scope": {}}).json["version"] == 1


def test_activate_later_version_after_rollback(api, uniq):
    n = uniq("cfg")
    create(api, n, {}, {"a": 1})
    create(api, n, {}, {"a": 2})
    api.post(f"/v1/configs/{n}/1:activate", {"scope": {}})
    r = api.post(f"/v1/configs/{n}/2:activate", {"scope": {}})
    assert r.status == 200
    assert api.post(f"/v1/configs/{n}:active", {"scope": {}}).json["version"] == 2


def test_activate_missing(api, uniq):
    n = uniq("cfg")
    r = api.post(f"/v1/configs/{n}/1:activate", {"scope": {}})
    assert_error(r, 404, "not_found")
    create(api, n, {}, {"a": 1})
    r = api.post(f"/v1/configs/{n}/5:activate", {"scope": {}})
    assert r.status in (404, 409), r
    assert_error(r, r.status)
    assert api.post(f"/v1/configs/{n}:active", {"scope": {}}).json["version"] == 1


def test_create_after_activate_becomes_active(api, uniq):
    n = uniq("cfg")
    create(api, n, {}, {"a": 1})
    create(api, n, {}, {"a": 2})
    api.post(f"/v1/configs/{n}/1:activate", {"scope": {}})
    v = create(api, n, {}, {"a": 3})
    assert v["version"] == 3 and v["active"] is True
    assert api.post(f"/v1/configs/{n}:active", {"scope": {}}).json["version"] == 3


def test_rollback(api, uniq):
    n = uniq("cfg")
    scope = {"env": "prod"}
    for i in range(3):
        create(api, n, scope, {"i": i})
    r = api.post(f"/v1/configs/{n}:rollback", {"scope": scope, "to_version": 1})
    assert r.status == 200, r
    assert r.json == {"name": n, "scope": scope, "version": 1, "active": True}
    assert api.post(f"/v1/configs/{n}:active", {"scope": scope}).json["config"] == {"i": 0}


def test_rollback_to_same_active_allowed_and_idempotent(api, uniq):
    n = uniq("cfg")
    create(api, n, {}, {"a": 1})
    create(api, n, {}, {"a": 2})
    r1 = api.post(f"/v1/configs/{n}:rollback", {"scope": {}, "to_version": 2})
    r2 = api.post(f"/v1/configs/{n}:rollback", {"scope": {}, "to_version": 2})
    assert r1.status == 200 and r2.status == 200
    assert r1.raw == r2.raw
    assert r1.json["version"] == 2


def test_rollback_forward_conflict(api, uniq):
    n = uniq("cfg")
    for i in range(3):
        create(api, n, {}, {"i": i})
    api.post(f"/v1/configs/{n}:rollback", {"scope": {}, "to_version": 1})
    r = api.post(f"/v1/configs/{n}:rollback", {"scope": {}, "to_version": 3})
    assert_error(r, 409, "conflict")
    assert api.post(f"/v1/configs/{n}:active", {"scope": {}}).json["version"] == 1


def test_rollback_missing_pair(api, uniq):
    r = api.post(f"/v1/configs/{uniq('none')}:rollback", {"scope": {}, "to_version": 1})
    assert_error(r, 404, "not_found")


# ---------------------------------------------------------------- resolve


def test_resolve_spec_example(api, uniq):
    base, app = uniq("base"), uniq("billing")
    create(api, base, {"env": "prod"}, {"db": {"host": "prod.db", "pool": 4}})
    create(
        api,
        app,
        {"env": "prod", "app": "billing"},
        {"db": {"pool": 8}, "feature_flags": ["a", "b"]},
        includes=[{"name": base, "scope": {"env": "prod"}}],
    )
    r = resolve(api, app, {"env": "prod", "app": "billing"})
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


def test_resolve_no_includes(api, uniq):
    n = uniq("cfg")
    create(api, n, {}, {"a": {"b": 1}})
    r = resolve(api, n, {})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"a": {"b": 1}}
    assert r.json["resolution_graph"] == [{"name": n, "scope": {}, "version_used": 1}]


def test_resolve_merge_semantics(api, uniq):
    p, c = uniq("p"), uniq("c")
    create(
        api,
        p,
        {},
        {
            "arr": [1, 2, 3],
            "s": "parent",
            "n": None,
            "keep": True,
            "obj": {"x": 1, "y": {"z": 1, "w": 2}},
        },
    )
    create(
        api,
        c,
        {},
        {"arr": [9], "s": None, "n": 5, "obj": {"y": {"z": 7}, "q": "new"}},
        includes=[{"name": p, "scope": {}}],
    )
    r = resolve(api, c, {})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {
        "arr": [9],
        "s": None,
        "n": 5,
        "keep": True,
        "obj": {"x": 1, "y": {"z": 7, "w": 2}, "q": "new"},
    }


def test_resolve_includes_left_to_right(api, uniq):
    a, b, c = uniq("a"), uniq("b"), uniq("c")
    create(api, a, {}, {"k": "a", "only_a": 1, "o": {"a": 1}})
    create(api, b, {}, {"k": "b", "only_b": 1, "o": {"b": 1}})
    create(api, c, {}, {}, includes=[{"name": a, "scope": {}}, {"name": b, "scope": {}}])
    r = resolve(api, c, {})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"k": "b", "only_a": 1, "only_b": 1, "o": {"a": 1, "b": 1}}
    assert [g["name"] for g in r.json["resolution_graph"]] == [a, b, c]


def test_resolve_transitive_depth_first(api, uniq):
    g, p1, p2, c = uniq("g"), uniq("p1"), uniq("p2"), uniq("c")
    create(api, g, {"l": "g"}, {"v": "g", "g": 1})
    create(api, p1, {"l": "p1"}, {"v": "p1"}, includes=[{"name": g, "scope": {"l": "g"}}])
    create(api, p2, {"l": "p2"}, {"v": "p2", "p2": 1})
    create(
        api,
        c,
        {"l": "c"},
        {"c": 1},
        includes=[{"name": p1, "scope": {"l": "p1"}}, {"name": p2, "scope": {"l": "p2"}}],
    )
    r = resolve(api, c, {"l": "c"})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"v": "p2", "g": 1, "p2": 1, "c": 1}
    assert r.json["resolution_graph"] == [
        {"name": g, "scope": {"l": "g"}, "version_used": 1},
        {"name": p1, "scope": {"l": "p1"}, "version_used": 1},
        {"name": p2, "scope": {"l": "p2"}, "version_used": 1},
        {"name": c, "scope": {"l": "c"}, "version_used": 1},
    ]


def test_resolve_diamond_graph_unique(api, uniq):
    base, a, b, c = uniq("base"), uniq("a"), uniq("b"), uniq("c")
    create(api, base, {}, {"base": 1})
    create(api, a, {}, {"a": 1}, includes=[{"name": base, "scope": {}}])
    create(api, b, {}, {"b": 1}, includes=[{"name": base, "scope": {}}])
    create(api, c, {}, {"c": 1}, includes=[{"name": a, "scope": {}}, {"name": b, "scope": {}}])
    r = resolve(api, c, {})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"base": 1, "a": 1, "b": 1, "c": 1}
    names = [x["name"] for x in r.json["resolution_graph"]]
    assert len(names) == len(set(names)) == 4
    assert names[0] == base
    assert names[-1] == c
    assert names.index(a) < names.index(b)


def test_resolve_pinned_include_version(api, uniq):
    base, app = uniq("base"), uniq("app")
    create(api, base, {}, {"v": 1})
    create(api, base, {}, {"v": 2})
    create(api, app, {}, {}, includes=[{"name": base, "scope": {}, "version": 1}])
    r = resolve(api, app, {})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"v": 1}
    assert r.json["resolution_graph"][0] == {"name": base, "scope": {}, "version_used": 1}


def test_resolve_unpinned_include_uses_active_at_resolve_time(api, uniq):
    base, app = uniq("base"), uniq("app")
    create(api, base, {}, {"v": 1})
    create(api, app, {}, {}, includes=[{"name": base, "scope": {}, "version": None}])
    assert resolve(api, app, {}).json["resolved_config"] == {"v": 1}
    create(api, base, {}, {"v": 2})
    r = resolve(api, app, {})
    assert r.json["resolved_config"] == {"v": 2}
    assert r.json["resolution_graph"][0]["version_used"] == 2
    api.post(f"/v1/configs/{base}:rollback", {"scope": {}, "to_version": 1})
    r = resolve(api, app, {})
    assert r.json["resolved_config"] == {"v": 1}
    assert r.json["resolution_graph"][0]["version_used"] == 1


def test_resolve_specific_version(api, uniq):
    n = uniq("cfg")
    create(api, n, {}, {"v": 1})
    create(api, n, {}, {"v": 2})
    r = resolve(api, n, {}, version=1)
    assert r.status == 200, r
    assert r.json["version_used"] == 1
    assert r.json["resolved_config"] == {"v": 1}
    r = resolve(api, n, {})
    assert r.json["version_used"] == 2


def test_resolve_after_activate_uses_active(api, uniq):
    n = uniq("cfg")
    create(api, n, {}, {"v": 1})
    create(api, n, {}, {"v": 2})
    api.post(f"/v1/configs/{n}/1:activate", {"scope": {}})
    r = resolve(api, n, {})
    assert r.json["version_used"] == 1
    assert r.json["resolved_config"] == {"v": 1}


def test_resolve_is_idempotent(api, uniq):
    a, b = uniq("a"), uniq("b")
    create(api, a, {"e": "x"}, {"z": {"b": 1, "a": 2}})
    create(api, b, {"e": "x"}, {"y": 1}, includes=[{"name": a, "scope": {"e": "x"}}])
    r1 = resolve(api, b, {"e": "x"})
    r2 = resolve(api, b, {"e": "x"})
    assert r1.status == 200
    assert r1.raw == r2.raw


def test_resolve_missing_config(api, uniq):
    assert_error(resolve(api, uniq("none"), {}), 404, "not_found")
    n = uniq("cfg")
    create(api, n, {}, {})
    assert_error(resolve(api, n, {}, version=7), 404, "not_found")


def test_resolve_missing_include(api, uniq):
    n = uniq("cfg")
    r = api.post(
        f"/v1/configs/{n}",
        {"scope": {}, "config": {}, "includes": [{"name": uniq("missing"), "scope": {}}]},
    )
    if r.status != 201:
        # creation-time validation of references is also acceptable
        assert r.status in (404, 422), r
        assert_error(r, r.status)
        return
    assert_error(resolve(api, n, {}), 404, "not_found")


def test_resolve_cycle_detected(api, uniq):
    a, b = uniq("a"), uniq("b")
    create(api, a, {}, {"a": 1})
    create(api, b, {}, {"b": 1}, includes=[{"name": a, "scope": {}}])
    create(api, a, {}, {"a": 2}, includes=[{"name": b, "scope": {}}])
    r = resolve(api, a, {})
    assert_error(r, 409, "cycle_detected")
    # pinned older version of a has no cycle
    r = resolve(api, b, {}, version=1)
    assert r.status == 409  # b -> a(active v2) -> b : still a cycle
    r = resolve(api, a, {}, version=1)
    assert r.status == 200
    assert r.json["resolved_config"] == {"a": 1}


def test_resolve_self_cycle(api, uniq):
    a = uniq("a")
    create(api, a, {}, {"a": 1})
    create(api, a, {}, {"a": 2}, includes=[{"name": a, "scope": {}}])
    assert_error(resolve(api, a, {}), 409, "cycle_detected")


def test_resolve_include_older_version_of_self_is_not_cycle(api, uniq):
    a = uniq("a")
    create(api, a, {}, {"a": 1, "k": "old"})
    create(api, a, {}, {"k": "new"}, includes=[{"name": a, "scope": {}, "version": 1}])
    r = resolve(api, a, {})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"a": 1, "k": "new"}
    assert r.json["resolution_graph"] == [
        {"name": a, "scope": {}, "version_used": 1},
        {"name": a, "scope": {}, "version_used": 2},
    ]


def test_resolve_type_conflict(api, uniq):
    p, c = uniq("p"), uniq("c")
    create(api, p, {}, {"db": {"host": "x"}})
    create(api, c, {}, {"db": 5}, includes=[{"name": p, "scope": {}}])
    err = assert_error(resolve(api, c, {}), 422, "unprocessable")
    assert err["details"].get("path") == "/db"


def test_resolve_type_conflict_nested_array_vs_object(api, uniq):
    p, c = uniq("p"), uniq("c")
    create(api, p, {}, {"a": {"b": [1, 2]}})
    create(api, c, {}, {"a": {"b": {"x": 1}}}, includes=[{"name": p, "scope": {}}])
    err = assert_error(resolve(api, c, {}), 422, "unprocessable")
    assert err["details"].get("path") == "/a/b"


def test_resolve_max_depth(api, uniq):
    names = [uniq(f"n{i}") for i in range(70)]
    create(api, names[0], {}, {"d": 0})
    for i in range(1, 70):
        create(api, names[i], {}, {"d": i}, includes=[{"name": names[i - 1], "scope": {}}])
    # a short chain resolves fine
    r = resolve(api, names[10], {})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"d": 10}
    assert len(r.json["resolution_graph"]) == 11
    err = assert_error(resolve(api, names[69], {}), 422, "unprocessable")
    assert err["details"].get("reason") == "max_depth"


# ---------------------------------------------------------------- inherits_active


def test_inherits_active_fills_omitted_includes(api, uniq):
    base, n = uniq("base"), uniq("cfg")
    create(api, base, {}, {"b": 1})
    incs = [{"name": base, "scope": {}}]
    create(api, n, {}, {"x": 1}, includes=incs)
    r = api.post(f"/v1/configs/{n}", {"scope": {}, "config": {"x": 2}, "inherits_active": True})
    assert r.status == 201, r
    assert r.json["version"] == 2
    raw = api.post(f"/v1/configs/{n}/2", {"scope": {}}).json
    assert raw["config"] == {"x": 2}
    assert raw["includes"] == incs
    assert resolve(api, n, {}).json["resolved_config"] == {"b": 1, "x": 2}


def test_inherits_active_fills_omitted_config(api, uniq):
    base, n = uniq("base"), uniq("cfg")
    create(api, base, {}, {"b": 1})
    create(api, n, {}, {"x": 1})
    r = api.post(
        f"/v1/configs/{n}",
        {"scope": {}, "includes": [{"name": base, "scope": {}}], "inherits_active": True},
    )
    assert r.status == 201, r
    raw = api.post(f"/v1/configs/{n}/2", {"scope": {}}).json
    assert raw["config"] == {"x": 1}
    assert resolve(api, n, {}).json["resolved_config"] == {"b": 1, "x": 1}


def test_without_inherits_active_includes_not_inherited(api, uniq):
    base, n = uniq("base"), uniq("cfg")
    create(api, base, {}, {"b": 1})
    create(api, n, {}, {"x": 1}, includes=[{"name": base, "scope": {}}])
    create(api, n, {}, {"x": 2})
    assert resolve(api, n, {}).json["resolved_config"] == {"x": 2}


# ---------------------------------------------------------------- canonical JSON


def _assert_sorted_keys(raw):
    def hook(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), keys
        return dict(pairs)

    json.loads(raw.decode("utf-8"), object_pairs_hook=hook)


def test_canonical_json_sorted_keys(api, uniq):
    n = uniq("cfg")
    r = api.post(
        f"/v1/configs/{n}",
        raw=b'{"scope":{"z":"1","a":"2"},"config":{"zeta":{"y":1,"b":2},"alpha":[{"q":1,"c":2}],"n":1.0}}',
    )
    assert r.status == 201
    _assert_sorted_keys(r.raw)
    for resp in (
        api.post(f"/v1/configs/{n}:active", {"scope": {"z": "1", "a": "2"}}),
        api.post(f"/v1/configs/{n}/1", {"scope": {"z": "1", "a": "2"}}),
        api.post(f"/v1/configs/{n}:versions", {"scope": {"z": "1", "a": "2"}}),
        resolve(api, n, {"z": "1", "a": "2"}),
    ):
        assert resp.status == 200, resp
        _assert_sorted_keys(resp.raw)
        assert resp.raw.endswith(b"\n") and not resp.raw.endswith(b"\n\n")
        assert resp.headers.get("Content-Type", "").lower().startswith("application/json")
    raw = api.post(f"/v1/configs/{n}/1", {"scope": {"z": "1", "a": "2"}}).raw
    assert b"1.0" not in raw


def test_error_response_shape_and_canonical(api, uniq):
    r = api.post(f"/v1/configs/{uniq('none')}:active", {"scope": {}})
    assert_error(r, 404, "not_found")
    _assert_sorted_keys(r.raw)
    assert r.raw.endswith(b"\n")
    assert r.headers.get("Content-Type", "").lower().startswith("application/json")
