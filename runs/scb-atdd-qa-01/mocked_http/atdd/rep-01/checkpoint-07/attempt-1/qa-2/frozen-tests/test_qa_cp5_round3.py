"""Acceptance tests for problems reported by QA (checkpoint 5, round 3).

Rounds 1 and 2 moved the persisted state (process memory -> templates
directory -> working directory) and QA kept reporting the same five
failures.  The common factor is persisted API state leaking from one QA
scenario into another, unrelated one.  QA starts every instance from the
same working directory, so all instances share the store file
``./.hmock_store.json``.  Earlier scenarios leave state behind.  Template
sets in particular survive ``DELETE /api/v1/templates``: the "restart
preserves fs and sets after delete all" scenario keeps its set by design.

That stale state is merged into the next, unrelated instance (other
templates directory, other ports).  Persisted mocks that share a key with
the new instance's filesystem mocks override them, so:

- "restart preserves fs and sets after delete all": the filesystem mock is
  shadowed by another scenario's set mock with the same key -> 404.
- checkpoint 1/3/4 regressions: their filesystem mocks are shadowed ->
  404, no log entry, no webhook.

A *restart of the same instance* (same working directory, templates
directory, ports and environment) must still see the persisted mocks.
Those cases are covered by test_qa_cp5_round1/round2.  This file covers
the other direction: a different instance must not inherit them.
"""
import json

from test_admin_api import _file, _mock, _wait_404, _wait_body
from test_qa_cp5_round1 import VALUES_CONDITION, _entries, capture  # noqa: F401
from test_redis_and_send_http import _beh, _mocks, _reply


def _in_cwd(srv, cwd):
    """Run `srv` from the shared working directory (its logs stay private)."""
    srv.tmp_path = cwd
    return srv


def _earlier_scenario(hmock, cwd, set_items, base_items=None):
    """An unrelated, earlier scenario that leaves API state behind."""
    first = _in_cwd(hmock({"m.yaml": _file(_mock("first-fs", "/first-fs", "first"))},
                          start=False), cwd)
    first.start()
    first.wait_admin()
    if base_items:
        assert first.admin("POST", "/api/v1/templates", base_items).status == 200
    r = first.admin("POST", "/api/v1/template_sets/leftover", set_items)
    assert r.status == 200, first.logs()
    if base_items:
        assert first.admin("DELETE", "/api/v1/templates").status == 204
    first.stop()


def _later_scenario(hmock, cwd, files):
    srv = _in_cwd(hmock(files, start=False), cwd)
    srv.start()
    srv.wait_admin()
    return srv


def _shared(tmp_path):
    cwd = tmp_path / "qa-cwd"
    cwd.mkdir()
    return cwd


def test_restart_preserves_fs_and_sets_after_delete_all_with_leftover_set(hmock, tmp_path):
    cwd = _shared(tmp_path)
    _earlier_scenario(hmock, cwd, [_mock("fs", "/leftover-fs", "stale")],
                      base_items=[_mock("x", "/x", "X")])

    srv = _later_scenario(hmock, cwd, {"m.yaml": _file(_mock("fs", "/fs", "fs"))})
    assert srv.admin("POST", "/api/v1/templates", [_mock("base", "/base", "B")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/s1",
                     [_mock("s1m", "/s1m", "set")]).status == 200
    _wait_body(srv, "/base", "B")
    _wait_body(srv, "/s1m", "set")
    assert srv.admin("DELETE", "/api/v1/templates").status == 204
    _wait_404(srv, "/base")
    srv.stop()
    srv.start()
    srv.wait_admin()
    r = srv.request("GET", "/fs")
    assert (r.status, r.text) == (200, "fs"), srv.logs()
    _wait_body(srv, "/s1m", "set")
    assert srv.request("GET", "/base").status == 404


def test_http_log_required_fields_with_leftover_set(hmock, tmp_path):
    cwd = _shared(tmp_path)
    _earlier_scenario(hmock, cwd, [_mock("echo", "/other-echo", "stale")])
    srv = _later_scenario(hmock, cwd, {
        "m.yaml": _mocks(_beh("echo", "/echo", [_reply("got {{ .HTTPBody }}")]))})
    r = srv.request("POST", "/echo", body=b"ping")
    assert (r.status, r.text) == (200, "got ping"), srv.logs()
    entry = next((e for e in _entries(srv)
                  if e.get("http_path") == "/echo" and e.get("http_res") == "got ping"), None)
    assert entry is not None, srv.logs()
    assert entry["http_method"] == "POST"
    assert entry["http_req"] == "ping"
    assert entry.get("key") == "echo"


def test_normalizes_whitespace_in_body_template_with_leftover_set(hmock, tmp_path):
    cwd = _shared(tmp_path)
    _earlier_scenario(hmock, cwd, [_mock("ws", "/other-ws", "stale", method="POST")])
    srv = _later_scenario(hmock, cwd, {"m.yaml": (
        "- key: ws\n"
        "  expect:\n"
        "    http:\n"
        "      method: POST\n"
        "      path: /wsbody\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        body: \"{{ if\\n\\teq .HTTPBody \\\"hi\\\" }}\\n\\thello\\tworld\\n{{ end }}\"\n"
    )})
    r = srv.request("POST", "/wsbody", body=b"hi")
    assert r.status == 200, srv.logs()
    assert r.text == "  hello world "


def test_send_http_no_body_with_leftover_set(hmock, tmp_path, capture):
    cwd = _shared(tmp_path)
    _earlier_scenario(hmock, cwd, [_mock("nobody", "/other-trigger", "stale", method="POST")])
    srv = _later_scenario(hmock, cwd, {"m.yaml": _mocks(
        _beh("nobody", "/trigger", [
            {"send_http": {"url": capture.base + "/webhook", "method": "POST"}},
            _reply("sent"),
        ]),
    )})
    r = srv.request("POST", "/trigger")
    assert (r.status, r.text) == (200, "sent"), srv.logs()
    reqs = capture.wait_for(1)
    assert len(reqs) >= 1, srv.logs()
    assert reqs[0]["path"] == "/webhook"
    assert reqs[0]["body"] == b""


def test_values_in_expect_condition_with_leftover_set(hmock, tmp_path):
    cwd = _shared(tmp_path)
    _earlier_scenario(hmock, cwd, [_mock("prod-check", "/other-secured", "stale")])
    srv = _later_scenario(hmock, cwd, {"m.yaml": VALUES_CONDITION})
    r = srv.request("GET", "/secured", headers={"X-Token": "prod-secret-123"})
    assert (r.status, r.text) == (200, "authorized"), srv.logs()
    assert srv.request("GET", "/secured", headers={"X-Token": "nope"}).status == 404
    r = srv.admin("GET", "/api/v1/templates")
    assert r.status == 200
    assert "stale" not in json.dumps(json.loads(r.text))
