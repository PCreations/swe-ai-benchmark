import json

import pytest

from conftest import assert_error, promote, propose, review


# ---------- helpers ----------

def create(client, name, scope, config, includes=None, **extra):
    body = {"scope": scope, "config": config}
    if includes is not None:
        body["includes"] = includes
    body.update(extra)
    return client.post("/v1/configs/%s" % name, body)


def drafted(client, name, scope, config, includes=None, **extra):
    r = create(client, name, scope, config, includes, **extra)
    assert r.status == 201, (r.status, r.raw)
    return r.json["version"]


def created(client, name, scope, config, includes=None, **extra):
    """Create a version and activate it through the proposal workflow."""
    v = drafted(client, name, scope, config, includes, **extra)
    promote(client, name, scope, v)
    return v


def resolve(client, name, scope, **extra):
    body = {"scope": scope}
    body.update(extra)
    return client.post("/v1/configs/%s:resolve" % name, body)


def ref(name, scope, version=None):
    d = {"name": name, "scope": scope}
    if version is not None:
        d["version"] = version
    return d


def graph(resp):
    return [(g["name"], g["scope"], g["version_used"]) for g in resp.json["resolution_graph"]]


# ---------- health / format ----------

def test_healthz(client):
    r = client.get("/healthz")
    assert r.status == 200
    assert r.json == {"ok": True}
    assert "application/json" in r.headers.get("content-type", "")


def _keys_sorted(raw):
    problems = []

    def hook(pairs):
        keys = [k for k, _ in pairs]
        if keys != sorted(keys):
            problems.append(keys)
        return dict(pairs)

    json.loads(raw.decode("utf-8"), object_pairs_hook=hook)
    return problems


def test_canonical_json_sorted_keys_and_trailing_newline(client, uid):
    scope = {"z": "1", "a": "2", "m": "3"}
    created(client, uid, scope, {"zeta": {"y": 1, "b": 2}, "alpha": [{"q": 1, "c": 2}], "n": 3})
    r = client.post("/v1/configs/%s:active" % uid, {"scope": scope})
    assert r.status == 200
    assert "application/json" in r.headers.get("content-type", "")
    assert r.raw.endswith(b"\n") and not r.raw.endswith(b"\n\n")
    assert not r.raw.startswith(b"\xef\xbb\xbf")
    assert _keys_sorted(r.raw) == []
    for line in r.raw.decode("utf-8").split("\n"):
        assert line == line.rstrip(" ")
    rr = resolve(client, uid, scope)
    assert rr.status == 200
    assert rr.raw.endswith(b"\n")
    assert _keys_sorted(rr.raw) == []


def test_integer_numbers_rendered_without_decimal(client, uid):
    created(client, uid, {}, {"i": 5, "f": 1.5, "neg": -3, "b": True, "n": None})
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {}})
    assert r.status == 200
    assert r.json["config"] == {"i": 5, "f": 1.5, "neg": -3, "b": True, "n": None}
    text = r.raw.decode("utf-8")
    assert "5.0" not in text
    assert "true" in text and "null" in text


def test_error_shape_on_unknown_config(client, uid):
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {}})
    assert_error(r, 404, "not_found")
    assert r.raw.endswith(b"\n")


# ---------- create ----------

def test_create_returns_version_1_draft(client, uid):
    scope = {"env": "prod", "app": "billing"}
    r = create(client, uid, scope, {"a": 1})
    assert r.status == 201
    assert r.json == {"name": uid, "scope": scope, "version": 1,
                      "status": "draft", "active": False}


def test_versions_increment_per_name_scope(client, uid):
    created = drafted
    assert created(client, uid, {"env": "prod"}, {"a": 1}) == 1
    assert created(client, uid, {"env": "prod"}, {"a": 2}) == 2
    assert created(client, uid, {"env": "dev"}, {"a": 3}) == 1
    assert created(client, uid, {}, {"a": 4}) == 1
    assert created(client, uid + "_other", {"env": "prod"}, {"a": 5}) == 1
    assert created(client, uid, {"env": "prod"}, {"a": 6}) == 3


def test_scope_exact_match_and_case_sensitive(client, uid):
    created(client, uid, {"env": "prod"}, {"v": "prod"})
    assert created(client, uid, {"env": "Prod"}, {"v": "Prod"}) == 1
    assert created(client, uid, {"Env": "prod"}, {"v": "Env"}) == 1
    assert created(client, uid, {"env": "prod", "app": "x"}, {"v": "superset"}) == 1
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {"env": "prod"}})
    assert r.json["config"] == {"v": "prod"}
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {"env": "prod", "app": "x"}})
    assert r.json["config"] == {"v": "superset"}
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {"app": "x"}})
    assert_error(r, 404, "not_found")


def test_name_is_case_sensitive(client, uid):
    created(client, uid + "a", {}, {"v": 1})
    r = client.post("/v1/configs/%sA:active" % uid, {"scope": {}})
    assert_error(r, 404, "not_found")


def test_scope_key_order_does_not_matter(client, uid):
    created(client, uid, {"a": "1", "b": "2"}, {"v": 1})
    raw = b'{"scope": {"b": "2", "a": "1"}, "config": {"v": 2}}'
    r = client.post("/v1/configs/%s" % uid, raw=raw)
    assert r.status == 201
    assert r.json["version"] == 2


def test_new_version_stays_draft_until_merged(client, uid):
    created(client, uid, {}, {"v": 1})
    r = create(client, uid, {}, {"v": 2})
    assert r.status == 201
    assert r.json["version"] == 2
    assert r.json["status"] == "draft" and r.json["active"] is False
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {}})
    assert r.status == 200
    assert r.json["version"] == 1
    assert r.json["config"] == {"v": 1}
    promote(client, uid, {}, 2)
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {}})
    assert r.json["version"] == 2
    assert r.json["active"] is True
    assert r.json["config"] == {"v": 2}


def test_first_version_is_not_active(client, uid):
    drafted(client, uid, {}, {"v": 1})
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {}})
    assert_error(r, 404, "not_found")
    r = client.post("/v1/configs/%s:versions" % uid, {"scope": {}})
    assert r.status == 200
    assert r.json["versions"] == [{"version": 1, "active": False}]


def test_identical_create_is_not_idempotent(client, uid):
    raw = json.dumps({"scope": {"env": "prod"}, "config": {"x": [1, 2]}}).encode()
    r1 = client.post("/v1/configs/%s" % uid, raw=raw)
    assert r1.status == 201
    r2 = client.post("/v1/configs/%s" % uid, raw=raw)
    assert r2.status == 201
    assert (r1.json["version"], r2.json["version"]) == (1, 2)
    r = client.post("/v1/configs/%s:versions" % uid, {"scope": {"env": "prod"}})
    assert r.json["versions"] == [{"version": 1, "active": False},
                                  {"version": 2, "active": False}]


@pytest.mark.parametrize("body", [
    {"scope": "prod", "config": {}},
    {"scope": {"env": 1}, "config": {}},
    {"scope": {"env": {"nested": "x"}}, "config": {}},
    {"scope": {}, "config": [1, 2]},
    {"scope": {}, "config": "str"},
    {"scope": {}, "config": {}, "includes": "nope"},
    {"scope": {}, "config": {}, "includes": [{"scope": {}}]},
    {"scope": {}, "config": {}, "includes": [{"name": "x", "scope": {}, "version": "one"}]},
    {"scope": {}, "config": {}, "includes": [{"name": "x", "scope": "s"}]},
    {"scope": {}, "config": {}, "includes": [5]},
])
def test_create_invalid_input(client, uid, body):
    r = client.post("/v1/configs/%s" % uid, body)
    assert r.status in (400, 422), (r.status, r.raw)
    assert_error(r, r.status, "invalid_input" if r.status == 400 else "unprocessable")
    r = client.post("/v1/configs/%s:versions" % uid, {"scope": {}})
    assert r.status == 404


def test_create_malformed_json(client, uid):
    r = client.post("/v1/configs/%s" % uid, raw=b'{"scope": {}, "config": ')
    assert_error(r, 400, "invalid_input")


def test_create_body_not_object(client, uid):
    r = client.post("/v1/configs/%s" % uid, raw=b'[1,2,3]')
    assert_error(r, 400, "invalid_input")


def test_body_too_large(client, uid):
    big = "x" * (1024 * 1024 + 100)
    raw = json.dumps({"scope": {}, "config": {"blob": big}}).encode()
    r = client.post("/v1/configs/%s" % uid, raw=raw)
    assert_error(r, 413, "too_large")


# ---------- list / get ----------

def test_list_versions(client, uid):
    scope = {"env": "prod", "app": "billing"}
    for i in range(3):
        created(client, uid, scope, {"i": i})
    r = client.post("/v1/configs/%s:versions" % uid, {"scope": scope})
    assert r.status == 200
    assert r.json == {
        "name": uid, "scope": scope,
        "versions": [
            {"version": 1, "active": False},
            {"version": 2, "active": False},
            {"version": 3, "active": True},
        ],
    }


def test_list_versions_unknown_pair_404(client, uid):
    created(client, uid, {"env": "prod"}, {})
    r = client.post("/v1/configs/%s:versions" % uid, {"scope": {"env": "dev"}})
    assert_error(r, 404, "not_found")


def test_get_raw_version(client, uid):
    scope = {"env": "prod"}
    inc = [{"name": uid + "_base", "scope": {"env": "prod"}, "version": 1}]
    created(client, uid + "_base", scope, {"b": 1})
    created(client, uid, scope, {"a": {"x": 1}}, inc)
    created(client, uid, scope, {"a": 2})
    r = client.post("/v1/configs/%s/1" % uid, {"scope": scope})
    assert r.status == 200
    assert r.json["name"] == uid
    assert r.json["scope"] == scope
    assert r.json["version"] == 1
    assert r.json["active"] is False
    assert r.json["config"] == {"a": {"x": 1}}
    assert r.json["includes"] == inc
    r = client.post("/v1/configs/%s/2" % uid, {"scope": scope})
    assert r.json["version"] == 2 and r.json["active"] is True
    assert r.json["config"] == {"a": 2}


def test_get_raw_version_missing(client, uid):
    created(client, uid, {}, {})
    assert_error(client.post("/v1/configs/%s/5" % uid, {"scope": {}}), 404, "not_found")
    assert_error(client.post("/v1/configs/%s/1" % uid, {"scope": {"x": "y"}}), 404, "not_found")
    assert_error(client.post("/v1/configs/%s_nope/1" % uid, {"scope": {}}), 404, "not_found")


def test_get_active(client, uid):
    scope = {"env": "prod", "app": "billing"}
    created(client, uid, scope, {"v": 1})
    created(client, uid, scope, {"v": 2})
    r = client.post("/v1/configs/%s:active" % uid, {"scope": scope})
    assert r.status == 200
    assert r.json["name"] == uid and r.json["scope"] == scope
    assert r.json["version"] == 2 and r.json["active"] is True
    assert r.json["config"] == {"v": 2}
    assert r.json.get("includes", []) in ([], None)


def test_get_active_missing(client, uid):
    assert_error(client.post("/v1/configs/%s:active" % uid, {"scope": {}}), 404, "not_found")


# ---------- activate / rollback ----------

def test_activate_without_proposal_requires_approval(client, uid):
    created(client, uid, {}, {"v": 1})
    drafted(client, uid, {}, {"v": 2})
    r = client.post("/v1/configs/%s/2:activate" % uid, {"scope": {}})
    assert_error(r, 409, "approval_required")
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {}})
    assert r.json["version"] == 1


def test_activate_with_open_proposal_requires_approval(client, uid):
    created(client, uid, {}, {"v": 1})
    drafted(client, uid, {}, {"v": 2})
    p = propose(client, uid, {}, 2)
    assert p.status == 201, p.raw
    pid = p.json["proposal_id"]
    assert review(client, pid, "rev1", "approve").status == 200
    r = client.post("/v1/configs/%s/2:activate" % uid, {"scope": {}, "proposal_id": pid})
    assert_error(r, 409, "approval_required")
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {}})
    assert r.json["version"] == 1


def test_activate_with_unknown_proposal_requires_approval(client, uid):
    created(client, uid, {}, {"v": 1})
    drafted(client, uid, {}, {"v": 2})
    r = client.post("/v1/configs/%s/2:activate" % uid,
                    {"scope": {}, "proposal_id": 987654321})
    assert_error(r, 409, "approval_required")


def test_activate_with_approved_proposal_equals_merge(client, uid):
    created(client, uid, {}, {"v": 1})
    drafted(client, uid, {}, {"v": 2})
    p = propose(client, uid, {}, 2)
    pid = p.json["proposal_id"]
    review(client, pid, "rev1", "approve")
    assert review(client, pid, "rev2", "approve").json["status"] == "approved"
    r = client.post("/v1/configs/%s/2:activate" % uid, {"scope": {}, "proposal_id": pid})
    assert r.status == 200, r.raw
    assert r.json["activated_version"] == 2
    assert r.json["previous_active"] == 1
    assert r.json["proposal_id"] == pid
    m = client.post("/v1/proposals/%s:merge" % pid, {})
    assert m.status == 200
    assert m.raw == r.raw
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {}})
    assert r.json["version"] == 2 and r.json["config"] == {"v": 2}
    r = client.post("/v1/configs/%s:versions" % uid, {"scope": {}})
    assert r.json["versions"] == [{"version": 1, "active": False},
                                  {"version": 2, "active": True}]


def test_activate_missing_config(client, uid):
    r = client.post("/v1/configs/%s_nope/1:activate" % uid, {"scope": {}})
    assert r.status in (404, 409)
    assert_error(r, r.status)


def test_rollback_without_proposal_requires_approval(client, uid):
    for i in range(1, 3):
        created(client, uid, {"env": "prod"}, {"v": i})
    r = client.post("/v1/configs/%s:rollback" % uid, {"scope": {"env": "prod"}, "to_version": 1})
    assert_error(r, 409, "approval_required")
    r = client.post("/v1/configs/%s:active" % uid, {"scope": {"env": "prod"}})
    assert r.json["version"] == 2 and r.json["config"] == {"v": 2}


def test_rollback_missing_pair(client, uid):
    r = client.post("/v1/configs/%s:rollback" % uid, {"scope": {}, "to_version": 1})
    assert r.status in (404, 409)
    assert_error(r, r.status)


# ---------- resolve ----------

def test_resolve_spec_example(client, uid):
    base, app = uid + "_base", uid + "_billing"
    created(client, base, {"env": "prod"}, {"db": {"host": "prod.db", "pool": 4}})
    created(client, app, {"env": "prod", "app": "billing"},
            {"db": {"pool": 8}, "feature_flags": ["a", "b"]},
            [ref(base, {"env": "prod"})])
    r = resolve(client, app, {"env": "prod", "app": "billing"})
    assert r.status == 200, r.raw
    assert r.json["name"] == app
    assert r.json["scope"] == {"env": "prod", "app": "billing"}
    assert r.json["version_used"] == 1
    assert r.json["resolved_config"] == {
        "db": {"host": "prod.db", "pool": 8}, "feature_flags": ["a", "b"]}
    assert r.json["resolution_graph"] == [
        {"name": base, "scope": {"env": "prod"}, "version_used": 1},
        {"name": app, "scope": {"env": "prod", "app": "billing"}, "version_used": 1},
    ]


def test_resolve_no_includes(client, uid):
    created(client, uid, {}, {"a": 1})
    r = resolve(client, uid, {})
    assert r.status == 200
    assert r.json["resolved_config"] == {"a": 1}
    assert graph(r) == [(uid, {}, 1)]


def test_resolve_merge_order_left_to_right(client, uid):
    a, b, c = uid + "_a", uid + "_b", uid + "_c"
    created(client, a, {}, {"k": "a", "only_a": 1, "obj": {"x": "a", "y": "a"}})
    created(client, b, {}, {"k": "b", "only_b": 2, "obj": {"y": "b", "z": "b"}})
    created(client, c, {}, {"own": True, "obj": {"z": "c"}}, [ref(a, {}), ref(b, {})])
    r = resolve(client, c, {})
    assert r.status == 200
    assert r.json["resolved_config"] == {
        "k": "b", "only_a": 1, "only_b": 2, "own": True,
        "obj": {"x": "a", "y": "b", "z": "c"},
    }
    assert graph(r) == [(a, {}, 1), (b, {}, 1), (c, {}, 1)]


def test_resolve_arrays_and_scalars_replace(client, uid):
    p, ch = uid + "_p", uid + "_c"
    created(client, p, {}, {"arr": [1, 2, 3], "s": "x", "n": 1, "nul": 5, "t": True})
    created(client, ch, {}, {"arr": [9], "s": 2, "n": None, "nul": "v", "t": False}, [ref(p, {})])
    r = resolve(client, ch, {})
    assert r.status == 200
    assert r.json["resolved_config"] == {"arr": [9], "s": 2, "n": None, "nul": "v", "t": False}


def test_resolve_transitive_depth_first(client, uid):
    g, p1, p2, ch = uid + "_g", uid + "_p1", uid + "_p2", uid + "_c"
    created(client, g, {"l": "g"}, {"v": "g", "g": 1})
    created(client, p1, {"l": "p1"}, {"v": "p1"}, [ref(g, {"l": "g"})])
    created(client, p2, {"l": "p2"}, {"v": "p2", "p2": 1})
    created(client, ch, {"l": "c"}, {"c": 1}, [ref(p1, {"l": "p1"}), ref(p2, {"l": "p2"})])
    r = resolve(client, ch, {"l": "c"})
    assert r.status == 200
    assert r.json["resolved_config"] == {"v": "p2", "g": 1, "p2": 1, "c": 1}
    assert graph(r) == [
        (g, {"l": "g"}, 1), (p1, {"l": "p1"}, 1), (p2, {"l": "p2"}, 1), (ch, {"l": "c"}, 1)]


def test_resolve_graph_dedups_diamond(client, uid):
    d, b, c, a = uid + "_d", uid + "_b", uid + "_c", uid + "_a"
    created(client, d, {}, {"d": 1})
    created(client, b, {}, {"b": 1}, [ref(d, {})])
    created(client, c, {}, {"c": 1}, [ref(d, {})])
    created(client, a, {}, {"a": 1}, [ref(b, {}), ref(c, {})])
    r = resolve(client, a, {})
    assert r.status == 200
    assert r.json["resolved_config"] == {"a": 1, "b": 1, "c": 1, "d": 1}
    g = graph(r)
    assert len(g) == len({(n, json.dumps(s, sort_keys=True), v) for n, s, v in g})
    assert g[0] == (d, {}, 1)
    assert g[-1] == (a, {}, 1)
    assert [x[0] for x in g if x[0] in (b, c)] == [b, c]


def test_resolve_pinned_vs_floating_include(client, uid):
    base, pin, flo = uid + "_base", uid + "_pin", uid + "_flo"
    created(client, base, {}, {"v": 1})
    created(client, base, {}, {"v": 2})
    created(client, pin, {}, {}, [ref(base, {}, 1)])
    created(client, flo, {}, {}, [{"name": base, "scope": {}, "version": None}])
    r = resolve(client, pin, {})
    assert r.json["resolved_config"] == {"v": 1}
    assert graph(r)[0] == (base, {}, 1)
    r = resolve(client, flo, {})
    assert r.json["resolved_config"] == {"v": 2}
    assert graph(r)[0] == (base, {}, 2)
    # floating include follows activation at resolve time
    created(client, base, {}, {"v": 3})
    r = resolve(client, flo, {})
    assert r.json["resolved_config"] == {"v": 3}
    assert graph(r)[0] == (base, {}, 3)
    r = resolve(client, pin, {})
    assert r.json["resolved_config"] == {"v": 1}


def test_resolve_specific_version(client, uid):
    created(client, uid, {}, {"v": 1})
    created(client, uid, {}, {"v": 2})
    drafted(client, uid, {}, {"v": 3})
    r = resolve(client, uid, {}, version=3)
    assert r.status == 200
    assert r.json["version_used"] == 3
    assert r.json["resolved_config"] == {"v": 3}
    r = resolve(client, uid, {}, version=1)
    assert r.status == 200
    assert r.json["version_used"] == 1
    assert r.json["resolved_config"] == {"v": 1}
    r = resolve(client, uid, {})
    assert r.json["version_used"] == 2
    assert r.json["resolved_config"] == {"v": 2}


def test_resolve_is_idempotent(client, uid):
    p, ch = uid + "_p", uid + "_c"
    created(client, p, {"e": "x"}, {"a": {"b": 1}})
    created(client, ch, {"e": "y"}, {"a": {"c": 2}}, [ref(p, {"e": "x"})])
    r1 = resolve(client, ch, {"e": "y"})
    r2 = resolve(client, ch, {"e": "y"})
    assert r1.status == r2.status == 200
    assert r1.raw == r2.raw
    r = client.post("/v1/configs/%s:versions" % ch, {"scope": {"e": "y"}})
    assert len(r.json["versions"]) == 1


def test_resolve_missing_config(client, uid):
    assert_error(resolve(client, uid, {}), 404, "not_found")


def test_resolve_missing_version(client, uid):
    created(client, uid, {}, {})
    assert_error(resolve(client, uid, {}, version=9), 404, "not_found")


def test_resolve_missing_include_target(client, uid):
    ch = uid + "_c"
    r = create(client, ch, {}, {"a": 1}, [ref(uid + "_ghost", {})])
    if r.status == 201:
        assert_error(resolve(client, ch, {}, version=1), 404, "not_found")
    else:
        assert r.status in (404, 422)
        assert_error(r, r.status)


def test_resolve_missing_pinned_include_version(client, uid):
    base, ch = uid + "_base", uid + "_c"
    created(client, base, {}, {"a": 1})
    r = create(client, ch, {}, {}, [ref(base, {}, 4)])
    if r.status == 201:
        assert_error(resolve(client, ch, {}, version=1), 404, "not_found")
    else:
        assert r.status in (404, 422)
        assert_error(r, r.status)


def _activate_or_cycle(client, name, scope, version):
    """Proposing a cyclic draft may be rejected up-front (cycle_detected);
    otherwise it is activated and resolve must detect the cycle."""
    p = propose(client, name, scope, version)
    if p.status != 201:
        assert_error(p, 409, "cycle_detected")
        return False
    promote_existing = p.json["proposal_id"]
    review(client, promote_existing, "rev1", "approve")
    review(client, promote_existing, "rev2", "approve")
    m = client.post("/v1/proposals/%s:merge" % promote_existing, {})
    assert m.status == 200, m.raw
    return True


def test_resolve_cycle_detected(client, uid):
    a, b = uid + "_a", uid + "_b"
    created(client, a, {}, {"a": 1})
    created(client, b, {}, {"b": 1}, [ref(a, {})])
    drafted(client, a, {}, {"a": 2}, [ref(b, {})])
    if not _activate_or_cycle(client, a, {}, 2):
        return
    assert_error(resolve(client, a, {}), 409, "cycle_detected")
    assert_error(resolve(client, b, {}), 409, "cycle_detected")
    # an older, non-cyclic version still resolves
    r = resolve(client, a, {}, version=1)
    assert r.status == 200 and r.json["resolved_config"] == {"a": 1}


def test_resolve_self_cycle(client, uid):
    created(client, uid, {}, {"a": 1})
    drafted(client, uid, {}, {"a": 2}, [ref(uid, {})])
    if not _activate_or_cycle(client, uid, {}, 2):
        return
    assert_error(resolve(client, uid, {}), 409, "cycle_detected")


def test_resolve_include_older_version_of_self_is_not_cycle(client, uid):
    created(client, uid, {}, {"a": 1, "b": 1})
    created(client, uid, {}, {"b": 2}, [ref(uid, {}, 1)])
    r = resolve(client, uid, {})
    assert r.status == 200
    assert r.json["resolved_config"] == {"a": 1, "b": 2}
    assert graph(r) == [(uid, {}, 1), (uid, {}, 2)]


def test_resolve_type_conflict_object_vs_array(client, uid):
    p, ch = uid + "_p", uid + "_c"
    created(client, p, {}, {"db": {"host": "x"}})
    drafted(client, ch, {}, {"db": [1, 2]}, [ref(p, {})])
    err = assert_error(resolve(client, ch, {}, version=1), 422, "unprocessable")
    assert err["details"].get("path") == "/db"


def test_resolve_type_conflict_nested_path(client, uid):
    p, ch = uid + "_p", uid + "_c"
    created(client, p, {}, {"a": {"b": {"c": 1}}})
    drafted(client, ch, {}, {"a": {"b": "scalar"}}, [ref(p, {})])
    err = assert_error(resolve(client, ch, {}, version=1), 422, "unprocessable")
    assert err["details"].get("path") == "/a/b"


def test_resolve_type_conflict_between_includes(client, uid):
    a, b, c = uid + "_a", uid + "_b", uid + "_c"
    created(client, a, {}, {"x": 1})
    created(client, b, {}, {"x": {"y": 1}})
    drafted(client, c, {}, {}, [ref(a, {}), ref(b, {})])
    err = assert_error(resolve(client, c, {}, version=1), 422, "unprocessable")
    assert err["details"].get("path") == "/x"


def test_resolve_max_depth(client, uid):
    n = 70
    drafted(client, "%s_0" % uid, {}, {"lvl": 0})
    for i in range(1, n):
        drafted(client, "%s_%d" % (uid, i), {}, {"lvl": i}, [ref("%s_%d" % (uid, i - 1), {}, 1)])
    err = assert_error(resolve(client, "%s_%d" % (uid, n - 1), {}, version=1),
                       422, "unprocessable")
    assert err["details"].get("reason") == "max_depth"


def test_resolve_moderate_chain_ok(client, uid):
    n = 20
    drafted(client, "%s_0" % uid, {}, {"lvl": 0, "base": True})
    for i in range(1, n):
        drafted(client, "%s_%d" % (uid, i), {}, {"lvl": i}, [ref("%s_%d" % (uid, i - 1), {}, 1)])
    r = resolve(client, "%s_%d" % (uid, n - 1), {}, version=1)
    assert r.status == 200
    assert r.json["resolved_config"] == {"lvl": n - 1, "base": True}
    assert [g[0] for g in graph(r)] == ["%s_%d" % (uid, i) for i in range(n)]


# ---------- inherits_active ----------

def test_inherits_active_copies_omitted_includes(client, uid):
    base, ch = uid + "_base", uid + "_c"
    created(client, base, {}, {"b": 1})
    inc = [ref(base, {})]
    created(client, ch, {}, {"c": 1}, inc)
    r = client.post("/v1/configs/%s" % ch, {"scope": {}, "config": {"c": 2}, "inherits_active": True})
    assert r.status == 201 and r.json["version"] == 2
    promote(client, ch, {}, 2)
    r = client.post("/v1/configs/%s/2" % ch, {"scope": {}})
    assert r.json["config"] == {"c": 2}
    assert r.json["includes"] == inc
    r = resolve(client, ch, {})
    assert r.json["resolved_config"] == {"b": 1, "c": 2}


def test_inherits_active_copies_omitted_config(client, uid):
    base, ch = uid + "_base", uid + "_c"
    created(client, base, {}, {"b": 1})
    created(client, ch, {}, {"keep": "me"})
    r = client.post("/v1/configs/%s" % ch,
                    {"scope": {}, "includes": [ref(base, {})], "inherits_active": True})
    assert r.status == 201 and r.json["version"] == 2
    r = client.post("/v1/configs/%s/2" % ch, {"scope": {}})
    assert r.json["config"] == {"keep": "me"}
    assert r.json["includes"] == [ref(base, {})]


def test_without_inherits_active_omitted_includes_are_empty(client, uid):
    base, ch = uid + "_base", uid + "_c"
    created(client, base, {}, {"b": 1})
    created(client, ch, {}, {"c": 1}, [ref(base, {})])
    created(client, ch, {}, {"c": 2})
    r = client.post("/v1/configs/%s/2" % ch, {"scope": {}})
    assert r.json.get("includes") in ([], None)
    r = resolve(client, ch, {})
    assert r.json["resolved_config"] == {"c": 2}
    assert graph(r) == [(ch, {}, 2)]
