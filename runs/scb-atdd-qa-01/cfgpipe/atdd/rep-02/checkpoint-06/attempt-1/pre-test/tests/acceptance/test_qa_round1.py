"""QA round 1 regressions.

Spec section 4: sources are consulted in the order default, env, file, arg
(later sources override earlier ones, so arg ends up highest priority, as in
examples 8.1/8.2). "When a source provides a value, it is parsed against the
parameter's declared type. If parsing fails, resolution halts immediately -
no further sources for that parameter are consulted". Hence an invalid value
in an earlier-consulted source is a failure even if a later source holds a
valid value.

Spec section 6: boolean accepts common boolean string representations;
anything else (e.g. a value padded with whitespace) is a parse failure. Only
file contents are trimmed (section 4).
"""
import pytest

P = "CFGPIPE_T_"


def assert_failure(res):
    assert res.returncode != 0, res.stdout
    assert res.stdout.strip() == "", f"stdout must be empty on failure: {res.stdout!r}"
    assert res.stderr.strip() != ""


def test_default_parse_error_stops(run):
    schema = {
        "port": {"type": "integer", "default": "notint", "env": P + "PORT", "arg": "port"},
        "other": {"type": "string", "default": "x"},
    }
    res = run(schema, "--port=8080", env={P + "PORT": "9090"})
    assert_failure(res)
    assert "port" in res.stderr
    assert "default" in res.stderr


def test_env_parse_error_priority(run, tmp_path):
    f = tmp_path / "port.conf"
    f.write_text("7000\n")
    schema = {
        "port": {"type": "integer", "default": "3000", "env": P + "PORT",
                 "file": str(f), "arg": "port"},
    }
    res = run(schema, "--port=8080", env={P + "PORT": "abc"})
    assert_failure(res)
    assert "port" in res.stderr
    assert "env" in res.stderr


def test_file_parse_error_stops(run, tmp_path):
    f = tmp_path / "ratio.txt"
    f.write_text("not-a-float\n")
    schema = {
        "ratio": {"type": "float", "default": "0.5", "file": str(f), "arg": "ratio"},
        "later": {"type": "string", "env": P + "UNSET_LATER"},
    }
    res = run(schema, "-ratio=1.25")
    assert_failure(res)
    assert "ratio" in res.stderr
    assert "file" in res.stderr
    # Resolution halted: the unresolved-parameter error for "later" is not reached.
    assert "later" not in res.stderr


@pytest.mark.parametrize("raw", [" true", "false ", " yes ", "\ttrue"])
def test_invalid_boolean_whitespace_env(run, raw):
    res = run({"flag": {"type": "boolean", "env": P + "B"}}, env={P + "B": raw})
    assert_failure(res)
    assert "flag" in res.stderr
    assert "env" in res.stderr


def test_invalid_boolean_whitespace_default(run):
    res = run({"flag": {"type": "boolean", "default": " true "}})
    assert_failure(res)
    assert "flag" in res.stderr
    assert "default" in res.stderr
