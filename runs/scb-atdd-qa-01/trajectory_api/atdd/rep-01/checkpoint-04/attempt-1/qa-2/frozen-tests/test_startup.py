import subprocess

from conftest import Client, _free_port, start_server, stop_server


def test_ready_line(server):
    assert server["line"] == f"READY agent_trajectories_api 127.0.0.1 {server['port']}"


def test_default_address_with_port():
    port = _free_port()
    proc, line = start_server(port, extra_args=["--port", str(port)])
    try:
        assert line == f"READY agent_trajectories_api 0.0.0.0 {port}"
        r = Client("127.0.0.1", port).get("/trajectories")
        assert r.status == 200
        assert r.json == {"items": [], "next_cursor": None}
    finally:
        stop_server(proc)
