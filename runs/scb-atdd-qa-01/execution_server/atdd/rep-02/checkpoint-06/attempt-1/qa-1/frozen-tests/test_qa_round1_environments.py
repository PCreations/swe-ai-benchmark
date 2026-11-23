"""QA round 1 (checkpoint 6): duplicate environment status and caching with
default (never-mode) environments."""
import shlex


def _create(srv, body):
    status, _, resp = srv.create_env(body)
    assert status == 201, (status, resp)
    return resp


def test_create_duplicate_environment_returns_404(server):
    _create(server, {"name": "qa1-dup", "files": {"a.txt": "x"}})
    status, hdrs, body = server.create_env({"name": "qa1-dup", "files": {"a.txt": "y"}})
    assert status == 404, (status, body)
    assert "application/json" in (hdrs.get("Content-Type") or "")
    assert isinstance(body, dict) and isinstance(body.get("error"), str) and body["error"]
    assert body.get("code") == "ENVIRONMENT_EXISTS", body


def test_duplicate_environment_with_different_mode_returns_404(server):
    _create(server, {"name": "qa1-dup-mode", "concurrency_mode": "fork"})
    status, _, body = server.create_env({"name": "qa1-dup-mode", "concurrency_mode": "base"})
    assert status == 404, (status, body)


def test_env_vars_cache_hit_in_default_mode_environment(server, tmp_path):
    """Caching (checkpoint 5) still applies with an environment in the default
    concurrency mode when the request and environment state are unchanged."""
    _create(server, {"name": "qa1-cache-default"})
    counter = shlex.quote(str(tmp_path / "count"))
    req = {
        "command": f'echo run >> {counter}; echo "$GREETING"',
        "env": {"GREETING": "hello"},
        "environment": "qa1-cache-default",
    }
    status, _, first = server.execute_raw(req)
    assert status == 201, (status, first)
    assert first["cached"] is False
    assert first["stdout"] == "hello\n"
    status, _, second = server.execute_raw(req)
    assert status == 201, (status, second)
    assert second["cached"] is True
    assert second["stdout"] == "hello\n"
    assert (tmp_path / "count").read_text().splitlines() == ["run"]


def test_env_vars_cache_hit_in_explicit_never_mode_environment(server):
    _create(server, {"name": "qa1-cache-never", "concurrency_mode": "never",
                     "files": {"cfg.txt": "v1"}})
    req = {"command": "cat cfg.txt; echo $X", "env": {"X": "1"},
           "environment": "qa1-cache-never"}
    status, _, first = server.execute_raw(req)
    assert status == 201 and first["cached"] is False, first
    status, _, second = server.execute_raw(req)
    assert status == 201, second
    assert second["cached"] is True
    assert second["stdout"] == first["stdout"] == "v11\n"
