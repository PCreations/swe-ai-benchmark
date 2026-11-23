"""Checkpoint 4: command chains (array `command`) and command-level stats."""
import re
import statistics
import uuid

import pytest

CODE_RE = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")
TOL = 0.0021
STAT_KEYS = ("average", "median", "max", "min", "stddev")


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _assert_error(status, hdrs, body):
    assert 400 <= status < 500, (status, body)
    assert "application/json" in (hdrs.get("Content-Type") or "")
    assert isinstance(body, dict)
    assert isinstance(body.get("error"), str) and body["error"]
    assert isinstance(body.get("code"), str) and CODE_RE.match(body["code"]), body.get("code")


def _assert_cmd_shape(c):
    for key in ("cmd", "stdout", "stderr", "exit_code", "duration", "timed_out"):
        assert key in c, key
    assert isinstance(c["cmd"], str)
    assert isinstance(c["stdout"], str)
    assert isinstance(c["stderr"], str)
    assert isinstance(c["exit_code"], int) and not isinstance(c["exit_code"], bool)
    assert _is_num(c["duration"]) and c["duration"] >= 0
    assert round(c["duration"], 3) == c["duration"]
    assert isinstance(c["timed_out"], bool)


def _assert_chain_shape(body):
    assert isinstance(body, dict)
    assert uuid.UUID(body["id"]).version == 4
    assert isinstance(body["commands"], list)
    for c in body["commands"]:
        _assert_cmd_shape(c)
    assert isinstance(body["exit_code"], int) and not isinstance(body["exit_code"], bool)
    assert _is_num(body["duration"]) and body["duration"] >= 0
    assert round(body["duration"], 3) == body["duration"]
    assert isinstance(body["timed_out"], bool)
    # top-level stdout/stderr belong to the string format only
    assert "stdout" not in body
    assert "stderr" not in body


def _run(server, payload, timeout=30):
    status, hdrs, body = server.execute(payload, timeout=timeout)
    assert status == 201, (status, body)
    assert "application/json" in (hdrs.get("Content-Type") or "")
    _assert_chain_shape(body)
    return body


# ---------- basic chain semantics ----------

def test_single_command_chain(server):
    body = _run(server, {"command": [{"cmd": "echo hi"}]})
    assert len(body["commands"]) == 1
    c = body["commands"][0]
    assert c["cmd"] == "echo hi"
    assert c["stdout"] == "hi\n"
    assert c["stderr"] == ""
    assert c["exit_code"] == 0
    assert c["timed_out"] is False
    assert body["exit_code"] == 0
    assert body["timed_out"] is False


def test_all_succeed_runs_all_in_order(server):
    body = _run(server, {"command": [{"cmd": "echo a"}, {"cmd": "echo b"}, {"cmd": "echo c"}]})
    assert [c["cmd"] for c in body["commands"]] == ["echo a", "echo b", "echo c"]
    assert [c["stdout"] for c in body["commands"]] == ["a\n", "b\n", "c\n"]
    assert body["exit_code"] == 0
    assert body["timed_out"] is False


def test_stop_on_first_failure_example(server):
    body = _run(server, {
        "command": [
            {"cmd": "echo 'step 1' && exit 0"},
            {"cmd": "echo 'step 2' && exit 1"},
            {"cmd": "echo 'step 3'"},
        ]
    })
    cmds = body["commands"]
    assert len(cmds) == 2
    assert cmds[0]["cmd"] == "echo 'step 1' && exit 0"
    assert cmds[0]["stdout"] == "step 1\n"
    assert cmds[0]["exit_code"] == 0
    assert cmds[1]["cmd"] == "echo 'step 2' && exit 1"
    assert cmds[1]["stdout"] == "step 2\n"
    assert cmds[1]["exit_code"] == 1
    assert body["exit_code"] == 1
    assert body["timed_out"] is False


def test_skipped_command_has_no_side_effects(server):
    body = _run(server, {
        "command": [
            {"cmd": "exit 3"},
            {"cmd": "echo ran > marker.txt"},
        ],
        "track": ["*.txt"],
    })
    assert len(body["commands"]) == 1
    assert body["exit_code"] == 3
    assert body["files"] == {}


def test_required_runs_despite_failure_example(server):
    body = _run(server, {
        "command": [
            {"cmd": "sh -c 'echo build > artifact.txt'"},
            {"cmd": "sh -c 'cat nope.txt'"},
            {"cmd": "sh -c 'echo cleanup >> artifact.txt'", "required": True},
        ],
        "track": ["*.txt"],
    })
    cmds = body["commands"]
    assert len(cmds) == 3
    assert cmds[0]["exit_code"] == 0
    assert cmds[1]["exit_code"] != 0
    assert "nope.txt" in cmds[1]["stderr"]
    assert cmds[2]["cmd"] == "sh -c 'echo cleanup >> artifact.txt'"
    assert cmds[2]["exit_code"] == 0
    assert cmds[2]["required"] is True
    assert body["exit_code"] == cmds[1]["exit_code"]
    assert body["files"] == {"artifact.txt": "build\ncleanup\n"}


def test_required_flag_only_echoed_when_required(server):
    body = _run(server, {
        "command": [{"cmd": "echo a"}, {"cmd": "echo b", "required": True}],
    })
    assert "required" not in body["commands"][0]
    assert body["commands"][1]["required"] is True


def test_non_required_after_failure_skipped_but_later_required_runs(server):
    body = _run(server, {
        "command": [
            {"cmd": "exit 2"},
            {"cmd": "echo skipped"},
            {"cmd": "echo req1", "required": True},
            {"cmd": "echo skipped2"},
            {"cmd": "echo req2", "required": True},
        ],
    })
    assert [c["cmd"] for c in body["commands"]] == ["exit 2", "echo req1", "echo req2"]
    assert [c["stdout"] for c in body["commands"]] == ["", "req1\n", "req2\n"]
    assert body["exit_code"] == 2


def test_required_commands_run_on_success_too(server):
    body = _run(server, {
        "command": [{"cmd": "echo a"}, {"cmd": "echo b", "required": True}, {"cmd": "echo c"}],
    })
    assert [c["stdout"] for c in body["commands"]] == ["a\n", "b\n", "c\n"]
    assert body["exit_code"] == 0


def test_continue_on_error_example(server):
    body = _run(server, {
        "command": [
            {"cmd": "echo 'test 1' && exit 1"},
            {"cmd": "echo 'test 2' && exit 0"},
            {"cmd": "echo 'test 3' && exit 1"},
        ],
        "continue_on_error": True,
    })
    cmds = body["commands"]
    assert len(cmds) == 3
    assert [c["stdout"] for c in cmds] == ["test 1\n", "test 2\n", "test 3\n"]
    assert [c["exit_code"] for c in cmds] == [1, 0, 1]
    assert body["exit_code"] == 1


def test_overall_exit_code_is_first_nonzero(server):
    body = _run(server, {
        "command": [{"cmd": "exit 0"}, {"cmd": "exit 5"}, {"cmd": "exit 7"}],
        "continue_on_error": True,
    })
    assert [c["exit_code"] for c in body["commands"]] == [0, 5, 7]
    assert body["exit_code"] == 5


def test_required_failure_does_not_override_first_nonzero(server):
    body = _run(server, {
        "command": [{"cmd": "exit 4"}, {"cmd": "exit 9", "required": True}],
    })
    assert [c["exit_code"] for c in body["commands"]] == [4, 9]
    assert body["exit_code"] == 4


def test_continue_on_error_false_explicit(server):
    body = _run(server, {
        "command": [{"cmd": "exit 1"}, {"cmd": "echo no"}],
        "continue_on_error": False,
    })
    assert len(body["commands"]) == 1
    assert body["exit_code"] == 1


# ---------- shared working directory / env / stdin ----------

def test_commands_share_working_directory(server):
    body = _run(server, {
        "command": [
            {"cmd": "echo artifact > out.bin"},
            {"cmd": "mkdir sub && cp out.bin sub/copy"},
            {"cmd": "cat sub/copy"},
        ],
    })
    assert body["commands"][2]["stdout"] == "artifact\n"
    assert body["exit_code"] == 0


def test_seeded_files_visible_to_all_commands(server):
    body = _run(server, {
        "command": [{"cmd": "cat in.txt"}, {"cmd": "cat in.txt"}],
        "files": {"in.txt": "seed"},
    })
    assert [c["stdout"] for c in body["commands"]] == ["seed", "seed"]


def test_env_applies_to_all_commands(server):
    body = _run(server, {
        "command": [{"cmd": "echo $FOO"}, {"cmd": "echo $FOO-2"}],
        "env": {"FOO": "bar"},
    })
    assert [c["stdout"] for c in body["commands"]] == ["bar\n", "bar-2\n"]


def test_only_first_command_receives_stdin(server):
    body = _run(server, {
        "command": [{"cmd": "cat"}, {"cmd": "cat"}],
        "stdin": "hello",
    }, timeout=30)
    assert body["commands"][0]["stdout"] == "hello"
    assert body["commands"][1]["stdout"] == ""
    assert body["commands"][1]["timed_out"] is False
    assert body["exit_code"] == 0


def test_tracked_files_reflect_state_after_all_commands(server):
    body = _run(server, {
        "command": [
            {"cmd": "echo one > a.txt"},
            {"cmd": "echo two >> a.txt"},
            {"cmd": "echo three > b.txt"},
        ],
        "track": ["*.txt"],
    })
    assert body["files"] == {"a.txt": "one\ntwo\n", "b.txt": "three\n"}


# ---------- timeouts ----------

def test_per_command_timeout_example(server):
    body = _run(server, {
        "command": [
            {"cmd": "echo fast"},
            {"cmd": "sleep 5", "timeout": 1},
            {"cmd": "echo 'never runs'", "required": True},
        ],
        "timeout": 10,
    })
    cmds = body["commands"]
    assert len(cmds) == 3
    assert cmds[0]["stdout"] == "fast\n" and cmds[0]["timed_out"] is False
    assert cmds[1]["timed_out"] is True
    assert cmds[1]["exit_code"] == -1
    assert 0.9 <= cmds[1]["duration"] < 4.5
    assert cmds[2]["stdout"] == "never runs\n"
    assert cmds[2]["timed_out"] is False
    assert cmds[2]["required"] is True
    assert body["exit_code"] == -1
    assert body["timed_out"] is True


def test_timed_out_command_stops_chain(server):
    body = _run(server, {
        "command": [{"cmd": "sleep 5", "timeout": 0.5}, {"cmd": "echo after"}],
    })
    assert len(body["commands"]) == 1
    assert body["commands"][0]["timed_out"] is True
    assert body["timed_out"] is True
    assert body["exit_code"] == -1


def test_top_level_timeout_is_default_per_command(server):
    body = _run(server, {
        "command": [{"cmd": "echo a"}, {"cmd": "sleep 5"}],
        "timeout": 0.5,
    })
    cmds = body["commands"]
    assert cmds[0]["timed_out"] is False
    assert cmds[1]["timed_out"] is True
    assert cmds[1]["duration"] < 4.5
    assert body["timed_out"] is True


def test_per_command_timeout_overrides_default(server):
    body = _run(server, {
        "command": [{"cmd": "sleep 0.8", "timeout": 5}],
        "timeout": 0.3,
    })
    c = body["commands"][0]
    assert c["timed_out"] is False
    assert c["exit_code"] == 0
    assert body["timed_out"] is False


def test_timed_out_continue_on_error(server):
    body = _run(server, {
        "command": [{"cmd": "sleep 5", "timeout": 0.5}, {"cmd": "echo after"}],
        "continue_on_error": True,
    })
    assert len(body["commands"]) == 2
    assert body["commands"][1]["stdout"] == "after\n"
    assert body["timed_out"] is True
    assert body["exit_code"] == -1


def test_overall_duration_is_sum_of_command_durations(server):
    body = _run(server, {
        "command": [{"cmd": "sleep 0.2"}, {"cmd": "sleep 0.3"}, {"cmd": "true"}],
    })
    total = sum(c["duration"] for c in body["commands"])
    assert abs(body["duration"] - total) <= 0.005
    assert body["duration"] >= 0.5


def test_tracked_files_after_timeout_in_chain(server):
    body = _run(server, {
        "command": [
            {"cmd": "echo x > a.txt"},
            {"cmd": "sleep 5", "timeout": 0.5},
            {"cmd": "echo y >> a.txt", "required": True},
        ],
        "track": ["a.txt"],
    })
    assert body["files"] == {"a.txt": "x\ny\n"}


# ---------- backward compatibility ----------

def test_string_command_keeps_old_format(server):
    status, _, body = server.execute({"command": "echo 'hello world'"})
    assert status == 201
    assert "commands" not in body
    assert body["stdout"] == "hello world\n"
    assert body["stderr"] == ""
    assert body["exit_code"] == 0
    assert body["timed_out"] is False


# ---------- validation ----------

@pytest.mark.parametrize(
    "payload",
    [
        {"command": []},
        {"command": ["echo hi"]},
        {"command": [{"cmd": "echo hi"}, "echo two"]},
        {"command": [{}]},
        {"command": [{"timeout": 1}]},
        {"command": [{"cmd": ""}]},
        {"command": [{"cmd": 5}]},
        {"command": [{"cmd": None}]},
        {"command": [{"cmd": "echo hi", "timeout": 0}]},
        {"command": [{"cmd": "echo hi", "timeout": -2}]},
        {"command": [{"cmd": "echo hi", "timeout": "1"}]},
        {"command": [{"cmd": "echo hi", "timeout": True}]},
        {"command": [{"cmd": "echo hi", "required": "yes"}]},
        {"command": [{"cmd": "echo hi", "required": 1}]},
        {"command": [{"cmd": "echo hi"}], "continue_on_error": "true"},
        {"command": [{"cmd": "echo hi"}], "continue_on_error": 1},
        {"command": [{"cmd": "echo hi"}], "timeout": 0},
        {"command": {"cmd": "echo hi"}},
    ],
    ids=[
        "empty-array", "string-item", "mixed-items", "empty-object", "missing-cmd",
        "empty-cmd", "int-cmd", "null-cmd", "zero-timeout", "negative-timeout",
        "string-timeout", "bool-timeout", "string-required", "int-required",
        "string-continue", "int-continue", "zero-default-timeout", "object-command",
    ],
)
def test_invalid_chain_rejected(server, payload):
    status, hdrs, body = server.execute(payload)
    _assert_error(status, hdrs, body)


def test_invalid_chain_runs_nothing(server):
    # An invalid later item must reject the whole request before anything runs.
    status, hdrs, body = server.execute({
        "command": [{"cmd": "echo x > /dev/null"}, {"cmd": 3}],
    })
    _assert_error(status, hdrs, body)


# ---------- stats ----------

def _assert_cmd_stats_empty(stats):
    c = stats["commands"]
    assert c["total"] == 0
    assert c["ran"] == 0
    assert c["average"] is None
    assert c["average_ran"] is None
    for key in STAT_KEYS:
        assert key in c["duration"] and c["duration"][key] is None, key


def test_stats_commands_empty_on_start(fresh_server):
    status, _, stats = fresh_server.stats()
    assert status == 200
    assert stats["ran"] == 0
    for key in STAT_KEYS:
        assert stats["duration"][key] is None
    _assert_cmd_stats_empty(stats)


def test_stats_commands_not_counted_for_rejected(fresh_server):
    status, _, _ = fresh_server.execute({"command": [{"cmd": ""}]})
    assert 400 <= status < 500
    _, _, stats = fresh_server.stats()
    assert stats["ran"] == 0
    _assert_cmd_stats_empty(stats)


def test_stats_commands_aggregate(fresh_server):
    b1 = _run(fresh_server, {
        "command": [{"cmd": "echo a"}, {"cmd": "sleep 0.2"}, {"cmd": "exit 0"}],
    })
    # 4 commands submitted, only 2 actually run (stop on failure)
    b2 = _run(fresh_server, {
        "command": [{"cmd": "sleep 0.1"}, {"cmd": "exit 1"}, {"cmd": "echo x"}, {"cmd": "echo y"}],
    })
    assert len(b1["commands"]) == 3
    assert len(b2["commands"]) == 2
    status, _, stats = fresh_server.stats()
    assert status == 200
    assert stats["ran"] == 2
    c = stats["commands"]
    assert c["total"] == 7
    assert c["ran"] == 5
    assert abs(c["average"] - 3.5) <= TOL
    durs = [x["duration"] for x in b1["commands"] + b2["commands"]]
    d = c["duration"]
    for key in STAT_KEYS:
        assert _is_num(d[key]), key
        assert round(d[key], 3) == d[key], key
    assert abs(d["max"] - max(durs)) <= TOL
    assert abs(d["min"] - min(durs)) <= TOL
    assert abs(d["median"] - statistics.median(durs)) <= TOL
    assert abs(d["average"] - statistics.mean(durs)) <= TOL
    assert statistics.pstdev(durs) - TOL <= d["stddev"] <= statistics.stdev(durs) + TOL
    # top-level duration stats are per execution request
    top = stats["duration"]
    req = [b1["duration"], b2["duration"]]
    assert abs(top["max"] - max(req)) <= TOL
    assert abs(top["min"] - min(req)) <= TOL


def test_stats_commands_ran_increments(fresh_server):
    _run(fresh_server, {"command": [{"cmd": "true"}, {"cmd": "true"}]})
    _, _, stats = fresh_server.stats()
    assert stats["ran"] == 1
    assert stats["commands"]["total"] == 2
    assert stats["commands"]["ran"] == 2
    _run(fresh_server, {"command": [{"cmd": "exit 1"}, {"cmd": "true", "required": True}, {"cmd": "true"}]})
    _, _, stats = fresh_server.stats()
    assert stats["ran"] == 2
    assert stats["commands"]["total"] == 5
    assert stats["commands"]["ran"] == 4
