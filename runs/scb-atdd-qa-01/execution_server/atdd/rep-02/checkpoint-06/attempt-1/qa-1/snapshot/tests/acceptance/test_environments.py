"""Checkpoint 6: persistent environments with concurrency modes.

Concurrency tests are made deterministic by having the long-running execution
touch a marker file at an absolute path (pytest tmp_path, outside the
environment) before sleeping; the test waits for the marker before sending the
concurrent request, so it is known that the first execution is in progress.
"""
import shlex
import threading
import time

import pytest

LONG_SLEEP = 4
MARKER_WAIT = 20.0


def _create(srv, body):
    status, hdrs, resp = srv.create_env(body)
    assert status == 201, (status, resp)
    assert "application/json" in (hdrs.get("Content-Type") or "")
    return resp


def _run(srv, body, timeout=30):
    status, hdrs, resp = srv.execute_raw(body, timeout=timeout)
    assert status == 201, (status, resp)
    return resp


def _assert_error(status, hdrs, body, expected_status=None, code=None):
    if expected_status is None:
        assert 400 <= status < 500, (status, body)
    else:
        assert status == expected_status, (status, body)
    assert "application/json" in (hdrs.get("Content-Type") or "")
    assert isinstance(body, dict)
    assert isinstance(body.get("error"), str) and body["error"]
    assert isinstance(body.get("code"), str) and body["code"]
    if code is not None:
        assert body["code"] == code, body


class Background:
    """Run an execute request in a thread; result available after join()."""

    def __init__(self, srv, body, timeout=40):
        self.result = None
        self.exc = None

        def target():
            try:
                self.result = srv.execute_raw(body, timeout=timeout)
            except BaseException as e:  # pragma: no cover - surfaced in join
                self.exc = e

        self.thread = threading.Thread(target=target, daemon=True)
        self.thread.start()

    def join(self, timeout=40):
        self.thread.join(timeout)
        assert not self.thread.is_alive(), "background request did not finish"
        if self.exc is not None:
            raise self.exc
        return self.result


def _wait_for(path):
    deadline = time.monotonic() + MARKER_WAIT
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.05)
    pytest.fail("long-running execution never started")


def _hold_cmd(marker, then=""):
    m = shlex.quote(str(marker))
    tail = f" && {then}" if then else ""
    return f"touch {m} && sleep {LONG_SLEEP}{tail}"


# ---------------------------------------------------------------- creation

def test_create_plain_text_files(server):
    resp = _create(server, {
        "name": "create-plain",
        "concurrency_mode": "never",
        "files": {"counter.txt": "0", "dir/u.txt": "héllo"},
    })
    assert resp["name"] == "create-plain"
    assert resp["concurrency_mode"] == "never"
    assert resp["files"] == {
        "counter.txt": {"written_bytes": 1},
        "dir/u.txt": {"written_bytes": len("héllo".encode())},
    }


def test_create_default_mode_is_never(server):
    resp = _create(server, {"name": "create-default-mode", "files": {"a.txt": "x"}})
    assert resp["concurrency_mode"] == "never"


def test_create_without_files(server):
    resp = _create(server, {"name": "create-nofiles", "concurrency_mode": "base"})
    assert resp["name"] == "create-nofiles"
    assert resp["concurrency_mode"] == "base"
    assert resp["files"] == {}
    out = _run(server, {"command": "ls -A", "environment": "create-nofiles"})
    assert out["stdout"] == ""


@pytest.mark.parametrize("mode", ["fork", "base", "never"])
def test_create_each_mode_echoed(server, mode):
    resp = _create(server, {"name": f"create-mode-{mode}", "concurrency_mode": mode})
    assert resp["concurrency_mode"] == mode


def test_create_structured_files_written_bytes_match_disk(server):
    files = {
        "config.yaml": {"dsn": "sqlite:///db.sqlite", "mode": "full"},
        "seed.jsonl": [{"id": 1}, {"id": 2}],
        "table.csv.gz": {"b": [True, False], "a": [1, 2]},
    }
    resp = _create(server, {"name": "create-structured", "concurrency_mode": "never", "files": files})
    assert set(resp["files"]) == set(files)
    for name in files:
        out = _run(server, {"command": f"wc -c < {name} | tr -d ' '", "environment": "create-structured"})
        assert out["exit_code"] == 0
        assert resp["files"][name] == {"written_bytes": int(out["stdout"].strip())}, name


def test_structured_files_serialized_in_environment(server):
    _create(server, {
        "name": "create-ser",
        "concurrency_mode": "base",
        "files": {"seed.jsonl": [{"id": 1}, {"id": 2}], "t.csv.gz": {"b": [1], "a": [2]}},
    })
    out = _run(server, {
        "command": "wc -l < seed.jsonl | tr -d ' '; gzip -dc t.csv.gz",
        "environment": "create-ser",
    })
    assert out["stdout"] == "2\na,b\n2,1\n"


def test_duplicate_name_rejected(server):
    _create(server, {"name": "dup-env", "files": {"a.txt": "first"}})
    status, hdrs, body = server.create_env({"name": "dup-env", "files": {"a.txt": "second"}})
    # The spec maps a duplicate environment to 404 ("does not exist/creates
    # duplicate environment"); QA round 1 confirmed 404 is expected, not 409.
    _assert_error(status, hdrs, body, expected_status=404, code="ENVIRONMENT_EXISTS")
    # original environment untouched
    out = _run(server, {"command": "cat a.txt", "environment": "dup-env"})
    assert out["stdout"] == "first"


@pytest.mark.parametrize("payload", [
    {"files": {"a.txt": "x"}},
    {"name": ""},
    {"name": 123},
    {"name": None},
    {"name": "bad-mode", "concurrency_mode": "sometimes"},
    {"name": "bad-mode-type", "concurrency_mode": 1},
    {"name": "bad-files-type", "files": ["a.txt"]},
    {"name": "bad-path-abs", "files": {"/etc/x.txt": "x"}},
    {"name": "bad-path-up", "files": {"../x.txt": "x"}},
    {"name": "bad-ser", "files": {"t.csv": 5}},
])
def test_invalid_create_rejected(server, payload):
    status, hdrs, body = server.create_env(payload)
    _assert_error(status, hdrs, body)


def test_invalid_create_body_not_object(server):
    status, hdrs, body = server.request("POST", "/v1/environment", raw='["x"]')
    _assert_error(status, hdrs, body)
    status, hdrs, body = server.request("POST", "/v1/environment", raw="{bad")
    _assert_error(status, hdrs, body)


def test_failed_create_does_not_register_name(server):
    status, hdrs, body = server.create_env({"name": "half-made", "files": {"../x": "x"}})
    _assert_error(status, hdrs, body)
    status, hdrs, body = server.execute_raw({"command": "true", "environment": "half-made"})
    _assert_error(status, hdrs, body, expected_status=404, code="ENVIRONMENT_NOT_FOUND")
    # the name is still available
    _create(server, {"name": "half-made", "files": {"ok.txt": "ok"}})


# ---------------------------------------------------------------- execute errors

def test_missing_environment_field(server):
    status, hdrs, body = server.execute_raw({"command": "echo hello"})
    _assert_error(status, hdrs, body, expected_status=400, code="MISSING_ENVIRONMENT")


@pytest.mark.parametrize("value", ["", None])
def test_empty_environment_field(server, value):
    status, hdrs, body = server.execute_raw({"command": "echo hello", "environment": value})
    _assert_error(status, hdrs, body, expected_status=400)


@pytest.mark.parametrize("value", [123, ["x"], {"name": "x"}, True])
def test_non_string_environment_field(server, value):
    status, hdrs, body = server.execute_raw({"command": "echo hello", "environment": value})
    _assert_error(status, hdrs, body, expected_status=400)


def test_unknown_environment(server):
    status, hdrs, body = server.execute_raw({"command": "true", "environment": "nope"})
    _assert_error(status, hdrs, body, expected_status=404, code="ENVIRONMENT_NOT_FOUND")


def test_missing_environment_runs_nothing(server, tmp_path):
    marker = tmp_path / "ran"
    status, hdrs, body = server.execute_raw({"command": f"touch {shlex.quote(str(marker))}"})
    assert status == 400
    status, hdrs, body = server.execute_raw(
        {"command": f"touch {shlex.quote(str(marker))}", "environment": "nope-2"}
    )
    assert status == 404
    assert not marker.exists()


def test_rejected_environment_requests_not_in_stats(fresh_server):
    fresh_server.execute_raw({"command": "echo a"})
    fresh_server.execute_raw({"command": "echo a", "environment": "nope"})
    status, _, stats = fresh_server.stats()
    assert status == 200
    assert stats["ran"] == 0


# ---------------------------------------------------------------- never mode

def test_never_mode_example_commits_state(server):
    _create(server, {
        "name": "etl-base",
        "concurrency_mode": "never",
        "files": {
            "config.yaml": {"dsn": "sqlite:///db.sqlite", "mode": "full"},
            "temp.txt": "tmp",
        },
    })
    cmd = "sh -c \"echo run >> run.log && rm -f temp.txt && grep dsn config.yaml > dsn.txt\""
    out = _run(server, {"command": cmd, "environment": "etl-base", "track": ["*.txt", "*.log"]})
    assert out["exit_code"] == 0
    assert out["timed_out"] is False
    assert set(out["files"]) == {"dsn.txt", "run.log"}
    assert out["files"]["run.log"] == "run\n"
    assert "sqlite:///db.sqlite" in out["files"]["dsn.txt"]
    assert out["environment"] == {"name": "etl-base", "snapshot_source": "exclusive", "committed": True}
    assert isinstance(out["id"], str)

    # second run sees the committed state, including the deletion
    out = _run(server, {"command": cmd, "environment": "etl-base", "track": ["*.log", "*.txt"]})
    assert out["files"]["run.log"] == "run\nrun\n"
    assert "temp.txt" not in out["files"]
    out = _run(server, {"command": "ls", "environment": "etl-base"})
    assert out["stdout"].split() == ["config.yaml", "dsn.txt", "run.log"]


def test_never_mode_failed_command_still_releases_environment(server):
    _create(server, {"name": "never-fail", "concurrency_mode": "never"})
    out = _run(server, {"command": "echo x > a.txt; exit 3", "environment": "never-fail"})
    assert out["exit_code"] == 3
    out = _run(server, {"command": "cat a.txt", "environment": "never-fail"})
    assert out["exit_code"] == 0
    assert out["stdout"] == "x\n"
    assert out["environment"]["snapshot_source"] == "exclusive"


def test_never_mode_timeout_releases_environment(server):
    _create(server, {"name": "never-timeout", "concurrency_mode": "never"})
    out = _run(server, {"command": "sleep 5", "timeout": 0.5, "environment": "never-timeout"})
    assert out["timed_out"] is True
    out = _run(server, {"command": "echo ok", "environment": "never-timeout"})
    assert out["stdout"] == "ok\n"


def test_never_mode_concurrent_use_rejected(server, tmp_path):
    _create(server, {"name": "never-busy", "concurrency_mode": "never", "files": {"a.txt": "a"}})
    marker = tmp_path / "started"
    t1 = Background(server, {
        "command": _hold_cmd(marker, "echo done > b.txt"),
        "environment": "never-busy",
    })
    _wait_for(marker)
    status, hdrs, body = server.execute_raw({"command": "echo second > c.txt", "environment": "never-busy"})
    _assert_error(status, hdrs, body, expected_status=423)
    s1, _, r1 = t1.join()
    assert s1 == 201, r1
    assert r1["exit_code"] == 0
    assert r1["environment"] == {"name": "never-busy", "snapshot_source": "exclusive", "committed": True}
    # lock released; the rejected request had no effect
    out = _run(server, {"command": "ls", "environment": "never-busy"})
    assert out["stdout"].split() == ["a.txt", "b.txt"]


def test_never_mode_lock_is_per_environment(server, tmp_path):
    _create(server, {"name": "never-a", "concurrency_mode": "never"})
    _create(server, {"name": "never-b", "concurrency_mode": "never"})
    marker = tmp_path / "started"
    t1 = Background(server, {"command": _hold_cmd(marker), "environment": "never-a"})
    _wait_for(marker)
    out = _run(server, {"command": "echo free", "environment": "never-b"})
    assert out["stdout"] == "free\n"
    s1, _, r1 = t1.join()
    assert s1 == 201, r1


# ---------------------------------------------------------------- overlays / tracking / isolation

def test_request_files_overlay_environment_files(server):
    _create(server, {
        "name": "overlay-env",
        "concurrency_mode": "base",
        "files": {"a.txt": "env-a", "b.txt": "env-b"},
    })
    out = _run(server, {
        "command": "cat a.txt b.txt c.txt",
        "environment": "overlay-env",
        "files": {"b.txt": "req-b", "c.txt": "req-c"},
    })
    assert out["stdout"] == "env-areq-breq-c"


def test_tracking_includes_environment_files(server):
    _create(server, {"name": "track-env", "concurrency_mode": "never", "files": {"keep.txt": "k"}})
    out = _run(server, {"command": "echo n > new.txt", "environment": "track-env", "track": ["*.txt"]})
    assert out["files"] == {"keep.txt": "k", "new.txt": "n\n"}


def test_no_track_omits_files_but_has_environment(server):
    _create(server, {"name": "notrack-env", "concurrency_mode": "never"})
    out = _run(server, {"command": "echo hi", "environment": "notrack-env"})
    assert out["stdout"] == "hi\n"
    assert out["exit_code"] == 0
    assert out["environment"]["name"] == "notrack-env"


def test_environments_are_isolated(server):
    _create(server, {"name": "iso-1", "concurrency_mode": "never", "files": {"f.txt": "one"}})
    _create(server, {"name": "iso-2", "concurrency_mode": "never", "files": {"f.txt": "two"}})
    _run(server, {"command": "echo changed > f.txt; touch only1", "environment": "iso-1"})
    out = _run(server, {"command": "ls; cat f.txt", "environment": "iso-2"})
    assert out["stdout"] == "f.txt\ntwo"


def test_chain_commands_with_environment(server):
    _create(server, {"name": "chain-env", "concurrency_mode": "never", "files": {"n.txt": "1"}})
    out = _run(server, {
        "command": [{"cmd": "cat n.txt"}, {"cmd": "echo 2 > n.txt"}],
        "environment": "chain-env",
    })
    assert out["exit_code"] == 0
    assert out["environment"] == {"name": "chain-env", "snapshot_source": "exclusive", "committed": True}
    out = _run(server, {"command": "cat n.txt", "environment": "chain-env"})
    assert out["stdout"] == "2\n"


# ---------------------------------------------------------------- base mode

def test_base_mode_example_isolated(server):
    resp = _create(server, {
        "name": "test-base",
        "concurrency_mode": "base",
        "files": {"setup.sh": "#!/bin/bash\necho 'initialized'\n"},
    })
    assert resp["files"] == {"setup.sh": {"written_bytes": len("#!/bin/bash\necho 'initialized'\n")}}
    out = _run(server, {
        "command": "sh -c \"echo modified > state.txt\"",
        "environment": "test-base",
        "track": ["*.txt"],
    })
    assert out["exit_code"] == 0
    assert out["files"] == {"state.txt": "modified\n"}
    assert out["environment"] == {"name": "test-base", "snapshot_source": "base", "committed": False}

    out = _run(server, {"command": "ls", "environment": "test-base"})
    assert out["stdout"] == "setup.sh\n"
    assert out["environment"] == {"name": "test-base", "snapshot_source": "base", "committed": False}


def test_base_mode_modifications_and_deletions_discarded(server):
    _create(server, {"name": "base-rm", "concurrency_mode": "base", "files": {"a.txt": "orig"}})
    _run(server, {"command": "echo new > a.txt; rm a.txt", "environment": "base-rm"})
    _run(server, {"command": "echo new > a.txt", "environment": "base-rm"})
    out = _run(server, {"command": "cat a.txt", "environment": "base-rm"})
    assert out["stdout"] == "orig"


def test_base_mode_overlay_not_persisted(server):
    _create(server, {"name": "base-overlay", "concurrency_mode": "base", "files": {"a.txt": "orig"}})
    _run(server, {"command": "true", "environment": "base-overlay", "files": {"a.txt": "over", "b.txt": "b"}})
    out = _run(server, {"command": "ls; cat a.txt", "environment": "base-overlay"})
    assert out["stdout"] == "a.txt\norig"


def test_base_mode_allows_concurrent_executions(server, tmp_path):
    _create(server, {"name": "base-conc", "concurrency_mode": "base", "files": {"a.txt": "base"}})
    marker = tmp_path / "started"
    t1 = Background(server, {
        "command": "echo t1 > a.txt && " + _hold_cmd(marker),
        "environment": "base-conc",
    })
    _wait_for(marker)
    out = _run(server, {"command": "cat a.txt", "environment": "base-conc"})
    assert out["stdout"] == "base"
    assert out["environment"] == {"name": "base-conc", "snapshot_source": "base", "committed": False}
    s1, _, r1 = t1.join()
    assert s1 == 201, r1
    assert r1["environment"] == {"name": "base-conc", "snapshot_source": "base", "committed": False}
    out = _run(server, {"command": "cat a.txt", "environment": "base-conc"})
    assert out["stdout"] == "base"


# ---------------------------------------------------------------- fork mode

def test_fork_mode_sequential_is_exclusive_and_committed(server):
    resp = _create(server, {"name": "fork-seq", "concurrency_mode": "fork", "files": {"counter.txt": "0"}})
    assert resp == {"name": "fork-seq", "concurrency_mode": "fork", "files": {"counter.txt": {"written_bytes": 1}}}
    out = _run(server, {
        "command": "sh -c \"echo 1 > counter.txt\"",
        "environment": "fork-seq",
        "track": ["*.txt"],
    })
    assert out["files"] == {"counter.txt": "1\n"}
    assert out["environment"] == {"name": "fork-seq", "snapshot_source": "exclusive", "committed": True}
    out = _run(server, {"command": "cat counter.txt", "environment": "fork-seq"})
    assert out["stdout"] == "1\n"
    assert out["environment"]["snapshot_source"] == "exclusive"


def test_fork_mode_concurrent_forks_current_state(server, tmp_path):
    _create(server, {"name": "fork-env", "concurrency_mode": "fork", "files": {"counter.txt": "0"}})
    _run(server, {"command": "sh -c \"echo 1 > counter.txt\"", "environment": "fork-env"})

    marker = tmp_path / "started"
    t1 = Background(server, {
        "command": _hold_cmd(marker, "echo 2 > counter.txt"),
        "environment": "fork-env",
    })
    _wait_for(marker)
    out = _run(server, {"command": "cat counter.txt", "environment": "fork-env", "track": ["*.txt"]})
    assert out["stdout"] == "1\n"
    assert out["exit_code"] == 0
    assert out["files"] == {"counter.txt": "1\n"}
    assert out["environment"] == {"name": "fork-env", "snapshot_source": "current", "committed": True}

    s1, _, r1 = t1.join()
    assert s1 == 201, r1
    assert r1["exit_code"] == 0
    assert r1["environment"] == {"name": "fork-env", "snapshot_source": "exclusive", "committed": True}

    out = _run(server, {"command": "cat counter.txt", "environment": "fork-env"})
    assert out["stdout"] == "2\n"
    assert out["environment"]["snapshot_source"] == "exclusive"


@pytest.mark.parametrize("mode", ["never", "fork"])
def test_stateful_environments_are_not_served_from_cache(server, mode):
    name = f"nocache-{mode}"
    _create(server, {"name": name, "concurrency_mode": mode})
    req = {"command": "echo x >> log.txt; wc -l < log.txt | tr -d ' '", "environment": name}
    first = _run(server, req)
    second = _run(server, req)
    assert first["stdout"] == "1\n"
    assert second["stdout"] == "2\n"
    assert second["cached"] is False
