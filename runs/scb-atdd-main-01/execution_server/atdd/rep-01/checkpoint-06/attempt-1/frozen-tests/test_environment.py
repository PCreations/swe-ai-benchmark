"""Acceptance tests for checkpoint 6: persistent environments + concurrency modes."""
import shlex
import threading
import time

import pytest

from test_execute import RESULT_KEYS, assert_error, is_json

WAIT_LIMIT = 20  # seconds to wait for a background signal before giving up


# ---------------------------------------------------------------- helpers


def create(server, body, expect=201):
    status, headers, resp = server.create_environment(body)
    assert status == expect, (status, resp)
    assert is_json(headers)
    return resp


def run(server, body):
    status, headers, resp = server.execute(body, auto_env=False)
    assert status == 201, (status, resp)
    assert is_json(headers)
    assert RESULT_KEYS <= set(resp)
    return resp


def sh(script):
    return "sh -c " + shlex.quote(script)


def env_meta(resp, name, source, committed):
    assert resp["environment"] == {
        "name": name, "snapshot_source": source, "committed": committed,
    }, resp.get("environment")


def wait_for(path):
    deadline = time.monotonic() + WAIT_LIMIT
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.05)
    raise AssertionError(f"background execution never signalled {path}")


class Blocker:
    """Starts an execution in a thread that blocks until released.

    The command touches `started` once running and loops until `release`
    exists, so ordering is driven by explicit signals, not by timing.
    """

    def __init__(self, server, tmp_path, environment, after="", track=None):
        self.started = tmp_path / "started"
        self.release_file = tmp_path / "release"
        script = (
            f"touch {shlex.quote(str(self.started))}; "
            f"while [ ! -f {shlex.quote(str(self.release_file))} ]; do sleep 0.05; done"
        )
        if after:
            script += f"; {after}"
        body = {"command": sh(script), "environment": environment, "timeout": 40}
        if track is not None:
            body["track"] = track
        self.result = None
        self.thread = threading.Thread(target=self._go, args=(server, body), daemon=True)

    def _go(self, server, body):
        self.result = server.execute(body, auto_env=False)

    def __enter__(self):
        self.thread.start()
        wait_for(self.started)
        return self

    def release(self):
        self.release_file.touch()
        self.thread.join(timeout=45)
        assert not self.thread.is_alive(), "blocked execution did not finish"
        return self.result

    def __exit__(self, *exc):
        if self.thread.is_alive():
            self.release_file.touch()
            self.thread.join(timeout=45)


# ---------------------------------------------------------------- create


def test_create_never_mode_response(server):
    resp = create(server, {
        "name": "n1", "concurrency_mode": "never",
        "files": {"a.txt": "hello world\n", "sub/b.txt": "x"},
    })
    assert resp == {
        "name": "n1", "concurrency_mode": "never",
        "files": {"a.txt": {"written_bytes": 12}, "sub/b.txt": {"written_bytes": 1}},
    }


def test_create_defaults_mode_never_and_empty_files(server):
    resp = create(server, {"name": "plain"})
    assert resp["name"] == "plain"
    assert resp["concurrency_mode"] == "never"
    assert resp["files"] == {}


@pytest.mark.parametrize("mode", ["fork", "base", "never"])
def test_create_each_mode(server, mode):
    resp = create(server, {"name": f"m-{mode}", "concurrency_mode": mode,
                           "files": {"counter.txt": "0"}})
    assert resp == {"name": f"m-{mode}", "concurrency_mode": mode,
                    "files": {"counter.txt": {"written_bytes": 1}}}


def test_create_base_script_written_bytes(server):
    content = "#!/bin/bash\necho 'initialized'\n"
    resp = create(server, {"name": "test-base", "concurrency_mode": "base",
                           "files": {"setup.sh": content}})
    assert resp["files"] == {"setup.sh": {"written_bytes": len(content.encode())}}


def test_create_structured_files_written_bytes_match_disk(server):
    resp = create(server, {
        "name": "etl-base",
        "concurrency_mode": "never",
        "files": {
            "config.yaml": {"dsn": "sqlite:///db.sqlite", "mode": "full"},
            "seed.jsonl": [{"id": 1}, {"id": 2}],
            "table.csv.gz": {"b": [True, False], "a": [1, 2]},
        },
    })
    assert resp["name"] == "etl-base"
    assert set(resp["files"]) == {"config.yaml", "seed.jsonl", "table.csv.gz"}
    sizes = {k: v["written_bytes"] for k, v in resp["files"].items()}
    for v in sizes.values():
        assert isinstance(v, int) and not isinstance(v, bool) and v > 0
    out = run(server, {
        "command": "wc -c < config.yaml; wc -c < seed.jsonl; wc -c < table.csv.gz; "
                   "head -c 2 table.csv.gz | od -An -tx1",
        "environment": "etl-base",
    })
    lines = out["stdout"].split("\n")
    assert int(lines[0]) == sizes["config.yaml"]
    assert int(lines[1]) == sizes["seed.jsonl"]
    assert int(lines[2]) == sizes["table.csv.gz"]
    assert lines[3].split() == ["1f", "8b"]  # gzip magic


def test_created_files_visible_to_execution(server):
    create(server, {"name": "vis", "files": {
        "config.yaml": {"dsn": "sqlite:///db.sqlite", "mode": "full"},
        "seed.jsonl": [{"id": 1}, {"id": 2}],
        "dir/note.txt": "note",
    }})
    resp = run(server, {"command": "cat dir/note.txt; echo; grep dsn config.yaml; grep -c id seed.jsonl",
                        "environment": "vis"})
    lines = resp["stdout"].split("\n")
    assert lines[0] == "note"
    assert "sqlite:///db.sqlite" in lines[1]
    assert int(lines[2]) == 2


def test_create_duplicate_name_rejected(server):
    create(server, {"name": "dup", "files": {"a.txt": "1"}})
    status, headers, body = server.create_environment({"name": "dup", "files": {"a.txt": "2"}})
    assert_error(status, headers, body)
    assert body["code"] == "ENVIRONMENT_EXISTS"
    # Original environment untouched.
    resp = run(server, {"command": "cat a.txt", "environment": "dup"})
    assert resp["stdout"] == "1"


def test_create_duplicate_name_across_modes_rejected(server):
    create(server, {"name": "dup2", "concurrency_mode": "base"})
    status, headers, body = server.create_environment({"name": "dup2", "concurrency_mode": "fork"})
    assert_error(status, headers, body)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"files": {"a.txt": "x"}},
        {"name": ""},
        {"name": 123},
        {"name": None},
        {"name": ["x"]},
        {"name": "badmode", "concurrency_mode": "sometimes"},
        {"name": "badmode2", "concurrency_mode": 1},
        {"name": "badmode3", "concurrency_mode": "NEVER"},
        {"name": "badfiles", "files": ["a.txt"]},
        {"name": "badfiles2", "files": "a.txt"},
        {"name": "badpath", "files": {"../escape.txt": "x"}},
        {"name": "badpath2", "files": {"/etc/abs.txt": "x"}},
        {"name": "badser", "files": {"x.json.gz.bz2": {"a": 1}}},
    ],
    ids=[
        "empty", "missing-name", "empty-name", "int-name", "null-name", "list-name",
        "unknown-mode", "int-mode", "uppercase-mode", "files-list", "files-string",
        "path-traversal", "absolute-path", "multi-compression",
    ],
)
def test_create_invalid_is_4xx(server, payload):
    status, headers, body = server.create_environment(payload)
    assert_error(status, headers, body)


@pytest.mark.parametrize("raw", ["{not json", "[1, 2]", '"str"', ""])
def test_create_malformed_body_is_4xx(server, raw):
    status, headers, body = server.request("POST", "/v1/environment", raw=raw)
    assert_error(status, headers, body)


def test_invalid_create_does_not_register_name(server):
    status, headers, body = server.create_environment(
        {"name": "later", "concurrency_mode": "bogus"})
    assert_error(status, headers, body)
    create(server, {"name": "later", "concurrency_mode": "never"})


# ---------------------------------------------------------------- execute: env field


def test_execute_missing_environment(server):
    status, headers, body = server.execute({"command": "echo hello"}, auto_env=False)
    assert status == 400
    assert_error(status, headers, body)
    assert body["code"] == "MISSING_ENVIRONMENT"


@pytest.mark.parametrize("value", ["", None, 5, ["x"], {"name": "x"}],
                         ids=["empty", "null", "int", "list", "object"])
def test_execute_invalid_environment_field(server, value):
    status, headers, body = server.execute({"command": "true", "environment": value},
                                           auto_env=False)
    assert status == 400
    assert_error(status, headers, body)


def test_execute_unknown_environment(server):
    status, headers, body = server.execute({"command": "true", "environment": "nope"},
                                           auto_env=False)
    assert status == 404
    assert_error(status, headers, body)
    assert body["code"] == "ENVIRONMENT_NOT_FOUND"


def test_unknown_environment_not_counted_in_stats(server):
    server.execute({"command": "true", "environment": "nope"}, auto_env=False)
    server.execute({"command": "true"}, auto_env=False)
    status, _, body = server.stats()
    assert status == 200
    assert body["ran"] == 0


# ---------------------------------------------------------------- never mode


def test_never_mode_exclusive_and_persists(server):
    create(server, {"name": "etl", "concurrency_mode": "never",
                    "files": {"config.yaml": {"dsn": "sqlite:///db.sqlite", "mode": "full"},
                              "temp.txt": "tmp"}})
    first = run(server, {
        "command": sh("echo run >> run.log && rm -f temp.txt && grep -c dsn config.yaml > dsn.txt"),
        "environment": "etl",
        "track": ["*.txt", "*.log"],
    })
    assert first["exit_code"] == 0
    assert first["files"] == {"dsn.txt": "1\n", "run.log": "run\n"}
    env_meta(first, "etl", "exclusive", True)

    second = run(server, {
        "command": sh("echo again >> run.log; ls"),
        "environment": "etl",
        "track": ["*.log"],
    })
    assert second["exit_code"] == 0
    assert second["files"] == {"run.log": "run\nagain\n"}
    assert "temp.txt" not in second["stdout"].split()
    assert "dsn.txt" in second["stdout"].split()
    env_meta(second, "etl", "exclusive", True)


def test_never_mode_concurrent_rejected_with_423(server, tmp_path):
    create(server, {"name": "lock", "concurrency_mode": "never", "files": {"a.txt": "a"}})
    with Blocker(server, tmp_path, "lock", after="echo done > b.txt") as blk:
        status, headers, body = server.execute(
            {"command": "cat a.txt", "environment": "lock"}, auto_env=False)
        assert status == 423, (status, body)
        assert is_json(headers)
        assert isinstance(body.get("error"), str) and body["error"]
        assert body.get("code") in ("ENVIRONMENT_IN_USE", "ENVIRONMENT_LOCKED"), body
        st, _, resp = blk.release()
    assert st == 201, resp
    assert resp["exit_code"] == 0
    env_meta(resp, "lock", "exclusive", True)

    # Lock released afterwards; committed state visible.
    after = run(server, {"command": "cat b.txt", "environment": "lock"})
    assert after["stdout"] == "done\n"
    env_meta(after, "lock", "exclusive", True)


def test_never_mode_lock_does_not_affect_other_environments(server, tmp_path):
    create(server, {"name": "e1", "concurrency_mode": "never"})
    create(server, {"name": "e2", "concurrency_mode": "never"})
    with Blocker(server, tmp_path, "e1") as blk:
        resp = run(server, {"command": "echo other", "environment": "e2"})
        assert resp["stdout"] == "other\n"
        env_meta(resp, "e2", "exclusive", True)
        st, _, _ = blk.release()
    assert st == 201


def test_never_mode_failed_command_still_returns_metadata(server):
    create(server, {"name": "fail", "concurrency_mode": "never"})
    resp = run(server, {"command": sh("echo x > f.txt; exit 3"), "environment": "fail"})
    assert resp["exit_code"] == 3
    assert resp["environment"]["name"] == "fail"
    assert resp["environment"]["snapshot_source"] == "exclusive"
    assert isinstance(resp["environment"]["committed"], bool)


# ---------------------------------------------------------------- fork mode


def test_fork_mode_sequential_is_exclusive_and_commits(server):
    create(server, {"name": "fork-env", "concurrency_mode": "fork",
                    "files": {"counter.txt": "0"}})
    first = run(server, {"command": sh("echo 1 > counter.txt"),
                         "environment": "fork-env", "track": ["*.txt"]})
    assert first["exit_code"] == 0
    assert first["files"] == {"counter.txt": "1\n"}
    env_meta(first, "fork-env", "exclusive", True)
    second = run(server, {"command": "cat counter.txt", "environment": "fork-env"})
    assert second["stdout"] == "1\n"
    env_meta(second, "fork-env", "exclusive", True)


def test_fork_mode_concurrent_forks_current_state(server, tmp_path):
    create(server, {"name": "fork-env", "concurrency_mode": "fork",
                    "files": {"counter.txt": "0"}})
    first = run(server, {"command": sh("echo 1 > counter.txt"),
                         "environment": "fork-env", "track": ["*.txt"]})
    env_meta(first, "fork-env", "exclusive", True)

    with Blocker(server, tmp_path, "fork-env", after="echo 2 > counter.txt") as blk:
        t2 = run(server, {"command": "cat counter.txt", "environment": "fork-env",
                          "track": ["*.txt"]})
        assert t2["stdout"] == "1\n"
        assert t2["exit_code"] == 0
        assert t2["files"] == {"counter.txt": "1\n"}
        env_meta(t2, "fork-env", "current", True)
        st, _, t1 = blk.release()
    assert st == 201, t1
    assert t1["exit_code"] == 0
    env_meta(t1, "fork-env", "exclusive", True)

    final = run(server, {"command": "cat counter.txt; echo end", "environment": "fork-env"})
    assert final["stdout"] == "2\nend\n"
    env_meta(final, "fork-env", "exclusive", True)


def test_fork_mode_multiple_concurrent_forks(server, tmp_path):
    create(server, {"name": "fork2", "concurrency_mode": "fork", "files": {"a.txt": "a"}})
    with Blocker(server, tmp_path, "fork2") as blk:
        r1 = run(server, {"command": "cat a.txt", "environment": "fork2"})
        r2 = run(server, {"command": "cat a.txt; echo", "environment": "fork2"})
        assert r1["stdout"] == "a"
        assert r2["stdout"] == "a\n"
        env_meta(r1, "fork2", "current", True)
        env_meta(r2, "fork2", "current", True)
        st, _, t1 = blk.release()
    assert st == 201, t1
    env_meta(t1, "fork2", "exclusive", True)


# ---------------------------------------------------------------- base mode


def test_base_mode_isolated_executions(server):
    content = "#!/bin/bash\necho 'initialized'\n"
    create(server, {"name": "test-base", "concurrency_mode": "base",
                    "files": {"setup.sh": content}})
    first = run(server, {"command": sh("echo modified > state.txt; echo junk >> setup.sh"),
                         "environment": "test-base", "track": ["*.txt"]})
    assert first["exit_code"] == 0
    assert first["files"] == {"state.txt": "modified\n"}
    env_meta(first, "test-base", "base", False)

    second = run(server, {"command": "ls", "environment": "test-base"})
    assert second["stdout"] == "setup.sh\n"
    assert second["exit_code"] == 0
    env_meta(second, "test-base", "base", False)

    third = run(server, {"command": "cat setup.sh", "environment": "test-base"})
    assert third["stdout"] == content


def test_base_mode_allows_concurrent_executions(server, tmp_path):
    create(server, {"name": "par", "concurrency_mode": "base", "files": {"a.txt": "base"}})
    with Blocker(server, tmp_path, "par", after="echo changed > a.txt") as blk:
        t2 = run(server, {"command": "cat a.txt", "environment": "par"})
        assert t2["stdout"] == "base"
        env_meta(t2, "par", "base", False)
        st, _, t1 = blk.release()
    assert st == 201, t1
    env_meta(t1, "par", "base", False)
    after = run(server, {"command": "cat a.txt; echo", "environment": "par"})
    assert after["stdout"] == "base\n"


def test_request_files_overlay_environment_files(server):
    create(server, {"name": "ovl", "concurrency_mode": "base",
                    "files": {"a.txt": "from-env", "b.txt": "keep"}})
    resp = run(server, {"command": "cat a.txt; echo; cat b.txt", "environment": "ovl",
                        "files": {"a.txt": "from-request"}})
    assert resp["stdout"] == "from-request\nkeep"
    # Base unchanged for the next run.
    again = run(server, {"command": "cat a.txt", "environment": "ovl"})
    assert again["stdout"] == "from-env"
