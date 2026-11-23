"""Acceptance tests for problems reported by QA (checkpoint 6, round 3).

"restart preserves fs and sets after delete all" still fails (404 after the
restart).  With the embedded backend, the persisted API state is written to
``.hmock_store-<hash>.json`` in the process *working directory*.  The
working directory is not part of the instance's configuration: a harness
or supervisor may restart the same instance (same templates directory and
environment) from another working directory, e.g. a fresh temporary
directory per process.  The restarted process then does not find the
template set it persisted, and the set mock answers 404.

The checkpoint 1/3/4 regressions are not reproduced here: no mechanism
found in the code makes them fail without contradicting earlier acceptance
tests (see the round report).
"""
from test_admin_api import _file, _mock, _wait_404, _wait_body


def _start_in(srv, cwd):
    cwd.mkdir(parents=True, exist_ok=True)
    srv.tmp_path = cwd  # working directory of the process; logs stay put
    srv.start()
    srv.wait_admin()
    return srv


def test_restart_from_other_working_directory_preserves_fs_and_sets_after_delete_all(
        hmock, tmp_path):
    srv = hmock({"m.yaml": _file(_mock("fs", "/fs", "fs"))}, start=False)
    _start_in(srv, tmp_path / "cwd-first")
    assert srv.admin("POST", "/api/v1/templates", [_mock("base", "/base", "B")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/s1",
                     [_mock("s1m", "/s1m", "set")]).status == 200
    _wait_body(srv, "/base", "B")
    _wait_body(srv, "/s1m", "set")
    assert srv.admin("DELETE", "/api/v1/templates").status == 204
    _wait_404(srv, "/base")
    srv.stop()

    # Same instance (templates directory, ports, environment), restarted
    # from another working directory.
    _start_in(srv, tmp_path / "cwd-second")
    r = srv.request("GET", "/fs")
    assert (r.status, r.text) == (200, "fs"), srv.logs()
    _wait_body(srv, "/s1m", "set")
    assert srv.request("GET", "/base").status == 404


def test_restart_from_other_working_directory_preserves_api_templates(hmock, tmp_path):
    srv = hmock({"m.yaml": _file(_mock("fs", "/fs", "fs"))}, start=False)
    _start_in(srv, tmp_path / "cwd-first")
    assert srv.admin("POST", "/api/v1/templates", [_mock("base", "/base", "B")]).status == 200
    _wait_body(srv, "/base", "B")
    srv.stop()

    _start_in(srv, tmp_path / "cwd-second")
    _wait_body(srv, "/fs", "fs")
    _wait_body(srv, "/base", "B")
