"""Checkpoint 4: command chains (`command` as an array of command objects)."""
import uuid

import pytest

TOL = 0.0015
CMD_KEYS = {"cmd", "stdout", "stderr", "exit_code", "duration", "timed_out"}


def _is_json(hdrs):
    return "application/json" in (hdrs.get("Content-Type") or "")


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _chain(client, body, timeout=30):
    status, hdrs, resp = client.execute(body, timeout=timeout)
    assert status == 201, resp
    assert _is_json(hdrs)
    assert uuid.UUID(resp["id"]).version == 4
    assert isinstance(resp["commands"], list)
    for c in resp["commands"]:
        assert CMD_KEYS <= set(c), c
        assert isinstance(c["stdout"], str) and isinstance(c["stderr"], str)
        assert isinstance(c["exit_code"], int) and not isinstance(c["exit_code"], bool)
        assert _is_num(c["duration"]) and c["duration"] >= 0
        assert round(c["duration"], 3) == c["duration"]
        assert isinstance(c["timed_out"], bool)
    assert _is_num(resp["duration"])
    assert round(resp["duration"], 3) == resp["duration"]
    assert isinstance(resp["timed_out"], bool)
    # Chain responses do not carry the single-command top-level fields.
    assert "stdout" not in resp
    assert "stderr" not in resp
    return resp


def _sum_ok(resp):
    total = sum(c["duration"] for c in resp["commands"])
    assert abs(resp["duration"] - total) <= 0.002 * max(1, len(resp["commands"]))


# ------------------------------------------------------------- basic flow


def test_all_succeed(client):
    resp = _chain(
        client,
        {"command": [{"cmd": "echo one"}, {"cmd": "echo two"}, {"cmd": "printf three"}]},
    )
    assert [c["cmd"] for c in resp["commands"]] == ["echo one", "echo two", "printf three"]
    assert [c["stdout"] for c in resp["commands"]] == ["one\n", "two\n", "three"]
    assert all(c["exit_code"] == 0 for c in resp["commands"])
    assert all(c["timed_out"] is False for c in resp["commands"])
    assert resp["exit_code"] == 0
    assert resp["timed_out"] is False
    assert resp.get("files", {}) == {}
    _sum_ok(resp)


def test_single_element_chain(client):
    resp = _chain(client, {"command": [{"cmd": "printf solo"}]})
    assert len(resp["commands"]) == 1
    assert resp["commands"][0]["stdout"] == "solo"
    assert resp["exit_code"] == 0


def test_stop_on_first_failure(client):
    resp = _chain(
        client,
        {
            "command": [
                {"cmd": "echo 'step 1' && exit 0"},
                {"cmd": "echo 'step 2' && exit 1"},
                {"cmd": "echo 'step 3'"},
            ]
        },
    )
    cmds = resp["commands"]
    assert len(cmds) == 2
    assert cmds[0]["cmd"] == "echo 'step 1' && exit 0"
    assert cmds[0]["stdout"] == "step 1\n"
    assert cmds[0]["exit_code"] == 0
    assert cmds[1]["stdout"] == "step 2\n"
    assert cmds[1]["exit_code"] == 1
    assert resp["exit_code"] == 1
    assert resp["timed_out"] is False
    assert resp.get("files", {}) == {}
    _sum_ok(resp)


def test_stderr_captured_per_command(client):
    resp = _chain(
        client,
        {"command": [{"cmd": "printf a; printf b >&2"}, {"cmd": "printf c >&2"}]},
    )
    assert resp["commands"][0]["stdout"] == "a"
    assert resp["commands"][0]["stderr"] == "b"
    assert resp["commands"][1]["stdout"] == ""
    assert resp["commands"][1]["stderr"] == "c"


def test_overall_exit_code_is_first_nonzero(client):
    resp = _chain(
        client,
        {
            "command": [{"cmd": "exit 0"}, {"cmd": "exit 3"}, {"cmd": "exit 5"}],
            "continue_on_error": True,
        },
    )
    assert [c["exit_code"] for c in resp["commands"]] == [0, 3, 5]
    assert resp["exit_code"] == 3


def test_continue_on_error(client):
    resp = _chain(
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
    cmds = resp["commands"]
    assert [c["stdout"] for c in cmds] == ["test 1\n", "test 2\n", "test 3\n"]
    assert [c["exit_code"] for c in cmds] == [1, 0, 1]
    assert resp["exit_code"] == 1
    assert resp["timed_out"] is False
    _sum_ok(resp)


def test_continue_on_error_false_explicit(client):
    resp = _chain(
        client,
        {"command": [{"cmd": "exit 2"}, {"cmd": "echo no"}], "continue_on_error": False},
    )
    assert len(resp["commands"]) == 1
    assert resp["exit_code"] == 2


# ------------------------------------------------------------- required


def test_required_runs_after_failure_and_shares_workdir(client):
    resp = _chain(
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
    cmds = resp["commands"]
    assert len(cmds) == 3
    assert cmds[0]["exit_code"] == 0
    assert cmds[1]["exit_code"] != 0
    assert "nope.txt" in cmds[1]["stderr"]
    assert cmds[2]["exit_code"] == 0
    assert cmds[2]["required"] is True
    assert "required" not in cmds[0]
    assert "required" not in cmds[1]
    assert resp["exit_code"] == cmds[1]["exit_code"]
    assert resp["files"] == {"artifact.txt": "build\ncleanup\n"}
    _sum_ok(resp)


def test_skipped_non_required_between_required(client):
    resp = _chain(
        client,
        {
            "command": [
                {"cmd": "exit 4"},
                {"cmd": "echo skipped"},
                {"cmd": "echo req1", "required": True},
                {"cmd": "echo skipped2"},
                {"cmd": "echo req2", "required": True},
            ]
        },
    )
    assert [c["cmd"] for c in resp["commands"]] == ["exit 4", "echo req1", "echo req2"]
    assert [c["stdout"] for c in resp["commands"]] == ["", "req1\n", "req2\n"]
    assert resp["exit_code"] == 4


def test_required_false_is_not_echoed_and_is_skipped(client):
    resp = _chain(
        client,
        {"command": [{"cmd": "exit 1"}, {"cmd": "echo x", "required": False}]},
    )
    assert len(resp["commands"]) == 1
    assert "required" not in resp["commands"][0]


def test_required_on_success_path_echoed(client):
    resp = _chain(
        client,
        {"command": [{"cmd": "echo a"}, {"cmd": "echo b", "required": True}]},
    )
    assert len(resp["commands"]) == 2
    assert "required" not in resp["commands"][0]
    assert resp["commands"][1]["required"] is True
    assert resp["exit_code"] == 0


def test_failing_required_sets_exit_when_first(client):
    resp = _chain(
        client,
        {
            "command": [
                {"cmd": "true"},
                {"cmd": "exit 7", "required": True},
                {"cmd": "echo after"},
            ]
        },
    )
    assert [c["exit_code"] for c in resp["commands"]] == [0, 7]
    assert resp["exit_code"] == 7


# ------------------------------------------------------------- timeouts


def test_per_command_timeout_then_required(client):
    resp = _chain(
        client,
        {
            "command": [
                {"cmd": "echo fast"},
                {"cmd": "sleep 5", "timeout": 0.5},
                {"cmd": "echo skipped"},
                {"cmd": "echo 'never runs'", "required": True},
            ],
            "timeout": 10,
        },
    )
    cmds = resp["commands"]
    assert [c["cmd"] for c in cmds] == ["echo fast", "sleep 5", "echo 'never runs'"]
    assert cmds[0]["timed_out"] is False
    assert cmds[1]["timed_out"] is True
    assert cmds[1]["exit_code"] == -1
    assert 0.4 <= cmds[1]["duration"] < 4
    assert cmds[2]["stdout"] == "never runs\n"
    assert cmds[2]["exit_code"] == 0
    assert cmds[2]["timed_out"] is False
    assert cmds[2]["required"] is True
    assert resp["exit_code"] == -1
    assert resp["timed_out"] is True
    _sum_ok(resp)


def test_request_timeout_is_default_for_commands(client):
    resp = _chain(
        client,
        {"command": [{"cmd": "sleep 5"}, {"cmd": "echo no"}], "timeout": 0.5},
    )
    assert len(resp["commands"]) == 1
    assert resp["commands"][0]["timed_out"] is True
    assert resp["commands"][0]["exit_code"] == -1
    assert resp["commands"][0]["duration"] < 4
    assert resp["timed_out"] is True
    assert resp["exit_code"] == -1


def test_per_command_timeout_overrides_default(client):
    resp = _chain(
        client,
        {"command": [{"cmd": "sleep 0.8; echo done", "timeout": 5}], "timeout": 0.3},
    )
    assert resp["commands"][0]["timed_out"] is False
    assert resp["commands"][0]["stdout"] == "done\n"
    assert resp["timed_out"] is False


def test_timeout_with_continue_on_error(client):
    resp = _chain(
        client,
        {
            "command": [{"cmd": "sleep 5", "timeout": 0.3}, {"cmd": "exit 2"}],
            "continue_on_error": True,
        },
    )
    assert [c["exit_code"] for c in resp["commands"]] == [-1, 2]
    assert resp["exit_code"] == -1
    assert resp["timed_out"] is True


# ------------------------------------------------------------- shared context


def test_files_env_and_workdir_shared(client):
    resp = _chain(
        client,
        {
            "command": [
                {"cmd": "cat in.txt > copy.txt; printf \"$GREETING\""},
                {"cmd": "cat copy.txt; printf \"$GREETING\" > out.txt"},
            ],
            "files": {"in.txt": "payload"},
            "env": {"GREETING": "hi"},
            "track": ["out.txt", "copy.txt"],
        },
    )
    assert resp["commands"][0]["stdout"] == "hi"
    assert resp["commands"][1]["stdout"] == "payload"
    assert resp["files"] == {"copy.txt": "payload", "out.txt": "hi"}


def test_stdin_only_first_command(client):
    resp = _chain(
        client,
        {"command": [{"cmd": "cat"}, {"cmd": "cat; echo end"}], "stdin": "input-data"},
    )
    assert resp["commands"][0]["stdout"] == "input-data"
    assert resp["commands"][1]["stdout"] == "end\n"


def test_tracked_files_reflect_state_after_all_commands(client):
    resp = _chain(
        client,
        {
            "command": [
                {"cmd": "printf v1 > a.txt; printf tmp > b.txt"},
                {"cmd": "printf v2 > a.txt; rm b.txt"},
            ],
            "track": ["*.txt"],
        },
    )
    assert resp["files"] == {"a.txt": "v2"}


# ------------------------------------------------------------- backward compat


def test_string_command_keeps_single_format(client):
    status, _, body = client.execute({"command": "echo 'hello world'"})
    assert status == 201
    assert "commands" not in body
    assert body["stdout"] == "hello world\n"
    assert body["stderr"] == ""
    assert body["exit_code"] == 0
    assert body["timed_out"] is False


# ------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "body",
    [
        {"command": []},
        {"command": [{}]},
        {"command": [{"cmd": ""}]},
        {"command": [{"cmd": "   "}]},
        {"command": [{"cmd": 5}]},
        {"command": [{"cmd": None}]},
        {"command": ["echo hi"]},
        {"command": [{"cmd": "echo ok"}, 3]},
        {"command": [{"cmd": "echo ok"}, {"timeout": 1}]},
        {"command": [{"cmd": "echo", "timeout": 0}]},
        {"command": [{"cmd": "echo", "timeout": -1}]},
        {"command": [{"cmd": "echo", "timeout": "1"}]},
        {"command": [{"cmd": "echo", "required": "yes"}]},
        {"command": [{"cmd": "echo"}], "continue_on_error": "yes"},
        {"command": {"cmd": "echo"}},
        {"command": 42},
    ],
    ids=[
        "empty_array",
        "missing_cmd",
        "empty_cmd",
        "blank_cmd",
        "int_cmd",
        "null_cmd",
        "string_element",
        "int_element",
        "second_missing_cmd",
        "zero_timeout",
        "negative_timeout",
        "string_timeout",
        "nonbool_required",
        "nonbool_continue_on_error",
        "object_command",
        "int_command",
    ],
)
def test_invalid_chain_rejected(client, body):
    status, hdrs, resp = client.execute(body)
    assert 400 <= status < 500, (status, resp)
    assert _is_json(hdrs)
    assert isinstance(resp, dict)


def test_invalid_chain_runs_nothing(client):
    # A later invalid element must reject the whole request before execution.
    status, _, _ = client.execute(
        {
            "command": [{"cmd": "printf x > marker.txt"}, {"cmd": 1}],
            "track": ["*.txt"],
        }
    )
    assert 400 <= status < 500


# ------------------------------------------------------------- stats


EMPTY_DURATION = {"average": None, "median": None, "max": None, "min": None, "stddev": None}


def test_stats_empty_has_commands_block(fresh_client):
    status, hdrs, body = fresh_client.stats()
    assert status == 200
    assert _is_json(hdrs)
    assert body["ran"] == 0
    assert body["duration"] == EMPTY_DURATION
    assert body["commands"] == {
        "total": 0,
        "ran": 0,
        "average": None,
        "average_ran": None,
        "duration": EMPTY_DURATION,
    }


def test_stats_commands_counts(fresh_client):
    # Request 1: 3 commands, all run.
    r1 = _chain(
        fresh_client,
        {"command": [{"cmd": "true"}, {"cmd": "true"}, {"cmd": "true"}]},
    )
    # Request 2: 4 commands, only first runs + one required.
    r2 = _chain(
        fresh_client,
        {
            "command": [
                {"cmd": "exit 1"},
                {"cmd": "true"},
                {"cmd": "true"},
                {"cmd": "true", "required": True},
            ]
        },
    )
    assert len(r1["commands"]) == 3
    assert len(r2["commands"]) == 2
    # Invalid request is not counted.
    status, _, _ = fresh_client.execute({"command": [{"cmd": 1}]})
    assert 400 <= status < 500

    status, _, body = fresh_client.stats()
    assert status == 200
    assert body["ran"] == 2
    c = body["commands"]
    assert c["total"] == 7
    assert c["ran"] == 5
    assert abs(c["average"] - 3.5) <= TOL
    assert abs(c["average_ran"] - 2.5) <= TOL

    per_cmd = [x["duration"] for x in r1["commands"] + r2["commands"]]
    d = c["duration"]
    for key in ["average", "median", "max", "min", "stddev"]:
        assert _is_num(d[key]), key
        assert round(d[key], 3) == d[key], key
    assert abs(d["max"] - max(per_cmd)) <= TOL
    assert abs(d["min"] - min(per_cmd)) <= TOL

    req = [r1["duration"], r2["duration"]]
    top = body["duration"]
    assert abs(top["max"] - max(req)) <= TOL
    assert abs(top["min"] - min(req)) <= TOL


def test_stats_command_durations_distinct_from_request(fresh_client):
    r = _chain(
        fresh_client,
        {"command": [{"cmd": "sleep 0.3"}, {"cmd": "sleep 0.3"}]},
    )
    status, _, body = fresh_client.stats()
    assert body["ran"] == 1
    c = body["commands"]
    assert c["total"] == 2
    assert c["ran"] == 2
    assert abs(c["average"] - 2.0) <= TOL
    assert abs(c["average_ran"] - 2.0) <= TOL
    # Request-level duration is the sum (~0.6), command-level max is ~0.3.
    assert abs(body["duration"]["max"] - r["duration"]) <= TOL
    assert body["duration"]["min"] >= 0.55
    assert c["duration"]["max"] < body["duration"]["max"]
    assert abs(c["duration"]["max"] - max(x["duration"] for x in r["commands"])) <= TOL


def test_stats_string_command_counts_as_one(fresh_client):
    status, _, _ = fresh_client.execute({"command": "true"})
    assert status == 201
    status, _, body = fresh_client.stats()
    assert body["ran"] == 1
    assert body["commands"]["total"] == 1
    assert body["commands"]["ran"] == 1
    assert abs(body["commands"]["average"] - 1.0) <= TOL
    assert abs(body["commands"]["average_ran"] - 1.0) <= TOL
