"""Acceptance tests reproducing QA round 1 failures."""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "appctl.py"

FAKE_SSH = """#!{python}
import json, os, sys
with open(os.environ["FAKE_SSH_LOG"], "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(0)
"""


class Env:
    def __init__(self, tmp):
        self.project = tmp / "project"
        self.project.mkdir()
        self.root_dir = tmp / "root"
        self.root_dir.mkdir()
        self.global_cfg = tmp / "global" / "config.yml"
        self.global_cfg.parent.mkdir()
        self.home = tmp / "home"
        self.home.mkdir()
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.ssh_log = tmp / "ssh.log"
        ssh = self.bin / "ssh"
        ssh.write_text(FAKE_SSH.format(python=sys.executable))
        ssh.chmod(ssh.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def run(self, *args, extra=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        env["APPCTL_CONFIG_PATH"] = str(self.global_cfg)
        env["FAKE_SSH_LOG"] = str(self.ssh_log)
        if extra:
            env.update(extra)
        return subprocess.run(
            [sys.executable, str(APP), *args],
            capture_output=True, text=True, timeout=30,
            cwd=str(self.project), env=env, stdin=subprocess.DEVNULL,
        )

    def ssh_calls(self):
        if not self.ssh_log.exists():
            return []
        return [json.loads(l) for l in self.ssh_log.read_text().splitlines() if l.strip()]


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


# --- QA: config runtime overrides project (--color=<value> is a runtime global)

def test_runtime_color_value_overrides_project_config(e):
    (e.project / "appctl.yml").write_text("color: always\n")
    r = e.run("cli", "version", "--color=never")
    assert r.returncode == 0, r.stderr
    assert "unknown --color parameter" not in r.stderr


def test_runtime_color_value_before_command_accepted(e):
    (e.project / "appctl.yml").write_text("color: always\n")
    r = e.run("--color=never", "cli", "version")
    assert r.returncode == 0, r.stderr
    assert "appctl" in r.stdout


def test_runtime_color_value_not_passed_to_command(e):
    (e.project / "appctl.yml").write_text("color: always\n")
    r = e.run("site", "list", "--color=never")
    assert r.returncode == 0, r.stderr
    assert "Format: table" in r.stdout
    assert "color" not in r.stdout


# --- QA: APPCTL_SSH_PRE_CMD is chained before the remote command with '&&'

def test_ssh_pre_cmd_chained_with_and(e):
    (e.project / "appctl.yml").write_text('"@srv":\n  ssh: user@host\n')
    r = e.run("@srv", "site", "list", extra={"APPCTL_SSH_PRE_CMD": "echo prepare"})
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    assert "echo prepare && appctl site list" in " ".join(calls[0])


# --- QA: --debug global produces debug output on STDERR

def test_debug_flag_after_command_emits_debug_output(e):
    r = e.run("site", "list", "--debug")
    assert r.returncode == 0, r.stderr
    assert "Format: table" in r.stdout
    assert "Debug:" in r.stderr


def test_debug_flag_before_command_emits_debug_output(e):
    r = e.run("--debug", "site", "list")
    assert r.returncode == 0, r.stderr
    assert "Debug:" in r.stderr


def test_no_debug_output_without_flag(e):
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert "Debug:" not in r.stderr
