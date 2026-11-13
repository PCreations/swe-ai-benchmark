"""Acceptance tests for checkpoint 3: command chains."""
import statistics
import uuid

import pytest

from test_execute import RESULT_KEYS, assert_error, assert_rounded3, is_json

CMD_KEYS = {"cmd", "stdout", "stderr", "exit_code", "duration", "timed_out"}


def chain(server, body):
    status, headers, resp = server.execute(body)
    assert status == 201, (status, resp)
    assert is_json(headers)
    assert isinstance(resp.get("commands"), list), resp
    for c in resp["commands"]:
        assert CMD_KEYS <= set(c), c
        assert_rounded3(c["duration"])
    assert uuid.UUID(resp["id"]).version == 4
    assert_rounded3(resp["duration"])
    assert {"exit_code", "duration", "timed_out"} <= set(resp)
    return resp


def assert_sum_duration(resp):
    total = sum(c["duration"] for c in resp["commands"])
    assert abs(resp["duration"] - total) <= 0.0011 * (len(resp["commands"]) + 1), resp


# ---------------------------------------------------------------- semantics


def test_all_succeed(server):
    resp = chain(server, {"command": [{"cmd": "echo one"}, {"cmd": "echo two"}]})
    cmds = resp["commands"]
    assert [c["cmd"] for c in cmds] == ["echo one", "echo two"]
    assert [c["stdout"] for c in cmds] == ["one\n", "two\n"]
    assert all(c["stderr"] == "" for c in cmds)
    assert all(c["exit_code"] == 0 for c in cmds)
    assert all(c["timed_out"] is False for c in cmds)
    assert all("required" not in c for c in cmds)
    assert resp["exit_code"] == 0
    assert resp["timed_out"] is False
    assert "stdout" not in resp and "stderr" not in resp
    assert_sum_duration(resp)


def test_stop_on_first_failure(server):
    resp = chain(server, {"command": [
        {"cmd": "echo 'step 1' && exit 0"},
        {"cmd": "echo 'step 2' && exit 1"},
        {"cmd": "echo 'step 3'"},
    ]})
    cmds = resp["commands"]
    assert len(cmds) == 2
    assert cmds[0]["cmd"] == "echo 'step 1' && exit 0"
    assert cmds[0]["stdout"] == "step 1\n" and cmds[0]["exit_code"] == 0
    assert cmds[1]["cmd"] == "echo 'step 2' && exit 1"
    assert cmds[1]["stdout"] == "step 2\n" and cmds[1]["exit_code"] == 1
    assert resp["exit_code"] == 1
    assert resp["timed_out"] is False
    assert_sum_duration(resp)


def test_required_runs_after_failure_and_shares_workdir(server):
    resp = chain(server, {
        "command": [
            {"cmd": "sh -c 'echo build > artifact.txt'"},
            {"cmd": "sh -c 'cat nope.txt'"},
            {"cmd": "sh -c 'echo skipped >> artifact.txt'"},
            {"cmd": "sh -c 'echo cleanup >> artifact.txt'", "required": True},
        ],
        "track": ["*.txt"],
    })
    cmds = resp["commands"]
    assert [c["cmd"] for c in cmds] == [
        "sh -c 'echo build > artifact.txt'",
        "sh -c 'cat nope.txt'",
        "sh -c 'echo cleanup >> artifact.txt'",
    ]
    assert cmds[0]["exit_code"] == 0
    assert cmds[1]["exit_code"] != 0
    assert "nope.txt" in cmds[1]["stderr"]
    assert cmds[2]["exit_code"] == 0
    assert cmds[2]["required"] is True
    assert "required" not in cmds[0] and "required" not in cmds[1]
    assert resp["exit_code"] == cmds[1]["exit_code"]
    assert resp["files"] == {"artifact.txt": "build\ncleanup\n"}
    assert_sum_duration(resp)


def test_required_command_in_successful_chain(server):
    resp = chain(server, {"command": [
        {"cmd": "echo a"},
        {"cmd": "echo b", "required": True},
    ]})
    cmds = resp["commands"]
    assert len(cmds) == 2
    assert cmds[1]["required"] is True
    assert cmds[1]["stdout"] == "b\n"
    assert resp["exit_code"] == 0


def test_failing_required_does_not_mask_first_exit_code(server):
    resp = chain(server, {"command": [
        {"cmd": "exit 3"},
        {"cmd": "echo skipped"},
        {"cmd": "exit 5", "required": True},
    ]})
    cmds = resp["commands"]
    assert [c["exit_code"] for c in cmds] == [3, 5]
    assert resp["exit_code"] == 3


def test_continue_on_error(server):
    resp = chain(server, {
        "command": [
            {"cmd": "echo 'test 1' && exit 1"},
            {"cmd": "echo 'test 2' && exit 0"},
            {"cmd": "echo 'test 3' && exit 2"},
        ],
        "continue_on_error": True,
    })
    cmds = resp["commands"]
    assert [c["stdout"] for c in cmds] == ["test 1\n", "test 2\n", "test 3\n"]
    assert [c["exit_code"] for c in cmds] == [1, 0, 2]
    assert resp["exit_code"] == 1
    assert resp["timed_out"] is False
    assert_sum_duration(resp)


def test_continue_on_error_false_explicit(server):
    resp = chain(server, {
        "command": [{"cmd": "exit 4"}, {"cmd": "echo no"}],
        "continue_on_error": False,
    })
    assert len(resp["commands"]) == 1
    assert resp["exit_code"] == 4


def test_per_command_timeout_then_required(server):
    resp = chain(server, {
        "command": [
            {"cmd": "echo fast"},
            {"cmd": "sleep 5", "timeout": 0.5},
            {"cmd": "echo skipped"},
            {"cmd": "echo 'never runs'", "required": True},
        ],
        "timeout": 10,
    })
    cmds = resp["commands"]
    assert [c["cmd"] for c in cmds] == ["echo fast", "sleep 5", "echo 'never runs'"]
    assert cmds[0]["timed_out"] is False and cmds[0]["stdout"] == "fast\n"
    assert cmds[1]["timed_out"] is True
    assert cmds[1]["exit_code"] == -1
    assert 0.4 <= cmds[1]["duration"] < 4
    assert cmds[2]["stdout"] == "never runs\n"
    assert cmds[2]["exit_code"] == 0 and cmds[2]["timed_out"] is False
    assert cmds[2]["required"] is True
    assert resp["exit_code"] == -1
    assert resp["timed_out"] is True
    assert_sum_duration(resp)


def test_default_timeout_applies_to_commands_without_one(server):
    resp = chain(server, {
        "command": [{"cmd": "sleep 5"}, {"cmd": "echo after"}],
        "timeout": 0.5,
        "continue_on_error": True,
    })
    cmds = resp["commands"]
    assert cmds[0]["timed_out"] is True and cmds[0]["exit_code"] == -1
    assert cmds[0]["duration"] < 4
    assert cmds[1]["stdout"] == "after\n" and cmds[1]["timed_out"] is False
    assert resp["timed_out"] is True
    assert resp["exit_code"] == -1


def test_per_command_timeout_overrides_default(server):
    resp = chain(server, {
        "command": [{"cmd": "sleep 0.3 && echo done", "timeout": 10}],
        "timeout": 0.1,
    })
    c = resp["commands"][0]
    assert c["timed_out"] is False
    assert c["stdout"] == "done\n"
    assert resp["timed_out"] is False


def test_stdin_only_to_first_command(server):
    resp = chain(server, {
        "command": [{"cmd": "cat"}, {"cmd": "cat"}],
        "stdin": "hello\n",
    })
    cmds = resp["commands"]
    assert cmds[0]["stdout"] == "hello\n"
    assert cmds[1]["stdout"] == ""
    assert cmds[1]["timed_out"] is False


def test_stdin_array_to_first_command(server):
    resp = chain(server, {
        "command": [{"cmd": "cat"}, {"cmd": "cat"}],
        "stdin": ["a", "b"],
    })
    assert resp["commands"][0]["stdout"] == "a\nb\n"
    assert resp["commands"][1]["stdout"] == ""


def test_env_and_files_shared_by_all_commands(server):
    resp = chain(server, {
        "command": [
            {"cmd": "echo $GREETING"},
            {"cmd": "cat in.txt"},
            {"cmd": "echo $GREETING-again"},
        ],
        "env": {"GREETING": "hey"},
        "files": {"in.txt": "content\n"},
    })
    assert [c["stdout"] for c in resp["commands"]] == ["hey\n", "content\n", "hey-again\n"]


def test_later_command_sees_earlier_artifacts(server):
    resp = chain(server, {
        "command": [
            {"cmd": "mkdir -p out && printf 'x' > out/a.bin"},
            {"cmd": "cat out/a.bin"},
        ],
    })
    assert resp["commands"][1]["stdout"] == "x"
    assert resp["exit_code"] == 0


def test_tracked_files_after_all_commands(server):
    resp = chain(server, {
        "command": [
            {"cmd": "printf 'one\\n' > a.txt"},
            {"cmd": "printf 'two\\n' >> a.txt && printf 'b\\n' > b.txt"},
            {"cmd": "rm b.txt"},
        ],
        "track": ["*.txt"],
    })
    assert resp["files"] == {"a.txt": "one\ntwo\n"}


def test_single_command_chain(server):
    resp = chain(server, {"command": [{"cmd": "echo solo"}]})
    assert len(resp["commands"]) == 1
    assert resp["commands"][0]["stdout"] == "solo\n"
    assert resp["exit_code"] == 0


def test_string_command_backward_compatible(server):
    status, _, resp = server.execute({"command": "echo 'hello world'"})
    assert status == 201
    assert RESULT_KEYS <= set(resp)
    assert "commands" not in resp
    assert resp["stdout"] == "hello world\n"
    assert resp["exit_code"] == 0


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize("command", [
    [],
    ["echo hi"],
    [{"cmd": "echo hi"}, 5],
    [{}],
    [{"cmd": None}],
    [{"cmd": 42}],
    [{"cmd": ""}],
    [{"cmd": "echo hi", "timeout": "fast"}],
    [{"cmd": "echo hi", "timeout": -1}],
    [{"cmd": "echo hi", "timeout": 0}],
    [{"cmd": "echo hi", "required": "yes"}],
    {"cmd": "echo hi"},
    42,
])
def test_invalid_command_structure(server, command):
    status, headers, body = server.execute({"command": command})
    assert_error(status, headers, body)


def test_invalid_continue_on_error(server):
    status, headers, body = server.execute(
        {"command": [{"cmd": "echo hi"}], "continue_on_error": "yes"}
    )
    assert_error(status, headers, body)


def test_invalid_chain_not_counted_in_stats(server):
    status, _, _ = server.execute({"command": [{"cmd": 1}]})
    assert 400 <= status < 500
    _, _, stats = server.stats()
    assert stats["ran"] == 0
    assert stats["commands"]["total"] == 0
    assert stats["commands"]["ran"] == 0


# ---------------------------------------------------------------- stats


DKEYS = ("average", "median", "max", "min", "stddev")


def test_stats_commands_empty(server):
    status, headers, body = server.stats()
    assert status == 200 and is_json(headers)
    assert body["ran"] == 0
    c = body["commands"]
    assert c["total"] == 0
    assert c["ran"] == 0
    assert c["average"] is None
    assert c["average_ran"] is None
    for k in DKEYS:
        assert c["duration"][k] is None
        assert body["duration"][k] is None


def test_stats_commands_after_chains(server):
    r1 = chain(server, {"command": [
        {"cmd": "echo a"}, {"cmd": "exit 1"}, {"cmd": "echo skipped"},
    ]})
    r2 = chain(server, {"command": [
        {"cmd": "sleep 0.3"}, {"cmd": "echo b"}, {"cmd": "echo c"},
    ]})
    assert len(r1["commands"]) == 2 and len(r2["commands"]) == 3

    status, _, body = server.stats()
    assert status == 200
    assert body["ran"] == 2
    c = body["commands"]
    assert c["total"] == 6
    assert c["ran"] == 5
    assert abs(c["average"] - 3.0) < 1e-9
    assert isinstance(c["average_ran"], (int, float))

    cmd_durs = [x["duration"] for x in r1["commands"] + r2["commands"]]
    tol = 0.0021
    cd = c["duration"]
    for k in DKEYS:
        assert_rounded3(cd[k])
    assert abs(cd["max"] - max(cmd_durs)) <= tol
    assert abs(cd["min"] - min(cmd_durs)) <= tol
    assert abs(cd["median"] - statistics.median(cmd_durs)) <= tol
    assert abs(cd["average"] - statistics.mean(cmd_durs)) <= tol
    assert cd["max"] >= 0.29
    assert cd["stddev"] >= 0

    req_durs = [r1["duration"], r2["duration"]]
    d = body["duration"]
    for k in DKEYS:
        assert_rounded3(d[k])
    assert abs(d["max"] - max(req_durs)) <= tol
    assert abs(d["min"] - min(req_durs)) <= tol
    assert abs(d["average"] - statistics.mean(req_durs)) <= tol


def test_stats_commands_average_rounded(server):
    chain(server, {"command": [{"cmd": "true"}]})
    chain(server, {"command": [{"cmd": "true"}, {"cmd": "true"}]})
    chain(server, {"command": [{"cmd": "true"}, {"cmd": "true"}, {"cmd": "true"}, {"cmd": "true"}]})
    _, _, body = server.stats()
    c = body["commands"]
    assert body["ran"] == 3
    assert c["total"] == 7
    assert c["ran"] == 7
    assert abs(c["average"] - 2.333) < 1e-9
