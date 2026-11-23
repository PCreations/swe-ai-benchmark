"""Acceptance tests for QA round 1 findings on checkpoint 6.

1. QA's omctl scenarios run the CLI as its own script (`python <omctl>`),
   not as a sub-command of hmock.py; there was no such script. `omctl.py`
   (and an extension-less `omctl`) next to hmock.py must provide the CLI.

2. Regressions in checkpoints 1-3 and the checkpoint-5 restart scenario: QA
   starts all its instances from one shared working directory. API mocks
   persisted there by one instance leaked into unrelated instances (other
   filesystem mocks) and overrode their mocks. Persisted state must only be
   picked up by a restart of the same deployment (same filesystem mocks).
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_cp6_omctl import NO_PROXY_ENV, _make_dir, _mock, _payload_keys, fake_admin  # noqa: F401
from test_qa_cp5_round1 import Proc, _behavior, _req

ROOT = Path(__file__).resolve().parents[2]


def _run(script, args, cwd):
    env = dict(os.environ)
    env.update(NO_PROXY_ENV)
    try:
        return subprocess.run([sys.executable, str(ROOT / script)] + list(args),
                              cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=15)
    except subprocess.TimeoutExpired as e:
        pytest.fail("omctl did not finish: %r" % (e.output,))


@pytest.mark.parametrize("script", ["omctl.py", "omctl"])
def test_standalone_omctl_push_recursive_and_set(tmp_path, fake_admin, script):  # noqa: F811
    admin = fake_admin(200)
    d = _make_dir(tmp_path / "tpl", {
        "a.yaml": _mock("one", "/one", "1"),
        "sub/b.yml": _mock("two", "/two", "2"),
    })
    r = _run(script, ["push", "-d", str(d), "-u", admin.url], tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    r = _run(script, ["push", "--directory", str(d), "--url", admin.url,
                      "--set-key", "s1"], tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert [q["path"] for q in admin.requests] == [
        "/api/v1/templates", "/api/v1/template_sets/s1"]
    for q in admin.requests:
        assert q["method"] == "POST"
        assert q["headers"]["content-type"].startswith("application/yaml")
        assert sorted(_payload_keys(q["body"])) == ["one", "two"]


def test_standalone_omctl_delete(tmp_path, fake_admin):  # noqa: F811
    admin = fake_admin(204)
    r = _run("omctl.py", ["delete", "-u", admin.url, "-k", "s1"], tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert [(q["method"], q["path"]) for q in admin.requests] == [
        ("DELETE", "/api/v1/template_sets/s1")]


def _fs(key, path, body):
    return _mock(key, path, body)


def test_api_mocks_of_other_instance_in_same_cwd_do_not_leak(tmp_path):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    ta = _make_dir(tmp_path / "ta", {"m.yaml": _fs("helper", "/h", "fs-a")})
    p = Proc(cwd, ta, tmp_path / "a.log")
    try:
        assert _req(p.admin, "POST", "/api/v1/templates",
                    [_behavior("helper-b", "/h", "leaked-api")])[0] == 200
        assert _req(p.admin, "POST", "/api/v1/template_sets/s1",
                    [_behavior("shared", "/x", "leaked-set")])[0] == 200
    finally:
        p.stop()
    tb = _make_dir(tmp_path / "tb", {"m.yaml": _fs("shared", "/x", "own")})
    p = Proc(cwd, tb, tmp_path / "b.log")
    try:
        assert _req(p.port, "GET", "/x") == (200, "own")
        assert _req(p.port, "GET", "/h")[0] == 404
    finally:
        p.stop()
