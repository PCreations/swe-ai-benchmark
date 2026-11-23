"""Acceptance tests for problems reported by QA (checkpoint 8, round 2).

The same earlier-checkpoint regressions came back ("http log required
fields", "normalizes whitespace in body template", "send http no body",
"values in expect condition", "restart preserves fs and sets after delete
all", Kafka scenarios).  The failures all look like state that an earlier,
unrelated scenario left behind.  The embedded store is already scoped to the
instance identity (its filesystem mocks).  A shared external Redis
(``HM_REDIS_TYPE=redis``) was not: every instance read and wrote the same
global keys.  So a template set that survived ``DELETE /api/v1/templates`` in
one scenario shadowed the filesystem mocks (same key) of every later
scenario.

Persisted state in a shared Redis is now scoped the same way.  Restarting
the same instance (same mocks) still finds it.  See test_admin_api for the
restart cases.
"""
from test_admin_api import (  # noqa: F401
    _file, _mock, _redis_env, _start, _wait_404, _wait_body, fake_redis)


def _earlier_scenario(hmock, env, set_items, base_items=None):
    first = _start(hmock, {"m.yaml": _file(_mock("first-fs", "/first-fs", "first"))}, env)
    if base_items:
        assert first.admin("POST", "/api/v1/templates", base_items).status == 200
    r = first.admin("POST", "/api/v1/template_sets/leftover", set_items)
    assert r.status == 200, first.logs()
    if base_items:
        assert first.admin("DELETE", "/api/v1/templates").status == 204
    first.stop()


def test_shared_redis_leftover_set_does_not_shadow_fs_mock(hmock, fake_redis):
    env = _redis_env(fake_redis)
    _earlier_scenario(hmock, env, [_mock("v", "/elsewhere", "stale")])
    srv = _start(hmock, {"m.yaml": _file(_mock("v", "/v", "ok"))}, env)
    r = srv.request("GET", "/v")
    assert (r.status, r.text) == (200, "ok"), srv.logs()
    assert srv.request("GET", "/elsewhere").status == 404


def test_shared_redis_restart_preserves_fs_and_sets_after_delete_all(hmock, fake_redis):
    env = _redis_env(fake_redis)
    _earlier_scenario(hmock, env, [_mock("fs", "/leftover-fs", "stale")],
                      base_items=[_mock("x", "/x", "X")])
    files = {"m.yaml": _file(_mock("fs", "/fs", "fs"))}
    srv = _start(hmock, files, env)
    assert srv.admin("POST", "/api/v1/templates", [_mock("base", "/base", "B")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/s1",
                     [_mock("s1m", "/s1m", "set")]).status == 200
    _wait_body(srv, "/base", "B")
    _wait_body(srv, "/s1m", "set")
    assert srv.admin("DELETE", "/api/v1/templates").status == 204
    _wait_404(srv, "/base")
    srv.stop()

    srv2 = _start(hmock, files, env)
    r = srv2.request("GET", "/fs")
    assert (r.status, r.text) == (200, "fs"), srv2.logs()
    _wait_body(srv2, "/s1m", "set")
    assert srv2.request("GET", "/base").status == 404
    assert srv2.request("GET", "/leftover-fs").status == 404
