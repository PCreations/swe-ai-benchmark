"""Acceptance tests for checkpoint 4: command chains."""

import re
import statistics

import pytest

from test_execute import UUID4, _is_3dp, assert_error

CMD_FIELDS = {"cmd", "stdout", "stderr", "exit_code", "duration", "timed_out"}
STAT_KEYS = ("average", "median", "max", "min", "stddev")


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def assert_chain_shape(b):
    assert {"id", "commands", "exit_code", "duration", "timed_out"} <= set(b)
    assert isinstance(b["id"], str) and UUID4.match(b["id"].lower())
    assert isinstance(b["commands"], list)
    assert isinstance(b["exit_code"], int) and not isinstance(b["exit_code"], bool)
    assert _num(b["duration"]) and b["duration"] >= 0 and _is_3dp(b["duration"])
    assert isinstance(b["timed_out"], bool)
    for c in b["commands"]:
        assert CMD_FIELDS <= set(c), c
        assert isinstance(c["cmd"], str)
        assert isinstance(c["stdout"], str)
        assert isinstance(c["stderr"], str)
        assert isinstance(c["exit_code"], int) and not isinstance(c["exit_code"], bool)
        assert _num(c["duration"]) and c["duration"] >= 0 and _is_3dp(c["duration"])
        assert isinstance(c["timed_out"], bool)
    # No top-level stdout/stderr in chain format.
    assert "stdout" not in b and "stderr" not in b


def _chain(client, body, timeout=40):
    r = client.execute(body, timeout=timeout)
    assert r.status == 201, (r.status, r.payload)
    assert "application/json" in r.content_type
    b = r.json()
    assert_chain_shape(b)
    return b


def _sum_ok(b):
    total = sum(c["duration"] for c in b["commands"])
    assert abs(b["duration"] - total) <= 0.002 * max(1, len(b["commands"]))


# ---------- spec examples ----------


def test_stop_on_first_failure(client):
    b = _chain(
        client,
        {
            "command": [
                {"cmd": "echo 'step 1' && exit 0"},
                {"cmd": "echo 'step 2' && exit 1"},
                {"cmd": "echo 'step 3'"},
            ]
        },
    )
    cmds = b["commands"]
    assert len(cmds) == 2
    assert cmds[0]["cmd"] == "echo 'step 1' && exit 0"
    assert cmds[0]["stdout"] == "step 1\n"
    assert cmds[0]["stderr"] == ""
    assert cmds[0]["exit_code"] == 0
    assert cmds[0]["timed_out"] is False
    assert cmds[1]["cmd"] == "echo 'step 2' && exit 1"
    assert cmds[1]["stdout"] == "step 2\n"
    assert cmds[1]["exit_code"] == 1
    assert b["exit_code"] == 1
    assert b["timed_out"] is False
    assert b.get("files", {}) == {}
    for c in cmds:
        assert "required" not in c
    _sum_ok(b)


def test_required_runs_despite_failure_with_tracking(client):
    b = _chain(
        client,
        {
            "command": [
                {"cmd": "sh -c 'echo build > artifact.txt'"},
                {"cmd": "sh -c 'cat nope.txt'"},
                {"cmd": "sh -c 'echo cleanup >> artifact.txt'", "required": True},
            ],
            "track": ["*.txt"],
        },
    )
    cmds = b["commands"]
    assert len(cmds) == 3
    assert cmds[0]["exit_code"] == 0
    assert cmds[1]["exit_code"] != 0
    assert "nope.txt" in cmds[1]["stderr"]
    assert cmds[2]["cmd"] == "sh -c 'echo cleanup >> artifact.txt'"
    assert cmds[2]["exit_code"] == 0
    assert cmds[2]["required"] is True
    assert "required" not in cmds[0] and "required" not in cmds[1]
    assert b["exit_code"] == cmds[1]["exit_code"]
    assert b["timed_out"] is False
    assert b["files"] == {"artifact.txt": "build\ncleanup\n"}
    _sum_ok(b)


def test_continue_on_error(client):
    b = _chain(
        client,
        {
            "command": [
                {"cmd": "echo 'test 1' && exit 1"},
                {"cmd": "echo 'test 2' && exit 0"},
                {"cmd": "echo 'test 3' && exit 1"},
            ],
            "continue_on_error": True,
        },
    )
    cmds = b["commands"]
    assert [c["stdout"] for c in cmds] == ["test 1\n", "test 2\n", "test 3\n"]
    assert [c["exit_code"] for c in cmds] == [1, 0, 1]
    assert b["exit_code"] == 1
    assert b["timed_out"] is False
    assert b.get("files", {}) == {}
    _sum_ok(b)


def test_per_command_timeout_then_required(client):
    b = _chain(
        client,
        {
            "command": [
                {"cmd": "echo fast"},
                {"cmd": "sleep 5", "timeout": 1},
                {"cmd": "echo 'never runs'", "required": True},
            ],
            "timeout": 10,
        },
    )
    cmds = b["commands"]
    assert len(cmds) == 3
    assert cmds[0]["stdout"] == "fast\n" and cmds[0]["timed_out"] is False
    assert cmds[1]["timed_out"] is True
    assert cmds[1]["exit_code"] == -1
    assert 0.9 <= cmds[1]["duration"] < 4.5
    assert cmds[2]["stdout"] == "never runs\n"
    assert cmds[2]["exit_code"] == 0
    assert cmds[2]["required"] is True
    assert b["exit_code"] == -1
    assert b["timed_out"] is True
    _sum_ok(b)


def test_string_command_backward_compatible(client):
    r = client.execute({"command": "echo 'hello world'"})
    assert r.status == 201
    b = r.json()
    assert "commands" not in b
    assert b["stdout"] == "hello world\n"
    assert b["stderr"] == ""
    assert b["exit_code"] == 0
    assert b["timed_out"] is False


# ---------- chain semantics ----------


def test_all_succeed(client):
    b = _chain(client, {"command": [{"cmd": "echo a"}, {"cmd": "echo b"}, {"cmd": "echo c"}]})
    assert [c["stdout"] for c in b["commands"]] == ["a\n", "b\n", "c\n"]
    assert b["exit_code"] == 0
    assert b["timed_out"] is False
    _sum_ok(b)


def test_single_element_chain_uses_chain_format(client):
    b = _chain(client, {"command": [{"cmd": "echo only"}]})
    assert len(b["commands"]) == 1
    assert b["commands"][0]["stdout"] == "only\n"
    assert b["exit_code"] == 0


def test_shared_working_directory(client):
    b = _chain(
        client,
        {
            "command": [
                {"cmd": "mkdir -p out && printf 'x' > out/a.bin"},
                {"cmd": "cat out/a.bin input.txt"},
            ],
            "files": {"input.txt": "IN"},
        },
    )
    assert b["commands"][1]["stdout"] == "xIN"
    assert b["exit_code"] == 0


def test_env_applies_to_all_commands(client):
    b = _chain(
        client,
        {
            "command": [{"cmd": 'printf "%s" "$V1"'}, {"cmd": 'printf "%s" "$V1"'}],
            "env": {"V1": "val"},
        },
    )
    assert [c["stdout"] for c in b["commands"]] == ["val", "val"]


def test_stdin_only_first_command(client):
    b = _chain(
        client,
        {"command": [{"cmd": "cat"}, {"cmd": "cat", "timeout": 5}], "stdin": "data"},
    )
    assert b["commands"][0]["stdout"] == "data"
    assert b["commands"][1]["stdout"] == ""
    assert b["commands"][1]["timed_out"] is False


def test_stdin_array_only_first_command(client):
    b = _chain(
        client,
        {"command": [{"cmd": "cat"}, {"cmd": "cat", "timeout": 5}], "stdin": ["l1", "l2"]},
    )
    out = b["commands"][0]["stdout"]
    assert "l1" in out and "l2" in out and out.index("l1") < out.index("l2")
    assert b["commands"][1]["stdout"] == ""


def test_default_timeout_applies_to_commands_without_one(client):
    b = _chain(client, {"command": [{"cmd": "sleep 5"}], "timeout": 0.5})
    c = b["commands"][0]
    assert c["timed_out"] is True
    assert c["exit_code"] == -1
    assert b["timed_out"] is True
    assert b["exit_code"] == -1


def test_per_command_timeout_overrides_default(client):
    b = _chain(
        client,
        {"command": [{"cmd": "sleep 1.2 && echo done", "timeout": 10}], "timeout": 0.3},
    )
    c = b["commands"][0]
    assert c["timed_out"] is False
    assert c["stdout"] == "done\n"
    assert b["timed_out"] is False


def test_timeout_stops_chain_without_required(client):
    b = _chain(client, {"command": [{"cmd": "sleep 5", "timeout": 0.5}, {"cmd": "echo after"}]})
    assert len(b["commands"]) == 1
    assert b["timed_out"] is True
    assert b["exit_code"] == -1


def test_overall_exit_code_is_first_nonzero(client):
    b = _chain(
        client,
        {
            "command": [{"cmd": "exit 0"}, {"cmd": "exit 3"}, {"cmd": "exit 5"}],
            "continue_on_error": True,
        },
    )
    assert [c["exit_code"] for c in b["commands"]] == [0, 3, 5]
    assert b["exit_code"] == 3


def test_required_failure_after_success_sets_exit_code(client):
    b = _chain(client, {"command": [{"cmd": "true"}, {"cmd": "exit 4", "required": True}]})
    assert len(b["commands"]) == 2
    assert b["commands"][1]["required"] is True
    assert b["exit_code"] == 4


def test_skipped_non_required_but_later_required_runs(client):
    b = _chain(
        client,
        {
            "command": [
                {"cmd": "exit 2"},
                {"cmd": "echo skipped1"},
                {"cmd": "echo req1", "required": True},
                {"cmd": "echo skipped2"},
                {"cmd": "echo req2", "required": True},
            ]
        },
    )
    assert [c["cmd"] for c in b["commands"]] == ["exit 2", "echo req1", "echo req2"]
    assert [c["stdout"] for c in b["commands"]] == ["", "req1\n", "req2\n"]
    assert b["exit_code"] == 2
    _sum_ok(b)


def test_continue_on_error_false_explicit(client):
    b = _chain(
        client,
        {"command": [{"cmd": "exit 1"}, {"cmd": "echo no"}], "continue_on_error": False},
    )
    assert len(b["commands"]) == 1


def test_tracked_files_after_all_commands(client):
    b = _chain(
        client,
        {
            "command": [
                {"cmd": "printf one > a.txt"},
                {"cmd": "printf two > b.txt && rm a.txt"},
            ],
            "track": ["*.txt"],
        },
    )
    assert b["files"] == {"b.txt": "two"}


def test_tracked_files_collected_when_chain_stops(client):
    b = _chain(
        client,
        {
            "command": [{"cmd": "printf kept > k.txt && exit 1"}, {"cmd": "printf no > n.txt"}],
            "track": ["*.txt"],
        },
    )
    assert b["files"] == {"k.txt": "kept"}


def test_chain_workdir_is_throwaway(client):
    _chain(client, {"command": [{"cmd": "touch chain_marker_qq.txt"}]})
    b = _chain(client, {"command": [{"cmd": "ls"}]})
    assert "chain_marker_qq.txt" not in b["commands"][0]["stdout"]


# ---------- validation ----------


@pytest.mark.parametrize(
    "body",
    [
        {"command": []},
        {"command": ["echo hi"]},
        {"command": [{}]},
        {"command": [{"cmd": ""}]},
        {"command": [{"cmd": 5}]},
        {"command": [{"cmd": None}]},
        {"command": [{"cmd": "echo"}, 3]},
        {"command": [{"cmd": "echo", "timeout": 0}]},
        {"command": [{"cmd": "echo", "timeout": -2}]},
        {"command": [{"cmd": "echo", "timeout": "5"}]},
        {"command": [{"cmd": "echo", "required": "yes"}]},
        {"command": [{"cmd": "echo"}], "continue_on_error": "true"},
        {"command": [{"cmd": "echo"}], "timeout": 0},
        {"command": [{"cmd": "echo"}], "env": {"A": 1}},
        {"command": [{"cmd": "echo"}], "track": "*.txt"},
        {"command": {"cmd": "echo"}},
    ],
    ids=[
        "empty-array",
        "string-element",
        "missing-cmd",
        "empty-cmd",
        "int-cmd",
        "null-cmd",
        "int-element",
        "cmd-timeout-zero",
        "cmd-timeout-negative",
        "cmd-timeout-string",
        "required-not-bool",
        "continue-on-error-not-bool",
        "default-timeout-zero",
        "env-bad",
        "track-bad",
        "object-command",
    ],
)
def test_invalid_chain_inputs(client, body):
    assert_error(client.execute(body))


def test_invalid_chain_runs_nothing(fresh_client):
    assert_error(
        fresh_client.execute({"command": [{"cmd": "echo ok"}, {"cmd": "echo bad", "timeout": "x"}]})
    )
    b = fresh_client.stats().json()
    assert b["ran"] == 0
    assert b["commands"]["total"] == 0
    assert b["commands"]["ran"] == 0


# ---------- stats ----------


def test_stats_empty_shape(fresh_client):
    r = fresh_client.stats()
    assert r.status == 200
    assert "application/json" in r.content_type
    b = r.json()
    assert b["ran"] == 0
    for k in STAT_KEYS:
        assert b["duration"][k] is None
    c = b["commands"]
    assert c["total"] == 0
    assert c["ran"] == 0
    assert c["average"] is None
    assert c["average_ran"] is None
    for k in STAT_KEYS:
        assert k in c["duration"] and c["duration"][k] is None


def test_stats_counts_chains_and_strings(fresh_client):
    exec_durations = []
    cmd_durations = []

    b = _chain(
        fresh_client,
        {"command": [{"cmd": "echo a"}, {"cmd": "exit 1"}, {"cmd": "echo skipped"}]},
    )
    exec_durations.append(b["duration"])
    cmd_durations += [c["duration"] for c in b["commands"]]

    b = _chain(
        fresh_client,
        {"command": [{"cmd": "sleep 0.2"}, {"cmd": "true"}, {"cmd": "echo x"}]},
    )
    exec_durations.append(b["duration"])
    cmd_durations += [c["duration"] for c in b["commands"]]

    r = fresh_client.execute({"command": "echo plain"})
    assert r.status == 201
    exec_durations.append(r.json()["duration"])
    cmd_durations.append(r.json()["duration"])

    assert_error(fresh_client.execute({"command": []}))

    s = fresh_client.stats().json()
    assert s["ran"] == 3
    c = s["commands"]
    assert c["total"] == 7
    assert c["ran"] == 6
    assert _num(c["average"]) and abs(c["average"] - 7 / 3) <= 0.0015
    assert _is_3dp(c["average"])
    assert _num(c["average_ran"])
    assert _is_3dp(c["average_ran"])

    tol = 0.003
    for name, durs, d in (
        ("commands", cmd_durations, c["duration"]),
        ("executions", exec_durations, s["duration"]),
    ):
        for k in STAT_KEYS:
            assert _num(d[k]) and _is_3dp(d[k]), (name, k, d[k])
        assert abs(d["max"] - max(durs)) <= tol, name
        assert abs(d["min"] - min(durs)) <= tol, name
        assert abs(d["median"] - statistics.median(durs)) <= tol, name
        assert abs(d["average"] - statistics.mean(durs)) <= tol, name
        assert 0 <= d["stddev"] <= (d["max"] - d["min"]) + tol


def test_stats_string_command_counts_as_one_command(fresh_client):
    assert fresh_client.execute({"command": "true"}).status == 201
    assert fresh_client.execute({"command": "exit 2"}).status == 201
    s = fresh_client.stats().json()
    assert s["ran"] == 2
    assert s["commands"]["total"] == 2
    assert s["commands"]["ran"] == 2
    assert abs(s["commands"]["average"] - 1.0) <= 0.0015
