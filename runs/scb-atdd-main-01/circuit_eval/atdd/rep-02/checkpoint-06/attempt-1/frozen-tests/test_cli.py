def assert_error(res, code, etype, command):
    assert res.code == code, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is False
    assert obj["command"] == command
    assert obj["exit_code"] == code
    err = obj["error"]
    assert err["type"] == etype
    assert isinstance(err["message"], str)
    for k in ("file", "line", "col"):
        assert k in err
    return obj


def test_help_exit_zero(run):
    res = run("--help")
    assert res.code == 0
    assert res.stdout.strip()


def test_help_with_json_is_plain_text(run):
    res = run("--help", "--json")
    assert res.code == 0
    assert res.stdout.strip()
    assert not res.stdout.strip().startswith("{")


def test_version_plain(run):
    res = run("--version")
    assert res.code == 0
    assert res.stdout.strip()
    assert not res.stdout.strip().startswith("{")


def test_version_json(run):
    res = run("--version", "--json")
    assert res.code == 0
    obj = res.json()
    assert obj["ok"] is True
    assert obj["command"] == "__version__"
    assert isinstance(obj["version"], str) and obj["version"]


def test_version_plain_matches_json(run):
    plain = run("--version").stdout.strip()
    obj = run("--version", "--json").json()
    assert plain == obj["version"]


def test_no_args_is_usage_error(run):
    res = run()
    assert res.code == 1


def test_json_alone_is_usage_error(run):
    res = run("--json")
    assert_error(res, 1, "CliUsageError", "__cli__")


def test_unknown_command(run):
    res = run("frobnicate", "--json")
    assert_error(res, 1, "CliUsageError", "__cli__")


def test_unknown_flag(run):
    res = run("--bogus-flag", "--json")
    assert_error(res, 1, "CliUsageError", "__cli__")


def test_check_missing_file_arg(run):
    res = run("check", "--json")
    assert res.code == 1
    obj = res.json()
    assert obj["ok"] is False
    assert obj["error"]["type"] == "CliUsageError"
    assert obj["exit_code"] == 1


def test_check_nonexistent_file(run):
    res = run("check", "does_not_exist.circ", "--json")
    assert_error(res, 1, "FileNotFoundError", "check")


def test_json_output_single_object(run, circ):
    name = circ("input a\noutput y\ny = BUF(a)\n")
    res = run("check", name, "--json")
    assert res.code == 0
    import json
    # exactly one JSON object on stdout
    json.loads(res.stdout)
    assert res.stdout.strip().startswith("{")
