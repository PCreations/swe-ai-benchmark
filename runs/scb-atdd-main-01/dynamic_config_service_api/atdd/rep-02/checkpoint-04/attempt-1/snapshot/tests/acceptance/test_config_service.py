import json

import pytest

PROD = {"env": "prod"}
APP = {"env": "prod", "app": "billing"}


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


# ---------------------------------------------------------------- health / format


def test_healthz(c):
    r = c.get("/healthz")
    assert r.status == 200
    assert r.json == {"ok": True}
    assert "application/json" in (r.header("Content-Type") or "")


def test_response_body_ends_with_single_newline(c):
    r = c.get("/healthz")
    assert r.raw.endswith(b"\n")
    assert not r.raw.endswith(b"\n\n")


def test_canonical_json_sorted_keys(c, uniq):
    name = uniq()
    cfg = {"zeta": 1, "alpha": {"y": True, "b": None, "m": [3, {"q": 1, "a": 2}]}, "mid": "x"}
    assert c.create(name, {"z": "1", "a": "2"}, cfg).status == 201
    r = c.get_version(name, 1, {"z": "1", "a": "2"})
    assert r.status == 200
    assert r.raw.endswith(b"\n") and not r.raw.endswith(b"\n\n")

    def check(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), keys
        return dict(pairs)

    parsed = json.loads(r.raw.decode("utf-8"), object_pairs_hook=check)
    assert parsed["config"] == cfg
    for line in r.raw.decode("utf-8").split("\n"):
        assert line == line.rstrip(" \t")


def test_integers_rendered_without_decimal(c, uniq):
    name = uniq()
    assert c.create(name, {}, {"n": 5, "neg": -3, "f": 1.5}).status == 201
    r = c.get_version(name, 1, {})
    text = r.raw.decode("utf-8")
    assert "5.0" not in text
    assert r.json["config"] == {"n": 5, "neg": -3, "f": 1.5}
    assert isinstance(r.json["config"]["n"], int)


def test_error_shape_and_content_type(c, uniq):
    r = c.active(uniq(), PROD)
    err = assert_error(r, 404, "not_found")
    assert "application/json" in (r.header("Content-Type") or "")
    assert "details" not in err or isinstance(err["details"], dict)


# ---------------------------------------------------------------- create


def test_create_first_version(c, uniq):
    name = uniq()
    r = c.create_draft(name, APP, {"a": 1})
    assert r.status == 201, r
    assert r.json == {"name": name, "scope": APP, "version": 1, "status": "draft", "active": False}


def test_create_increments_versions(c, uniq):
    name = uniq()
    assert c.create(name, PROD, {"a": 1}).json["version"] == 1
    r = c.create(name, PROD, {"a": 2})
    assert r.status == 201
    assert r.json["version"] == 2
    assert r.json["active"] is False
    assert r.json["status"] == "draft"
    r = c.create(name, PROD, {"a": 3})
    assert r.json["version"] == 3


def test_versions_are_per_name_and_scope(c, uniq):
    name = uniq()
    other = uniq("other")
    assert c.create(name, PROD, {"a": 1}).json["version"] == 1
    assert c.create(name, PROD, {"a": 2}).json["version"] == 2
    # different scope -> independent sequence
    assert c.create(name, APP, {"a": 1}).json["version"] == 1
    assert c.create(name, {}, {"a": 1}).json["version"] == 1
    assert c.create(name, {"env": "Prod"}, {"a": 1}).json["version"] == 1
    # different name -> independent sequence
    assert c.create(other, PROD, {"a": 1}).json["version"] == 1


def test_scope_key_order_does_not_matter(c, uniq):
    name = uniq()
    assert c.post("/v1/configs/%s" % name, raw=b'{"scope":{"a":"1","b":"2"},"config":{"x":1}}').status == 201
    r = c.post("/v1/configs/%s" % name, raw=b'{"scope":{"b":"2","a":"1"},"config":{"x":2}}')
    assert r.status == 201
    assert r.json["version"] == 2


def test_names_are_case_sensitive(c, uniq):
    name = uniq("abc")
    assert c.create(name, PROD, {"a": 1}).json["version"] == 1
    assert c.create(name.upper(), PROD, {"a": 1}).json["version"] == 1


def test_create_identical_body_never_activates(c, uniq):
    # Checkpoint 3: creation always yields an inactive draft (creation is non-idempotent).
    name = uniq()
    body = json.dumps({"scope": PROD, "config": {"a": 1, "b": [1, 2]}}).encode()
    r1 = c.post("/v1/configs/%s" % name, raw=body)
    assert r1.status == 201
    assert r1.json["active"] is False and r1.json["status"] == "draft"
    r2 = c.post("/v1/configs/%s" % name, raw=body)
    assert r2.status in (200, 201), r2
    assert r2.json["active"] is False
    v = c.versions(name, PROD)
    assert all(item["active"] is False for item in v.json["versions"])
    assert_error(c.active(name, PROD), 404, "not_found")


def test_create_with_includes_stored_raw(c, uniq):
    name = uniq()
    base = uniq("base")
    inc = [{"name": base, "scope": PROD, "version": 1}]
    assert c.create(base, PROD, {"x": 1}).status == 201
    assert c.create(name, APP, {"y": 2}, includes=inc).status == 201
    r = c.get_version(name, 1, APP)
    assert r.status == 200
    assert r.json["config"] == {"y": 2}
    assert len(r.json["includes"]) == 1
    got = r.json["includes"][0]
    assert got["name"] == base
    assert got["scope"] == PROD
    assert got["version"] == 1


@pytest.mark.parametrize(
    "body",
    [
        {"scope": PROD, "config": [1, 2]},
        {"scope": PROD, "config": "str"},
        {"scope": PROD, "config": 5},
        {"scope": {"env": 1}, "config": {}},
        {"scope": {"env": {"x": "y"}}, "config": {}},
        {"scope": "prod", "config": {}},
        {"scope": PROD, "config": {}, "includes": "nope"},
        {"scope": PROD, "config": {}, "includes": [{"scope": PROD}]},
        {"scope": PROD, "config": {}, "includes": [{"name": "", "scope": PROD}]},
        {"scope": PROD, "config": {}, "includes": [{"name": "x", "scope": {"a": 1}}]},
        {"scope": PROD, "config": {}, "includes": [{"name": "x", "scope": PROD, "version": "1"}]},
        {"scope": PROD, "config": {}, "includes": [5]},
    ],
)
def test_create_validation_errors(c, uniq, body):
    name = uniq()
    r = c.post("/v1/configs/%s" % name, body)
    assert r.status in (400, 422), r
    assert_error(r, r.status, ("invalid_input", "unprocessable"))
    # nothing was created
    a = c.active(name, PROD)
    assert a.status == 404


def test_create_malformed_json(c, uniq):
    r = c.post("/v1/configs/%s" % uniq(), raw=b'{"scope": {"env": "prod"}, "config": ')
    assert_error(r, 400, "invalid_input")


def test_create_body_not_object(c, uniq):
    r = c.post("/v1/configs/%s" % uniq(), raw=b"[1,2,3]")
    assert r.status in (400, 422)
    assert_error(r, r.status, ("invalid_input", "unprocessable"))


def test_body_too_large(c, uniq):
    big = "x" * (1024 * 1024 + 100)
    raw = json.dumps({"scope": PROD, "config": {"big": big}}).encode()
    r = c.post("/v1/configs/%s" % uniq(), raw=raw, timeout=30)
    assert_error(r, 413, "too_large")


def test_inherits_active_fills_omitted_includes(c, uniq):
    name = uniq()
    base = uniq("base")
    assert c.create(base, PROD, {"x": 1}).status == 201
    inc = [{"name": base, "scope": PROD, "version": 1}]
    assert c.create(name, APP, {"a": 1}, includes=inc).status == 201
    r = c.post("/v1/configs/%s" % name, {"scope": APP, "config": {"a": 2}, "inherits_active": True})
    assert r.status == 201
    assert r.json["version"] == 2
    v2 = c.get_version(name, 2, APP).json
    assert v2["config"] == {"a": 2}
    assert len(v2["includes"]) == 1
    assert v2["includes"][0]["name"] == base
    assert v2["includes"][0]["version"] == 1
    assert c.publish(name, 2, APP).status == 200
    res = c.resolve(name, APP)
    assert res.json["resolved_config"] == {"x": 1, "a": 2}


def test_inherits_active_fills_omitted_config(c, uniq):
    name = uniq()
    base = uniq("base")
    assert c.create(base, PROD, {"x": 1}).status == 201
    assert c.create(name, APP, {"a": 1}).status == 201
    inc = [{"name": base, "scope": PROD, "version": 1}]
    r = c.post("/v1/configs/%s" % name, {"scope": APP, "includes": inc, "inherits_active": True})
    assert r.status == 201
    v2 = c.get_version(name, 2, APP).json
    assert v2["config"] == {"a": 1}
    assert v2["includes"][0]["name"] == base


def test_without_inherits_active_includes_not_inherited(c, uniq):
    name = uniq()
    base = uniq("base")
    assert c.create(base, PROD, {"x": 1}).status == 201
    inc = [{"name": base, "scope": PROD, "version": 1}]
    assert c.create(name, APP, {"a": 1}, includes=inc).status == 201
    assert c.create(name, APP, {"a": 2}).status == 201
    v2 = c.get_version(name, 2, APP).json
    assert not v2.get("includes")
    assert c.resolve(name, APP).json["resolved_config"] == {"a": 2}


# ---------------------------------------------------------------- list / get


def test_list_versions(c, uniq):
    name = uniq()
    for i in range(3):
        c.create(name, APP, {"i": i})
    r = c.versions(name, APP)
    assert r.status == 200
    assert r.json["name"] == name and r.json["scope"] == APP
    assert [{"version": v["version"], "active": v["active"]} for v in r.json["versions"]] == [
        {"version": 1, "active": False},
        {"version": 2, "active": False},
        {"version": 3, "active": True},
    ]


def test_list_versions_sorted_with_drafts(c, uniq):
    name = uniq()
    for i in range(4):
        c.create_draft(name, PROD, {"i": i})
    assert c.activate(name, 2, PROD).status == 200
    r = c.versions(name, PROD)
    assert [v["version"] for v in r.json["versions"]] == [1, 2, 3, 4]
    assert [v["active"] for v in r.json["versions"]] == [False, True, False, False]


def test_list_versions_missing_pair(c, uniq):
    name = uniq()
    c.create(name, PROD, {"a": 1})
    r = c.versions(name, APP)
    assert_error(r, 404, "not_found")


def test_get_specific_version(c, uniq):
    name = uniq()
    c.create(name, APP, {"v": 1, "nested": {"k": [1, 2]}})
    c.create(name, APP, {"v": 2})
    r = c.get_version(name, 1, APP)
    assert r.status == 200
    j = r.json
    assert j["name"] == name
    assert j["scope"] == APP
    assert j["version"] == 1
    assert j["active"] is False
    assert j["config"] == {"v": 1, "nested": {"k": [1, 2]}}
    r = c.get_version(name, 2, APP)
    assert r.json["active"] is True
    assert r.json["config"] == {"v": 2}


def test_get_version_missing(c, uniq):
    name = uniq()
    c.create(name, PROD, {"a": 1})
    assert_error(c.get_version(name, 2, PROD), 404, "not_found")
    assert_error(c.get_version(name, 1, APP), 404, "not_found")
    assert_error(c.get_version(uniq("nope"), 1, PROD), 404, "not_found")


def test_get_active(c, uniq):
    name = uniq()
    c.create(name, APP, {"v": 1})
    c.create(name, APP, {"v": 2})
    r = c.active(name, APP)
    assert r.status == 200
    j = r.json
    assert j["name"] == name and j["scope"] == APP
    assert j["version"] == 2 and j["active"] is True
    assert j["config"] == {"v": 2}
    assert "includes" in j


def test_get_active_missing(c, uniq):
    assert_error(c.active(uniq(), PROD), 404, "not_found")


def test_scope_exact_match_no_partial(c, uniq):
    name = uniq()
    c.create(name, APP, {"a": 1})
    assert_error(c.active(name, PROD), 404, "not_found")
    assert_error(c.active(name, {"env": "prod", "app": "billing", "x": "y"}), 404, "not_found")
    assert_error(c.active(name, {"env": "PROD", "app": "billing"}), 404, "not_found")
    assert c.active(name, {"app": "billing", "env": "prod"}).status == 200


# ---------------------------------------------------------------- activate / rollback


def test_activate_version(c, uniq):
    name = uniq()
    c.create_draft(name, APP, {"v": 1})
    c.create_draft(name, APP, {"v": 2})
    c.create_draft(name, APP, {"v": 3})
    r = c.activate(name, 2, APP)
    assert r.status == 200, r
    assert r.json["activated_version"] == 2
    assert r.json["previous_active"] is None
    assert isinstance(r.json["proposal_id"], int)
    a = c.active(name, APP).json
    assert a["version"] == 2 and a["config"] == {"v": 2}
    # contents unchanged
    assert c.get_version(name, 2, APP).json["config"] == {"v": 2}
    assert c.get_version(name, 3, APP).json["active"] is False
    # activate forward again is allowed
    r = c.activate(name, 3, APP)
    assert r.status == 200, r
    assert r.json["activated_version"] == 3
    assert r.json["previous_active"] == 2
    assert c.active(name, APP).json["version"] == 3


def test_activate_idempotent(c, uniq):
    name = uniq()
    c.create_draft(name, PROD, {"v": 1})
    c.create_draft(name, PROD, {"v": 2})
    pid, _ = c.approved_proposal(name, 1, PROD)
    body = {"scope": PROD, "proposal_id": pid}
    r1 = c.post("/v1/configs/%s/1:activate" % name, body)
    r2 = c.post("/v1/configs/%s/1:activate" % name, body)
    assert r1.status == r2.status == 200, (r1, r2)
    assert r1.raw == r2.raw
    assert [{"version": v["version"], "active": v["active"]}
            for v in c.versions(name, PROD).json["versions"]] == [
        {"version": 1, "active": True},
        {"version": 2, "active": False},
    ]


def test_activate_missing(c, uniq):
    name = uniq()
    c.create(name, PROD, {"v": 1})
    r = c.post("/v1/configs/%s/5:activate" % name, {"scope": PROD, "proposal_id": 999999})
    assert r.status in (404, 409)
    assert_error(r, r.status, ("not_found", "conflict", "approval_required"))
    assert c.active(name, PROD).json["version"] == 1
    r = c.post("/v1/configs/%s/1:activate" % uniq("nope"), {"scope": PROD, "proposal_id": 999999})
    assert r.status in (404, 409)
    assert_error(r, r.status, ("not_found", "approval_required"))


def test_new_version_after_activate_is_draft(c, uniq):
    name = uniq()
    c.create(name, PROD, {"v": 1})
    r = c.create(name, PROD, {"v": 2})
    assert c.active(name, PROD).json["version"] == 2
    r = c.create_draft(name, PROD, {"v": 3})
    assert r.json["version"] == 3 and r.json["active"] is False
    assert c.active(name, PROD).json["version"] == 2


def test_rollback_without_proposal_requires_approval(c, uniq):
    name = uniq()
    c.create(name, APP, {"v": 1})
    c.create(name, APP, {"v": 2})
    c.create(name, APP, {"v": 3})
    assert_error(c.rollback(name, APP, 1), 409, "approval_required")
    assert c.active(name, APP).json["version"] == 3


def test_rollback_invalid_to_version(c, uniq):
    name = uniq()
    c.create(name, PROD, {"v": 1})
    r = c.post("/v1/configs/%s:rollback" % name, {"scope": PROD, "to_version": "one"})
    assert r.status in (400, 409, 422)
    assert_error(r, r.status, ("invalid_input", "unprocessable", "approval_required"))


# ---------------------------------------------------------------- resolve


def test_resolve_spec_example(c, uniq):
    base = uniq("base")
    app = uniq("billing")
    assert c.create(base, PROD, {"db": {"host": "prod.db", "pool": 4}}).status == 201
    r = c.create(
        app, APP, {"db": {"pool": 8}, "feature_flags": ["a", "b"]},
        includes=[{"name": base, "scope": PROD}],
    )
    assert r.status == 201
    r = c.resolve(app, APP)
    assert r.status == 200, r
    assert r.json["name"] == app
    assert r.json["scope"] == APP
    assert r.json["version_used"] == 1
    assert r.json["resolved_config"] == {
        "db": {"host": "prod.db", "pool": 8},
        "feature_flags": ["a", "b"],
    }
    assert r.json["resolution_graph"] == [
        {"name": base, "scope": PROD, "version_used": 1},
        {"name": app, "scope": APP, "version_used": 1},
    ]


def test_resolve_no_includes(c, uniq):
    name = uniq()
    c.create(name, PROD, {"a": {"b": 1}})
    r = c.resolve(name, PROD)
    assert r.status == 200
    assert r.json["resolved_config"] == {"a": {"b": 1}}
    assert r.json["resolution_graph"] == [{"name": name, "scope": PROD, "version_used": 1}]


def test_resolve_null_version_include(c, uniq):
    base = uniq("base")
    app = uniq("app")
    c.create(base, PROD, {"x": 1})
    c.create(app, APP, {}, includes=[{"name": base, "scope": PROD, "version": None}])
    r = c.resolve(app, APP)
    assert r.json["resolved_config"] == {"x": 1}


def test_resolve_uses_current_active_of_include(c, uniq):
    base = uniq("base")
    app = uniq("app")
    c.create(base, PROD, {"x": 1})
    c.create(app, APP, {"y": 1}, includes=[{"name": base, "scope": PROD}])
    c.create(base, PROD, {"x": 2})
    r = c.resolve(app, APP)
    assert r.json["resolved_config"] == {"x": 2, "y": 1}
    assert r.json["resolution_graph"][0]["version_used"] == 2
    # a new draft of the include does not change what is resolved
    c.create_draft(base, PROD, {"x": 3})
    r = c.resolve(app, APP)
    assert r.json["resolved_config"] == {"x": 2, "y": 1}
    assert r.json["resolution_graph"][0]["version_used"] == 2


def test_resolve_pinned_include_version(c, uniq):
    base = uniq("base")
    app = uniq("app")
    c.create(base, PROD, {"x": 1})
    c.create(base, PROD, {"x": 2})
    c.create(app, APP, {}, includes=[{"name": base, "scope": PROD, "version": 1}])
    r = c.resolve(app, APP)
    assert r.json["resolved_config"] == {"x": 1}
    assert r.json["resolution_graph"] == [
        {"name": base, "scope": PROD, "version_used": 1},
        {"name": app, "scope": APP, "version_used": 1},
    ]


def test_resolve_explicit_version(c, uniq):
    name = uniq()
    c.create(name, PROD, {"v": 1})
    c.create(name, PROD, {"v": 2})
    r = c.resolve(name, PROD, version=1)
    assert r.status == 200
    assert r.json["version_used"] == 1
    assert r.json["resolved_config"] == {"v": 1}
    r = c.resolve(name, PROD)
    assert r.json["version_used"] == 2
    assert r.json["resolved_config"] == {"v": 2}


def test_resolve_follows_active_not_latest_draft(c, uniq):
    name = uniq()
    c.create(name, PROD, {"v": 1})
    c.create_draft(name, PROD, {"v": 2})
    r = c.resolve(name, PROD)
    assert r.json["version_used"] == 1
    assert r.json["resolved_config"] == {"v": 1}
    r = c.resolve(name, PROD, version=2)
    assert r.status == 200, r
    assert r.json["version_used"] == 2
    assert r.json["resolved_config"] == {"v": 2}


def test_resolve_order_left_to_right_and_depth_first(c, uniq):
    d = uniq("d")
    b = uniq("b")
    cc = uniq("c")
    a = uniq("a")
    c.create(d, {"l": "d"}, {"k": "d", "only_d": 1, "obj": {"d": 1}})
    c.create(b, {"l": "b"}, {"k": "b", "obj": {"b": 1}}, includes=[{"name": d, "scope": {"l": "d"}}])
    c.create(cc, {"l": "c"}, {"k": "c", "obj": {"c": 1}, "only_c": True})
    c.create(
        a, {"l": "a"}, {"obj": {"a": 1}},
        includes=[{"name": b, "scope": {"l": "b"}}, {"name": cc, "scope": {"l": "c"}}],
    )
    r = c.resolve(a, {"l": "a"})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {
        "k": "c",
        "only_d": 1,
        "only_c": True,
        "obj": {"a": 1, "b": 1, "c": 1, "d": 1},
    }
    assert r.json["resolution_graph"] == [
        {"name": d, "scope": {"l": "d"}, "version_used": 1},
        {"name": b, "scope": {"l": "b"}, "version_used": 1},
        {"name": cc, "scope": {"l": "c"}, "version_used": 1},
        {"name": a, "scope": {"l": "a"}, "version_used": 1},
    ]


def test_resolve_include_order_reversed_changes_winner(c, uniq):
    x = uniq("x")
    y = uniq("y")
    a = uniq("a")
    c.create(x, {}, {"k": "x"})
    c.create(y, {}, {"k": "y"})
    c.create(a, {}, {}, includes=[{"name": y, "scope": {}}, {"name": x, "scope": {}}])
    r = c.resolve(a, {})
    assert r.json["resolved_config"] == {"k": "x"}
    assert [g["name"] for g in r.json["resolution_graph"]] == [y, x, a]


def test_merge_arrays_replace_and_scalars(c, uniq):
    base = uniq("base")
    app = uniq("app")
    c.create(base, {}, {"arr": [1, 2, 3], "s": "a", "n": 1, "b": True, "z": None, "keep": [9]})
    c.create(app, {}, {"arr": [4], "s": None, "n": 2.5, "b": False, "z": "now"},
             includes=[{"name": base, "scope": {}}])
    r = c.resolve(app, {})
    assert r.json["resolved_config"] == {
        "arr": [4], "s": None, "n": 2.5, "b": False, "z": "now", "keep": [9],
    }


# Since checkpoint 3 a version whose resolution fails can never be merged, so the
# failing-resolution scenarios below resolve the stored draft explicitly by version.


def test_merge_array_and_scalar_replace(c, uniq):
    base = uniq("base")
    app = uniq("app")
    c.create(base, {}, {"a": [1, 2], "b": "str"})
    c.create_draft(app, {}, {"a": "now-scalar", "b": [1]}, includes=[{"name": base, "scope": {}}])
    r = c.resolve(app, {}, version=1)
    # Only object vs non-object is a conflict? Either replace (200) or 422.
    if r.status == 200:
        assert r.json["resolved_config"] == {"a": "now-scalar", "b": [1]}
    else:
        assert_error(r, 422, "unprocessable")


def test_merge_type_conflict_object_vs_scalar(c, uniq):
    base = uniq("base")
    app = uniq("app")
    c.create(base, {}, {"db": {"host": "h"}})
    c.create_draft(app, {}, {"db": 5}, includes=[{"name": base, "scope": {}}])
    r = c.resolve(app, {}, version=1)
    err = assert_error(r, 422, "unprocessable")
    assert err["details"]["path"] == "/db"


def test_merge_type_conflict_nested_path(c, uniq):
    base = uniq("base")
    app = uniq("app")
    c.create(base, {}, {"a": {"b": {"c": [1]}}})
    c.create_draft(app, {}, {"a": {"b": {"c": {"d": 1}}}}, includes=[{"name": base, "scope": {}}])
    r = c.resolve(app, {}, version=1)
    err = assert_error(r, 422, "unprocessable")
    assert err["details"]["path"] == "/a/b/c"


def test_merge_type_conflict_between_includes(c, uniq):
    x = uniq("x")
    y = uniq("y")
    a = uniq("a")
    c.create(x, {}, {"k": {"o": 1}})
    c.create(y, {}, {"k": [1]})
    c.create_draft(a, {}, {}, includes=[{"name": x, "scope": {}}, {"name": y, "scope": {}}])
    err = assert_error(c.resolve(a, {}, version=1), 422, "unprocessable")
    assert err["details"]["path"] == "/k"


def test_resolve_idempotent(c, uniq):
    base = uniq("base")
    app = uniq("app")
    c.create(base, PROD, {"z": 1, "a": {"y": 2, "b": 3}})
    c.create(app, APP, {"m": [1]}, includes=[{"name": base, "scope": PROD}])
    r1 = c.resolve(app, APP)
    r2 = c.resolve(app, APP)
    assert r1.status == r2.status == 200
    assert r1.raw == r2.raw


def test_resolve_does_not_mutate_versions(c, uniq):
    base = uniq("base")
    app = uniq("app")
    c.create(base, {}, {"a": {"x": 1}})
    c.create(app, {}, {"a": {"y": 2}}, includes=[{"name": base, "scope": {}}])
    c.resolve(app, {})
    assert c.get_version(base, 1, {}).json["config"] == {"a": {"x": 1}}
    assert c.get_version(app, 1, {}).json["config"] == {"a": {"y": 2}}
    vs = c.versions(app, {}).json["versions"]
    assert [{"version": v["version"], "active": v["active"]} for v in vs] == [
        {"version": 1, "active": True}]


def test_resolve_missing_config(c, uniq):
    assert_error(c.resolve(uniq(), PROD), 404, "not_found")


def test_resolve_missing_version(c, uniq):
    name = uniq()
    c.create(name, PROD, {"a": 1})
    assert_error(c.resolve(name, PROD, version=9), 404, "not_found")


def test_resolve_missing_include_target(c, uniq):
    app = uniq("app")
    ghost = uniq("ghost")
    r = c.create_draft(app, {}, {}, includes=[{"name": ghost, "scope": {}}])
    if r.status == 201:
        assert_error(c.resolve(app, {}, version=1), 404, "not_found")
    else:
        assert r.status in (400, 404, 422)


def test_resolve_missing_pinned_include_version(c, uniq):
    base = uniq("base")
    app = uniq("app")
    c.create(base, {}, {"a": 1})
    r = c.create_draft(app, {}, {}, includes=[{"name": base, "scope": {}, "version": 42}])
    if r.status == 201:
        assert_error(c.resolve(app, {}, version=1), 404, "not_found")
    else:
        assert r.status in (400, 404, 422)


def test_cycle_self_include(c, uniq):
    name = uniq()
    c.create(name, PROD, {"a": 1})
    r = c.create_draft(name, PROD, {"a": 2}, includes=[{"name": name, "scope": PROD, "version": 2}])
    assert r.status == 201
    assert_error(c.resolve(name, PROD, version=2), 409, "cycle_detected")
    # the active version is unaffected
    assert c.resolve(name, PROD).json["resolved_config"] == {"a": 1}


def test_cycle_two_configs(c, uniq):
    a = uniq("a")
    b = uniq("b")
    assert c.create(b, {}, {"b": 1}).status == 201
    assert c.create(a, {}, {"a": 1}, includes=[{"name": b, "scope": {}, "version": 2}]).status == 201
    assert c.create_draft(b, {}, {"b": 2}, includes=[{"name": a, "scope": {}, "version": 1}]).status == 201
    assert_error(c.resolve(a, {}, version=1), 409, "cycle_detected")
    assert_error(c.resolve(b, {}, version=2), 409, "cycle_detected")
    r = c.resolve(b, {})
    assert r.status == 200
    assert r.json["resolved_config"] == {"b": 1}


def test_cycle_three_configs(c, uniq):
    a, b, d = uniq("a"), uniq("b"), uniq("d")
    c.create(d, {}, {})
    c.create_draft(d, {}, {}, includes=[{"name": a, "scope": {}, "version": 1}])
    c.create_draft(b, {}, {}, includes=[{"name": d, "scope": {}, "version": 2}])
    c.create_draft(a, {}, {}, includes=[{"name": b, "scope": {}, "version": 1}])
    assert_error(c.resolve(a, {}, version=1), 409, "cycle_detected")


def test_same_name_different_version_not_a_cycle(c, uniq):
    name = uniq()
    c.create(name, {}, {"x": 1, "y": 1})
    r = c.create(name, {}, {"y": 2}, includes=[{"name": name, "scope": {}, "version": 1}])
    assert r.status == 201
    r = c.resolve(name, {})
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"x": 1, "y": 2}
    assert r.json["resolution_graph"] == [
        {"name": name, "scope": {}, "version_used": 1},
        {"name": name, "scope": {}, "version_used": 2},
    ]


def test_same_name_different_scope_not_a_cycle(c, uniq):
    name = uniq()
    c.create(name, PROD, {"x": 1})
    c.create(name, APP, {"y": 1}, includes=[{"name": name, "scope": PROD}])
    r = c.resolve(name, APP)
    assert r.status == 200
    assert r.json["resolved_config"] == {"x": 1, "y": 1}


def test_max_include_depth_exceeded(c, uniq):
    n = 70
    names = [uniq("n%d" % i) for i in range(n)]
    assert c.create_draft(names[0], {}, {"leaf": 0}).status == 201
    for i in range(1, n):
        r = c.create_draft(names[i], {}, {"lvl": i},
                           includes=[{"name": names[i - 1], "scope": {}, "version": 1}])
        assert r.status == 201
    r = c.resolve(names[-1], {}, version=1)
    err = assert_error(r, 422, "unprocessable")
    assert err["details"]["reason"] == "max_depth"


def test_moderate_include_chain_ok(c, uniq):
    n = 10
    names = [uniq("n%d" % i) for i in range(n)]
    c.create(names[0], {}, {"leaf": 0, "lvl": 0})
    for i in range(1, n):
        c.create(names[i], {}, {"lvl": i}, includes=[{"name": names[i - 1], "scope": {}}])
    r = c.resolve(names[-1], {})
    assert r.status == 200
    assert r.json["resolved_config"] == {"leaf": 0, "lvl": n - 1}
    assert [g["name"] for g in r.json["resolution_graph"]] == names


def test_unknown_route_404_json(c):
    r = c.post("/v1/nothing-here", {})
    assert r.status == 404
    assert_error(r, 404)
