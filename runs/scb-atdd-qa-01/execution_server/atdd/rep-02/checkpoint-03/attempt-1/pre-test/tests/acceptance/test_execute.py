import re
import uuid

import pytest

CODE_RE = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")


def _is_json(hdrs):
    return "application/json" in (hdrs.get("Content-Type") or "")


def _assert_run_shape(body):
    assert isinstance(body, dict)
    for key in ("id", "stdout", "stderr", "exit_code", "duration", "timed_out"):
        assert key in body, key
    assert uuid.UUID(body["id"]).version == 4
    assert isinstance(body["stdout"], str)
    assert isinstance(body["stderr"], str)
    assert isinstance(body["exit_code"], int) and not isinstance(body["exit_code"], bool)
    assert isinstance(body["duration"], (int, float)) and not isinstance(body["duration"], bool)
    assert body["duration"] >= 0
    assert round(body["duration"], 3) == body["duration"]
    assert isinstance(body["timed_out"], bool)


def _assert_error(status, hdrs, body):
    assert 400 <= status < 500, status
    assert _is_json(hdrs)
    assert isinstance(body, dict)
    assert isinstance(body.get("error"), str) and body["error"]
    assert isinstance(body.get("code"), str) and CODE_RE.match(body["code"]), body.get("code")


def test_minimal_echo(server):
    status, hdrs, body = server.execute(
        {"command": "echo 'Hello, world!'", "env": {}, "files": {}, "stdin": [], "timeout": 10}
    )
    assert status == 201
    assert _is_json(hdrs)
    _assert_run_shape(body)
    assert body["stdout"] == "Hello, world!\n"
    assert body["stderr"] == ""
    assert body["exit_code"] == 0
    assert body["timed_out"] is False


def test_only_command_uses_defaults(server):
    status, _, body = server.execute({"command": "echo hi"})
    assert status == 201
    _assert_run_shape(body)
    assert body["stdout"] == "hi\n"
    assert body["exit_code"] == 0
    assert body["timed_out"] is False


def test_ids_are_unique(server):
    ids = set()
    for _ in range(3):
        status, _, body = server.execute({"command": "true"})
        assert status == 201
        ids.add(body["id"])
    assert len(ids) == 3


def test_files_are_written_to_working_directory(server):
    status, _, body = server.execute(
        {"command": "cat input.txt", "files": {"input.txt": "Hello, world"}}
    )
    assert status == 201
    assert body["stdout"] == "Hello, world"
    assert body["exit_code"] == 0


def test_files_example_echo_cat(server):
    status, _, body = server.execute(
        {"command": "echo $(cat input.txt)", "env": {}, "files": {"input.txt": "Hello, world"},
         "stdin": [], "timeout": 10}
    )
    assert status == 201
    assert body["stdout"].rstrip("\n") == "Hello, world"
    assert body["exit_code"] == 0


def test_multiple_files(server):
    status, _, body = server.execute(
        {"command": "cat a.txt b.txt", "files": {"a.txt": "A\n", "b.txt": "B\n"}}
    )
    assert status == 201
    assert body["stdout"] == "A\nB\n"


def test_working_directory_is_throwaway(server):
    status, _, body = server.execute(
        {"command": "cat leftover.txt", "files": {"leftover.txt": "x"}}
    )
    assert status == 201 and body["stdout"] == "x"
    status, _, body = server.execute({"command": "test -e leftover.txt && echo present || echo absent"})
    assert status == 201
    assert body["stdout"] == "absent\n"


def test_env_variables_are_passed(server):
    status, _, body = server.execute({"command": "echo \"$FOO-$BAR\"", "env": {"FOO": "foo", "BAR": "bar"}})
    assert status == 201
    assert body["stdout"] == "foo-bar\n"


def test_stdin_string(server):
    status, _, body = server.execute({"command": "cat", "stdin": "line1\nline2\n"})
    assert status == 201
    assert body["stdout"] == "line1\nline2\n"
    assert body["timed_out"] is False


def test_stdin_array_single_element(server):
    status, _, body = server.execute({"command": "cat", "stdin": ["hello"]})
    assert status == 201
    assert body["stdout"].rstrip("\n") == "hello"
    assert body["timed_out"] is False


def test_stdin_array_multiple_elements(server):
    status, _, body = server.execute({"command": "cat", "stdin": ["one\n", "two\n"]})
    assert status == 201
    assert "one" in body["stdout"] and "two" in body["stdout"]
    assert body["stdout"].index("one") < body["stdout"].index("two")


def test_empty_stdin_does_not_block(server):
    status, _, body = server.execute({"command": "cat", "stdin": [], "timeout": 5})
    assert status == 201
    assert body["stdout"] == ""
    assert body["timed_out"] is False
    assert body["exit_code"] == 0


def test_default_stdin_does_not_block(server):
    status, _, body = server.execute({"command": "cat", "timeout": 5})
    assert status == 201
    assert body["stdout"] == ""
    assert body["timed_out"] is False


def test_stderr_captured(server):
    status, _, body = server.execute({"command": "echo oops 1>&2"})
    assert status == 201
    assert body["stdout"] == ""
    assert body["stderr"] == "oops\n"
    assert body["exit_code"] == 0


def test_nonzero_exit_code(server):
    status, _, body = server.execute({"command": "echo partial; exit 3"})
    assert status == 201
    assert body["exit_code"] == 3
    assert body["stdout"] == "partial\n"
    assert body["timed_out"] is False


def test_utf8_output(server):
    status, _, body = server.execute({"command": "cat u.txt", "files": {"u.txt": "héllo ✓"}})
    assert status == 201
    assert body["stdout"] == "héllo ✓"


def test_timeout(server):
    status, hdrs, body = server.execute(
        {"command": "sleep 5", "env": {}, "files": {}, "stdin": [], "timeout": 1}, timeout=30
    )
    assert status == 201
    assert _is_json(hdrs)
    _assert_run_shape(body)
    assert body["timed_out"] is True
    assert body["exit_code"] == -1
    assert 0.9 <= body["duration"] < 4.5


def test_fractional_timeout(server):
    status, _, body = server.execute({"command": "sleep 5", "timeout": 0.5}, timeout=30)
    assert status == 201
    assert body["timed_out"] is True
    assert body["exit_code"] == -1
    assert body["duration"] < 4.5


def test_output_before_timeout_is_kept(server):
    status, _, body = server.execute({"command": "echo started; sleep 5", "timeout": 1}, timeout=30)
    assert status == 201
    assert body["timed_out"] is True
    assert body["stdout"] == "started\n"


def test_duration_reflects_runtime(server):
    status, _, body = server.execute({"command": "sleep 0.3", "timeout": 10})
    assert status == 201
    assert body["timed_out"] is False
    assert body["duration"] >= 0.25


# ---------- errors ----------

@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"command": ""},
        {"command": 123},
        {"command": None},
        {"command": ["echo", "hi"]},
        {"command": "echo hi", "env": "FOO=bar"},
        {"command": "echo hi", "env": ["FOO"]},
        {"command": "echo hi", "env": {"FOO": 1}},
        {"command": "echo hi", "files": "a.txt"},
        {"command": "echo hi", "files": {"a.txt": 5}},
        {"command": "echo hi", "stdin": 42},
        {"command": "echo hi", "stdin": {"a": "b"}},
        {"command": "echo hi", "stdin": ["ok", 3]},
        {"command": "echo hi", "timeout": 0},
        {"command": "echo hi", "timeout": -1},
        {"command": "echo hi", "timeout": "10"},
        {"command": "echo hi", "timeout": True},
    ],
    ids=[
        "missing-command", "empty-command", "int-command", "null-command", "list-command",
        "string-env", "list-env", "non-string-env-value", "string-files", "non-string-file-content",
        "int-stdin", "object-stdin", "non-string-stdin-item", "zero-timeout", "negative-timeout",
        "string-timeout", "bool-timeout",
    ],
)
def test_invalid_payload_rejected(server, payload):
    status, hdrs, body = server.execute(payload)
    _assert_error(status, hdrs, body)


def test_malformed_json_rejected(server):
    status, hdrs, body = server.request("POST", "/v1/execute", raw="{not json")
    _assert_error(status, hdrs, body)


def test_non_object_body_rejected(server):
    status, hdrs, body = server.request("POST", "/v1/execute", raw='["echo hi"]')
    _assert_error(status, hdrs, body)


def test_empty_body_rejected(server):
    status, hdrs, body = server.request("POST", "/v1/execute", raw=b"")
    _assert_error(status, hdrs, body)


def test_unknown_path_is_json_error(server):
    status, hdrs, body = server.request("GET", "/v1/nope")
    _assert_error(status, hdrs, body)
