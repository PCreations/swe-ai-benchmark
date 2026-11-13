import re
import statistics

import pytest

UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
FIELDS = {"id", "stdout", "stderr", "exit_code", "duration", "timed_out"}


def _is_3dp(v):
    return abs(round(v, 3) - v) < 1e-9


def assert_run_shape(body):
    assert FIELDS <= set(body.keys())
    assert isinstance(body["id"], str) and UUID4.match(body["id"].lower())
    assert isinstance(body["stdout"], str)
    assert isinstance(body["stderr"], str)
    assert isinstance(body["exit_code"], int) and not isinstance(body["exit_code"], bool)
    assert isinstance(body["duration"], (int, float)) and not isinstance(body["duration"], bool)
    assert body["duration"] >= 0
    assert _is_3dp(body["duration"])
    assert isinstance(body["timed_out"], bool)


# ---------- POST /v1/execute: success paths ----------


def test_minimal_echo(client):
    r = client.execute({"command": "echo 'Hello, world!'", "env": {}, "files": {}, "stdin": [], "timeout": 10})
    assert r.status == 201
    assert "application/json" in r.content_type
    b = r.json()
    assert_run_shape(b)
    assert b["stdout"] == "Hello, world!\n"
    assert b["stderr"] == ""
    assert b["exit_code"] == 0
    assert b["timed_out"] is False


def test_only_command_required(client):
    r = client.execute({"command": "echo hi"})
    assert r.status == 201
    b = r.json()
    assert_run_shape(b)
    assert b["stdout"] == "hi\n"
    assert b["exit_code"] == 0
    assert b["timed_out"] is False


def test_ids_are_unique(client):
    ids = {client.execute({"command": "true"}).json()["id"] for _ in range(3)}
    assert len(ids) == 3


def test_files_are_written_to_working_directory(client):
    r = client.execute({"command": "echo $(cat input.txt)", "files": {"input.txt": "Hello, world"}})
    assert r.status == 201
    b = r.json()
    assert b["stdout"].rstrip("\n") == "Hello, world"
    assert b["exit_code"] == 0


def test_file_content_preserved_exactly(client):
    content = "line1\nline2\n  spaced\n"
    r = client.execute({"command": "cat data.txt", "files": {"data.txt": content}})
    assert r.status == 201
    assert r.json()["stdout"] == content


def test_files_in_subdirectory(client):
    r = client.execute({"command": "cat sub/dir/f.txt", "files": {"sub/dir/f.txt": "nested"}})
    assert r.status == 201
    b = r.json()
    assert b["stdout"] == "nested"
    assert b["exit_code"] == 0


def test_multiple_files(client):
    r = client.execute({"command": "cat a.txt b.txt", "files": {"a.txt": "A", "b.txt": "B"}})
    assert r.status == 201
    assert r.json()["stdout"] == "AB"


def test_working_directory_is_throwaway(client):
    r1 = client.execute({"command": "ls", "files": {"leftover_marker_xyz.txt": "x"}})
    assert r1.status == 201
    assert "leftover_marker_xyz.txt" in r1.json()["stdout"]
    r2 = client.execute({"command": "ls"})
    assert r2.status == 201
    assert "leftover_marker_xyz.txt" not in r2.json()["stdout"]


def test_env_variables_passed(client):
    r = client.execute({"command": 'printf "%s" "$MY_VAR"', "env": {"MY_VAR": "value123"}})
    assert r.status == 201
    assert r.json()["stdout"] == "value123"


def test_stdin_string(client):
    r = client.execute({"command": "cat", "stdin": "from stdin"})
    assert r.status == 201
    assert r.json()["stdout"] == "from stdin"


def test_stdin_array(client):
    r = client.execute({"command": "cat", "stdin": ["alpha", "beta"]})
    assert r.status == 201
    out = r.json()["stdout"]
    assert "alpha" in out and "beta" in out
    assert out.index("alpha") < out.index("beta")


def test_stdin_default_empty(client):
    r = client.execute({"command": "cat"})
    assert r.status == 201
    b = r.json()
    assert b["stdout"] == ""
    assert b["timed_out"] is False


def test_stderr_captured(client):
    r = client.execute({"command": "echo oops 1>&2"})
    assert r.status == 201
    b = r.json()
    assert b["stderr"] == "oops\n"
    assert b["stdout"] == ""


def test_nonzero_exit_code(client):
    r = client.execute({"command": "exit 3"})
    assert r.status == 201
    b = r.json()
    assert b["exit_code"] == 3
    assert b["timed_out"] is False


def test_timeout(client):
    r = client.execute({"command": "sleep 5", "timeout": 1}, timeout=30)
    assert r.status == 201
    b = r.json()
    assert_run_shape(b)
    assert b["timed_out"] is True
    assert b["exit_code"] == -1
    assert 0.9 <= b["duration"] < 4.5


def test_fractional_timeout(client):
    r = client.execute({"command": "sleep 5", "timeout": 0.5}, timeout=30)
    assert r.status == 201
    b = r.json()
    assert b["timed_out"] is True
    assert b["exit_code"] == -1


def test_timeout_keeps_partial_output(client):
    r = client.execute({"command": "echo before; sleep 5", "timeout": 1}, timeout=30)
    assert r.status == 201
    b = r.json()
    assert b["timed_out"] is True
    assert b["stdout"] == "before\n"


# ---------- POST /v1/execute: errors ----------


def assert_error(r):
    assert 400 <= r.status < 500, (r.status, r.payload)
    assert "application/json" in r.content_type
    b = r.json()
    assert isinstance(b.get("error"), str) and b["error"]
    assert isinstance(b.get("code"), str)
    assert re.match(r"^[A-Z][A-Z0-9_]*$", b["code"])


def test_invalid_json(client):
    assert_error(client.request("POST", "/v1/execute", raw="{not json"))


def test_body_not_object(client):
    assert_error(client.request("POST", "/v1/execute", raw="[1, 2]"))


def test_missing_command(client):
    assert_error(client.execute({"env": {}}))


@pytest.mark.parametrize(
    "body",
    [
        {"command": ""},
        {"command": 123},
        {"command": None},
        {"command": "echo", "env": "x"},
        {"command": "echo", "env": {"A": 1}},
        {"command": "echo", "files": []},
        {"command": "echo", "files": {"a.txt": 5}},
        {"command": "echo", "stdin": 5},
        {"command": "echo", "stdin": [1, 2]},
        {"command": "echo", "timeout": 0},
        {"command": "echo", "timeout": -1},
        {"command": "echo", "timeout": "10"},
    ],
    ids=[
        "empty-command",
        "int-command",
        "null-command",
        "env-not-object",
        "env-non-string-value",
        "files-not-object",
        "files-non-string-value",
        "stdin-int",
        "stdin-array-of-ints",
        "timeout-zero",
        "timeout-negative",
        "timeout-string",
    ],
)
def test_invalid_inputs(client, body):
    assert_error(client.execute(body))


# ---------- GET /v1/stats/execution ----------


def test_stats_empty(fresh_client):
    r = fresh_client.stats()
    assert r.status == 200
    assert "application/json" in r.content_type
    b = r.json()
    assert b["ran"] == 0
    d = b["duration"]
    for k in ("average", "median", "max", "min", "stddev"):
        assert k in d and d[k] is None


def test_stats_after_runs(fresh_client):
    durations = []
    for cmd in ("true", "echo hi", "sleep 0.3"):
        r = fresh_client.execute({"command": cmd})
        assert r.status == 201
        durations.append(r.json()["duration"])
    r = fresh_client.stats()
    assert r.status == 200
    b = r.json()
    assert b["ran"] == 3
    d = b["duration"]
    for k in ("average", "median", "max", "min", "stddev"):
        assert isinstance(d[k], (int, float)) and not isinstance(d[k], bool)
        assert _is_3dp(d[k]), (k, d[k])
    tol = 0.0015
    assert abs(d["max"] - max(durations)) <= tol
    assert abs(d["min"] - min(durations)) <= tol
    assert abs(d["median"] - statistics.median(durations)) <= tol
    assert abs(d["average"] - statistics.mean(durations)) <= tol
    assert d["min"] <= d["median"] <= d["max"]
    assert d["min"] <= d["average"] <= d["max"]
    assert 0 <= d["stddev"] <= (d["max"] - d["min"]) + tol


def test_stats_count_timeouts_not_errors(fresh_client):
    assert fresh_client.execute({"command": "sleep 5", "timeout": 0.5}, timeout=30).status == 201
    assert fresh_client.execute({"command": "exit 1"}).status == 201
    assert_error(fresh_client.execute({"command": ""}))
    assert_error(fresh_client.request("POST", "/v1/execute", raw="nope"))
    b = fresh_client.stats().json()
    assert b["ran"] == 2
