"""Acceptance tests for cfgpipe checkpoint 21: environment prefix and env
files (--env-prefix, --env-file, --env, --ignore-environment, --env-fallback).

Variable names used here are removed from the inherited process environment
before every run, so results never depend on the machine's environment.
Store-backed tests reuse the fake HTTP stores of the checkpoint 4 tests
(127.0.0.1, ephemeral port; no external network).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_watch_secondary import fake, lines, split_output  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"
TIMEOUT = 30
JSON = ["--error-format", "json"]

# names that tests may set; always scrubbed from the inherited environment
SCRUB_EXACT = {"HOST", "PORT", "USER_NAME", "PREFIX", "ZQ"}
SCRUB_PREFIXES = ("APP_", "ZQ", "OTHER_", "X_")


def _env(env):
    base = {k: v for k, v in os.environ.items()
            if k not in SCRUB_EXACT and not k.startswith(SCRUB_PREFIXES)}
    if env:
        base.update(env)
    return base


def invoke(tmp_path, argv, env=None):
    return subprocess.run(
        [sys.executable, str(PROGRAM), *argv],
        cwd=str(tmp_path), env=_env(env), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )


def schema_file(tmp_path, schema):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema))
    return str(path)


def run(tmp_path, schema, flags=(), args=(), env=None):
    return invoke(tmp_path, [*flags, schema_file(tmp_path, schema), *args], env)


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
    return name


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    return json.loads(proc.stdout)


EXIT = {"USAGE": 2, "SCHEMA": 3, "UNRESOLVED": 4, "PARSE": 4,
        "CONSTRAINT": 4, "STORE": 5}


def json_error(proc, code):
    assert proc.returncode == EXIT[code], (
        f"exit={proc.returncode} expected {EXIT[code]} stderr={proc.stderr!r}")
    objs = [json.loads(l) for l in proc.stderr.splitlines() if l.strip()]
    assert objs, "expected an error line on stderr"
    err = objs[-1]
    assert err.get("code") == code, err
    assert isinstance(err.get("message"), str)
    return err


def setup_error(proc):
    err = json_error(proc, "USAGE")
    assert proc.stdout == "", f"stdout must be empty: {proc.stdout!r}"
    return err


# ------------------------------------------------------------------ example

BASE_ENV = '# defaults\nexport APP_HOST="db.internal"\nAPP_PORT=5432\nPORT=1\n'
LOCAL_ENV = "APP_PORT = 6000\n"
EX_SCHEMA = {
    "host": {"type": "string", "env": "HOST"},
    "port": {"type": "integer", "env": "PORT", "default": "80"},
    "user": {"type": "string", "env": "USER_NAME", "default": "nobody"},
}
EX_PROC_ENV = {"APP_PORT": "7000", "USER_NAME": "root"}


@pytest.fixture
def ex(tmp_path):
    write(tmp_path, "base.env", BASE_ENV)
    write(tmp_path, "local.env", LOCAL_ENV)

    def go(*flags):
        return run(tmp_path, EX_SCHEMA, flags=[*JSON, *flags], env=EX_PROC_ENV)
    return go


FIRST = ["--env-prefix", "APP_", "--env-file", "base.env"]


def test_example_prefix_and_file(ex):
    assert ok(ex(*FIRST)) == {"host": "db.internal", "port": 7000, "user": "nobody"}


def test_example_ignore_environment(ex):
    assert ok(ex(*FIRST, "--ignore-environment")) == {
        "host": "db.internal", "port": 5432, "user": "nobody"}


def test_example_env_assignment_wins(ex):
    assert ok(ex(*FIRST, "--env", "APP_PORT=9"))["port"] == 9


def test_example_fallback(ex):
    assert ok(ex(*FIRST, "--env-fallback")) == {
        "host": "db.internal", "port": 7000, "user": "root"}


def test_example_no_prefix_unresolved(ex):
    err = json_error(ex("--env-file", "base.env"), "UNRESOLVED")
    assert err["paths"] == ["host"]


def test_example_bad_line(ex):
    err = setup_error(ex("--env-file", "base.env", "--env-file", "local.env"))
    assert err["flag"] == "--env-file"
    assert err["value"] == "local.env"
    assert err["line"] == 1 and isinstance(err["line"], int)


def test_example_env_without_equals(ex):
    err = setup_error(ex("--env", "PORT"))
    assert err["flag"] == "--env" and err["value"] == "PORT"


# ------------------------------------------------------------------ providers

S1 = {"v": {"type": "string", "env": "ZQ_V"}}


def test_env_file_value_without_prefix(tmp_path):
    write(tmp_path, "a.env", "ZQ_V=from-file\n")
    assert ok(run(tmp_path, S1, flags=["--env-file", "a.env"])) == {"v": "from-file"}


def test_process_env_beats_file(tmp_path):
    write(tmp_path, "a.env", "ZQ_V=from-file\n")
    assert ok(run(tmp_path, S1, flags=["--env-file", "a.env"],
                  env={"ZQ_V": "proc"})) == {"v": "proc"}


def test_env_assignment_beats_process_env(tmp_path):
    assert ok(run(tmp_path, S1, flags=["--env", "ZQ_V=cli"],
                  env={"ZQ_V": "proc"})) == {"v": "cli"}


def test_last_env_file_searched_first(tmp_path):
    write(tmp_path, "a.env", "ZQ_V=a\n")
    write(tmp_path, "b.env", "ZQ_V=b\n")
    assert ok(run(tmp_path, S1, flags=["--env-file", "a.env", "--env-file", "b.env"])) == {"v": "b"}
    assert ok(run(tmp_path, S1, flags=["--env-file", "b.env", "--env-file", "a.env"])) == {"v": "a"}


def test_earlier_file_used_when_later_lacks_name(tmp_path):
    write(tmp_path, "a.env", "ZQ_V=a\n")
    write(tmp_path, "b.env", "ZQ_OTHER=b\n")
    assert ok(run(tmp_path, S1, flags=["--env-file", "a.env", "--env-file", "b.env"])) == {"v": "a"}


def test_ignore_environment_hides_process_env(tmp_path):
    schema = {"v": {"type": "string", "env": "ZQ_V", "default": "d"}}
    assert ok(run(tmp_path, schema, flags=["--ignore-environment"],
                  env={"ZQ_V": "proc"})) == {"v": "d"}


def test_ignore_environment_keeps_assignments_and_files(tmp_path):
    write(tmp_path, "a.env", "ZQ_W=file\n")
    schema = {"v": {"type": "string", "env": "ZQ_V"},
              "w": {"type": "string", "env": "ZQ_W"}}
    proc = run(tmp_path, schema,
               flags=["--ignore-environment", "--env", "ZQ_V=cli", "--env-file", "a.env"],
               env={"ZQ_V": "proc", "ZQ_W": "proc"})
    assert ok(proc) == {"v": "cli", "w": "file"}


def test_empty_assignment_stops_search(tmp_path):
    write(tmp_path, "a.env", "ZQ_V=file\n")
    proc = run(tmp_path, S1, flags=["--env", "ZQ_V=", "--env-file", "a.env"],
               env={"ZQ_V": "proc"})
    assert ok(proc) == {"v": ""}


def test_empty_process_value_stops_search(tmp_path):
    write(tmp_path, "a.env", "ZQ_V=file\n")
    proc = run(tmp_path, S1, flags=["--env-file", "a.env"], env={"ZQ_V": ""})
    assert ok(proc) == {"v": ""}


def test_empty_file_value_in_later_file_stops_search(tmp_path):
    write(tmp_path, "a.env", "ZQ_V=a\n")
    write(tmp_path, "b.env", "ZQ_V=\n")
    proc = run(tmp_path, S1, flags=["--env-file", "a.env", "--env-file", "b.env"])
    assert ok(proc) == {"v": ""}


def test_last_env_assignment_wins(tmp_path):
    proc = run(tmp_path, S1, flags=["--env", "ZQ_V=one", "--env", "ZQ_V=two"])
    assert ok(proc) == {"v": "two"}


def test_env_assignment_value_taken_exactly(tmp_path):
    proc = run(tmp_path, S1, flags=["--env", "ZQ_V= \"a=b\" # c "])
    assert ok(proc) == {"v": " \"a=b\" # c "}


def test_env_assignment_splits_at_first_equals(tmp_path):
    proc = run(tmp_path, S1, flags=["--env", "ZQ_V==x="])
    assert ok(proc) == {"v": "=x="}


# ------------------------------------------------------------------ prefix and fallback


def test_prefix_applies_to_process_env(tmp_path):
    proc = run(tmp_path, S1, flags=["--env-prefix", "APP_"],
               env={"APP_ZQ_V": "prefixed", "ZQ_V": "plain"})
    assert ok(proc) == {"v": "prefixed"}


def test_prefix_without_match_unset(tmp_path):
    schema = {"v": {"type": "string", "env": "ZQ_V", "default": "d"}}
    proc = run(tmp_path, schema, flags=["--env-prefix", "APP_"], env={"ZQ_V": "plain"})
    assert ok(proc) == {"v": "d"}


def test_prefix_applies_to_assignments(tmp_path):
    schema = {"v": {"type": "string", "env": "ZQ_V", "default": "d"}}
    proc = run(tmp_path, schema, flags=["--env-prefix", "APP_", "--env", "ZQ_V=plain"])
    assert ok(proc) == {"v": "d"}
    proc = run(tmp_path, schema, flags=["--env-prefix", "APP_", "--env", "APP_ZQ_V=p"])
    assert ok(proc) == {"v": "p"}


def test_last_prefix_wins(tmp_path):
    proc = run(tmp_path, S1, flags=["--env-prefix", "OTHER_", "--env-prefix", "APP_"],
               env={"APP_ZQ_V": "app", "OTHER_ZQ_V": "other"})
    assert ok(proc) == {"v": "app"}


def test_empty_prefix(tmp_path):
    proc = run(tmp_path, S1, flags=["--env-prefix", "APP_", "--env-prefix", ""],
               env={"APP_ZQ_V": "app", "ZQ_V": "plain"})
    assert ok(proc) == {"v": "plain"}


def test_prefix_any_text_accepted(tmp_path):
    # the prefixed name need not be a valid identifier; it is simply absent
    schema = {"v": {"type": "string", "env": "ZQ_V", "default": "d"}}
    proc = run(tmp_path, schema, flags=["--env-prefix", "a b-c.", "--env", "ZQ_V=x"])
    assert ok(proc) == {"v": "d"}


def test_fallback_prefixed_name_searched_in_all_providers_first(tmp_path):
    # APP_ZQ_V only in a file (last provider), ZQ_V in --env (first provider)
    write(tmp_path, "a.env", "APP_ZQ_V=prefixed\n")
    proc = run(tmp_path, S1, flags=["--env-prefix", "APP_", "--env-fallback",
                                    "--env", "ZQ_V=plain", "--env-file", "a.env"])
    assert ok(proc) == {"v": "prefixed"}


def test_fallback_searches_all_providers(tmp_path):
    write(tmp_path, "a.env", "ZQ_V=file\n")
    proc = run(tmp_path, S1, flags=["--env-prefix", "APP_", "--env-fallback",
                                    "--env-file", "a.env"])
    assert ok(proc) == {"v": "file"}


def test_fallback_respects_ignore_environment(tmp_path):
    schema = {"v": {"type": "string", "env": "ZQ_V", "default": "d"}}
    proc = run(tmp_path, schema, flags=["--env-prefix", "APP_", "--env-fallback",
                                        "--ignore-environment"], env={"ZQ_V": "proc"})
    assert ok(proc) == {"v": "d"}


def test_fallback_not_used_when_prefixed_empty(tmp_path):
    proc = run(tmp_path, S1, flags=["--env-prefix", "APP_", "--env-fallback"],
               env={"APP_ZQ_V": "", "ZQ_V": "plain"})
    assert ok(proc) == {"v": ""}


def test_fallback_without_prefix_changes_nothing(tmp_path):
    schema = {"v": {"type": "string", "env": "ZQ_V", "default": "d"}}
    assert ok(run(tmp_path, schema, flags=["--env-fallback"], env={"ZQ_V": "x"})) == {"v": "x"}
    assert ok(run(tmp_path, schema, flags=["--env-fallback"])) == {"v": "d"}


def test_prefix_does_not_change_env_format_keys(tmp_path):
    schema = {"zq": {"type": "string", "env": "ZQ_V"}}
    proc = run(tmp_path, schema, flags=["--env-prefix", "APP_", "--format", "env"],
               env={"APP_ZQ_V": "x"})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "ZQ=x\n"


# ------------------------------------------------------------------ env file syntax


def file_values(tmp_path, text, names):
    write(tmp_path, "f.env", text)
    schema = {n.lower(): {"type": "string", "env": n, "required": False} for n in names}
    return ok(run(tmp_path, schema, flags=["--env-file", "f.env"]))


def test_file_quotes_and_literal_values(tmp_path):
    text = ("ZQ_A=\"x y\"\n"
            "ZQ_B=\"x'\n"
            "ZQ_C=1 # one\n"
            "ZQ_D=\n"
            "ZQ_E='single'\n"
            "ZQ_F=\"\"\n"
            "ZQ_G=\"\n"
            "ZQ_H=a=b=c\n"
            "ZQ_I=\"$HOME\\n\"\n"
            "ZQ_J=  \"  padded  \"  \n"
            "ZQ_K=\"a\"b\"\n")
    got = file_values(tmp_path, text, ["ZQ_A", "ZQ_B", "ZQ_C", "ZQ_D", "ZQ_E", "ZQ_F",
                                       "ZQ_G", "ZQ_H", "ZQ_I", "ZQ_J", "ZQ_K"])
    assert got == {"zq_a": "x y", "zq_b": "\"x'", "zq_c": "1 # one", "zq_d": "",
                   "zq_e": "single", "zq_f": "", "zq_g": "\"", "zq_h": "a=b=c",
                   "zq_i": "$HOME\\n", "zq_j": "  padded  ", "zq_k": "a\"b"}


def test_file_whitespace_comments_export(tmp_path):
    text = ("\n"
            "   \t\n"
            "  # indented comment\n"
            "#ZQ_A=commented\n"
            " \tZQ_A=  spaced\t \r\n"
            "export\tZQ_B=tab\n"
            "export   ZQ_C=spaces\n"
            "  export ZQ_D=indented\n"
            "export=plainname\n"
            "_ZQ_e9=lower\n")
    got = file_values(tmp_path, text, ["ZQ_A", "ZQ_B", "ZQ_C", "ZQ_D", "export", "_ZQ_e9"])
    assert got == {"zq_a": "spaced", "zq_b": "tab", "zq_c": "spaces",
                   "zq_d": "indented", "export": "plainname", "_zq_e9": "lower"}


def test_file_crlf_line_endings(tmp_path):
    got = file_values(tmp_path, "ZQ_A=one\r\nZQ_B=\"two\"\r\n", ["ZQ_A", "ZQ_B"])
    assert got == {"zq_a": "one", "zq_b": "two"}


def test_file_without_final_newline(tmp_path):
    assert file_values(tmp_path, "ZQ_A=last", ["ZQ_A"]) == {"zq_a": "last"}


def test_file_duplicate_name_last_line_wins(tmp_path):
    assert file_values(tmp_path, "ZQ_A=1\nZQ_A=2\nZQ_A=3\n", ["ZQ_A"]) == {"zq_a": "3"}


def test_file_utf8_value(tmp_path):
    assert file_values(tmp_path, "ZQ_A=café ✓\n", ["ZQ_A"]) == {"zq_a": "café ✓"}


def test_empty_env_file(tmp_path):
    write(tmp_path, "f.env", "")
    schema = {"v": {"type": "string", "env": "ZQ_V", "default": "d"}}
    assert ok(run(tmp_path, schema, flags=["--env-file", "f.env"])) == {"v": "d"}


# ------------------------------------------------------------------ env file errors

SD = {"v": {"type": "string", "env": "ZQ_V", "default": "d"}}


@pytest.mark.parametrize("bad, lineno", [
    ("ZQ_A =1\n", 1),
    ("# c\n\nZQ_A=1\nnoequals\n", 4),
    ("1ZQ=1\n", 1),
    ("ZQ-A=1\n", 1),
    ("=value\n", 1),
    ("export\n", 1),
    ("export ZQ A=1\n", 1),
    ("ZQ_A=1\nZQ_é=1\n", 2),
    ("ZQ_A=1\n  \n#x\n\"ZQ_B\"=1\n", 4),
])
def test_invalid_line(tmp_path, bad, lineno):
    write(tmp_path, "bad.env", bad)
    err = setup_error(run(tmp_path, SD, flags=[*JSON, "--env-file", "bad.env"]))
    assert err["flag"] == "--env-file"
    assert err["value"] == "bad.env"
    assert err["line"] == lineno and isinstance(err["line"], int)


def test_missing_file(tmp_path):
    err = setup_error(run(tmp_path, SD, flags=[*JSON, "--env-file", "nope.env"]))
    assert err["flag"] == "--env-file" and err["value"] == "nope.env"


def test_missing_file_path_as_given(tmp_path):
    (tmp_path / "sub").mkdir()
    err = setup_error(run(tmp_path, SD, flags=[*JSON, "--env-file", "./sub/../nope.env"]))
    assert err["value"] == "./sub/../nope.env"


def test_directory_not_readable(tmp_path):
    (tmp_path / "dir.env").mkdir()
    err = setup_error(run(tmp_path, SD, flags=[*JSON, "--env-file", "dir.env"]))
    assert err["flag"] == "--env-file" and err["value"] == "dir.env"


def test_invalid_utf8(tmp_path):
    write(tmp_path, "bin.env", b"ZQ_V=\xff\xfe\n")
    err = setup_error(run(tmp_path, SD, flags=[*JSON, "--env-file", "bin.env"]))
    assert err["flag"] == "--env-file" and err["value"] == "bin.env"


def test_first_problem_reported(tmp_path):
    write(tmp_path, "a.env", "ZQ_A=1\nbad line\n")
    write(tmp_path, "b.env", "worse\n")
    err = setup_error(run(tmp_path, SD, flags=[*JSON, "--env-file", "missing.env",
                                               "--env-file", "a.env"]))
    assert err["value"] == "missing.env"
    err = setup_error(run(tmp_path, SD, flags=[*JSON, "--env-file", "a.env",
                                               "--env-file", "b.env"]))
    assert err["value"] == "a.env" and err["line"] == 2
    err = setup_error(run(tmp_path, SD, flags=[*JSON, "--env-file", "b.env",
                                               "--env-file", "a.env"]))
    assert err["value"] == "b.env" and err["line"] == 1


def test_bad_file_fails_even_if_unneeded(tmp_path):
    write(tmp_path, "bad.env", "UNRELATED =1\n")
    schema = {"v": {"type": "string", "default": "d"}}
    err = setup_error(run(tmp_path, schema, flags=[*JSON, "--env-file", "bad.env"],
                          env={"ZQ_V": "x"}))
    assert err["flag"] == "--env-file" and err["value"] == "bad.env"
    assert err["line"] == 1


def test_bad_file_text_format(tmp_path):
    write(tmp_path, "bad.env", "# one\n# two\nZQ_A=1\n\nZQ_B =2\n")
    proc = run(tmp_path, SD, flags=["--env-file", "bad.env"])
    assert proc.returncode == 2, proc.stderr
    assert proc.stdout == ""
    assert "bad.env" in proc.stderr
    assert "5" in proc.stderr


def test_missing_file_text_format(tmp_path):
    proc = run(tmp_path, SD, flags=["--env-file", "absent-file.env"])
    assert proc.returncode == 2, proc.stderr
    assert proc.stdout == ""
    assert "absent-file.env" in proc.stderr


def test_schema_error_before_env_file(tmp_path):
    schema = {"v": {"type": "nosuchtype", "env": "ZQ_V"}}
    proc = run(tmp_path, schema, flags=[*JSON, "--env-file", "missing.env"])
    json_error(proc, "SCHEMA")


def test_bad_file_no_store_contacted(tmp_path, fake):
    fake.primary["app/k"] = ("v", 1)
    write(tmp_path, "bad.env", "nope\n")
    schema = {"k": {"type": "string", "primary-store": "app/k"}}
    proc = run(tmp_path, schema, flags=[*JSON, "--primary-store", fake.url,
                                        "--env-file", "bad.env"])
    setup_error(proc)
    assert fake.all_requests() == []


@pytest.mark.parametrize("mode", ["--print-priority", "--migrate-schema"])
def test_modes_do_not_read_env_files(tmp_path, mode):
    proc = run(tmp_path, SD, flags=[mode, "--env-file", "missing.env"])
    assert proc.returncode == 0, proc.stderr
    write(tmp_path, "bad.env", "bad\n")
    proc = run(tmp_path, SD, flags=[mode, "--env-file", "bad.env"])
    assert proc.returncode == 0, proc.stderr


# ------------------------------------------------------------------ --env errors


@pytest.mark.parametrize("token", ["PORT", "=x", "1A=x", "A B=x", "A-B=x",
                                   " A=x", "A =x", ""])
def test_invalid_env_assignment(tmp_path, token):
    err = setup_error(run(tmp_path, SD, flags=[*JSON, "--env", token]))
    assert err["flag"] == "--env"
    assert err["value"] == token


@pytest.mark.parametrize("flag", ["--env-prefix", "--env-file", "--env"])
def test_flag_missing_value(tmp_path, flag):
    proc = invoke(tmp_path, [*JSON, flag])
    err = json_error(proc, "USAGE")
    assert err["flag"] == flag
    assert proc.stdout == ""


# ------------------------------------------------------------------ ordinary env value


def test_file_value_ranked_by_priority(tmp_path):
    write(tmp_path, "a.env", "ZQ_V=7\n")
    val = tmp_path / "val.txt"
    val.write_text("3")
    schema = {"f": {"type": "integer", "default": "1", "file": str(val), "env": "ZQ_V"},
              "a": {"type": "integer", "default": "1", "env": "ZQ_V", "arg": "a"}}
    proc = run(tmp_path, schema, flags=["--env-file", "a.env"], args=["--a=9"])
    assert ok(proc) == {"f": 7, "a": 9}


def test_file_value_parse_error_source_env(tmp_path):
    write(tmp_path, "a.env", "ZQ_V=notanumber\n")
    schema = {"n": {"type": "integer", "env": "ZQ_V"}}
    err = json_error(run(tmp_path, schema, flags=[*JSON, "--env-file", "a.env"]), "PARSE")
    assert err["path"] == "n" and err["source"] == "env"


def test_assignment_constraint_error_source_env(tmp_path):
    schema = {"n": {"type": "integer", "env": "ZQ_V", "min": "10"}}
    proc = run(tmp_path, schema, flags=[*JSON, "--env-prefix", "APP_",
                                        "--env", "APP_ZQ_V=5"])
    err = json_error(proc, "CONSTRAINT")
    assert err["path"] == "n" and err["source"] == "env"


def test_explain_reports_env_for_file_value(tmp_path):
    write(tmp_path, "a.env", "APP_ZQ_V=42\n")
    schema = {"n": {"type": "integer", "default": "1", "env": "ZQ_V"}}
    proc = run(tmp_path, schema, flags=["--explain", "--env-prefix", "APP_",
                                        "--env-file", "a.env"])
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    e = report["n"]
    assert e["source"] == "env" and e["value"] == "42"
    assert e["provided"] == ["default", "env"]
    assert e["values"] == {"default": "1", "env": "42"}


def test_deprecation_warning_for_assignment_value(tmp_path):
    schema = {"n": {"type": "string", "env": "ZQ_V", "deprecated": "use m"}}
    proc = run(tmp_path, schema, flags=[*JSON, "--env", "ZQ_V=x"])
    assert ok(proc) == {"n": "x"}
    warnings = [json.loads(l)["warning"] for l in proc.stderr.splitlines() if l.strip()]
    assert len(warnings) == 1
    assert "use m" in warnings[0]


def test_unresolved_when_no_provider_defines(tmp_path):
    write(tmp_path, "a.env", "ZQ_OTHER=1\n")
    schema = {"v": {"type": "string", "env": "ZQ_V"}}
    err = json_error(run(tmp_path, schema, flags=[*JSON, "--env-file", "a.env",
                                                  "--ignore-environment"],
                         env={"ZQ_V": "x"}), "UNRESOLVED")
    assert err["paths"] == ["v"]


# ------------------------------------------------------------------ watch mode


def test_watch_seed_uses_env_file(tmp_path, fake):
    fake.primary["app/host"] = ("h", 1)
    write(tmp_path, "a.env", "APP_ZQ_PORT=6000\n")
    schema = {"host": {"type": "string", "primary-store": "app/host"},
              "port": {"type": "integer", "default": "80", "env": "ZQ_PORT"}}
    proc = run(tmp_path, schema, flags=["--primary-store", fake.url, "--watch",
                                        "--env-prefix", "APP_", "--env-file", "a.env"])
    # watch script empty -> first watch request fails -> process terminates
    seed, config, runtime = split_output(lines(proc.stdout))
    assert config == {"host": "h", "port": 6000}
    ports = [e for e in seed if e["path"] == "port"]
    assert ports and ports[0]["current"] == "6000"
