"""Acceptance tests for configuration loading, aliases and global parameters.

Every test runs in an isolated temp directory:
  * cwd is a fresh project directory (no config files unless written),
  * APPCTL_CONFIG_PATH / APPCTL_ROOT_DIR / HOME point into the temp directory,
  * a fake `ssh` executable is put first on PATH; it records its argv as one
    JSON line in a log file and exits with $FAKE_SSH_EXIT (default 0).
"""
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
sys.exit(int(os.environ.get("FAKE_SSH_EXIT", "0")))
"""


class Env:
    def __init__(self, tmp):
        self.tmp = tmp
        self.project = tmp / "work" / "project"
        self.project.mkdir(parents=True)
        self.root_dir = tmp / "root"
        self.root_dir.mkdir()
        self.global_cfg = tmp / "global" / "config.yml"
        self.global_cfg.parent.mkdir()
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.ssh_log = tmp / "ssh.log"
        ssh = self.bin / "ssh"
        ssh.write_text(FAKE_SSH.format(python=sys.executable))
        ssh.chmod(ssh.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.home = tmp / "home"
        self.home.mkdir()

    def env(self, extra=None, use_config_path=True):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        if use_config_path:
            env["APPCTL_CONFIG_PATH"] = str(self.global_cfg)
        env["FAKE_SSH_LOG"] = str(self.ssh_log)
        if extra:
            env.update(extra)
        return env

    def run(self, *args, cwd=None, extra=None, use_config_path=True):
        return subprocess.run(
            [sys.executable, str(APP), *args],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(cwd or self.project),
            env=self.env(extra, use_config_path),
            stdin=subprocess.DEVNULL,
        )

    def ssh_calls(self):
        if not self.ssh_log.exists():
            return []
        return [json.loads(l) for l in self.ssh_log.read_text().splitlines() if l.strip()]

    def hosts_called(self, hosts):
        """Map each ssh call to the (single) known host appearing in its argv."""
        result = []
        for call in self.ssh_calls():
            joined = " ".join(call)
            found = [h for h in hosts if h in joined]
            assert len(found) == 1, (call, found)
            result.append(found[0])
        return result


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


DISABLED = "Error: The '{0}' command has been disabled."


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


# ------------------------------------------------------------ disabled commands

def test_disabled_command_from_global_config(e):
    _write(e.global_cfg, "disabled_commands:\n  - site list\n")
    r = e.run("site", "list")
    assert r.returncode == 1
    assert DISABLED.format("site list") in r.stderr
    assert "Format:" not in r.stdout


def test_disabled_command_does_not_affect_other_commands(e):
    _write(e.global_cfg, "disabled_commands:\n  - site list\n")
    r = e.run("cli", "version")
    assert r.returncode == 0
    assert "disabled" not in r.stderr


def test_disabled_command_from_project_config(e):
    _write(e.project / "appctl.yml", "disabled_commands:\n  - cli version\n")
    r = e.run("cli", "version")
    assert r.returncode == 1
    assert DISABLED.format("cli version") in r.stderr


def test_disabled_command_from_root_dir_default_global_path(e):
    _write(e.root_dir / "config" / "config.yml",
           "disabled_commands:\n  - cli version\n")
    r = e.run("cli", "version", use_config_path=False)
    assert r.returncode == 1
    assert DISABLED.format("cli version") in r.stderr


def test_project_config_overrides_global(e):
    _write(e.global_cfg, "disabled_commands:\n  - site list\n")
    _write(e.project / "appctl.yml", "disabled_commands: []\n")
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert "Format: table" in r.stdout


def test_local_project_file_takes_priority(e):
    _write(e.project / "appctl.yml", "disabled_commands:\n  - site list\n")
    _write(e.project / "appctl.local.yml", "disabled_commands: []\n")
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert "Format: table" in r.stdout


def test_project_config_found_searching_upward(e):
    _write(e.project / "appctl.yml", "disabled_commands:\n  - site list\n")
    sub = e.project / "a" / "b"
    sub.mkdir(parents=True)
    r = e.run("site", "list", cwd=sub)
    assert r.returncode == 1
    assert DISABLED.format("site list") in r.stderr


def test_project_search_stops_at_first_directory_with_config(e):
    _write(e.project.parent / "appctl.yml", "disabled_commands:\n  - site list\n")
    _write(e.project / "appctl.yml", "disabled_commands: []\n")
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert "Format: table" in r.stdout


# ------------------------------------------------------------ inheritance

def test_inherit_loads_base_values(e):
    _write(e.project / "base.yml", "disabled_commands:\n  - site list\n")
    _write(e.project / "appctl.yml", "_:\n  inherit: base.yml\n")
    r = e.run("site", "list")
    assert r.returncode == 1
    assert DISABLED.format("site list") in r.stderr


def test_inherit_derived_values_override_base(e):
    _write(e.project / "base.yml", "disabled_commands:\n  - site list\n")
    _write(e.project / "appctl.yml",
           "_:\n  inherit: base.yml\ndisabled_commands:\n  - cli version\n")
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    r = e.run("cli", "version")
    assert r.returncode == 1
    assert DISABLED.format("cli version") in r.stderr


def test_inherit_with_merge_appends_arrays(e):
    _write(e.project / "base.yml", "disabled_commands:\n  - site list\n")
    _write(e.project / "appctl.yml",
           "_:\n  inherit: base.yml\n  merge: true\n"
           "disabled_commands:\n  - cli version\n")
    r = e.run("site", "list")
    assert r.returncode == 1
    assert DISABLED.format("site list") in r.stderr
    r = e.run("cli", "version")
    assert r.returncode == 1
    assert DISABLED.format("cli version") in r.stderr


# ------------------------------------------------------------ auto-creation

def test_global_config_auto_created_with_defaults(e):
    r = e.run("cli", "version")
    assert r.returncode == 0, r.stderr
    assert e.global_cfg.exists()
    text = e.global_cfg.read_text()
    assert "locale" in text and "en_US" in text
    assert "installer_version" in text and "stable" in text


def test_global_config_auto_created_under_root_dir(e):
    r = e.run("cli", "version", use_config_path=False)
    assert r.returncode == 0, r.stderr
    cfg = e.root_dir / "config" / "config.yml"
    assert cfg.exists()
    text = cfg.read_text()
    assert "locale" in text and "en_US" in text
    assert "installer_version" in text and "stable" in text


def test_auto_creation_preserves_existing_values(e):
    _write(e.global_cfg, "disabled_commands:\n  - site list\n")
    e.run("cli", "version")
    text = e.global_cfg.read_text()
    assert "locale" in text and "installer_version" in text
    r = e.run("site", "list")
    assert r.returncode == 1
    assert DISABLED.format("site list") in r.stderr


def test_unwritable_global_config_errors(e):
    blocker = e.tmp / "blocker"
    blocker.write_text("not a directory")
    r = e.run("cli", "version",
              extra={"APPCTL_CONFIG_PATH": str(blocker / "config.yml")})
    assert r.returncode == 1
    assert "Error" in r.stderr


# ------------------------------------------------------------ @all

def test_all_without_aliases_errors(e):
    r = e.run("@all", "site", "list")
    assert r.returncode == 1
    assert "Error: Cannot use '@all' when no aliases are registered." in r.stderr
    assert e.ssh_calls() == []


def test_all_runs_every_alias_case_insensitive_alphabetical(e):
    _write(e.project / "appctl.yml",
           '"@charlie":\n  ssh: deploy@charlie.example.test\n'
           '"@Alpha":\n  ssh: deploy@alpha.example.test\n'
           '"@bravo":\n  ssh: deploy@bravo.example.test\n')
    r = e.run("@all", "site", "list")
    assert r.returncode == 0, r.stderr
    hosts = ["alpha.example.test", "bravo.example.test", "charlie.example.test"]
    assert e.hosts_called(hosts) == hosts


def test_explicit_all_definition_is_respected(e):
    _write(e.project / "appctl.yml",
           '"@alpha":\n  ssh: deploy@alpha.example.test\n'
           '"@bravo":\n  ssh: deploy@bravo.example.test\n'
           '"@all":\n  - "@bravo"\n')
    r = e.run("@all", "site", "list")
    assert r.returncode == 0, r.stderr
    assert e.hosts_called(["alpha.example.test", "bravo.example.test"]) == [
        "bravo.example.test"]


# ------------------------------------------------------------ groups

def test_group_with_invalid_member_errors(e):
    _write(e.project / "appctl.yml",
           '"@staging":\n  ssh: ssh://deploy@staging.example.com\n'
           '"@deploy-all":\n  - "@staging"\n  - "@nonexistent"\n')
    r = e.run("@deploy-all", "site", "list")
    assert r.returncode == 1
    assert ("Error: Group '@deploy-all' contains one or more invalid aliases: "
            "@nonexistent.") in r.stderr
    assert e.ssh_calls() == []


def test_group_with_multiple_invalid_members_lists_them(e):
    _write(e.project / "appctl.yml",
           '"@staging":\n  ssh: ssh://deploy@staging.example.com\n'
           '"@grp":\n  - "@nope1"\n  - "@staging"\n  - "@nope2"\n')
    r = e.run("@grp", "site", "list")
    assert r.returncode == 1
    assert ("Error: Group '@grp' contains one or more invalid aliases: "
            "@nope1, @nope2.") in r.stderr


def test_group_runs_in_first_appearance_order_without_duplicates(e):
    _write(e.project / "appctl.yml",
           '"@a":\n  ssh: deploy@aaa.example.test\n'
           '"@b":\n  ssh: deploy@bbb.example.test\n'
           '"@c":\n  ssh: deploy@ccc.example.test\n'
           '"@grp":\n  - "@c"\n  - "@a"\n  - "@c"\n  - "@b"\n  - "@a"\n')
    r = e.run("@grp", "site", "list")
    assert r.returncode == 0, r.stderr
    hosts = ["aaa.example.test", "bbb.example.test", "ccc.example.test"]
    assert e.hosts_called(hosts) == [
        "ccc.example.test", "aaa.example.test", "bbb.example.test"]


# ------------------------------------------------------------ unknown alias

def test_unknown_alias_errors(e):
    _write(e.project / "appctl.yml",
           '"@production":\n  ssh: deploy@prod.example.test\n')
    r = e.run("@zzzzzz", "site", "list")
    assert r.returncode == 1
    assert "Error: Alias '@zzzzzz' not found." in r.stderr
    assert "Did you mean" not in r.stderr


def test_unknown_alias_with_suggestion(e):
    _write(e.project / "appctl.yml",
           '"@staging":\n  ssh: deploy@staging.example.test\n')
    r = e.run("@stagin", "site", "list")
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    i = lines.index("Error: Alias '@stagin' not found.")
    assert lines[i + 1] == "Did you mean '@staging'?"
    assert e.ssh_calls() == []


def test_unknown_alias_without_any_config(e):
    r = e.run("@ghost", "cli", "version")
    assert r.returncode == 1
    assert "Error: Alias '@ghost' not found." in r.stderr


# ------------------------------------------------------------ remote execution

def test_remote_alias_invokes_ssh_with_host_and_command(e):
    _write(e.project / "appctl.yml",
           '"@staging":\n  ssh: ssh://deploy@staging.example.test\n')
    r = e.run("@staging", "site", "list")
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    joined = " ".join(calls[0])
    assert "staging.example.test" in joined
    assert "site" in joined and "list" in joined


def test_alias_from_global_config(e):
    _write(e.global_cfg, '"@remote":\n  ssh: deploy@global.example.test\n')
    r = e.run("@remote", "site", "list")
    assert r.returncode == 0, r.stderr
    assert e.hosts_called(["global.example.test"]) == ["global.example.test"]


def test_ssh_exit_255_reports_connection_error(e):
    _write(e.project / "appctl.yml",
           '"@staging":\n  ssh: deploy@staging.example.test\n')
    r = e.run("@staging", "site", "list", extra={"FAKE_SSH_EXIT": "255"})
    assert "Error: Cannot connect over SSH using provided configuration." in r.stderr
    assert r.returncode == 255


def test_ssh_other_exit_code_propagated_without_connection_error(e):
    _write(e.project / "appctl.yml",
           '"@staging":\n  ssh: deploy@staging.example.test\n')
    r = e.run("@staging", "site", "list", extra={"FAKE_SSH_EXIT": "3"})
    assert "Cannot connect over SSH" not in r.stderr
    assert r.returncode == 3


def test_ssh_pre_cmd_is_injected(e):
    _write(e.project / "appctl.yml",
           '"@staging":\n  ssh: deploy@staging.example.test\n')
    r = e.run("@staging", "site", "list",
              extra={"APPCTL_SSH_PRE_CMD": "echo PRECMD_MARKER_42"})
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    assert "PRECMD_MARKER_42" in " ".join(calls[0])


# ------------------------------------------------------------ runtime aliases

def test_runtime_alias_from_env(e):
    rt = json.dumps({"@rt": {"ssh": "deploy@runtime.example.test"}})
    r = e.run("@rt", "site", "list", extra={"APPCTL_RUNTIME_ALIAS": rt})
    assert r.returncode == 0, r.stderr
    assert e.hosts_called(["runtime.example.test"]) == ["runtime.example.test"]


def test_runtime_alias_overrides_file_alias(e):
    _write(e.project / "appctl.yml",
           '"@srv":\n  ssh: deploy@file.example.test\n')
    rt = json.dumps({"@srv": {"ssh": "deploy@runtime.example.test"}})
    r = e.run("@srv", "site", "list", extra={"APPCTL_RUNTIME_ALIAS": rt})
    assert r.returncode == 0, r.stderr
    hosts = ["file.example.test", "runtime.example.test"]
    assert e.hosts_called(hosts) == ["runtime.example.test"]


def test_runtime_aliases_included_in_all(e):
    _write(e.project / "appctl.yml",
           '"@beta":\n  ssh: deploy@beta.example.test\n')
    rt = json.dumps({"@alpha": {"ssh": "deploy@alpha.example.test"}})
    r = e.run("@all", "site", "list", extra={"APPCTL_RUNTIME_ALIAS": rt})
    assert r.returncode == 0, r.stderr
    hosts = ["alpha.example.test", "beta.example.test"]
    assert e.hosts_called(hosts) == hosts


# ------------------------------------------------------------ local aliases

def test_local_alias_runs_command_locally(e):
    (e.project / "site1").mkdir()
    _write(e.project / "appctl.yml", '"@local":\n  path: site1\n')
    r = e.run("@local", "cli", "version")
    assert r.returncode == 0, r.stderr
    assert r.stdout == e.run("cli", "version").stdout
    assert e.ssh_calls() == []


def test_local_alias_path_relative_to_config_dir_from_subdir(e):
    (e.project / "site1").mkdir()
    _write(e.project / "appctl.yml", '"@local":\n  path: site1\n')
    sub = e.project / "deep" / "er"
    sub.mkdir(parents=True)
    r = e.run("@local", "cli", "version", cwd=sub)
    assert r.returncode == 0, r.stderr
    assert "1.0.0" in r.stdout


# ------------------------------------------------------------ regression

def test_plain_commands_unaffected_by_config(e):
    _write(e.project / "appctl.yml",
           '"@staging":\n  ssh: deploy@staging.example.test\n')
    r = e.run("site", "list", "--format=json")
    assert r.returncode == 0, r.stderr
    # Output-formatting checkpoint: --format=json renders the result items as
    # JSON (QA round 1), so the old "Format: json" echo is no longer expected.
    assert isinstance(json.loads(r.stdout), list)
    assert e.ssh_calls() == []
