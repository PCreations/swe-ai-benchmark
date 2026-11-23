"""Checkpoint 5: in-memory caching of execution results.

Cache behaviour is observed deterministically through a side-effect counter
file living outside the (per-request) working directory: every *real*
execution appends a line to it and prints the line count, so a cached response
repeats an old count while a real run reports a new one.
"""
import shlex
import uuid

import pytest

from test_execute import _assert_error

TOL = 0.0015
RESULT_KEYS = ("stdout", "stderr", "exit_code", "duration", "timed_out", "files")
CHAIN_KEYS = ("commands", "exit_code", "duration", "timed_out", "files")


def _is_json(hdrs):
    return "application/json" in (hdrs.get("Content-Type") or "")


def _counter_cmd(tmp_path, name="counter"):
    path = shlex.quote(str(tmp_path / name))
    return f"echo run >> {path}; wc -l < {path} | tr -d ' '"


def _ok(client, body):
    status, hdrs, resp = client.execute(body)
    assert status == 201, resp
    assert _is_json(hdrs)
    assert uuid.UUID(resp["id"]).version == 4
    assert isinstance(resp.get("cached"), bool), resp
    return resp


def _count(resp):
    return int(resp["stdout"].strip())


# ------------------------------------------------------------ hit / miss


def test_first_request_is_not_cached(client, tmp_path):
    r = _ok(client, {"command": _counter_cmd(tmp_path)})
    assert r["cached"] is False
    assert _count(r) == 1


def test_identical_request_is_served_from_cache(client, tmp_path):
    body = {"command": _counter_cmd(tmp_path), "timeout": 5}
    r1 = _ok(client, body)
    r2 = _ok(client, body)
    assert r1["cached"] is False
    assert r2["cached"] is True
    # Command was not re-run.
    assert _count(r2) == 1
    assert (tmp_path / "counter").read_text().count("run") == 1
    for k in RESULT_KEYS:
        assert r2.get(k) == r1.get(k), k


def test_cache_hit_gets_fresh_unique_id(client, tmp_path):
    body = {"command": _counter_cmd(tmp_path)}
    ids = {_ok(client, body)["id"] for _ in range(3)}
    assert len(ids) == 3


def test_cache_hit_spec_example_echo(client):
    body = {"command": "echo 'hello from cache cp5'", "timeout": 5}
    r1 = _ok(client, body)
    r2 = _ok(client, body)
    assert r2["cached"] is True
    assert r2["stdout"] == "hello from cache cp5\n"
    assert r2["stderr"] == ""
    assert r2["exit_code"] == 0
    assert r2["timed_out"] is False
    # Untracked runs omit "files" (checkpoint 2 behaviour); an empty map is also fine.
    assert r2.get("files", {}) == {}
    assert r2["duration"] == r1["duration"]
    assert r2["id"] != r1["id"]


def test_failed_command_result_is_cached(client, tmp_path):
    body = {"command": _counter_cmd(tmp_path) + "; echo oops >&2; exit 3"}
    r1 = _ok(client, body)
    r2 = _ok(client, body)
    assert r1["cached"] is False
    assert r1["exit_code"] == 3
    assert r2["cached"] is True
    assert r2["exit_code"] == 3
    assert r2["stderr"] == r1["stderr"] == "oops\n"
    assert _count(r2) == 1


def test_tracked_files_returned_from_cache(client, tmp_path):
    body = {
        "command": _counter_cmd(tmp_path) + " > out.txt; cat out.txt",
        "track": ["*.txt"],
    }
    r1 = _ok(client, body)
    r2 = _ok(client, body)
    assert r1["files"] == {"out.txt": "1\n"}
    assert r2["cached"] is True
    assert r2["files"] == {"out.txt": "1\n"}
    assert r2["stdout"] == "1\n"


# ------------------------------------------------------ differing inputs


@pytest.mark.parametrize(
    "a, b",
    [
        ({"files": {"input.txt": "version 1"}}, {"files": {"input.txt": "version 2"}}),
        ({"files": {"a.txt": "x"}}, {"files": {"b.txt": "x"}}),
        ({"env": {"FOO": "1"}}, {"env": {"FOO": "2"}}),
        ({"stdin": "one"}, {"stdin": "two"}),
        ({"timeout": 5}, {"timeout": 6}),
        ({"track": ["*.txt"]}, {"track": ["*.log"]}),
    ],
    ids=["file_content", "file_name", "env", "stdin", "timeout", "track"],
)
def test_different_inputs_are_cache_misses(client, tmp_path, a, b):
    cmd = _counter_cmd(tmp_path)
    r1 = _ok(client, {"command": cmd, **a})
    r2 = _ok(client, {"command": cmd, **b})
    assert r1["cached"] is False
    assert r2["cached"] is False
    assert _count(r1) == 1
    assert _count(r2) == 2
    # Each variant is cached independently.
    r3 = _ok(client, {"command": cmd, **a})
    r4 = _ok(client, {"command": cmd, **b})
    assert r3["cached"] is True and _count(r3) == 1
    assert r4["cached"] is True and _count(r4) == 2


def test_different_command_is_cache_miss(client, tmp_path):
    cmd = _counter_cmd(tmp_path)
    r1 = _ok(client, {"command": cmd})
    r2 = _ok(client, {"command": cmd + "; true"})
    assert r2["cached"] is False
    assert _count(r1) == 1
    assert _count(r2) == 2


def test_spec_example_different_files(client):
    r1 = _ok(client, {"command": "cat input.txt # cp5", "files": {"input.txt": "version 1"}})
    r2 = _ok(client, {"command": "cat input.txt # cp5", "files": {"input.txt": "version 2"}})
    assert r1["stdout"] == "version 1"
    assert r2["stdout"] == "version 2"
    assert r2["cached"] is False


def test_continue_on_error_difference_is_cache_miss(client, tmp_path):
    chain = [{"cmd": _counter_cmd(tmp_path)}]
    r1 = _ok(client, {"command": chain, "continue_on_error": False})
    r2 = _ok(client, {"command": chain, "continue_on_error": True})
    assert r1["cached"] is False
    assert r2["cached"] is False
    assert r2["commands"][0]["stdout"] == "2\n"


# ------------------------------------------------------------------ force


def test_force_bypasses_cache_and_updates_it(client, tmp_path):
    cmd = _counter_cmd(tmp_path)
    r1 = _ok(client, {"command": cmd})
    r2 = _ok(client, {"command": cmd})
    r3 = _ok(client, {"command": cmd, "force": True})
    r4 = _ok(client, {"command": cmd})
    assert (r1["cached"], _count(r1)) == (False, 1)
    assert (r2["cached"], _count(r2)) == (True, 1)
    assert (r3["cached"], _count(r3)) == (False, 2)
    # Forced run replaced the cache entry.
    assert (r4["cached"], _count(r4)) == (True, 2)


def test_force_false_uses_cache(client, tmp_path):
    cmd = _counter_cmd(tmp_path)
    r1 = _ok(client, {"command": cmd, "force": False})
    r2 = _ok(client, {"command": cmd, "force": False})
    assert r1["cached"] is False
    assert r2["cached"] is True
    assert _count(r2) == 1


def test_force_on_first_request_runs(client, tmp_path):
    r = _ok(client, {"command": _counter_cmd(tmp_path), "force": True})
    assert r["cached"] is False
    assert _count(r) == 1


def test_force_with_tracked_files_spec_example(client, tmp_path):
    cmd = _counter_cmd(tmp_path) + " > timestamp.txt && cat timestamp.txt"
    body = {"command": cmd, "track": ["*.txt"]}
    r1 = _ok(client, body)
    r2 = _ok(client, body)
    r3 = _ok(client, {**body, "force": True})
    assert r1["files"] == {"timestamp.txt": "1\n"}
    assert r2["cached"] is True and r2["files"] == {"timestamp.txt": "1\n"}
    assert r3["cached"] is False
    assert r3["files"] == {"timestamp.txt": "2\n"}
    assert r3["stdout"] == "2\n"


@pytest.mark.parametrize("bad", ["yes", 1, None, [], {}], ids=["str", "int", "null", "list", "obj"])
def test_invalid_force_is_rejected(client, bad):
    status, hdrs, body = client.execute({"command": "true", "force": bad})
    _assert_error(status, hdrs, body)


# ----------------------------------------------------------------- chains


def test_chain_is_cached(client, tmp_path):
    body = {
        "command": [
            {"cmd": "echo 'step 1' > out.txt"},
            {"cmd": _counter_cmd(tmp_path) + " >> out.txt"},
        ],
        "track": ["*.txt"],
    }
    r1 = _ok(client, body)
    r2 = _ok(client, body)
    assert r1["cached"] is False
    assert r2["cached"] is True
    assert r1["files"] == {"out.txt": "step 1\n1\n"}
    for k in CHAIN_KEYS:
        assert r2[k] == r1[k], k
    assert "stdout" not in r2 and "stderr" not in r2
    assert [c["cmd"] for c in r2["commands"]] == [c["cmd"] for c in body["command"]]
    r3 = _ok(client, {**body, "force": True})
    assert r3["cached"] is False
    assert r3["files"] == {"out.txt": "step 1\n2\n"}


def test_chain_with_different_step_is_miss(client, tmp_path):
    c = _counter_cmd(tmp_path)
    r1 = _ok(client, {"command": [{"cmd": c}]})
    r2 = _ok(client, {"command": [{"cmd": c, "required": True}]})
    r3 = _ok(client, {"command": [{"cmd": c, "timeout": 7}]})
    assert r1["cached"] is False
    assert r2["cached"] is False
    assert r3["cached"] is False
    assert r3["commands"][0]["stdout"] == "3\n"


# ------------------------------------------------------------------ stats


def test_stats_empty_cache_block(fresh_client):
    status, hdrs, body = fresh_client.stats()
    assert status == 200
    assert _is_json(hdrs)
    cache = body["cache"]
    assert set(cache) >= {"hits", "misses", "hit_rate"}
    assert cache["hit_rate"] is None
    assert cache["hits"] in (0, None)
    assert cache["misses"] in (0, None)


def test_stats_cache_hits_and_misses(fresh_client, tmp_path):
    cmd = _counter_cmd(tmp_path)
    for _ in range(3):
        _ok(fresh_client, {"command": cmd})
    _ok(fresh_client, {"command": "true"})
    # Invalid requests count as neither hit nor miss.
    status, _, _ = fresh_client.execute({"command": ""})
    assert 400 <= status < 500

    status, _, body = fresh_client.stats()
    assert status == 200
    assert body["cache"]["hits"] == 2
    assert body["cache"]["misses"] == 2
    assert abs(body["cache"]["hit_rate"] - 0.5) <= TOL


def test_stats_hit_rate_rounded(fresh_client, tmp_path):
    cmd = _counter_cmd(tmp_path)
    for _ in range(3):
        _ok(fresh_client, {"command": cmd})
    status, _, body = fresh_client.stats()
    assert body["cache"]["hits"] == 2
    assert body["cache"]["misses"] == 1
    assert body["cache"]["hit_rate"] == 0.667


def test_stats_exclude_cached_executions(fresh_client, tmp_path):
    cmd = "sleep 0.2; " + _counter_cmd(tmp_path)
    r1 = _ok(fresh_client, {"command": cmd})
    for _ in range(3):
        assert _ok(fresh_client, {"command": cmd})["cached"] is True
    status, _, body = fresh_client.stats()
    assert body["ran"] == 1
    assert abs(body["duration"]["max"] - r1["duration"]) <= TOL
    assert body["duration"]["stddev"] == 0
    c = body["commands"]
    assert c["total"] == 1
    assert c["ran"] == 1


def test_stats_exclude_cached_chain_commands(fresh_client, tmp_path):
    body = {"command": [{"cmd": _counter_cmd(tmp_path)}, {"cmd": "true"}, {"cmd": "true"}]}
    _ok(fresh_client, body)
    assert _ok(fresh_client, body)["cached"] is True
    status, _, s = fresh_client.stats()
    assert s["ran"] == 1
    assert s["commands"]["total"] == 3
    assert s["commands"]["ran"] == 3
    assert abs(s["commands"]["average"] - 3.0) <= TOL


def test_stats_forced_run_is_counted_as_ran(fresh_client, tmp_path):
    cmd = _counter_cmd(tmp_path)
    _ok(fresh_client, {"command": cmd})
    _ok(fresh_client, {"command": cmd})
    _ok(fresh_client, {"command": cmd, "force": True})
    status, _, body = fresh_client.stats()
    assert body["ran"] == 2
    assert body["cache"]["hits"] == 1
