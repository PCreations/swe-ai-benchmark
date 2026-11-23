"""Acceptance tests for problems reported by QA (checkpoint 6, round 2).

The five failures (restart after delete all, and the checkpoint 1/3/4
regressions) all show filesystem mocks that are not served (404, missing
log entry, missing webhook).  Checkpoint 6 adds hot reload, which is on by
default: mocks can be created in the templates directory *after* the
process started.

The embedded store identifies an instance by the filesystem mocks it found
*at startup* and never re-evaluates that identity.  With hot reload this
breaks in both directions:

- "restart preserves fs and sets after delete all": an instance starts
  with an empty templates directory, its filesystem mock is created
  afterwards (hot reload), a set is added through the admin API, base
  templates are deleted, the process is restarted.  The restarted process
  sees the filesystem mock at startup, computes another identity and does
  not find the set it persisted -> 404.

- Checkpoint 1/3/4 scenarios: an earlier, unrelated scenario started from
  the same (shared) working directory with an empty templates directory and
  left a template set behind.  A later scenario that also starts empty and
  creates its mock files through hot reload inherits that set; set mocks
  that share a key with its filesystem mocks override them -> 404.

The persisted state must follow the instance's current filesystem mocks:
the restarted instance (same mocks) must find its set again, and an
instance whose mocks differ from the earlier scenario's must not inherit
its leftovers.
"""
import json
import time

from test_admin_api import RELOAD_WAIT, _file, _mock, _wait_404, _wait_body
from test_qa_cp5_round1 import VALUES_CONDITION, _entries, capture  # noqa: F401
from test_redis_and_send_http import _beh, _mocks, _reply

WS_BODY = (
    "- key: ws\n"
    "  expect:\n"
    "    http:\n"
    "      method: POST\n"
    "      path: /wsbody\n"
    "  actions:\n"
    "    - reply_http:\n"
    "        status_code: 200\n"
    "        body: \"{{ if\\n\\teq .HTTPBody \\\"hi\\\" }}\\n\\thello\\tworld\\n{{ end }}\"\n"
)


def _start_empty(hmock, cwd):
    """Start an instance with an empty templates directory from `cwd`."""
    srv = hmock({}, start=False)
    srv.tmp_path = cwd  # working directory only; logs stay private
    srv.start()
    srv.wait_admin()
    return srv


def _poll(srv, method, path, pred, headers=None, body=None):
    deadline = time.monotonic() + RELOAD_WAIT
    while True:
        r = srv.request(method, path, headers=headers, body=body)
        if pred(r) or time.monotonic() > deadline:
            return r
        time.sleep(0.1)


def _shared(tmp_path):
    cwd = tmp_path / "shared-cwd"
    cwd.mkdir()
    return cwd


def _earlier_scenario(hmock, cwd, set_items):
    """Unrelated scenario: empty templates dir, leaves a set behind."""
    first = _start_empty(hmock, cwd)
    r = first.admin("POST", "/api/v1/template_sets/leftover", set_items)
    assert r.status == 200, first.logs()
    first.stop()


# --------------------------------------------------------------------------
# restart after the filesystem mock was created through hot reload
# --------------------------------------------------------------------------

def test_restart_preserves_hot_reloaded_fs_and_sets_after_delete_all(hmock, tmp_path):
    cwd = _shared(tmp_path)
    srv = _start_empty(hmock, cwd)
    (srv.templates / "m.yaml").write_text(_file(_mock("fs", "/fs", "fs")))
    _wait_body(srv, "/fs", "fs")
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


# --------------------------------------------------------------------------
# earlier-checkpoint scenarios whose files are created after startup, after
# an unrelated empty-directory scenario left a set in the shared cwd
# --------------------------------------------------------------------------

def test_http_log_required_fields_hot_reloaded_after_leftover_set(hmock, tmp_path):
    cwd = _shared(tmp_path)
    _earlier_scenario(hmock, cwd, [_mock("echo", "/elsewhere", "stale")])
    srv = _start_empty(hmock, cwd)
    (srv.templates / "m.yaml").write_text(
        _mocks(_beh("echo", "/echo", [_reply("got {{ .HTTPBody }}")])))
    r = _poll(srv, "POST", "/echo", lambda r: r.status == 200, body=b"ping")
    assert (r.status, r.text) == (200, "got ping"), srv.logs()
    # Polling while the hot reload is pending legitimately logs 404 requests
    # on /echo; the entry under test is the one of the matched request.
    entry = next((e for e in _entries(srv) if e.get("http_path") == "/echo"
                  and e.get("http_status") == 200), None)
    assert entry is not None, srv.logs()
    assert entry["http_method"] == "POST"
    assert entry["http_req"] == "ping"
    assert entry["http_res"] == "got ping"
    assert entry.get("key") == "echo"


def test_normalizes_whitespace_hot_reloaded_after_leftover_set(hmock, tmp_path):
    cwd = _shared(tmp_path)
    _earlier_scenario(hmock, cwd, [_mock("ws", "/elsewhere", "stale", method="POST")])
    srv = _start_empty(hmock, cwd)
    (srv.templates / "m.yaml").write_text(WS_BODY)
    r = _poll(srv, "POST", "/wsbody", lambda r: r.status == 200, body=b"hi")
    assert r.status == 200, srv.logs()
    assert r.text == "  hello world "


def test_send_http_no_body_hot_reloaded_after_leftover_set(hmock, tmp_path, capture):
    cwd = _shared(tmp_path)
    _earlier_scenario(hmock, cwd, [_mock("nobody", "/elsewhere", "stale", method="POST")])
    srv = _start_empty(hmock, cwd)
    (srv.templates / "m.yaml").write_text(_mocks(
        _beh("nobody", "/trigger", [
            {"send_http": {"url": capture.base + "/webhook", "method": "POST"}},
            _reply("sent"),
        ]),
    ))
    r = _poll(srv, "POST", "/trigger", lambda r: r.status == 200)
    assert (r.status, r.text) == (200, "sent"), srv.logs()
    reqs = capture.wait_for(1)
    assert len(reqs) >= 1, srv.logs()
    assert reqs[0]["path"] == "/webhook"
    assert reqs[0]["body"] == b""


def test_values_in_expect_condition_hot_reloaded_after_leftover_set(hmock, tmp_path):
    cwd = _shared(tmp_path)
    _earlier_scenario(hmock, cwd, [_mock("prod-check", "/elsewhere", "stale")])
    srv = _start_empty(hmock, cwd)
    (srv.templates / "m.yaml").write_text(VALUES_CONDITION)
    hdr = {"X-Token": "prod-secret-123"}
    r = _poll(srv, "GET", "/secured", lambda r: r.status == 200, headers=hdr)
    assert (r.status, r.text) == (200, "authorized"), srv.logs()
    assert srv.request("GET", "/secured", headers={"X-Token": "nope"}).status == 404
