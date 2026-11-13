import json


def assert_cli_error(r, code=1, etype="CliUsageError", command="__cli__"):
    assert r.code == code, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["command"] == command
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype
    assert isinstance(obj["error"]["message"], str)
    for k in ("file", "line", "col"):
        assert k in obj["error"]
    return obj


def test_help_exits_zero(run):
    r = run(["--help"])
    assert r.code == 0
    assert r.out.strip()


def test_help_with_json_is_plain_text(run):
    r = run(["--help", "--json"])
    assert r.code == 0
    assert r.out.strip()
    try:
        obj = json.loads(r.out)
    except ValueError:
        obj = None
    assert not isinstance(obj, dict)


def test_version_plain(run):
    r = run(["--version"])
    assert r.code == 0
    lines = r.out.strip().splitlines()
    assert len(lines) == 1 and lines[0].strip()


def test_version_json(run):
    r = run(["--version", "--json"])
    assert r.code == 0
    obj = json.loads(r.out)
    assert obj["ok"] is True
    assert obj["command"] == "__version__"
    assert isinstance(obj["version"], str) and obj["version"]


def test_no_args_is_usage_error(run):
    r = run([])
    assert r.code == 1


def test_json_alone_is_usage_error(run):
    r = run(["--json"])
    assert_cli_error(r)


def test_unknown_command(run):
    r = run(["frobnicate", "--json"])
    assert_cli_error(r)


def test_unknown_command_plain_exit_code(run):
    r = run(["frobnicate"])
    assert r.code == 1


def test_unknown_flag(run):
    r = run(["--bogus-flag", "--json"])
    assert r.code == 1
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["error"]["type"] == "CliUsageError"


def test_check_missing_file_arg(run):
    r = run(["check", "--json"])
    assert r.code == 1
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["exit_code"] == 1
    assert obj["error"]["type"] == "CliUsageError"


def test_check_file_not_found(run, tmp_path):
    r = run(["check", "does_not_exist.circ", "--json"], cwd=tmp_path)
    assert_cli_error(r, code=1, etype="FileNotFoundError", command="check")


def test_check_file_not_found_plain(run, tmp_path):
    r = run(["check", "does_not_exist.circ"], cwd=tmp_path)
    assert r.code == 1
