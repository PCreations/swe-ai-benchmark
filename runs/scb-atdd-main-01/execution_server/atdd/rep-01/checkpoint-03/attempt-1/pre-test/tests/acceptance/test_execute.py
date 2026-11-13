import re
import uuid

import pytest

from conftest import _free_port

CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
RESULT_KEYS = {"id", "stdout", "stderr", "exit_code", "duration", "timed_out"}


def is_json(headers):
    return "application/json" in (headers.get("Content-Type") or "")


def assert_error(status, headers, body, lo=400, hi=499):
    assert lo <= status <= hi, (status, body)
    assert is_json(headers)
    assert isinstance(body, dict), body
    assert isinstance(body.get("error"), str) and body["error"]
    assert isinstance(body.get("code"), str) and CODE_RE.match(body["code"]), body


def assert_rounded3(v):
    assert isinstance(v, (int, float)) and not isinstance(v, bool)
    assert abs(round(v, 3) - v) < 1e-9, v


# ---------------------------------------------------------------- success


def test_minimal_echo(server):
    status, headers, body = server.execute(
        {"command": "echo 'Hello, world!'", "env": {}, "files": {}, "stdin": [], "timeout": 10}
    )
    assert status == 201
    assert is_json(headers)
    assert RESULT_KEYS <= set(body)
    assert body["stdout"] == "Hello, world!\n"
    assert body["stderr"] == ""
    assert body["exit_code"] == 0
    assert body["timed_out"] is False
    assert uuid.UUID(body["id"]).version == 4
    assert body["duration"] >= 0
    assert_rounded3(body["duration"])


def test_only_command_required(server):
    status, _, body = server.execute({"command": "echo hi"})
    assert status == 201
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


def test_files_are_written_into_working_directory(server):
    status, _, body = server.execute(
        {"command": "echo $(cat input.txt)", "files": {"input.txt": "Hello, world"}}
    )
    assert status == 201
    assert body["stdout"].rstrip("\n") == "Hello, world"
    assert body["exit_code"] == 0


def test_multiple_files_exact_content(server):
    status, _, body = server.execute(
        {"command": "cat a.txt b.txt", "files": {"a.txt": "one\n", "b.txt": "two\n"}}
    )
    assert status == 201
    assert body["stdout"] == "one\ntwo\n"


def test_working_directory_is_fresh_per_run(server):
    status, _, body = server.execute(
        {"command": "cat leftover.txt", "files": {"leftover.txt": "x"}}
    )
    assert status == 201 and body["stdout"] == "x"
    status, _, body = server.execute(
        {"command": "if [ -e leftover.txt ]; then echo present; else echo absent; fi"}
    )
    assert status == 201
    assert body["stdout"] == "absent\n"


def test_env_variables_are_passed(server):
    status, _, body = server.execute(
        {"command": 'printf "%s-%s" "$FOO" "$BAR"', "env": {"FOO": "foo", "BAR": "bar baz"}}
    )
    assert status == 201
    assert body["stdout"] == "foo-bar baz"


def test_stdin_string(server):
    status, _, body = server.execute({"command": "cat", "stdin": "line1\nline2\n"})
    assert status == 201
    assert body["stdout"] == "line1\nline2\n"
    assert body["timed_out"] is False


def test_stdin_array(server):
    status, _, body = server.execute({"command": "cat", "stdin": ["alpha", "beta"]})
    assert status == 201
    out = body["stdout"]
    assert "alpha" in out and "beta" in out
    assert out.index("alpha") < out.index("beta")
    assert body["timed_out"] is False


def test_empty_stdin_does_not_block(server):
    status, _, body = server.execute({"command": "cat", "stdin": [], "timeout": 5})
    assert status == 201
    assert body["stdout"] == ""
    assert body["timed_out"] is False
    assert body["exit_code"] == 0


def test_no_stdin_does_not_block(server):
    status, _, body = server.execute({"command": "cat", "timeout": 5})
    assert status == 201
    assert body["stdout"] == ""
    assert body["timed_out"] is False


def test_stderr_and_nonzero_exit_code(server):
    status, _, body = server.execute({"command": "echo out; echo oops 1>&2; exit 3"})
    assert status == 201
    assert body["stdout"] == "out\n"
    assert body["stderr"] == "oops\n"
    assert body["exit_code"] == 3
    assert body["timed_out"] is False


def test_unicode_output(server):
    status, _, body = server.execute({"command": "cat u.txt", "files": {"u.txt": "héllo ✓"}})
    assert status == 201
    assert body["stdout"] == "héllo ✓"


def test_timeout_returns_201(server):
    status, headers, body = server.execute(
        {"command": "sleep 5", "env": {}, "files": {}, "stdin": [], "timeout": 1}
    )
    assert status == 201
    assert is_json(headers)
    assert body["timed_out"] is True
    assert body["exit_code"] == -1
    assert 0.9 <= body["duration"] < 5
    assert_rounded3(body["duration"])


def test_fractional_timeout(server):
    status, _, body = server.execute({"command": "sleep 5", "timeout": 0.5})
    assert status == 201
    assert body["timed_out"] is True
    assert body["exit_code"] == -1
    assert body["duration"] < 5


def test_fast_command_within_timeout(server):
    status, _, body = server.execute({"command": "echo done", "timeout": 5})
    assert status == 201
    assert body["timed_out"] is False
    assert body["duration"] < 5


# ---------------------------------------------------------------- errors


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
        {"command": "echo hi", "stdin": 5},
        {"command": "echo hi", "stdin": [1, 2]},
        {"command": "echo hi", "timeout": 0},
        {"command": "echo hi", "timeout": -1},
        {"command": "echo hi", "timeout": "10"},
    ],
    ids=[
        "missing-command", "empty-command", "int-command", "null-command", "list-command",
        "env-string", "env-nonstring-value", "files-list", "files-nonstring-value",
        "stdin-int", "stdin-list-of-ints", "timeout-zero", "timeout-negative", "timeout-string",
    ],
)
def test_invalid_inputs_are_4xx(server, payload):
    status, headers, body = server.execute(payload)
    assert_error(status, headers, body)


@pytest.mark.parametrize("raw", ["{not json", "[1, 2, 3]", '"just a string"', ""])
def test_malformed_body_is_4xx(server, raw):
    status, headers, body = server.request("POST", "/v1/execute", raw=raw)
    assert_error(status, headers, body)


def test_unknown_route_is_json_404(server):
    status, headers, body = server.request("GET", "/v1/nope")
    assert status == 404
    assert_error(status, headers, body)


def test_errors_not_counted_in_stats(server):
    server.execute({})
    server.execute({"command": ""})
    status, _, body = server.stats()
    assert status == 200
    assert body["ran"] == 0


# ---------------------------------------------------------------- CLI


def test_cli_port_and_address(start_server):
    port = _free_port()
    client = start_server(port, "127.0.0.1")
    status, _, body = client.execute({"command": "echo cli"})
    assert status == 201
    assert body["stdout"] == "cli\n"
