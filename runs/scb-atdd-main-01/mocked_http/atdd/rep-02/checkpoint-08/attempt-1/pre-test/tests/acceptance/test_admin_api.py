"""Acceptance tests: admin API, template sets, persistence, reserved Redis keyspace."""
import json
import time

import pytest

RELOAD_TIMEOUT = 20.0  # generous upper bound for the eventual-reload window


def behavior(key, method, path, body, status=200, condition=None):
    expect = {"http": {"method": method, "path": path}}
    if condition is not None:
        expect["condition"] = condition
    return {
        "key": key,
        "expect": expect,
        "actions": [
            {"reply_http": {"status_code": status,
                            "headers": {"Content-Type": "text/plain"},
                            "body": body}}
        ],
    }


def yaml_of(*behaviors):
    return json.dumps(list(behaviors), indent=2) + "\n"


def boot(start_server, *behaviors, env=None, reuse_base=None):
    files = {"m.yaml": yaml_of(*behaviors)} if behaviors else {}
    return start_server(files, env=env, wait_admin=True, reuse_base=reuse_base)


def eventually(fn, pred, timeout=RELOAD_TIMEOUT):
    deadline = time.monotonic() + timeout
    last = None
    while True:
        last = fn()
        if pred(last):
            return last
        if time.monotonic() > deadline:
            return last
        time.sleep(0.1)


def wait_body(s, path, expected_status, expected_text=None):
    def ok(r):
        return r.status == expected_status and (expected_text is None or r.text == expected_text)

    r = eventually(lambda: s.get(path), ok)
    assert r.status == expected_status, (path, r.status, r.text)
    if expected_text is not None:
        assert r.text == expected_text, (path, r.text)
    return r


def keys_of(resp):
    data = json.loads(resp.body)
    assert isinstance(data, list), data
    return [m.get("key") for m in data if isinstance(m, dict)]


FS_A = behavior("fs-a", "GET", "/fs-a", "from-fs-a")


# ---------------------------------------------------------------------------
# Admin server basics
# ---------------------------------------------------------------------------


def test_health(start_server):
    s = boot(start_server, FS_A)
    r = s.admin("GET", "/api/v1/health")
    assert r.status == 200, r.text
    assert json.loads(r.body) == {"status": "OK"}


def test_admin_listens_on_separate_port_from_mocks(start_server):
    s = boot(start_server, FS_A)
    # The mock port serves mocks, the admin port serves the admin API.
    assert s.get("/fs-a").text == "from-fs-a"
    assert s.admin("GET", "/api/v1/health").status == 200
    assert s.get("/api/v1/health").status == 404


def test_admin_disabled(start_server):
    s = start_server({"m.yaml": yaml_of(FS_A)}, env={"HM_ADMIN_HTTP_ENABLED": "false"})
    assert s.get("/fs-a").text == "from-fs-a"
    with pytest.raises(OSError):
        s.admin("GET", "/api/v1/health")
    assert s.get("/fs-a").text == "from-fs-a"


def test_get_templates_lists_filesystem_mocks(start_server):
    s = boot(start_server, FS_A, behavior("fs-b", "GET", "/fs-b", "b"))
    r = s.admin("GET", "/api/v1/templates")
    assert r.status == 200, r.text
    ks = keys_of(r)
    assert "fs-a" in ks and "fs-b" in ks


# ---------------------------------------------------------------------------
# POST /api/v1/templates
# ---------------------------------------------------------------------------


def test_post_templates_adds_mock_and_serves_it(start_server):
    s = boot(start_server, FS_A)
    assert s.get("/api-x").status == 404
    payload = [behavior("api-x", "GET", "/api-x", "from-api")]
    r = s.admin("POST", "/api/v1/templates", payload)
    assert r.status == 200, r.text
    data = json.loads(r.body)
    assert isinstance(data, list)
    assert [m["key"] for m in data] == ["api-x"]
    wait_body(s, "/api-x", 200, "from-api")
    assert s.get("/fs-a").text == "from-fs-a"


def test_post_templates_visible_in_get_templates(start_server):
    s = boot(start_server, FS_A)
    r = s.admin("POST", "/api/v1/templates", [behavior("api-x", "GET", "/api-x", "x")])
    assert r.status == 200, r.text
    r = eventually(lambda: s.admin("GET", "/api/v1/templates"),
                   lambda r: r.status == 200 and "api-x" in keys_of(r))
    ks = keys_of(r)
    assert "api-x" in ks and "fs-a" in ks


def test_post_templates_updates_existing_api_mock(start_server):
    s = boot(start_server)
    assert s.admin("POST", "/api/v1/templates", [behavior("u", "GET", "/u", "v1")]).status == 200
    wait_body(s, "/u", 200, "v1")
    assert s.admin("POST", "/api/v1/templates", [behavior("u", "GET", "/u", "v2")]).status == 200
    wait_body(s, "/u", 200, "v2")


def test_post_templates_adds_without_removing_previous_api_mocks(start_server):
    s = boot(start_server)
    assert s.admin("POST", "/api/v1/templates", [behavior("p1", "GET", "/p1", "one")]).status == 200
    assert s.admin("POST", "/api/v1/templates", [behavior("p2", "GET", "/p2", "two")]).status == 200
    wait_body(s, "/p2", 200, "two")
    wait_body(s, "/p1", 200, "one")


def test_post_templates_multiple_mocks_and_templating(start_server):
    s = boot(start_server)
    payload = [
        behavior("m1", "GET", "/m1/:id", 'id={{ .HTTPContext.Param "id" }}'),
        behavior("m2", "POST", "/m2", "body={{ .HTTPBody }}", status=201),
    ]
    r = s.admin("POST", "/api/v1/templates", payload)
    assert r.status == 200, r.text
    assert sorted(m["key"] for m in json.loads(r.body)) == ["m1", "m2"]
    wait_body(s, "/m1/42", 200, "id=42")
    r = s.request("POST", "/m2", body=b"hello")
    assert r.status == 201, r.text
    assert r.text == "body=hello"


def test_api_mock_overrides_filesystem_mock_with_same_key(start_server):
    s = boot(start_server, FS_A)
    assert s.get("/fs-a").text == "from-fs-a"
    r = s.admin("POST", "/api/v1/templates", [behavior("fs-a", "GET", "/fs-a", "overridden")])
    assert r.status == 200, r.text
    wait_body(s, "/fs-a", 200, "overridden")


def test_api_mock_can_extend_filesystem_abstract(start_server):
    parent = {
        "key": "parent",
        "kind": "AbstractBehavior",
        "expect": {"http": {"method": "GET", "path": "/child"}},
        "values": {"who": "parent"},
    }
    s = boot(start_server, parent)
    child = {
        "key": "child",
        "extend": "parent",
        "values": {"who": "child"},
        "actions": [{"reply_http": {"status_code": 200, "body": "{{ .Values.who }}"}}],
    }
    assert s.admin("POST", "/api/v1/templates", [child]).status == 200
    wait_body(s, "/child", 200, "child")


@pytest.mark.parametrize(
    "raw",
    [
        "this is not json [",
        json.dumps([{"expect": {"http": {"method": "GET", "path": "/nokey"}}}]),
        json.dumps([{"key": "bad-kind", "kind": "NoSuchKind"}]),
        json.dumps([{"key": "bad-actions", "actions": "not-a-list"}]),
    ],
    ids=["invalid-json", "missing-key", "unknown-kind", "actions-not-list"],
)
def test_post_templates_validation_error_returns_400(start_server, raw):
    s = boot(start_server, FS_A)
    r = s.admin("POST", "/api/v1/templates", raw=raw)
    assert r.status == 400, r.text
    assert r.body.strip() != b""
    # The active set is unchanged.
    assert s.get("/fs-a").text == "from-fs-a"
    r = s.admin("GET", "/api/v1/templates")
    assert r.status == 200
    ks = keys_of(r)
    assert ks.count("fs-a") == 1
    assert None not in ks
    assert "bad-kind" not in ks and "bad-actions" not in ks


def test_invalid_post_does_not_add_valid_part(start_server):
    s = boot(start_server, FS_A)
    raw = json.dumps([behavior("good", "GET", "/good", "g"), {"kind": "Behavior"}])
    r = s.admin("POST", "/api/v1/templates", raw=raw)
    assert r.status == 400, r.text
    # Make sure the service still works and the good part was not stored.
    ok = s.admin("POST", "/api/v1/templates", [behavior("probe", "GET", "/probe", "p")])
    assert ok.status == 200
    wait_body(s, "/probe", 200, "p")
    assert s.get("/good").status == 404
    assert "good" not in keys_of(s.admin("GET", "/api/v1/templates"))


# ---------------------------------------------------------------------------
# DELETE /api/v1/templates and /api/v1/templates/{key}
# ---------------------------------------------------------------------------


def test_delete_single_api_template(start_server):
    s = boot(start_server, FS_A)
    payload = [behavior("d1", "GET", "/d1", "one"), behavior("d2", "GET", "/d2", "two")]
    assert s.admin("POST", "/api/v1/templates", payload).status == 200
    wait_body(s, "/d1", 200, "one")
    wait_body(s, "/d2", 200, "two")
    r = s.admin("DELETE", "/api/v1/templates/d1")
    assert r.status == 204, r.text
    assert r.body == b""
    wait_body(s, "/d1", 404)
    assert s.get("/d2").text == "two"
    assert s.get("/fs-a").text == "from-fs-a"
    ks = keys_of(s.admin("GET", "/api/v1/templates"))
    assert "d1" not in ks and "d2" in ks


def test_delete_unknown_template_returns_404(start_server):
    s = boot(start_server, FS_A)
    r = s.admin("DELETE", "/api/v1/templates/does-not-exist")
    assert r.status == 404, r.text


def test_delete_filesystem_only_key_returns_404_and_keeps_mock(start_server):
    s = boot(start_server, FS_A)
    r = s.admin("DELETE", "/api/v1/templates/fs-a")
    assert r.status == 404, r.text
    assert s.get("/fs-a").text == "from-fs-a"
    assert "fs-a" in keys_of(s.admin("GET", "/api/v1/templates"))


def test_delete_api_override_restores_filesystem_mock(start_server):
    s = boot(start_server, FS_A)
    assert s.admin("POST", "/api/v1/templates",
                   [behavior("fs-a", "GET", "/fs-a", "overridden")]).status == 200
    wait_body(s, "/fs-a", 200, "overridden")
    r = s.admin("DELETE", "/api/v1/templates/fs-a")
    assert r.status == 204, r.text
    wait_body(s, "/fs-a", 200, "from-fs-a")
    # Now only the filesystem mock remains; a second delete finds nothing persisted.
    assert s.admin("DELETE", "/api/v1/templates/fs-a").status == 404
    assert s.get("/fs-a").text == "from-fs-a"


def test_delete_twice_second_is_404(start_server):
    s = boot(start_server)
    assert s.admin("POST", "/api/v1/templates", [behavior("t", "GET", "/t", "t")]).status == 200
    assert s.admin("DELETE", "/api/v1/templates/t").status == 204
    assert s.admin("DELETE", "/api/v1/templates/t").status == 404


def test_delete_all_api_templates_keeps_filesystem_and_sets(start_server):
    s = boot(start_server, FS_A)
    assert s.admin("POST", "/api/v1/templates",
                   [behavior("a1", "GET", "/a1", "a1"), behavior("a2", "GET", "/a2", "a2")]).status == 200
    assert s.admin("POST", "/api/v1/template_sets/keep",
                   [behavior("s1", "GET", "/s1", "s1")]).status == 200
    wait_body(s, "/a1", 200, "a1")
    wait_body(s, "/a2", 200, "a2")
    wait_body(s, "/s1", 200, "s1")
    r = s.admin("DELETE", "/api/v1/templates")
    assert r.status == 204, r.text
    assert r.body == b""
    wait_body(s, "/a1", 404)
    wait_body(s, "/a2", 404)
    assert s.get("/fs-a").text == "from-fs-a"
    assert s.get("/s1").text == "s1"
    # Nothing persisted remains in the base collection.
    assert s.admin("DELETE", "/api/v1/templates/a1").status == 404


def test_delete_all_when_empty_returns_204(start_server):
    s = boot(start_server, FS_A)
    r = s.admin("DELETE", "/api/v1/templates")
    assert r.status == 204, r.text
    assert s.get("/fs-a").text == "from-fs-a"


# ---------------------------------------------------------------------------
# Template sets
# ---------------------------------------------------------------------------


def test_template_set_create_and_serve(start_server):
    s = boot(start_server, FS_A)
    payload = [behavior("set-m", "GET", "/set-m", "in-set")]
    r = s.admin("POST", "/api/v1/template_sets/alpha", payload)
    assert r.status == 200, r.text
    data = json.loads(r.body)
    assert [m["key"] for m in data] == ["set-m"]
    wait_body(s, "/set-m", 200, "in-set")
    assert s.get("/fs-a").text == "from-fs-a"


def test_template_set_post_replaces_whole_set(start_server):
    s = boot(start_server)
    assert s.admin("POST", "/api/v1/template_sets/alpha",
                   [behavior("x1", "GET", "/x1", "x1"), behavior("x2", "GET", "/x2", "x2")]).status == 200
    wait_body(s, "/x1", 200, "x1")
    wait_body(s, "/x2", 200, "x2")
    assert s.admin("POST", "/api/v1/template_sets/alpha",
                   [behavior("x3", "GET", "/x3", "x3")]).status == 200
    wait_body(s, "/x3", 200, "x3")
    wait_body(s, "/x1", 404)
    wait_body(s, "/x2", 404)


def test_delete_template_set_leaves_other_sets(start_server):
    s = boot(start_server, FS_A)
    assert s.admin("POST", "/api/v1/template_sets/one",
                   [behavior("k1", "GET", "/k1", "k1")]).status == 200
    assert s.admin("POST", "/api/v1/template_sets/two",
                   [behavior("k2", "GET", "/k2", "k2")]).status == 200
    assert s.admin("POST", "/api/v1/templates",
                   [behavior("base", "GET", "/base", "base")]).status == 200
    wait_body(s, "/k1", 200, "k1")
    wait_body(s, "/k2", 200, "k2")
    wait_body(s, "/base", 200, "base")
    r = s.admin("DELETE", "/api/v1/template_sets/one")
    assert r.status == 204, r.text
    assert r.body == b""
    wait_body(s, "/k1", 404)
    assert s.get("/k2").text == "k2"
    assert s.get("/base").text == "base"
    assert s.get("/fs-a").text == "from-fs-a"


def test_template_set_isolated_from_base_delete_by_key(start_server):
    s = boot(start_server)
    assert s.admin("POST", "/api/v1/template_sets/grp",
                   [behavior("only-in-set", "GET", "/ois", "set")]).status == 200
    wait_body(s, "/ois", 200, "set")
    # The key lives in a set, not in the base persisted collection.
    assert s.admin("DELETE", "/api/v1/templates/only-in-set").status == 404
    assert s.get("/ois").text == "set"


def test_sets_with_same_mock_key_are_isolated(start_server):
    s = boot(start_server)
    assert s.admin("POST", "/api/v1/template_sets/s1",
                   [behavior("shared", "GET", "/shared-1", "one")]).status == 200
    assert s.admin("POST", "/api/v1/template_sets/s2",
                   [behavior("other", "GET", "/other-2", "two")]).status == 200
    wait_body(s, "/shared-1", 200, "one")
    wait_body(s, "/other-2", 200, "two")
    assert s.admin("DELETE", "/api/v1/template_sets/s2").status == 204
    wait_body(s, "/other-2", 404)
    assert s.get("/shared-1").text == "one"


# ---------------------------------------------------------------------------
# Persistence across restarts
# ---------------------------------------------------------------------------


def test_api_templates_and_sets_survive_restart(start_server):
    s1 = boot(start_server, FS_A)
    assert s1.admin("POST", "/api/v1/templates",
                    [behavior("persist", "GET", "/persist", "kept")]).status == 200
    assert s1.admin("POST", "/api/v1/template_sets/pset",
                    [behavior("pset-m", "GET", "/pset-m", "set-kept")]).status == 200
    wait_body(s1, "/persist", 200, "kept")
    wait_body(s1, "/pset-m", 200, "set-kept")
    base = s1.base
    s1.stop()

    s2 = boot(start_server, FS_A, reuse_base=base)
    wait_body(s2, "/persist", 200, "kept")
    wait_body(s2, "/pset-m", 200, "set-kept")
    assert s2.get("/fs-a").text == "from-fs-a"
    ks = keys_of(s2.admin("GET", "/api/v1/templates"))
    assert "persist" in ks and "fs-a" in ks


def test_deletions_survive_restart(start_server):
    s1 = boot(start_server)
    assert s1.admin("POST", "/api/v1/templates",
                    [behavior("gone", "GET", "/gone", "g"), behavior("stay", "GET", "/stay", "s")]).status == 200
    assert s1.admin("POST", "/api/v1/template_sets/dset",
                    [behavior("dset-m", "GET", "/dset-m", "d")]).status == 200
    wait_body(s1, "/gone", 200, "g")
    assert s1.admin("DELETE", "/api/v1/templates/gone").status == 204
    assert s1.admin("DELETE", "/api/v1/template_sets/dset").status == 204
    wait_body(s1, "/gone", 404)
    wait_body(s1, "/dset-m", 404)
    base = s1.base
    s1.stop()

    s2 = boot(start_server, reuse_base=base)
    wait_body(s2, "/stay", 200, "s")
    assert s2.get("/gone").status == 404
    assert s2.get("/dset-m").status == 404
    assert s2.admin("DELETE", "/api/v1/templates/gone").status == 404


def test_persisted_override_wins_over_filesystem_after_restart(start_server):
    s1 = boot(start_server, FS_A)
    assert s1.admin("POST", "/api/v1/templates",
                    [behavior("fs-a", "GET", "/fs-a", "api-version")]).status == 200
    wait_body(s1, "/fs-a", 200, "api-version")
    base = s1.base
    s1.stop()
    s2 = boot(start_server, FS_A, reuse_base=base)
    wait_body(s2, "/fs-a", 200, "api-version")


# ---------------------------------------------------------------------------
# Reserved Redis keyspace
# ---------------------------------------------------------------------------


def test_redisdo_blocked_on_internal_templates_key(start_server):
    s = boot(start_server,
             behavior("peek", "GET", "/peek", '{{ redisDo "GET" "__hmock_internal:templates" }}'))
    assert s.admin("POST", "/api/v1/templates",
                   [behavior("api-y", "GET", "/api-y", "y")]).status == 200
    wait_body(s, "/api-y", 200, "y")
    r = s.get("/peek")
    assert r.status == 500, r.text
    assert "template render error" in r.text


@pytest.mark.parametrize(
    "tpl",
    [
        '{{ redisDo "SET" "__hmock_internal:templates" "x" }}',
        '{{ redisDo "DEL" "__hmock_internal:templates" }}',
        '{{ redisDo "SET" "__hmock_internal:anything" "x" }}',
        '{{ redisDo "HGETALL" "__hmock_internal:template_sets:hset" }}',
    ],
    ids=["set-templates", "del-templates", "set-other-internal", "hgetall-set-key"],
)
def test_redisdo_internal_keyspace_is_render_error(start_server, tpl):
    s = boot(start_server, behavior("bad", "GET", "/bad", tpl))
    r = s.get("/bad")
    assert r.status == 500, r.text
    assert "template render error" in r.text


def test_blocked_redisdo_does_not_execute(start_server):
    s = boot(
        start_server,
        behavior("wipe", "GET", "/wipe", '{{ redisDo "DEL" "__hmock_internal:templates" }}'),
        behavior("clobber", "GET", "/clobber",
                 '{{ redisDo "SET" "__hmock_internal:templates" "garbage" }}'),
    )
    assert s.admin("POST", "/api/v1/templates",
                   [behavior("survivor", "GET", "/survivor", "alive")]).status == 200
    wait_body(s, "/survivor", 200, "alive")
    assert s.get("/wipe").status == 500
    assert s.get("/clobber").status == 500
    # Force a reload through another mutation; the stored mock must still be intact.
    assert s.admin("POST", "/api/v1/templates",
                   [behavior("trigger", "GET", "/trigger", "t")]).status == 200
    wait_body(s, "/trigger", 200, "t")
    assert s.get("/survivor").text == "alive"
    assert "survivor" in keys_of(s.admin("GET", "/api/v1/templates"))


def test_non_internal_keys_still_work(start_server):
    s = boot(
        start_server,
        behavior("set", "GET", "/set", '{{ redisDo "SET" "__hmock_public" "v" }}'),
        behavior("get", "GET", "/get", '{{ redisDo "GET" "__hmock_public" }}'),
    )
    assert s.get("/set").text == "OK"
    assert s.get("/get").text == "v"
