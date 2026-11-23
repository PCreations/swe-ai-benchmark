import json


def assert_error(res, code, etype, command):
    assert res.code == code, (res.stdout, res.stderr)
    data = json.loads(res.stdout)
    assert data["ok"] is False
    assert data["command"] == command
    assert data["exit_code"] == code
    err = data["error"]
    assert err["type"] == etype
    assert isinstance(err["message"], str) and err["message"]
    for k in ("file", "line", "col"):
        assert k in err
    return data


def test_help_exits_zero(run):
    res = run("--help")
    assert res.code == 0
    assert res.stdout.strip()


def test_help_with_json_is_plain_text(run):
    res = run("--help", "--json")
    assert res.code == 0
    assert res.stdout.strip()
    try:
        json.loads(res.stdout)
        is_json = True
    except ValueError:
        is_json = False
    assert not is_json


def test_version_plain(run):
    res = run("--version")
    assert res.code == 0
    assert res.stdout.strip()
    assert len(res.stdout.strip().splitlines()) == 1


def test_version_json(run):
    res = run("--version", "--json")
    assert res.code == 0
    data = res.json()
    assert data["ok"] is True
    assert data["command"] == "__version__"
    assert isinstance(data["version"], str) and data["version"]


def test_version_json_matches_plain(run):
    plain = run("--version").stdout.strip()
    data = run("--json", "--version").json()
    assert data["version"] == plain


def test_no_args_is_usage_error(run):
    res = run()
    assert res.code == 1


def test_json_only_is_usage_error(run):
    res = run("--json")
    assert_error(res, 1, "CliUsageError", "__cli__")


def test_unknown_command(run):
    res = run("frobnicate", "--json")
    assert res.code == 1
    data = res.json()
    assert data["ok"] is False
    assert data["exit_code"] == 1
    assert data["error"]["type"] == "CliUsageError"


def test_unknown_flag(run):
    res = run("--bogus-flag", "--json")
    assert_error(res, 1, "CliUsageError", "__cli__")


def test_check_missing_file_arg(run):
    res = run("check", "--json")
    assert_error(res, 1, "CliUsageError", "check")


def test_check_nonexistent_file(run):
    res = run("check", "nope.circ", "--json")
    assert_error(res, 1, "FileNotFoundError", "check")


def test_check_nonexistent_file_plain_exit(run):
    res = run("check", "nope.circ")
    assert res.code == 1
