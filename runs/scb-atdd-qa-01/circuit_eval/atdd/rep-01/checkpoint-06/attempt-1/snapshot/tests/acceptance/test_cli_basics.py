import json


def assert_error_envelope(data, command, exit_code, etype):
    assert data["ok"] is False
    assert data["command"] == command
    assert data["exit_code"] == exit_code
    err = data["error"]
    assert err["type"] == etype
    assert isinstance(err["message"], str) and err["message"]
    for k in ("file", "line", "col"):
        assert k in err


def test_help_exits_zero(run):
    r = run("--help")
    assert r.code == 0
    assert r.out.strip()


def test_help_with_json_is_plain_text(run):
    r = run("--help", "--json")
    assert r.code == 0
    assert r.out.strip()
    try:
        json.loads(r.out)
        is_json = True
    except ValueError:
        is_json = False
    assert not is_json


def test_version_plain(run):
    r = run("--version")
    assert r.code == 0
    assert r.out.strip()


def test_version_json(run):
    r = run("--version", "--json")
    assert r.code == 0
    data = r.json()
    assert data["ok"] is True
    assert data["command"] == "__version__"
    assert isinstance(data["version"], str) and data["version"]


def test_version_json_matches_plain(run):
    plain = run("--version").out.strip()
    data = run("--version", "--json").json()
    assert data["version"] == plain


def test_no_args_is_usage_error(run):
    r = run()
    assert r.code == 1


def test_json_alone_is_usage_error(run):
    r = run("--json")
    assert r.code == 1
    assert_error_envelope(r.json(), "__cli__", 1, "CliUsageError")


def test_unknown_command(run):
    r = run("frobnicate", "--json")
    assert r.code == 1
    data = r.json()
    assert data["ok"] is False
    assert data["exit_code"] == 1
    assert data["error"]["type"] == "CliUsageError"


def test_unknown_flag(run):
    r = run("--bogus-flag", "--json")
    assert r.code == 1
    data = r.json()
    assert data["ok"] is False
    assert data["error"]["type"] == "CliUsageError"


def test_check_missing_file_arg(run):
    r = run("check", "--json")
    assert r.code == 1
    data = r.json()
    assert data["ok"] is False
    assert data["exit_code"] == 1
    assert data["error"]["type"] == "CliUsageError"


def test_check_nonexistent_file(run):
    r = run("check", "does_not_exist.circ", "--json")
    assert r.code == 1
    data = r.json()
    assert_error_envelope(data, "check", 1, "FileNotFoundError")


def test_check_nonexistent_file_no_json(run):
    r = run("check", "does_not_exist.circ")
    assert r.code == 1


def test_json_output_is_single_object(run, circ):
    name = circ("input a\noutput y\ny = BUF(a)\n")
    r = run("check", name, "--json")
    assert r.code == 0
    data = json.loads(r.out)
    assert isinstance(data, dict)


def test_json_flag_before_command(run, circ):
    name = circ("input a\noutput y\ny = BUF(a)\n")
    r = run("--json", "check", name)
    assert r.code == 0
    assert r.json()["command"] == "check"
