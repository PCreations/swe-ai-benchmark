"""Acceptance tests for persistent environments and their concurrency modes.

Concurrency is made deterministic with file "gates" outside the environment:
the long-running execution touches a `started` marker and then blocks until
the test creates a `release` marker, so no test relies on sleep timing.
"""

import shlex
import threading
import time

import pytest

GATE_WAIT = 20.0


# ---------------------------------------------------------------- helpers


def create(client, name, files=None, mode=None):
    body = {"name": name}
    if files is not None:
        body["files"] = files
    if mode is not None:
        body["concurrency_mode"] = mode
    return client.create_environment(body)


def create_ok(client, name, files=None, mode=None):
    status, _, body = create(client, name, files, mode)
    assert status == 201, (status, body)
    return body


def run(client, env, command, **extra):
    body = {"command": command, "environment": env, "timeout": 30}
    body.update(extra)
    status, _, resp = client.execute_raw(body)
    assert status == 201, (status, resp)
    return resp


def assert_error(status, body, lo=400, hi=499):
    assert lo <= status <= hi, (status, body)
    assert isinstance(body, dict), body
    assert isinstance(body.get("error"), str) and body["error"]
    assert isinstance(body.get("code"), str) and body["code"]


class Gate:
    """A blocking command whose progress the test controls via marker files."""

    def __init__(self, tmp_path):
        self.started = tmp_path / "started"
        self.release = tmp_path / "release"

    def block_cmd(self, before="", after=""):
        s, r = shlex.quote(str(self.started)), shlex.quote(str(self.release))
        parts = []
        if before:
            parts.append(before)
        parts.append(f"touch {s}")
        parts.append(
            f"i=0; while [ ! -f {r} ] && [ $i -lt 500 ]; do sleep 0.05; i=$((i+1)); done"
        )
        if after:
            parts.append(after)
        return "; ".join(parts)

    def wait_started(self):
        deadline = time.monotonic() + GATE_WAIT
        while time.monotonic() < deadline:
            if self.started.exists():
                return
            time.sleep(0.02)
        pytest.fail("blocking execution never started")

    def open(self):
        self.release.touch()


def run_in_thread(client, env, command, **extra):
    box = {}

    def target():
        body = {"command": command, "environment": env, "timeout": 40}
        body.update(extra)
        box["result"] = client.execute_raw(body, timeout=50)

    t = threading.Thread(target=target, daemon=True)
    t.start()
    return t, box


def finish(thread, box, gate):
    gate.open()
    thread.join(timeout=50)
    assert not thread.is_alive(), "blocking execution did not finish"
    status, _, body = box["result"]
    assert status == 201, (status, body)
    return body


# ---------------------------------------------------------------- POST /v1/environment


def test_create_environment_response_shape(client):
    status, hdrs, body = client.create_environment(
        {
            "name": "create-shape",
            "concurrency_mode": "never",
            "files": {"a.txt": "hello", "dir/b.txt": "hello world!"},
        }
    )
    assert status == 201, body
    assert hdrs.get("Content-Type", "").startswith("application/json")
    assert body["name"] == "create-shape"
    assert body["concurrency_mode"] == "never"
    assert body["files"] == {
        "a.txt": {"written_bytes": 5},
        "dir/b.txt": {"written_bytes": 12},
    }


def test_create_example_fork_counter(client):
    body = create_ok(client, "create-fork-example", {"counter.txt": "0"}, "fork")
    assert body == {
        "name": "create-fork-example",
        "concurrency_mode": "fork",
        "files": {"counter.txt": {"written_bytes": 1}},
    }


def test_create_example_base_setup_script(client):
    body = create_ok(
        client,
        "create-base-example",
        {"setup.sh": "#!/bin/bash\necho 'initialized'\n"},
        "base",
    )
    assert body["concurrency_mode"] == "base"
    assert body["files"] == {"setup.sh": {"written_bytes": 31}}


def test_create_defaults_mode_never_and_no_files(client):
    body = create_ok(client, "create-defaults")
    assert body["name"] == "create-defaults"
    assert body["concurrency_mode"] == "never"
    assert body["files"] == {}


def test_create_written_bytes_match_serialized_and_compressed_size(client):
    files = {
        "config.yaml": {"dsn": "sqlite:///db.sqlite", "mode": "full"},
        "seed.jsonl": [{"id": 1}, {"id": 2}],
        "table.csv.gz": {"b": [True, False], "a": [1, 2]},
        "plain.txt.bz2": "compress me please",
    }
    body = create_ok(client, "create-structured", files, "never")
    assert set(body["files"]) == set(files)
    resp = run(
        client,
        "create-structured",
        "for f in config.yaml seed.jsonl table.csv.gz plain.txt.bz2; "
        "do printf '%s %s\\n' $f $(wc -c < $f); done",
    )
    sizes = dict(line.split() for line in resp["stdout"].splitlines())
    for path in files:
        assert body["files"][path]["written_bytes"] == int(sizes[path]), path


def test_create_structured_content_is_serialized(client):
    create_ok(client, "create-json", {"data.json": {"k": [1, 2]}}, "never")
    resp = run(client, "create-json", "cat data.json")
    assert resp["exit_code"] == 0, resp
    assert resp["stdout"] == '{"k": [1, 2]}\n'


def test_create_duplicate_name_rejected(client):
    create_ok(client, "dup-env", {"a.txt": "first"})
    status, _, body = create(client, "dup-env", {"a.txt": "second"})
    assert_error(status, body)
    assert body["code"] == "ENVIRONMENT_EXISTS"
    # The original environment is untouched.
    resp = run(client, "dup-env", "cat a.txt")
    assert resp["stdout"] == "first"


@pytest.mark.parametrize("mode", ["sometimes", "", "NEVER", 1, True])
def test_create_invalid_concurrency_mode(client, mode):
    status, _, body = client.create_environment(
        {"name": f"bad-mode-{mode!r}", "concurrency_mode": mode}
    )
    assert_error(status, body)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"name": ""},
        {"name": 5},
        {"name": None},
        {"files": {"a.txt": "x"}},
    ],
)
def test_create_invalid_name(client, payload):
    status, _, body = client.create_environment(payload)
    assert_error(status, body)


@pytest.mark.parametrize(
    "idx,path", list(enumerate(["../escape.txt", "/abs.txt", "a/../../b.txt", ""]))
)
def test_create_invalid_file_path(client, idx, path):
    status, _, body = client.create_environment(
        {"name": f"bad-path-{idx}", "files": {path: "x"}}
    )
    assert_error(status, body)


def test_create_serialization_failure(client):
    status, _, body = client.create_environment(
        {"name": "bad-serialization", "files": {"notes.txt": {"not": "a string"}}}
    )
    assert_error(status, body)


def test_failed_create_does_not_register_environment(client):
    status, _, body = client.create_environment(
        {"name": "half-made", "files": {"ok.txt": "x", "bad.txt": {"a": 1}}}
    )
    assert_error(status, body)
    status, _, body = client.execute_raw({"command": "true", "environment": "half-made"})
    assert status == 404, body


def test_create_invalid_files_type(client):
    status, _, body = client.create_environment({"name": "bad-files", "files": ["a"]})
    assert_error(status, body)


def test_create_invalid_json_body(client):
    status, _, body = client.request("POST", "/v1/environment", raw="{nope")
    assert_error(status, body)


# ---------------------------------------------------------------- POST /v1/execute: environment field


def test_execute_missing_environment(client):
    status, _, body = client.execute_raw({"command": "echo hello"})
    assert status == 400, body
    assert body["code"] == "MISSING_ENVIRONMENT"
    assert isinstance(body["error"], str) and body["error"]


@pytest.mark.parametrize("value", ["", None])
def test_execute_empty_environment(client, value):
    status, _, body = client.execute_raw({"command": "echo hello", "environment": value})
    assert status == 400, body
    assert isinstance(body.get("code"), str) and body["code"]


def test_execute_non_string_environment(client):
    status, _, body = client.execute_raw({"command": "echo hello", "environment": 42})
    assert status == 400, body
    assert isinstance(body.get("code"), str) and body["code"]


def test_execute_unknown_environment(client):
    status, _, body = client.execute_raw({"command": "true", "environment": "nope"})
    assert status == 404, body
    assert body["code"] == "ENVIRONMENT_NOT_FOUND"
    assert isinstance(body["error"], str) and body["error"]


def test_execute_response_includes_environment_metadata(client):
    create_ok(client, "meta-env", {"x.txt": "x"}, "never")
    resp = run(client, "meta-env", "cat x.txt")
    assert resp["stdout"] == "x"
    assert resp["exit_code"] == 0
    assert resp["environment"] == {
        "name": "meta-env",
        "snapshot_source": "exclusive",
        "committed": True,
    }
    for key in ("id", "stdout", "stderr", "exit_code", "duration", "timed_out"):
        assert key in resp


# ---------------------------------------------------------------- never mode


def test_never_mode_state_persists_across_executions(client):
    create_ok(
        client,
        "etl-base",
        {"config.yaml": {"dsn": "sqlite:///db.sqlite", "mode": "full"}, "temp.txt": "t"},
        "never",
    )
    resp = run(
        client,
        "etl-base",
        "echo run >> run.log && rm -f temp.txt && grep -c dsn config.yaml > dsn.txt",
        track=["*.txt", "*.log"],
    )
    assert resp["exit_code"] == 0, resp
    assert resp["files"] == {"dsn.txt": "1\n", "run.log": "run\n"}
    assert resp["environment"] == {
        "name": "etl-base",
        "snapshot_source": "exclusive",
        "committed": True,
    }

    resp = run(client, "etl-base", "echo again >> run.log; ls; cat run.log")
    assert resp["exit_code"] == 0, resp
    assert resp["stdout"] == "config.yaml\ndsn.txt\nrun.log\nrun\nagain\n"
    assert resp["environment"]["committed"] is True


def test_never_mode_failed_command_still_runs_in_environment(client):
    create_ok(client, "never-fail", {"a.txt": "a"}, "never")
    resp = run(client, "never-fail", "echo b > b.txt; exit 3")
    assert resp["exit_code"] == 3
    assert resp["environment"]["name"] == "never-fail"
    resp = run(client, "never-fail", "ls -1")
    assert resp["exit_code"] == 0


def test_never_mode_concurrent_execution_rejected(client, tmp_path):
    create_ok(client, "never-busy", {"f.txt": "v0"}, "never")
    gate = Gate(tmp_path)
    t, box = run_in_thread(
        client, "never-busy", gate.block_cmd(after="echo v1 > f.txt")
    )
    try:
        gate.wait_started()
        status, _, body = client.execute_raw(
            {"command": "cat f.txt", "environment": "never-busy"}
        )
        assert status == 423, body
        assert body["code"] in ("ENVIRONMENT_IN_USE", "ENVIRONMENT_LOCKED")
        assert isinstance(body["error"], str) and body["error"]
    finally:
        first = finish(t, box, gate)
    assert first["environment"] == {
        "name": "never-busy",
        "snapshot_source": "exclusive",
        "committed": True,
    }
    # Lock is released after completion, and the first run's change was committed.
    resp = run(client, "never-busy", "cat ./f.txt")
    assert resp["stdout"] == "v1\n"


def test_never_mode_lock_is_per_environment(client, tmp_path):
    create_ok(client, "never-a", {"a.txt": "A"}, "never")
    create_ok(client, "never-b", {"b.txt": "B"}, "never")
    gate = Gate(tmp_path)
    t, box = run_in_thread(client, "never-a", gate.block_cmd())
    try:
        gate.wait_started()
        resp = run(client, "never-b", "cat b.txt")
        assert resp["stdout"] == "B"
    finally:
        finish(t, box, gate)


def test_never_mode_lock_released_after_timeout(client):
    create_ok(client, "never-timeout", {}, "never")
    status, _, resp = client.execute_raw(
        {"command": "sleep 5", "environment": "never-timeout", "timeout": 0.5}
    )
    assert status == 201, resp
    assert resp["timed_out"] is True
    resp = run(client, "never-timeout", "echo free")
    assert resp["stdout"] == "free\n"


# ---------------------------------------------------------------- fork mode


def test_fork_mode_sequential_is_exclusive_and_committed(client):
    create_ok(client, "fork-seq", {"counter.txt": "0"}, "fork")
    resp = run(client, "fork-seq", "echo 1 > counter.txt", track=["*.txt"])
    assert resp["exit_code"] == 0
    assert resp["files"] == {"counter.txt": "1\n"}
    assert resp["environment"] == {
        "name": "fork-seq",
        "snapshot_source": "exclusive",
        "committed": True,
    }
    resp = run(client, "fork-seq", "cat counter.txt")
    assert resp["stdout"] == "1\n"


def test_fork_mode_concurrent_execution_forks_current_state(client, tmp_path):
    create_ok(client, "fork-env", {"counter.txt": "0"}, "fork")
    resp = run(client, "fork-env", "echo 1 > counter.txt", track=["*.txt"])
    assert resp["files"] == {"counter.txt": "1\n"}

    gate = Gate(tmp_path)
    t, box = run_in_thread(
        client,
        "fork-env",
        gate.block_cmd(before="echo partial > counter.txt", after="echo 2 > counter.txt"),
    )
    try:
        gate.wait_started()
        status, _, t2 = client.execute_raw(
            {"command": "cat counter.txt", "environment": "fork-env", "track": ["*.txt"]}
        )
        assert status == 201, t2
        # T2 sees the last committed state, not T1's in-progress changes.
        assert t2["stdout"] == "1\n"
        assert t2["exit_code"] == 0
        assert t2["files"] == {"counter.txt": "1\n"}
        assert t2["environment"] == {
            "name": "fork-env",
            "snapshot_source": "current",
            "committed": True,
        }
    finally:
        t1 = finish(t, box, gate)
    assert t1["exit_code"] == 0
    assert t1["environment"] == {
        "name": "fork-env",
        "snapshot_source": "exclusive",
        "committed": True,
    }
    # T1 finished last; its state is what the environment now holds.
    resp = run(client, "fork-env", "cat ./counter.txt")
    assert resp["stdout"] == "2\n"
    assert resp["environment"]["snapshot_source"] == "exclusive"


def test_fork_mode_fork_does_not_affect_running_execution(client, tmp_path):
    create_ok(client, "fork-iso", {"v.txt": "orig\n"}, "fork")
    gate = Gate(tmp_path)
    t, box = run_in_thread(
        client, "fork-iso", gate.block_cmd(after="cat v.txt; ls"), track=["*.txt"]
    )
    try:
        gate.wait_started()
        t2 = run(client, "fork-iso", "echo forked > v.txt; echo x > extra.txt")
        assert t2["environment"]["snapshot_source"] == "current"
    finally:
        t1 = finish(t, box, gate)
    # The exclusive run's working directory was not touched by the fork.
    assert t1["stdout"] == "orig\nv.txt\n"
    assert t1["files"] == {"v.txt": "orig\n"}


# ---------------------------------------------------------------- base mode


def test_base_mode_executions_are_isolated(client):
    create_ok(
        client, "test-base", {"setup.sh": "#!/bin/bash\necho 'initialized'\n"}, "base"
    )
    resp = run(client, "test-base", "echo modified > state.txt", track=["*.txt"])
    assert resp["exit_code"] == 0
    assert resp["files"] == {"state.txt": "modified\n"}
    assert resp["environment"] == {
        "name": "test-base",
        "snapshot_source": "base",
        "committed": False,
    }
    resp = run(client, "test-base", "ls")
    assert resp["stdout"] == "setup.sh\n"
    assert resp["environment"] == {
        "name": "test-base",
        "snapshot_source": "base",
        "committed": False,
    }


def test_base_mode_modifications_and_deletions_not_persisted(client):
    create_ok(client, "base-del", {"keep.txt": "keep"}, "base")
    resp = run(client, "base-del", "rm keep.txt; echo changed > other.txt; ls")
    assert resp["stdout"] == "other.txt\n"
    resp = run(client, "base-del", "cat keep.txt; ls")
    assert resp["stdout"] == "keepkeep.txt\n"


def test_base_mode_allows_concurrent_executions(client, tmp_path):
    create_ok(client, "base-conc", {"seed.txt": "seed"}, "base")
    gate = Gate(tmp_path)
    t, box = run_in_thread(
        client, "base-conc", gate.block_cmd(before="echo busy > seed.txt")
    )
    try:
        gate.wait_started()
        t2 = run(client, "base-conc", "cat seed.txt")
        assert t2["stdout"] == "seed"
        assert t2["environment"] == {
            "name": "base-conc",
            "snapshot_source": "base",
            "committed": False,
        }
    finally:
        t1 = finish(t, box, gate)
    assert t1["environment"]["snapshot_source"] == "base"
    assert t1["environment"]["committed"] is False


# ---------------------------------------------------------------- interplay with other features


def test_environments_are_independent(client):
    create_ok(client, "indep-1", {"who.txt": "one"}, "never")
    create_ok(client, "indep-2", {"who.txt": "two"}, "never")
    run(client, "indep-1", "echo changed > who.txt")
    resp = run(client, "indep-2", "cat who.txt; ls")
    assert resp["stdout"] == "twowho.txt\n"


def test_request_files_overlay_environment_files(client):
    create_ok(client, "overlay-env", {"a.txt": "env-a", "b.txt": "env-b"}, "base")
    resp = run(
        client,
        "overlay-env",
        "cat a.txt; echo; cat b.txt; echo; cat c.txt",
        files={"a.txt": "req-a", "c.txt": "req-c"},
    )
    assert resp["stdout"] == "req-a\nenv-b\nreq-c"


def test_track_reports_environment_files(client):
    create_ok(client, "track-env", {"in/data.txt": "payload", "skip.bin": "x"}, "base")
    resp = run(client, "track-env", "true", track=["**/*.txt"])
    assert resp["files"] == {"in/data.txt": "payload"}


def test_chain_command_runs_in_environment(client):
    create_ok(client, "chain-env", {"n.txt": "5"}, "never")
    status, _, resp = client.execute_raw(
        {
            "command": [{"cmd": "cat n.txt > m.txt"}, {"cmd": "cat m.txt"}],
            "environment": "chain-env",
        }
    )
    assert status == 201, resp
    assert resp["exit_code"] == 0
    assert resp["commands"][1]["stdout"] == "5"
    assert resp["environment"]["name"] == "chain-env"
    resp = run(client, "chain-env", "cat m.txt; echo")
    assert resp["stdout"] == "5\n"
