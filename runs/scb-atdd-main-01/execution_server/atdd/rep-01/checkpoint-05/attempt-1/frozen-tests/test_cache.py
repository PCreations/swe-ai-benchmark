"""Acceptance tests for checkpoint 5: in-memory result caching."""
import uuid

import pytest

from test_execute import assert_error, assert_rounded3, is_json

# Produces output that differs on every real execution, so a cache hit is
# distinguishable from a re-run.
RAND = "head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \\n'"


def run(server, body):
    status, headers, resp = server.execute(body)
    assert status == 201, (status, resp)
    assert is_json(headers)
    assert uuid.UUID(resp["id"]).version == 4
    assert isinstance(resp.get("cached"), bool), resp
    return resp


def strip(resp):
    return {k: v for k, v in resp.items() if k not in ("id", "cached")}


# ---------------------------------------------------------------- hit / miss


def test_miss_then_hit(server):
    body = {"command": "echo 'hello from cache'", "timeout": 5}
    a = run(server, body)
    b = run(server, body)
    assert a["cached"] is False
    assert b["cached"] is True
    assert a["id"] != b["id"]
    assert a["stdout"] == b["stdout"] == "hello from cache\n"
    assert strip(a) == strip(b)
    assert_rounded3(b["duration"])


def test_hit_does_not_rerun(server):
    body = {"command": RAND}
    a = run(server, body)
    b = run(server, body)
    c = run(server, body)
    assert a["cached"] is False
    assert b["cached"] is True and c["cached"] is True
    assert len(a["stdout"]) == 32
    assert a["stdout"] == b["stdout"] == c["stdout"]
    assert len({a["id"], b["id"], c["id"]}) == 3


def test_failed_result_has_cached_flag(server):
    a = run(server, {"command": "echo err >&2; exit 3"})
    assert a["cached"] is False
    assert a["exit_code"] == 3


def test_tracked_files_returned_from_cache(server):
    body = {"command": RAND + " > t.txt; cat t.txt", "track": ["*.txt"]}
    a = run(server, body)
    b = run(server, body)
    assert a["cached"] is False and b["cached"] is True
    assert a["files"] == b["files"]
    assert b["files"]["t.txt"] == a["stdout"]


def test_different_files_miss(server):
    a = run(server, {"command": "cat input.txt", "files": {"input.txt": "version 1"}})
    b = run(server, {"command": "cat input.txt", "files": {"input.txt": "version 2"}})
    assert a["cached"] is False and b["cached"] is False
    assert a["stdout"] == "version 1"
    assert b["stdout"] == "version 2"
    c = run(server, {"command": "cat input.txt", "files": {"input.txt": "version 1"}})
    assert c["cached"] is True and c["stdout"] == "version 1"


def test_different_command_miss(server):
    a = run(server, {"command": "echo one"})
    b = run(server, {"command": "echo two"})
    assert a["cached"] is False and b["cached"] is False
    assert b["stdout"] == "two\n"


def test_different_env_miss(server):
    a = run(server, {"command": "echo $FOO", "env": {"FOO": "a"}})
    b = run(server, {"command": "echo $FOO", "env": {"FOO": "b"}})
    assert a["cached"] is False and b["cached"] is False
    assert a["stdout"] == "a\n" and b["stdout"] == "b\n"


def test_different_stdin_miss(server):
    a = run(server, {"command": "cat", "stdin": "x"})
    b = run(server, {"command": "cat", "stdin": "y"})
    assert a["cached"] is False and b["cached"] is False
    assert a["stdout"] == "x" and b["stdout"] == "y"


def test_different_track_miss(server):
    a = run(server, {"command": "echo hi > a.txt; echo yo > b.log", "track": ["*.txt"]})
    b = run(server, {"command": "echo hi > a.txt; echo yo > b.log", "track": ["*.log"]})
    assert a["cached"] is False and b["cached"] is False
    assert a["files"] == {"a.txt": "hi\n"}
    assert b["files"] == {"b.log": "yo\n"}


# ---------------------------------------------------------------- force


def test_force_bypasses_and_updates_cache(server):
    body = {"command": RAND + " > ts.txt && cat ts.txt", "track": ["*.txt"]}
    a = run(server, body)
    b = run(server, body)
    assert a["cached"] is False and b["cached"] is True
    assert b["stdout"] == a["stdout"]

    f = run(server, dict(body, force=True))
    assert f["cached"] is False
    assert f["stdout"] != a["stdout"]
    assert f["files"]["ts.txt"] == f["stdout"]

    c = run(server, body)
    assert c["cached"] is True
    assert c["stdout"] == f["stdout"]
    assert c["files"] == f["files"]


def test_force_on_first_request(server):
    body = {"command": RAND}
    a = run(server, dict(body, force=True))
    assert a["cached"] is False
    b = run(server, body)
    assert b["cached"] is True and b["stdout"] == a["stdout"]


def test_force_false_explicit_uses_cache(server):
    a = run(server, {"command": RAND})
    b = run(server, {"command": RAND, "force": False})
    assert a["cached"] is False
    assert b["cached"] is True and b["stdout"] == a["stdout"]


@pytest.mark.parametrize("value", ["yes", 1, None, [], {}])
def test_invalid_force(server, value):
    status, headers, body = server.execute({"command": "echo x", "force": value})
    assert_error(status, headers, body)


# ---------------------------------------------------------------- chains


def test_chain_cached(server):
    body = {
        "command": [
            {"cmd": "echo 'step 1' > out.txt"},
            {"cmd": "echo 'step 2' >> out.txt"},
            {"cmd": RAND},
        ],
        "track": ["*.txt"],
    }
    a = run(server, body)
    b = run(server, body)
    assert a["cached"] is False and b["cached"] is True
    assert a["id"] != b["id"]
    assert isinstance(b["commands"], list) and len(b["commands"]) == 3
    assert b["commands"] == a["commands"]
    assert b["files"] == {"out.txt": "step 1\nstep 2\n"}
    assert strip(a) == strip(b)
    for c in b["commands"]:
        assert "cached" not in c


def test_chain_different_continue_on_error_miss(server):
    cmds = [{"cmd": "exit 1"}, {"cmd": "echo after"}]
    a = run(server, {"command": cmds})
    b = run(server, {"command": cmds, "continue_on_error": True})
    assert a["cached"] is False and b["cached"] is False
    assert len(a["commands"]) == 1
    assert len(b["commands"]) == 2


# ---------------------------------------------------------------- stats


def test_stats_cache_empty(server):
    status, headers, body = server.stats()
    assert status == 200 and is_json(headers)
    cache = body["cache"]
    assert cache["hit_rate"] is None
    assert cache["hits"] in (0, None)
    assert cache["misses"] in (0, None)


def test_stats_cache_counts(server):
    run(server, {"command": "echo a"})
    run(server, {"command": "echo a"})
    run(server, {"command": "echo a"})
    status, _, body = server.stats()
    assert status == 200
    assert body["cache"]["hits"] == 2
    assert body["cache"]["misses"] == 1
    assert abs(body["cache"]["hit_rate"] - 0.667) < 1e-9


def test_stats_hit_rate_rounded(server):
    run(server, {"command": "echo a"})
    run(server, {"command": "echo b"})
    run(server, {"command": "echo c"})
    run(server, {"command": "echo a"})
    _, _, body = server.stats()
    c = body["cache"]
    assert c["hits"] == 1 and c["misses"] == 3
    assert abs(c["hit_rate"] - 0.25) < 1e-9
    run(server, {"command": "echo b"})
    run(server, {"command": "echo c"})
    _, _, body = server.stats()
    c = body["cache"]
    assert c["hits"] == 3 and c["misses"] == 3
    assert abs(c["hit_rate"] - 0.5) < 1e-9


def test_stats_cached_not_counted_as_ran(server):
    a = run(server, {"command": "sleep 0.3"})
    run(server, {"command": "sleep 0.3"})
    run(server, {"command": "sleep 0.3"})
    _, _, body = server.stats()
    assert body["ran"] == 1
    assert abs(body["duration"]["max"] - a["duration"]) <= 0.0021
    assert abs(body["duration"]["min"] - a["duration"]) <= 0.0021
    assert body["commands"]["total"] == 1
    assert body["commands"]["ran"] == 1


def test_stats_cached_chain_not_counted(server):
    body = {"command": [{"cmd": "true"}, {"cmd": "exit 1"}, {"cmd": "true"}]}
    run(server, body)
    run(server, body)
    _, _, s = server.stats()
    assert s["ran"] == 1
    assert s["commands"]["total"] == 3
    assert s["commands"]["ran"] == 2
    assert abs(s["commands"]["average"] - 3.0) < 1e-9
    assert s["cache"]["hits"] == 1
    assert s["cache"]["misses"] == 1
    assert abs(s["cache"]["hit_rate"] - 0.5) < 1e-9


def test_invalid_request_not_counted_in_cache(server):
    status, headers, body = server.execute({"command": 123})
    assert_error(status, headers, body)
    status, headers, body = server.execute({"command": "echo x", "force": "no"})
    assert_error(status, headers, body)
    run(server, {"command": "echo x"})
    _, _, s = server.stats()
    assert s["cache"]["hits"] == 0
    assert s["cache"]["misses"] == 1
    assert abs(s["cache"]["hit_rate"] - 0.0) < 1e-9
