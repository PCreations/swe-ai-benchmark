"""Acceptance tests for problems reported by QA (checkpoint 5, round 2).

Round 1 fixed the admin-port-busy and default-backend persistence
hypotheses, yet QA reported the very same five failures.  They are
consistent with persisted API state being tied to the *templates
directory*: with the embedded backend the store file
``.hmock_store.json`` is written inside ``HM_TEMPLATES_DIR``.

- "restart preserves fs and sets after delete all" (404 after restart):
  QA's restart starts a new instance from the same working directory and
  environment, with the same filesystem mocks written to a fresh templates
  directory.  The persisted set lived in the old templates directory and is
  lost -> 404.

- Checkpoint 1/3/4 regressions (404, missing log entry, no webhook): an
  earlier scenario's API-added mocks are written into a templates directory
  that a later, unrelated scenario (other working directory, i.e. another
  instance) reuses for its own filesystem mocks.  The stale persisted mocks
  override the later scenario's filesystem mocks with the same key, so its
  requests are no longer matched.  Mock *sources* must not be polluted with
  program state: the templates directory is input only.
"""
import json
import shutil

from test_admin_api import _file, _mock, _start, _wait_404, _wait_body
from test_qa_cp5_round1 import VALUES_CONDITION, _entries, capture  # noqa: F401
from test_redis_and_send_http import _beh, _mocks, _reply


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _listing(path):
    return sorted(p.relative_to(path).as_posix() for p in path.rglob("*"))


def _pollute(hmock, shared, items):
    """Run an earlier scenario on `shared` that adds API mocks, then stop it."""
    first = hmock({}, env={"HM_TEMPLATES_DIR": str(shared)})
    first.wait_admin()
    r = first.admin("POST", "/api/v1/templates", items)
    assert r.status == 200, first.logs()
    first.stop()


def _reuse(hmock, shared, files, env=None):
    """Later scenario (own working directory) reusing the templates dir."""
    for p in list(shared.glob("*.yaml")) + list(shared.glob("*.yml")):
        p.unlink()
    for rel, content in files.items():
        (shared / rel).write_text(content)
    e = {"HM_TEMPLATES_DIR": str(shared)}
    e.update(env or {})
    srv = hmock({}, env=e)
    srv.wait_admin()
    return srv


# --------------------------------------------------------------------------
# admin mutations do not write into the templates directory
# --------------------------------------------------------------------------

def test_admin_mutations_do_not_write_into_templates_dir(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs", "/fs", "fs"))})
    before = _listing(srv.templates)
    assert srv.admin("POST", "/api/v1/templates", [_mock("b", "/b", "B")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/s", [_mock("s", "/s", "S")]).status == 200
    _wait_body(srv, "/b", "B")
    _wait_body(srv, "/s", "S")
    assert _listing(srv.templates) == before


# --------------------------------------------------------------------------
# restart with the filesystem mocks in a fresh templates directory
# --------------------------------------------------------------------------

def test_restart_preserves_fs_and_sets_after_delete_all_fresh_templates_dir(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs", "/fs", "fs"))})
    assert srv.admin("POST", "/api/v1/templates", [_mock("base", "/base", "B")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/s1",
                     [_mock("s1m", "/s1m", "set")]).status == 200
    _wait_body(srv, "/base", "B")
    _wait_body(srv, "/s1m", "set")
    assert srv.admin("DELETE", "/api/v1/templates").status == 204
    _wait_404(srv, "/base")
    srv.stop()

    # Same instance (working directory, ports, environment); the same
    # filesystem mocks are deployed to a new templates directory.
    fresh = srv.tmp_path / "templates-redeployed"
    shutil.copytree(srv.templates, fresh, ignore=shutil.ignore_patterns(".*"))
    srv.env["HM_TEMPLATES_DIR"] = str(fresh)
    srv.start()
    srv.wait_admin()
    _wait_body(srv, "/fs", "fs")
    _wait_body(srv, "/s1m", "set")
    assert srv.request("GET", "/base").status == 404


# --------------------------------------------------------------------------
# earlier-checkpoint scenarios after an unrelated scenario added API mocks
# --------------------------------------------------------------------------

def test_http_log_required_fields_after_other_instance_added_mocks(hmock, tmp_path):
    shared = tmp_path / "shared-templates"
    shared.mkdir()
    _pollute(hmock, shared, [_mock("echo", "/other-echo", "stale")])
    srv = _reuse(hmock, shared, {
        "m.yaml": _mocks(_beh("echo", "/echo", [_reply("got {{ .HTTPBody }}")]))})
    r = srv.request("POST", "/echo", body=b"ping")
    assert (r.status, r.text) == (200, "got ping"), srv.logs()
    entry = next((e for e in _entries(srv)
                  if e.get("http_path") == "/echo" and e.get("http_res") == "got ping"), None)
    assert entry is not None, srv.logs()
    assert entry["http_method"] == "POST"
    assert entry["http_req"] == "ping"


def test_normalizes_whitespace_after_other_instance_added_mocks(hmock, tmp_path):
    shared = tmp_path / "shared-templates"
    shared.mkdir()
    _pollute(hmock, shared, [_mock("ws", "/other-ws", "stale", method="POST")])
    srv = _reuse(hmock, shared, {"m.yaml": (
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


def test_send_http_no_body_after_other_instance_added_mocks(hmock, tmp_path, capture):
    shared = tmp_path / "shared-templates"
    shared.mkdir()
    _pollute(hmock, shared, [_mock("nobody", "/other-trigger", "stale", method="POST")])
    srv = _reuse(hmock, shared, {"m.yaml": _mocks(
        _beh("nobody", "/trigger", [
            {"send_http": {"url": capture.base + "/webhook", "method": "POST"}},
            _reply("sent"),
        ]),
    )})
    r = srv.request("POST", "/trigger")
    assert (r.status, r.text) == (200, "sent"), srv.logs()
    reqs = capture.wait_for(1)
    assert len(reqs) >= 1, srv.logs()
    assert reqs[0]["body"] == b""


def test_values_in_expect_condition_after_other_instance_added_mocks(hmock, tmp_path):
    shared = tmp_path / "shared-templates"
    shared.mkdir()
    _pollute(hmock, shared, [_mock("prod-check", "/other-secured", "stale")])
    srv = _reuse(hmock, shared, {"m.yaml": VALUES_CONDITION})
    r = srv.request("GET", "/secured", headers={"X-Token": "prod-secret-123"})
    assert (r.status, r.text) == (200, "authorized"), srv.logs()
    r = srv.admin("GET", "/api/v1/templates")
    assert r.status == 200
    assert "stale" not in json.dumps(json.loads(r.text))
