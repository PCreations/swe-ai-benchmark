"""Acceptance tests for QA round 2 findings on checkpoint 5.

QA reported regressions in checkpoints 1-3 (HTTP log fields, helper
functions answering 500, send_http without body not delivered) together with
the checkpoint-5 restart scenario. All of those QA scenarios start
`python hmock.py` from one shared working directory, each with its own fresh
templates directory. The round-1 fix stores API-added mocks and template sets
in a file in the *working directory*, so mocks posted by one independent
instance (another templates directory) leak into every later instance started
from that directory and override its filesystem mocks (last loaded wins),
turning their responses into 500s / wrong replies.

These tests start one instance, post API mocks and a template set, stop it,
then start a *different* instance (different templates directory and
different working directory) and check that only its own filesystem mocks are
served.

QA round 3 correction: the original version used the *same* working directory
for both instances. That demanded isolation per templates directory, which the
specification does not define and which contradicts the QA scenario "restart
preserves fs and sets after delete all" (a restarted process must still see
its persisted template sets, see test_qa_cp5_round3.py). Independent instances
are now told apart by working directory.
"""
import json

from test_qa_cp5_round1 import Proc, _req

FS_HELPERS_YAML = r"""- key: helpers
  kind: Behavior
  expect:
    http:
      method: POST
      path: /helpers
  actions:
    - reply_http:
        status_code: 200
        headers:
          Content-Type: text/plain
        body: >-
          {{ gJsonPath "user.name" .HTTPBody }}|{{ hmacSHA256 "k" "d" }}|{{ len (regexFindAllSubmatch `(\w+)-(\d+)` "abc-12") }}
- key: logme
  kind: Behavior
  expect:
    http:
      method: GET
      path: /log
  actions:
    - reply_http:
        status_code: 200
        headers:
          Content-Type: text/plain
        body: fs-log
"""

LEAKY = [
    {
        "key": "helpers",
        "kind": "Behavior",
        "expect": {"http": {"method": "POST", "path": "/helpers"}},
        "actions": [{"reply_http": {"status_code": 500, "body": "leaked-api"}}],
    },
]
LEAKY_SET = [
    {
        "key": "logme",
        "kind": "Behavior",
        "expect": {"http": {"method": "GET", "path": "/log"}},
        "actions": [{"reply_http": {"status_code": 500, "body": "leaked-set"}}],
    },
]


def _run_leaking_instance(cwd, tdir, log):
    tdir.mkdir()
    p = Proc(cwd, tdir, log)
    try:
        assert _req(p.admin, "POST", "/api/v1/templates", LEAKY)[0] == 200
        assert _req(p.admin, "POST", "/api/v1/template_sets/leak", LEAKY_SET)[0] == 200
    finally:
        p.stop()


def _start_fresh_instance(cwd, tdir, log):
    tdir.mkdir()
    (tdir / "mocks.yaml").write_text(FS_HELPERS_YAML, encoding="utf-8")
    return Proc(cwd, tdir, log)


def test_helpers_of_new_instance_not_overridden_by_other_instance_mocks(tmp_path):
    cwd_a, cwd_b = tmp_path / "cwd_a", tmp_path / "cwd_b"
    cwd_a.mkdir()
    cwd_b.mkdir()
    _run_leaking_instance(cwd_a, tmp_path / "templates_a", tmp_path / "a.log")
    p = _start_fresh_instance(cwd_b, tmp_path / "templates_b", tmp_path / "b.log")
    try:
        status, body = _req(p.port, "POST", "/helpers", {"user": {"name": "bob"}})
        assert status == 200, body
        parts = body.split("|")
        assert parts[0] == "bob"
        assert len(parts[1]) == 64
        assert parts[2] == "3"
    finally:
        p.stop()


def test_template_set_of_other_instance_does_not_leak(tmp_path):
    cwd_a, cwd_b = tmp_path / "cwd_a", tmp_path / "cwd_b"
    cwd_a.mkdir()
    cwd_b.mkdir()
    _run_leaking_instance(cwd_a, tmp_path / "templates_a", tmp_path / "a.log")
    p = _start_fresh_instance(cwd_b, tmp_path / "templates_b", tmp_path / "b.log")
    try:
        assert _req(p.port, "GET", "/log") == (200, "fs-log")
        status, data = _req(p.admin, "GET", "/api/v1/templates")
        assert status == 200
        mocks = json.loads(data)
        bodies = json.dumps(mocks)
        assert "leaked-api" not in bodies and "leaked-set" not in bodies
    finally:
        p.stop()
