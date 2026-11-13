"""Acceptance tests: output formatting, colorization, messages, logging,
confirmation prompts and STDIN input."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import APP, ROOT, _base_env

ANSI = re.compile(r"\x1b\[[0-9;]*m")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")
ELAPSED = re.compile(r"\d+(\.\d+)?\s?s\b")


class Env:
    def __init__(self, base: Path):
        self.root = base / "root"
        self.root.mkdir()
        self.cfg = base / "config.yml"
        self.cwd = base / "cwd"
        self.cwd.mkdir()

    @property
    def log(self):
        return self.root / "logs" / "appctl.log"

    def log_text(self):
        return self.log.read_text() if self.log.exists() else ""

    def run(self, *args, input=None):
        env = _base_env()
        env["APPCTL_ROOT_DIR"] = str(self.root)
        env["APPCTL_CONFIG_PATH"] = str(self.cfg)
        kw = {"input": input} if input is not None else {
            "stdin": subprocess.DEVNULL}
        return subprocess.run(
            [sys.executable, str(APP), *args], cwd=str(self.cwd),
            capture_output=True, text=True, timeout=30, env=env, **kw)


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


def _prefix_color(text, prefix):
    m = re.search(r"((?:\x1b\[[0-9;]*m)+)" + prefix, text)
    assert m, "no color sequence before %r in %r" % (prefix, text)
    return m.group(1)


# ---------------------------------------------------------------------------
# Success / quiet
# ---------------------------------------------------------------------------

def test_success_goes_to_stdout(e):
    r = e.run("site", "create", "alpha", "--no-color")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("Success: ")
    assert "Success" not in r.stderr


def test_quiet_suppresses_success(e):
    r = e.run("site", "create", "alpha", "--quiet")
    assert r.returncode == 0, r.stderr
    assert "Success" not in r.stdout
    assert r.stdout.strip() == ""


def test_quiet_does_not_suppress_errors(e):
    r = e.run("bogus", "--quiet", "--no-color")
    assert r.returncode == 1
    assert r.stderr.startswith("Error: ")


# ---------------------------------------------------------------------------
# Colorization
# ---------------------------------------------------------------------------

def test_auto_color_disabled_when_piped(e):
    r = e.run("bogus")
    assert r.returncode == 1
    assert not ANSI.search(r.stderr)
    assert r.stderr.startswith("Error: ")


def test_no_color_plain_prefix(e):
    r = e.run("--no-color", "bogus")
    assert r.returncode == 1
    assert not ANSI.search(r.stderr)
    assert r.stderr.startswith("Error: ")
    r = e.run("site", "create", "alpha", "--no-color")
    assert not ANSI.search(r.stdout)
    assert r.stdout.startswith("Success: ")


def test_color_forces_error_color(e):
    r = e.run("--color", "bogus")
    assert r.returncode == 1
    assert ANSI.search(r.stderr)
    assert "Error:" in ANSI.sub("", r.stderr)
    _prefix_color(r.stderr, "Error:")


def test_color_forces_success_color(e):
    r = e.run("--color", "site", "create", "alpha")
    assert r.returncode == 0, r.stderr
    _prefix_color(r.stdout, "Success:")
    assert ANSI.sub("", r.stdout).startswith("Success: ")


def test_color_config_key_true(e):
    e.cfg.write_text("color: true\n")
    r = e.run("bogus")
    assert r.returncode == 1
    _prefix_color(r.stderr, "Error:")


def test_color_config_key_false_with_flag_override(e):
    e.cfg.write_text("color: false\n")
    r = e.run("bogus")
    assert not ANSI.search(r.stderr)
    r = e.run("--color", "bogus")
    _prefix_color(r.stderr, "Error:")


def test_prefix_colors_are_distinct(e):
    err = e.run("--color", "bogus").stderr
    succ = e.run("--color", "site", "create", "alpha").stdout
    warn = e.run("--color", "site", "delete", "alpha", input="n\n").stderr
    dbg = e.run("--color", "--debug", "cli", "version").stderr
    colors = [_prefix_color(err, "Error:"), _prefix_color(succ, "Success:"),
              _prefix_color(warn, "Warning:"), _prefix_color(dbg, "Debug:")]
    assert len(set(colors)) == 4, colors


# ---------------------------------------------------------------------------
# Debug
# ---------------------------------------------------------------------------

def test_debug_messages_on_stderr_with_elapsed(e):
    r = e.run("--debug", "--no-color", "cli", "version")
    assert r.returncode == 0, r.stderr
    assert "Debug:" not in r.stdout
    lines = [l for l in r.stderr.splitlines() if l.startswith("Debug:")]
    assert lines, r.stderr
    for line in lines:
        assert ELAPSED.search(line), line
    assert r.stdout.strip() == "appctl 1.0.0"


def test_no_debug_without_flag(e):
    r = e.run("cli", "version")
    assert "Debug" not in r.stderr
    assert "Debug" not in e.log_text()


def test_debug_messages_logged(e):
    e.run("--debug", "--no-color", "cli", "version")
    assert "Debug" in e.log_text()


# ---------------------------------------------------------------------------
# File logging
# ---------------------------------------------------------------------------

def test_invocation_creates_log_file(e):
    r = e.run("cli", "version")
    assert r.returncode == 0
    assert e.log.is_file()
    assert e.log_text().strip() != ""


def test_log_has_utc_timestamps(e):
    e.run("bogus")
    assert TIMESTAMP.search(e.log_text())


def test_log_appends_across_invocations(e):
    e.run("bogus")
    first = e.log_text()
    e.run("other-bogus")
    second = e.log_text()
    assert second.startswith(first)
    assert len(second.splitlines()) > len(first.splitlines())
    assert "'bogus' is not a registered" in second
    assert "'other-bogus' is not a registered" in second


def test_invocations_separated_by_delimiter(e):
    e.run("cli", "version")
    one = e.log_text().splitlines()
    e.run("cli", "version")
    e.run("cli", "version")
    three = e.log_text().splitlines()
    # Every invocation adds at least one delimiter line, so the log grows
    # with each run even for commands that emit nothing worth logging.
    assert len(three) >= 3 * len(one) > 0


def test_error_logged(e):
    r = e.run("bogus")
    assert r.returncode == 1
    assert "'bogus' is not a registered appctl command" in e.log_text()


def test_success_not_logged(e):
    r = e.run("site", "create", "alpha")
    assert r.returncode == 0
    log = e.log_text()
    assert "Success" not in log
    assert "Created site" not in log


def test_warning_logged(e):
    e.run("site", "delete", "alpha", input="n\n")
    assert "Operation cancelled." in e.log_text()


def test_log_has_no_color_codes(e):
    e.run("--color", "bogus")
    assert "\x1b[" not in e.log_text()


# ---------------------------------------------------------------------------
# Confirmation prompts
# ---------------------------------------------------------------------------

def test_delete_prompts_and_cancels_on_n(e):
    r = e.run("site", "delete", "alpha", "--no-color", input="n\n")
    assert "[y/n]" in r.stdout + r.stderr
    assert "Warning: Operation cancelled." in r.stderr
    assert "Deleted site" not in r.stdout


@pytest.mark.parametrize("answer", ["yes\n", "\n", "x\n", "no\n"])
def test_non_y_answers_cancel(e, answer):
    r = e.run("site", "delete", "alpha", "--no-color", input=answer)
    assert "Warning: Operation cancelled." in r.stderr
    assert "Deleted site" not in r.stdout


@pytest.mark.parametrize("answer", ["y\n", "Y\n", "  y  \n", " Y\n"])
def test_y_answer_confirms(e, answer):
    r = e.run("site", "delete", "alpha", "--no-color", input=answer)
    assert r.returncode == 0, r.stderr
    assert "Success: Deleted site 'alpha'." in r.stdout
    assert "cancelled" not in r.stderr


def test_yes_bypasses_prompt(e):
    r = e.run("site", "delete", "alpha", "--yes", "--no-color", input="n\n")
    assert r.returncode == 0, r.stderr
    assert "[y/n]" not in r.stdout + r.stderr
    assert "Success: Deleted site 'alpha'." in r.stdout


def test_prompt_eof_cancels(e):
    r = e.run("site", "delete", "alpha", "--no-color", input="")
    assert "Warning: Operation cancelled." in r.stderr
    assert "Deleted site" not in r.stdout


# ---------------------------------------------------------------------------
# STDIN input for missing positionals
# ---------------------------------------------------------------------------

def test_missing_positional_read_from_stdin(e):
    r = e.run("site", "create", "--no-color", input="fromstdin\n")
    assert r.returncode == 0, r.stderr
    assert "Success: Created site 'fromstdin'" in r.stdout


def test_missing_positional_without_stdin_still_usage(e):
    r = e.run("site", "create")
    assert r.returncode == 1
    assert "usage: appctl site create" in r.stdout + r.stderr


def test_stdin_invalid_json(e):
    r = e.run("site", "create", "--format=json", "--no-color",
              input="{not json")
    assert r.returncode == 1
    assert "Error: Invalid JSON: {not json" in r.stderr


def test_stdin_valid_json(e):
    r = e.run("site", "create", "--format=json", "--no-color",
              input='"jsonsite"')
    assert r.returncode == 0, r.stderr
    assert "Invalid JSON" not in r.stderr
    assert "jsonsite" in r.stdout


# ---------------------------------------------------------------------------
# Formats on empty results
# ---------------------------------------------------------------------------

def test_count_format_empty(e):
    r = e.run("site", "list", "--format=count")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "0"


def test_json_format_empty(e):
    r = e.run("site", "list", "--format=json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == []
