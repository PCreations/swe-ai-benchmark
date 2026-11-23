"""Acceptance tests for QA round 1 findings on checkpoint 5.

QA scenario "restart preserves fs and sets after delete all" got a 404 after a
process restart. Persisted API mocks / template sets must survive a restart.
The current implementation stores them in a file *inside the templates
directory*, so a deployment that re-provisions the filesystem templates (same
working directory, same mock files, freshly written templates directory)
loses every template set. These tests restart `python hmock.py` in the same
working directory and check that the filesystem mock and the template set are
both still served, while the deleted base API mock stays gone.

QA round 3 (checkpoint 6) correction: the memory Redis backend is an
embedded, per-process store; persisting it implicitly to a shared file made
API mocks of one instance leak into unrelated instances (the checkpoint 1-3
regressions). Persistence across restarts of the memory backend now uses an
explicit store file (HM_ADMIN_STORE_FILE); see also test_qa_cp6_round3.py
for restarts against an external Redis server.
"""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HMOCK = ROOT / "hmock.py"
TIMEOUT = 15.0

FS_YAML = """- key: fs-mock
  kind: Behavior
  expect:
    http:
      method: GET
      path: /fs
  actions:
    - reply_http:
        status_code: 200
        headers:
          Content-Type: text/plain
        body: from-fs
"""


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_port(proc, port):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _req(port, method, path, body=None):
    headers = {}
    if body is not None:
        body = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8", "replace")
    finally:
        conn.close()


def _behavior(key, path, body):
    return {
        "key": key,
        "kind": "Behavior",
        "expect": {"http": {"method": "GET", "path": path}},
        "actions": [{"reply_http": {"status_code": 200,
                                    "headers": {"Content-Type": "text/plain"},
                                    "body": body}}],
    }


class Proc:
    def __init__(self, cwd, tdir, log_path, store=None, extra_env=None):
        self.port = _free_port()
        self.admin = _free_port()
        env = dict(os.environ)
        for k in ("HM_LOG_LEVEL", "HM_ADMIN_STORE_FILE", "HM_ADMIN_HTTP_ENABLED"):
            env.pop(k, None)
        env.update({
            "HM_HTTP_PORT": str(self.port), "HM_HTTP_HOST": "127.0.0.1",
            "HM_ADMIN_HTTP_PORT": str(self.admin), "HM_ADMIN_HTTP_HOST": "127.0.0.1",
            "HM_TEMPLATES_DIR": str(tdir), "HM_REDIS_TYPE": "memory",
            "PYTHONUNBUFFERED": "1",
        })
        if store is not None:
            env["HM_ADMIN_STORE_FILE"] = str(store)
        if extra_env:
            env.update(extra_env)
        self.log_path = log_path
        with open(log_path, "wb") as f:
            self.proc = subprocess.Popen([sys.executable, str(HMOCK)], cwd=str(cwd),
                                         env=env, stdin=subprocess.DEVNULL,
                                         stdout=f, stderr=subprocess.STDOUT)
        ok = _wait_port(self.proc, self.port) and _wait_port(self.proc, self.admin)
        if not ok:
            self.stop()
            raise AssertionError("hmock did not start:\n" + log_path.read_text())

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)


def _write_templates(tdir):
    if tdir.exists():
        shutil.rmtree(tdir)
    tdir.mkdir()
    (tdir / "mocks.yaml").write_text(FS_YAML, encoding="utf-8")


def _populate_and_delete_all(p):
    assert _req(p.admin, "POST", "/api/v1/templates",
                [_behavior("api-mock", "/api", "from-api")])[0] == 200
    assert _req(p.admin, "POST", "/api/v1/template_sets/s1",
                [_behavior("set-mock", "/set", "from-set")])[0] == 200
    assert _req(p.admin, "DELETE", "/api/v1/templates")[0] == 204


def _check_after_restart(p):
    assert _req(p.port, "GET", "/fs") == (200, "from-fs")
    assert _req(p.port, "GET", "/set") == (200, "from-set")
    assert _req(p.port, "GET", "/api")[0] == 404
    status, data = _req(p.admin, "GET", "/api/v1/templates")
    assert status == 200
    keys = [m.get("key") for m in json.loads(data)]
    assert "fs-mock" in keys and "set-mock" in keys and "api-mock" not in keys


def test_restart_same_templates_dir_preserves_fs_and_sets_after_delete_all(tmp_path):
    tdir = tmp_path / "templates"
    _write_templates(tdir)
    p = Proc(tmp_path, tdir, tmp_path / "run1.log", store=tmp_path / "store.json")
    try:
        _populate_and_delete_all(p)
    finally:
        p.stop()
    p = Proc(tmp_path, tdir, tmp_path / "run2.log", store=tmp_path / "store.json")
    try:
        _check_after_restart(p)
    finally:
        p.stop()


def test_restart_with_reprovisioned_templates_dir_preserves_sets(tmp_path):
    # Same working directory, same filesystem mocks, but the templates
    # directory is written afresh before the restart (as a deployment does).
    tdir = tmp_path / "templates"
    _write_templates(tdir)
    p = Proc(tmp_path, tdir, tmp_path / "run1.log", store=tmp_path / "store.json")
    try:
        _populate_and_delete_all(p)
    finally:
        p.stop()
    _write_templates(tdir)
    p = Proc(tmp_path, tdir, tmp_path / "run2.log", store=tmp_path / "store.json")
    try:
        _check_after_restart(p)
    finally:
        p.stop()
