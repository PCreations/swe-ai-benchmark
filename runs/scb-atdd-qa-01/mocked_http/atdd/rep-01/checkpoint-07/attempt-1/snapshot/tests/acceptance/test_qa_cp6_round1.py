"""Acceptance tests for problems reported by QA (checkpoint 6, round 1).

- "restart preserves fs and sets after delete all" (404 after restart):
  the embedded store file is named after a digest that includes the HTTP and
  admin *ports*.  A test harness typically allocates fresh free ports every
  time it starts a process, so "restarting" the instance (same working
  directory, same templates directory with the same mocks) binds other
  ports, looks for another store file and loses the template set -> 404.
  Ports are transport details, not part of the instance's mock state: a
  restart on new ports must still find the persisted set.  (Isolation from
  *unrelated* instances, covered by test_qa_cp5_round3, relies on their
  different filesystem mocks and is not affected.)
"""
from conftest import _free_port
from test_admin_api import _file, _mock, _start, _wait_404, _wait_body


def _restart_on_new_ports(srv):
    srv.stop()
    old = {srv.port, srv.admin_port}
    port = _free_port()
    while port in old:
        port = _free_port()
    admin_port = _free_port()
    while admin_port in old or admin_port == port:
        admin_port = _free_port()
    srv.port, srv.admin_port = port, admin_port
    srv.env["HM_HTTP_PORT"] = str(port)
    srv.env["HM_ADMIN_HTTP_PORT"] = str(admin_port)
    srv.start()
    srv.wait_admin()
    return srv


def test_restart_on_new_ports_preserves_fs_and_sets_after_delete_all(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs", "/fs", "fs"))})
    assert srv.admin("POST", "/api/v1/templates", [_mock("base", "/base", "B")]).status == 200
    assert srv.admin("POST", "/api/v1/template_sets/s1",
                     [_mock("s1m", "/s1m", "set")]).status == 200
    _wait_body(srv, "/base", "B")
    _wait_body(srv, "/s1m", "set")
    assert srv.admin("DELETE", "/api/v1/templates").status == 204
    _wait_404(srv, "/base")

    _restart_on_new_ports(srv)
    r = srv.request("GET", "/fs")
    assert (r.status, r.text) == (200, "fs"), srv.logs()
    _wait_body(srv, "/s1m", "set")
    assert srv.request("GET", "/base").status == 404


def test_restart_on_new_ports_preserves_api_templates(hmock):
    srv = _start(hmock, {"m.yaml": _file(_mock("fs", "/fs", "fs"))})
    assert srv.admin("POST", "/api/v1/templates", [_mock("keep", "/keep", "K")]).status == 200
    _wait_body(srv, "/keep", "K")

    _restart_on_new_ports(srv)
    _wait_body(srv, "/keep", "K")
    assert srv.request("GET", "/fs").text == "fs"
