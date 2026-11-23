"""QA round 1: a parse failure in a source consulted earlier in the priority
order (default, env, file, arg) halts resolution, even if a later source would
provide a valid value. Spec 4: "If parsing fails, resolution halts immediately
-- no further sources for that parameter are consulted"."""


def _assert_failed(res, name, source):
    assert res.returncode != 0
    assert res.stdout.strip() == ""
    assert name in res.stderr
    assert source in res.stderr


def test_default_parse_error_stops(run, tmp_path):
    f = tmp_path / "port.txt"
    f.write_text("8080\n")
    schema = {
        "port": {"type": "integer", "default": "notanumber", "env": "CFGT_PORT",
                 "file": str(f), "arg": "port"},
        "debug": {"type": "boolean", "default": "false"},
    }
    res = run(schema, "--port=9000", env={"CFGT_PORT": "7000"})
    _assert_failed(res, "port", "default")


def test_env_parse_error_priority(run, tmp_path):
    f = tmp_path / "port.txt"
    f.write_text("8080\n")
    schema = {
        "port": {"type": "integer", "env": "CFGT_PORT", "file": str(f), "arg": "port"},
    }
    res = run(schema, "--port=9000", env={"CFGT_PORT": "abc"})
    _assert_failed(res, "port", "env")


def test_env_parse_error_with_valid_arg(run):
    schema = {"flag": {"type": "boolean", "env": "CFGT_FLAG", "arg": "flag"}}
    res = run(schema, "-flag=true", env={"CFGT_FLAG": "maybe"})
    _assert_failed(res, "flag", "env")


def test_file_parse_error_stops(run, tmp_path):
    f = tmp_path / "ratio.txt"
    f.write_text("not-a-float\n")
    schema = {
        "ratio": {"type": "float", "file": str(f), "arg": "ratio"},
        "name": {"type": "string", "default": "x"},
    }
    res = run(schema, "--ratio=1.5")
    _assert_failed(res, "ratio", "file")
