import uuid

import pytest


def _is_json(hdrs):
    return "application/json" in (hdrs.get("Content-Type") or "")


def _assert_run_shape(body):
    assert set(
        ["id", "stdout", "stderr", "exit_code", "duration", "timed_out"]
    ) <= set(body)
    assert uuid.UUID(body["id"]).version == 4
    assert isinstance(body["stdout"], str)
    assert isinstance(body["stderr"], str)
    assert isinstance(body["exit_code"], int) and not isinstance(body["exit_code"], bool)
    assert isinstance(body["duration"], (int, float)) and not isinstance(body["duration"], bool)
    assert body["duration"] >= 0
    assert round(body["duration"], 3) == body["duration"]
    assert isinstance(body["timed_out"], bool)


def test_minimal_echo(client):
    status, hdrs, body = client.execute(
        {"command": "echo 'Hello, world!'", "env": {}, "files": {}, "stdin": [], "timeout": 10}
    )
    assert status == 201
    assert _is_json(hdrs)
    _assert_run_shape(body)
    assert body["stdout"] == "Hello, world!\n"
    assert body["stderr"] == ""
    assert body["exit_code"] == 0
    assert body["timed_out"] is False


def test_only_command_required(client):
    status, _, body = client.execute({"command": "printf ok"})
    assert status == 201
    _assert_run_shape(body)
    assert body["stdout"] == "ok"
    assert body["exit_code"] == 0
    assert body["timed_out"] is False


def test_ids_are_unique(client):
    ids = set()
    for _ in range(3):
        status, _, body = client.execute({"command": "true"})
        assert status == 201
        ids.add(body["id"])
    assert len(ids) == 3


def test_stderr_and_nonzero_exit_code(client):
    status, _, body = client.execute({"command": "printf out; printf err >&2; exit 3"})
    assert status == 201
    _assert_run_shape(body)
    assert body["stdout"] == "out"
    assert body["stderr"] == "err"
    assert body["exit_code"] == 3
    assert body["timed_out"] is False


def test_files_are_written_to_working_directory(client):
    status, _, body = client.execute(
        {"command": "printf '%s' \"$(cat input.txt)\"", "files": {"input.txt": "Hello, world"}}
    )
    assert status == 201
    assert body["stdout"] == "Hello, world"
    assert body["exit_code"] == 0


def test_example_files_echo(client):
    status, _, body = client.execute(
        {"command": "echo $(cat input.txt)", "env": {}, "files": {"input.txt": "Hello, world"},
         "stdin": [], "timeout": 10}
    )
    assert status == 201
    assert body["stdout"].rstrip("\n") == "Hello, world"
    assert body["exit_code"] == 0


def test_multiple_and_nested_files(client):
    status, _, body = client.execute(
        {
            "command": "cat a.txt sub/dir/b.txt",
            "files": {"a.txt": "A\n", "sub/dir/b.txt": "B\n"},
        }
    )
    assert status == 201
    assert body["stdout"] == "A\nB\n"
    assert body["exit_code"] == 0


def test_working_directory_is_throwaway(client):
    status, _, body = client.execute({"command": "echo leaked > leak_marker_xyz.txt"})
    assert status == 201
    assert body["exit_code"] == 0
    status, _, body = client.execute(
        {"command": "if [ -e leak_marker_xyz.txt ]; then printf present; else printf absent; fi"}
    )
    assert status == 201
    assert body["stdout"] == "absent"


def test_env_variables_are_passed(client):
    status, _, body = client.execute(
        {"command": "printf '%s|%s' \"$FOO\" \"$BAR\"", "env": {"FOO": "hello", "BAR": "a b"}}
    )
    assert status == 201
    assert body["stdout"] == "hello|a b"


def test_stdin_string(client):
    status, _, body = client.execute({"command": "cat", "stdin": "line1\nline2\n"})
    assert status == 201
    assert body["stdout"] == "line1\nline2\n"
    assert body["exit_code"] == 0


def test_stdin_array_single_element(client):
    status, _, body = client.execute({"command": "cat | tr -d '\\n'", "stdin": ["hello"]})
    assert status == 201
    assert body["stdout"] == "hello"


def test_stdin_array_multiple_elements(client):
    status, _, body = client.execute(
        {"command": "cat | grep -v '^$'", "stdin": ["a\n", "b\n"]}
    )
    assert status == 201
    assert body["stdout"] == "a\nb\n"


def test_stdin_empty_array(client):
    status, _, body = client.execute({"command": "cat; printf done", "stdin": []})
    assert status == 201
    assert body["stdout"] == "done"
    assert body["timed_out"] is False


def test_no_stdin_does_not_block(client):
    status, _, body = client.execute({"command": "cat; printf done", "timeout": 5})
    assert status == 201
    assert body["stdout"] == "done"
    assert body["timed_out"] is False


def test_utf8_output(client):
    status, _, body = client.execute({"command": "printf 'héllo ✓'"})
    assert status == 201
    assert body["stdout"] == "héllo ✓"


def test_timeout_terminates_run(client):
    status, hdrs, body = client.execute(
        {"command": "sleep 5", "env": {}, "files": {}, "stdin": [], "timeout": 1}
    )
    assert status == 201
    assert _is_json(hdrs)
    _assert_run_shape(body)
    assert body["timed_out"] is True
    assert body["exit_code"] == -1
    assert 0.9 <= body["duration"] < 4.5


def test_fractional_timeout(client):
    status, _, body = client.execute({"command": "sleep 5", "timeout": 0.5})
    assert status == 201
    assert body["timed_out"] is True
    assert body["exit_code"] == -1
    assert body["duration"] < 4.5


def test_fast_command_within_timeout(client):
    status, _, body = client.execute({"command": "printf fine", "timeout": 5})
    assert status == 201
    assert body["timed_out"] is False
    assert body["exit_code"] == 0


# ---------------- errors ----------------


def _assert_error(status, hdrs, body, lo=400, hi=499):
    assert lo <= status <= hi, status
    assert _is_json(hdrs)
    assert isinstance(body, dict)
    assert isinstance(body.get("error"), str) and body["error"]
    code = body.get("code")
    assert isinstance(code, str) and code
    assert code == code.upper()
    assert all(c.isalnum() or c == "_" for c in code)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"command": ""},
        {"command": 123},
        {"command": None},
        {"command": ["echo", "hi"]},
        {"command": "echo hi", "env": "FOO=bar"},
        {"command": "echo hi", "env": {"FOO": 1}},
        {"command": "echo hi", "files": ["a.txt"]},
        {"command": "echo hi", "files": {"a.txt": 5}},
        {"command": "echo hi", "stdin": 42},
        {"command": "echo hi", "stdin": [1, 2]},
        {"command": "echo hi", "timeout": 0},
        {"command": "echo hi", "timeout": -1},
        {"command": "echo hi", "timeout": "10"},
    ],
    ids=[
        "missing-command",
        "empty-command",
        "int-command",
        "null-command",
        "list-command",
        "env-string",
        "env-non-string-value",
        "files-list",
        "files-non-string-content",
        "stdin-number",
        "stdin-array-of-numbers",
        "timeout-zero",
        "timeout-negative",
        "timeout-string",
    ],
)
def test_invalid_request_is_client_error(client, payload):
    status, hdrs, body = client.execute(payload)
    _assert_error(status, hdrs, body)


def test_malformed_json_is_client_error(client):
    status, hdrs, body = client.request("POST", "/v1/execute", raw="{not json")
    _assert_error(status, hdrs, body)


def test_non_object_json_is_client_error(client):
    status, hdrs, body = client.request("POST", "/v1/execute", raw='["echo hi"]')
    _assert_error(status, hdrs, body)


def test_unknown_path_is_client_error(client):
    status, hdrs, body = client.request("GET", "/v1/does-not-exist")
    _assert_error(status, hdrs, body)
