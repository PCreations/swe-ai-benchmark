"""Acceptance tests for checkpoint 6: persistent environments with concurrency modes."""

import itertools
import threading
import time

import pytest

from test_execute import assert_error, assert_run_shape

_COUNTER = itertools.count(1)

LOCKED_CODES = {"ENVIRONMENT_LOCKED", "ENVIRONMENT_IN_USE"}


def _name(prefix="env"):
    return f"{prefix}-{next(_COUNTER)}"


def _created(r):
    assert r.status == 201, (r.status, r.payload)
    assert "application/json" in r.content_type
    return r.json()


def _ok(r):
    assert r.status == 201, (r.status, r.payload)
    assert "application/json" in r.content_type
    b = r.json()
    assert_run_shape(b)
    return b


def _err(r, status, codes=None):
    assert r.status == status, (r.status, r.payload)
    assert "application/json" in r.content_type
    b = r.json()
    assert isinstance(b.get("error"), str) and b["error"]
    assert isinstance(b.get("code"), str) and b["code"]
    if codes is not None:
        assert b["code"] in codes, b
    return b


def _make(client, mode=None, files=None, name=None):
    name = name or _name(mode or "default")
    body = {"name": name}
    if files is not None:
        body["files"] = files
    if mode is not None:
        body["concurrency_mode"] = mode
    _created(client.create_environment(body))
    return name


def _run(client, env, command, **extra):
    # force=True keeps the result cache from short-circuiting stateful runs.
    body = {"command": command, "environment": env, "force": True, **extra}
    return _ok(client.execute(body, auto_env=False))


def _env_meta(b, name, source, committed):
    assert "environment" in b, b
    e = b["environment"]
    assert e["name"] == name
    assert e["snapshot_source"] == source
    assert e["committed"] is committed


class Blocker:
    """Runs a long execution in a thread that only finishes when released.

    The command signals that it started by touching a marker file in a test
    owned directory and then waits for a release file, so there is no reliance
    on sleeps or timing to create the overlap between two executions.
    """

    def __init__(self, client, env, tmp_path, after="true", track=None):
        self.dir = tmp_path
        self.started = tmp_path / "started"
        self.release_file = tmp_path / "release"
        cmd = (
            f"touch '{self.started}'; "
            f"while [ ! -e '{self.release_file}' ]; do sleep 0.05; done; {after}"
        )
        self.body = {"command": cmd, "environment": env, "force": True, "timeout": 40}
        if track is not None:
            self.body["track"] = track
        self.client = client
        self.response = None
        self.exc = None
        self.thread = threading.Thread(target=self._go, daemon=True)

    def _go(self):
        try:
            self.response = self.client.execute(self.body, auto_env=False, timeout=50)
        except Exception as e:  # pragma: no cover - surfaced by join()
            self.exc = e

    def __enter__(self):
        self.thread.start()
        deadline = time.monotonic() + 20
        while not self.started.exists():
            if not self.thread.is_alive() or time.monotonic() > deadline:
                self.release()
                self.thread.join(timeout=10)
                pytest.fail(f"blocking execution never started: {self.response and self.response.payload!r} {self.exc!r}")
            time.sleep(0.02)
        return self

    def release(self):
        self.release_file.touch()

    def join(self):
        self.release()
        self.thread.join(timeout=50)
        assert not self.thread.is_alive(), "blocking execution did not finish"
        assert self.exc is None, self.exc
        return self.response

    def __exit__(self, *a):
        self.release()
        self.thread.join(timeout=50)


# ---------- POST /v1/environment ----------


def test_create_spec_example_structured_files(client):
    name = _name("etl-base")
    b = _created(
        client.create_environment(
            {
                "name": name,
                "concurrency_mode": "never",
                "files": {
                    "config.yaml": {"dsn": "sqlite:///db.sqlite", "mode": "full"},
                    "seed.jsonl": [{"id": 1}, {"id": 2}],
                    "table.csv.gz": {"b": [True, False], "a": [1, 2]},
                },
            }
        )
    )
    assert b["name"] == name
    assert b["concurrency_mode"] == "never"
    assert set(b["files"]) == {"config.yaml", "seed.jsonl", "table.csv.gz"}
    for v in b["files"].values():
        assert isinstance(v["written_bytes"], int) and v["written_bytes"] > 0
    # written_bytes matches what is actually on disk in the environment
    r = _run(client, name, "wc -c < config.yaml; wc -c < seed.jsonl; wc -c < table.csv.gz")
    sizes = [int(x) for x in r["stdout"].split()]
    assert sizes == [
        b["files"]["config.yaml"]["written_bytes"],
        b["files"]["seed.jsonl"]["written_bytes"],
        b["files"]["table.csv.gz"]["written_bytes"],
    ]


def test_create_plain_written_bytes(client):
    name = _name("plain")
    b = _created(
        client.create_environment(
            {"name": name, "concurrency_mode": "fork", "files": {"counter.txt": "0", "a/b.txt": "hello world\n"}}
        )
    )
    assert b == {
        "name": name,
        "concurrency_mode": "fork",
        "files": {"counter.txt": {"written_bytes": 1}, "a/b.txt": {"written_bytes": 12}},
    }


def test_create_base_spec_example(client):
    name = _name("test-base")
    b = _created(
        client.create_environment(
            {"name": name, "concurrency_mode": "base", "files": {"setup.sh": "#!/bin/bash\necho 'initialized'\n"}}
        )
    )
    assert b["concurrency_mode"] == "base"
    assert set(b["files"]) == {"setup.sh"}
    # 31 bytes of UTF-8 text, no compression for .sh
    assert b["files"]["setup.sh"]["written_bytes"] == len("#!/bin/bash\necho 'initialized'\n".encode())


def test_create_default_mode_is_never(client):
    name = _name("dflt")
    b = _created(client.create_environment({"name": name}))
    assert b["name"] == name
    assert b["concurrency_mode"] == "never"
    assert b["files"] == {}


def test_create_duplicate_rejected(client):
    name = _name("dup")
    _make(client, "base", {"x.txt": "1"}, name=name)
    r = client.create_environment({"name": name, "files": {"y.txt": "2"}})
    assert_error(r)
    # original environment untouched
    out = _run(client, name, "ls")
    assert out["stdout"] == "x.txt\n"


@pytest.mark.parametrize("mode", ["always", "", "NEVER", 1, None, ["fork"]], ids=["word", "empty", "upper", "int", "null", "list"])
def test_create_invalid_mode_rejected(client, mode):
    name = _name("badmode")
    assert_error(client.create_environment({"name": name, "concurrency_mode": mode}))
    # rejected environment was not created
    _err(client.execute({"command": "true", "environment": name}, auto_env=False), 404)


@pytest.mark.parametrize("bad", [None, "", 5, ["x"], {}], ids=["null", "empty", "int", "list", "dict"])
def test_create_invalid_name_rejected(client, bad):
    assert_error(client.create_environment({"name": bad}))


def test_create_missing_name_rejected(client):
    assert_error(client.create_environment({"files": {"a.txt": "x"}}))


@pytest.mark.parametrize("path", ["../escape.txt", "/abs.txt", "a/../../b.txt"], ids=["dotdot", "abs", "nested"])
def test_create_invalid_path_rejected(client, path):
    name = _name("badpath")
    assert_error(client.create_environment({"name": name, "files": {path: "x"}}))
    _err(client.execute({"command": "true", "environment": name}, auto_env=False), 404)


def test_create_serialization_failure_rejected(client):
    name = _name("badser")
    assert_error(client.create_environment({"name": name, "files": {"data.txt": {"not": "a string"}}}))
    _err(client.execute({"command": "true", "environment": name}, auto_env=False), 404)


def test_create_invalid_json_rejected(client):
    assert_error(client.request("POST", "/v1/environment", raw="{nope"))


# ---------- /v1/execute environment validation ----------


def test_execute_missing_environment(client):
    b = _err(client.execute({"command": "echo hello"}, auto_env=False), 400, {"MISSING_ENVIRONMENT"})
    assert b["error"]


def test_execute_empty_environment(client):
    _err(client.execute({"command": "echo hello", "environment": ""}, auto_env=False), 400)


@pytest.mark.parametrize("bad", [5, ["x"], {"name": "x"}, True], ids=["int", "list", "dict", "bool"])
def test_execute_invalid_environment_type(client, bad):
    _err(client.execute({"command": "echo hello", "environment": bad}, auto_env=False), 400)


def test_execute_unknown_environment(client):
    _err(
        client.execute({"command": "true", "environment": "nope-does-not-exist"}, auto_env=False),
        404,
        {"ENVIRONMENT_NOT_FOUND"},
    )


def test_missing_environment_not_counted_in_stats(fresh_client):
    _err(fresh_client.execute({"command": "echo hello"}, auto_env=False), 400)
    _err(fresh_client.execute({"command": "true", "environment": "ghost"}, auto_env=False), 404)
    assert fresh_client.stats().json()["ran"] == 0


# ---------- never mode ----------


def test_never_spec_example_state_persists(client):
    name = _make(client, "never", {"config.yaml": {"dsn": "sqlite:///db.sqlite", "mode": "full"}, "temp.txt": "tmp"})
    cmd = "echo run >> run.log && rm -f temp.txt && grep dsn config.yaml | sed 's/^dsn: *//' > dsn.txt"
    b1 = _run(client, name, cmd, track=["*.txt", "*.log"])
    assert b1["exit_code"] == 0
    assert b1["files"]["run.log"] == "run\n"
    assert "temp.txt" not in b1["files"]
    assert "sqlite:///db.sqlite" in b1["files"]["dsn.txt"]
    _env_meta(b1, name, "exclusive", True)

    b2 = _run(client, name, cmd, track=["*.txt", "*.log"])
    assert b2["files"]["run.log"] == "run\nrun\n"
    assert "temp.txt" not in b2["files"]
    _env_meta(b2, name, "exclusive", True)


def test_never_deletions_persist(client):
    name = _make(client, "never", {"a.txt": "a", "b.txt": "b"})
    _run(client, name, "rm a.txt")
    b = _run(client, name, "ls")
    assert b["stdout"] == "b.txt\n"


def test_never_failed_command_still_returns_meta(client):
    name = _make(client, "never", {"a.txt": "a"})
    b = _run(client, name, "echo x > new.txt; exit 3")
    assert b["exit_code"] == 3
    assert b["environment"]["name"] == name
    assert b["environment"]["snapshot_source"] == "exclusive"
    assert isinstance(b["environment"]["committed"], bool)


def test_never_request_files_overlay(client):
    name = _make(client, "never", {"a.txt": "env-a", "b.txt": "env-b"})
    b = _run(client, name, "cat a.txt; echo; cat b.txt", files={"a.txt": "req-a"})
    assert b["stdout"] == "req-a\nenv-b"


def test_never_concurrent_rejected(client, tmp_path):
    name = _make(client, "never", {"counter.txt": "0"})
    with Blocker(client, name, tmp_path, after="echo 2 > counter.txt") as t1:
        r2 = client.execute({"command": "cat counter.txt", "environment": name, "force": True}, auto_env=False, timeout=20)
        _err(r2, 423, LOCKED_CODES)
        r1 = t1.join()
    b1 = _ok(r1)
    _env_meta(b1, name, "exclusive", True)
    # lock is released after completion and T1's change was committed
    b3 = _run(client, name, "cat counter.txt")
    assert b3["stdout"] == "2\n"
    _env_meta(b3, name, "exclusive", True)


def test_never_lock_is_per_environment(client, tmp_path):
    a = _make(client, "never", {"f.txt": "a"})
    other = _make(client, "never", {"f.txt": "other"})
    with Blocker(client, a, tmp_path) as t1:
        r = client.execute({"command": "cat f.txt", "environment": other, "force": True}, auto_env=False, timeout=20)
        b = _ok(r)
        assert b["stdout"] == "other"
        _ok(t1.join())


def test_never_locked_not_counted_in_stats(fresh_client, tmp_path):
    name = _make(fresh_client, "never")
    with Blocker(fresh_client, name, tmp_path) as t1:
        _err(fresh_client.execute({"command": "true", "environment": name, "force": True}, auto_env=False, timeout=20), 423)
        _ok(t1.join())
    assert fresh_client.stats().json()["ran"] == 1


# ---------- fork mode ----------


def test_fork_sequential_is_exclusive_and_commits(client):
    name = _make(client, "fork", {"counter.txt": "0"})
    b = _run(client, name, "echo 1 > counter.txt", track=["*.txt"])
    assert b["exit_code"] == 0
    assert b["files"] == {"counter.txt": "1\n"}
    _env_meta(b, name, "exclusive", True)
    b2 = _run(client, name, "cat counter.txt")
    assert b2["stdout"] == "1\n"
    _env_meta(b2, name, "exclusive", True)


def test_fork_concurrent_spec_example(client, tmp_path):
    name = _make(client, "fork", {"counter.txt": "0"})
    _run(client, name, "echo 1 > counter.txt")
    with Blocker(client, name, tmp_path, after="echo 2 > counter.txt") as t1:
        r2 = client.execute(
            {"command": "cat counter.txt", "environment": name, "track": ["*.txt"], "force": True},
            auto_env=False,
            timeout=20,
        )
        b2 = _ok(r2)
        assert b2["stdout"] == "1\n"
        assert b2["exit_code"] == 0
        assert b2["files"] == {"counter.txt": "1\n"}
        _env_meta(b2, name, "current", True)
        r1 = t1.join()
    b1 = _ok(r1)
    assert b1["exit_code"] == 0
    _env_meta(b1, name, "exclusive", True)
    b3 = _run(client, name, "cat counter.txt")
    assert b3["stdout"] == "2\n"


def test_fork_concurrent_does_not_see_inflight_changes(client, tmp_path):
    name = _make(client, "fork", {"base.txt": "b"})
    with Blocker(client, name, tmp_path, after="true") as t1:
        # T1 has already started; anything it would write later is not visible
        b2 = _ok(
            client.execute({"command": "ls", "environment": name, "force": True}, auto_env=False, timeout=20)
        )
        assert b2["stdout"] == "base.txt\n"
        assert b2["environment"]["snapshot_source"] == "current"
        _ok(t1.join())


# ---------- base mode ----------


def test_base_changes_not_committed(client):
    name = _make(client, "base", {"setup.sh": "#!/bin/bash\necho 'initialized'\n"})
    b1 = _run(client, name, "echo modified > state.txt", track=["*.txt"])
    assert b1["exit_code"] == 0
    assert b1["files"] == {"state.txt": "modified\n"}
    _env_meta(b1, name, "base", False)
    b2 = _run(client, name, "ls")
    assert b2["stdout"] == "setup.sh\n"
    _env_meta(b2, name, "base", False)


def test_base_deletions_and_edits_not_committed(client):
    name = _make(client, "base", {"a.txt": "orig", "b.txt": "keep"})
    _run(client, name, "rm b.txt; echo changed > a.txt")
    b = _run(client, name, "ls; cat a.txt")
    assert b["stdout"] == "a.txt\nb.txt\norig"


def test_base_concurrent_allowed(client, tmp_path):
    name = _make(client, "base", {"seed.txt": "s"})
    with Blocker(client, name, tmp_path, after="echo x > fromt1.txt") as t1:
        b2 = _ok(
            client.execute({"command": "ls", "environment": name, "force": True}, auto_env=False, timeout=20)
        )
        assert b2["stdout"] == "seed.txt\n"
        _env_meta(b2, name, "base", False)
        b1 = _ok(t1.join())
    _env_meta(b1, name, "base", False)
    assert _run(client, name, "ls")["stdout"] == "seed.txt\n"


def test_base_request_overlay_not_committed(client):
    name = _make(client, "base", {"a.txt": "env"})
    b1 = _run(client, name, "cat a.txt", files={"a.txt": "req"})
    assert b1["stdout"] == "req"
    b2 = _run(client, name, "cat a.txt")
    assert b2["stdout"] == "env"


def test_environment_with_chain_command(client):
    name = _make(client, "never", {"n.txt": "1"})
    r = client.execute(
        {
            "command": [{"cmd": "cat n.txt"}, {"cmd": "echo 2 > n.txt"}],
            "environment": name,
            "force": True,
        },
        auto_env=False,
    )
    # Chain responses use the chain format (no top-level stdout/stderr, see
    # test_chains.py), so the single-command shape check does not apply.
    assert r.status == 201, (r.status, r.payload)
    b = r.json()
    assert {"id", "commands", "exit_code", "duration", "timed_out"} <= set(b)
    assert [c["stdout"] for c in b["commands"]] == ["1", ""]
    _env_meta(b, name, "exclusive", True)
    assert _run(client, name, "cat n.txt")["stdout"] == "2\n"
