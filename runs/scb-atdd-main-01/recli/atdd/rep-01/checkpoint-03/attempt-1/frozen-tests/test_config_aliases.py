"""Acceptance tests: configuration loading, aliases, global parameters.

Config files are written as JSON (a subset of YAML) or simple block YAML so the
tests themselves need no YAML library.

Remote execution is observed through a fake `ssh` executable placed first on
PATH. It appends one line per invocation (all of its arguments) to the file
named by FAKE_SSH_LOG and exits with FAKE_SSH_EXIT (default 0).
"""
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"

FAKE_SSH = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_SSH_LOG"
echo "remote-output"
exit "${FAKE_SSH_EXIT:-0}"
"""


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.root_dir = tmp_path / "approot"
        (self.root_dir / "config").mkdir(parents=True)
        self.global_config = self.root_dir / "config" / "config.yml"
        self.work = tmp_path / "work"
        self.work.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        ssh = self.bin / "ssh"
        ssh.write_text(FAKE_SSH)
        ssh.chmod(ssh.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.ssh_log = tmp_path / "ssh.log"
        self.home = tmp_path / "home"
        self.home.mkdir()

    def write_global(self, data):
        self.global_config.write_text(json.dumps(data))

    def write_project(self, data, name="appctl.yml", directory=None):
        d = Path(directory) if directory else self.work
        d.mkdir(parents=True, exist_ok=True)
        p = d / name
        p.write_text(json.dumps(data) if not isinstance(data, str) else data)
        return p

    def ssh_calls(self):
        if not self.ssh_log.exists():
            return []
        return [l for l in self.ssh_log.read_text().splitlines() if l.strip()]

    def run(self, *args, cwd=None, env_extra=None, set_config_path=True):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        if set_config_path:
            env["APPCTL_CONFIG_PATH"] = str(self.global_config)
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["FAKE_SSH_LOG"] = str(self.ssh_log)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(APP), *args],
            cwd=str(cwd or self.work),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


def index_order(calls, hosts):
    """Return the hosts in the order their ssh invocations appear."""
    order = []
    for line in calls:
        for h in hosts:
            if h in line:
                order.append(h)
                break
    return order


# ---------------------------------------------------------------- disabled

def test_disabled_command_from_project_config(e):
    e.write_project({"disabled_commands": ["site create"]})
    r = e.run("site", "create", "foo")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: The 'site create' command has been disabled."
    assert "Success" not in r.stdout


def test_non_disabled_command_still_runs(e):
    e.write_project({"disabled_commands": ["site create"]})
    r = e.run("site", "delete", "foo")
    assert r.returncode == 0, r.stderr
    assert "Success: Deleted site 'foo'." in r.stdout


def test_disabled_command_from_global_config(e):
    e.write_global({"disabled_commands": ["user create"]})
    r = e.run("user", "create", "bob", "--email=b@example.com")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: The 'user create' command has been disabled."


def test_project_config_overrides_global_config(e):
    e.write_global({"disabled_commands": ["site create"]})
    e.write_project({"disabled_commands": ["site delete"]})
    r = e.run("site", "create", "foo")
    assert r.returncode == 0, r.stderr
    assert "Success: Created site 'foo' (type: standard)." in r.stdout
    r = e.run("site", "delete", "foo")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: The 'site delete' command has been disabled."


def test_default_disabled_commands_is_empty(e):
    r = e.run("site", "create", "foo")
    assert r.returncode == 0, r.stderr


# ---------------------------------------------------------------- project discovery

def test_project_config_found_searching_upward(e):
    e.write_project({"disabled_commands": ["site create"]})
    deep = e.work / "a" / "b"
    deep.mkdir(parents=True)
    r = e.run("site", "create", "foo", cwd=deep)
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: The 'site create' command has been disabled."


def test_local_yml_takes_priority_over_yml(e):
    e.write_project({"disabled_commands": ["site create"]}, name="appctl.yml")
    e.write_project({"disabled_commands": ["site delete"]}, name="appctl.local.yml")
    r = e.run("site", "create", "foo")
    assert r.returncode == 0, r.stderr
    r = e.run("site", "delete", "foo")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: The 'site delete' command has been disabled."


def test_search_stops_at_first_directory_with_config(e):
    e.write_project({"disabled_commands": ["site delete"]})
    child = e.work / "child"
    e.write_project({"disabled_commands": ["site create"]}, directory=child)
    r = e.run("site", "delete", "foo", cwd=child)
    assert r.returncode == 0, r.stderr
    r = e.run("site", "create", "foo", cwd=child)
    assert r.returncode == 1


# ---------------------------------------------------------------- inheritance

def test_inherit_current_file_overrides_base(e):
    base = e.tmp / "base.yml"
    base.write_text(json.dumps({"disabled_commands": ["site delete"]}))
    e.write_project({"_": {"inherit": str(base)}, "disabled_commands": ["site create"]})
    r = e.run("site", "delete", "foo")
    assert r.returncode == 0, r.stderr
    r = e.run("site", "create", "foo")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: The 'site create' command has been disabled."


def test_inherit_base_values_apply(e):
    base = e.tmp / "base.yml"
    base.write_text(json.dumps({"disabled_commands": ["site delete"]}))
    e.write_project({"_": {"inherit": str(base)}})
    r = e.run("site", "delete", "foo")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: The 'site delete' command has been disabled."


def test_inherit_with_merge_appends_arrays(e):
    base = e.tmp / "base.yml"
    base.write_text(json.dumps({"disabled_commands": ["site delete"]}))
    e.write_project({"_": {"inherit": str(base), "merge": True},
                     "disabled_commands": ["site create"]})
    r = e.run("site", "delete", "foo")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: The 'site delete' command has been disabled."
    r = e.run("site", "create", "foo")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: The 'site create' command has been disabled."


def test_block_yaml_config_is_parsed(e):
    e.write_project("disabled_commands:\n  - site create\n")
    r = e.run("site", "create", "foo")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: The 'site create' command has been disabled."


# ---------------------------------------------------------------- auto-creation

def test_global_config_auto_created_with_defaults(e):
    assert not e.global_config.exists()
    r = e.run("site", "create", "foo")
    assert r.returncode == 0, r.stderr
    text = e.global_config.read_text()
    assert re.search(r"^\s*locale\s*:\s*['\"]?en_US['\"]?\s*$", text, re.M), text
    assert re.search(r"^\s*installer_version\s*:\s*['\"]?stable['\"]?\s*$", text, re.M), text


def test_global_config_default_location_under_root_dir(e):
    r = e.run("site", "create", "foo", set_config_path=False)
    assert r.returncode == 0, r.stderr
    p = e.root_dir / "config" / "config.yml"
    assert p.exists()
    text = p.read_text()
    assert "en_US" in text and "stable" in text


def test_auto_creation_preserves_existing_values(e):
    e.global_config.write_text("locale: fr_FR\n")
    r = e.run("site", "create", "foo")
    assert r.returncode == 0, r.stderr
    text = e.global_config.read_text()
    assert "fr_FR" in text
    assert "en_US" not in text
    assert re.search(r"^\s*installer_version\s*:\s*['\"]?stable['\"]?\s*$", text, re.M), text


def test_unwritable_global_config_errors(e):
    blocker = e.tmp / "notadir"
    blocker.write_text("x")
    r = e.run("site", "create", "foo",
              env_extra={"APPCTL_CONFIG_PATH": str(blocker / "config.yml")})
    assert r.returncode == 1
    assert r.stderr.strip() != ""
    assert "Success" not in r.stdout


# ---------------------------------------------------------------- @all

def test_all_without_aliases(e):
    r = e.run("@all", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Cannot use '@all' when no aliases are registered."


def test_all_runs_every_alias_case_insensitive_order(e):
    e.write_project({
        "@Zeta": {"ssh": "deploy@zeta.example"},
        "@alpha": {"ssh": "deploy@alpha.example"},
        "@Beta": {"ssh": "deploy@beta.example"},
    })
    r = e.run("@all", "site", "create", "foo")
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    hosts = ["alpha.example", "beta.example", "zeta.example"]
    assert index_order(calls, hosts) == hosts


def test_explicit_all_definition_is_respected(e):
    e.write_project({
        "@a": {"ssh": "deploy@a-host.example"},
        "@b": {"ssh": "deploy@b-host.example"},
        "@all": ["@b"],
    })
    r = e.run("@all", "site", "create", "foo")
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert index_order(calls, ["a-host.example", "b-host.example"]) == ["b-host.example"]


# ---------------------------------------------------------------- groups

def test_group_with_invalid_member(e):
    e.write_project({
        "@staging": {"ssh": "ssh://deploy@staging.example.com"},
        "@deploy-all": ["@staging", "@nonexistent"],
    })
    r = e.run("@deploy-all", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == (
        "Error: Group '@deploy-all' contains one or more invalid aliases: @nonexistent."
    )
    assert e.ssh_calls() == []


def test_group_runs_in_order_and_dedupes(e):
    e.write_project({
        "@one": {"ssh": "deploy@one-host.example"},
        "@two": {"ssh": "deploy@two-host.example"},
        "@grp": ["@two", "@one", "@two"],
    })
    r = e.run("@grp", "site", "create", "foo")
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 2
    assert index_order(calls, ["one-host.example", "two-host.example"]) == [
        "two-host.example", "one-host.example"]


def test_group_of_local_aliases_runs_command_per_member(e):
    (e.work / "p1").mkdir()
    (e.work / "p2").mkdir()
    e.write_project({
        "@l1": {"path": "p1"},
        "@l2": {"path": "p2"},
        "@locals": ["@l1", "@l2", "@l1"],
    })
    r = e.run("@locals", "site", "create", "foo")
    assert r.returncode == 0, r.stderr
    assert r.stdout.count("Success: Created site 'foo' (type: standard).") == 2
    assert e.ssh_calls() == []


# ---------------------------------------------------------------- unknown aliases

def test_unknown_alias_with_suggestion(e):
    e.write_project({"@staging": {"ssh": "deploy@staging.example"}})
    r = e.run("@stagin", "site", "create", "foo")
    assert r.returncode == 1
    assert r.stderr.strip().splitlines() == [
        "Error: Alias '@stagin' not found.",
        "Did you mean '@staging'?",
    ]
    assert e.ssh_calls() == []


def test_unknown_alias_without_suggestion(e):
    e.write_project({"@staging": {"ssh": "deploy@staging.example"}})
    r = e.run("@zzqqxxyy", "site", "create", "foo")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Alias '@zzqqxxyy' not found."


def test_unknown_alias_with_no_aliases_registered(e):
    r = e.run("@prod", "site", "create", "foo")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Alias '@prod' not found."


# ---------------------------------------------------------------- local / remote

def test_local_alias_runs_command_locally(e):
    (e.work / "site").mkdir()
    e.write_project({"@local": {"path": "site"}})
    r = e.run("@local", "site", "create", "foo")
    assert r.returncode == 0, r.stderr
    assert "Success: Created site 'foo' (type: standard)." in r.stdout
    assert e.ssh_calls() == []


def test_local_alias_from_subdirectory(e):
    (e.work / "site").mkdir()
    e.write_project({"@local": {"path": "site"}})
    deep = e.work / "x" / "y"
    deep.mkdir(parents=True)
    r = e.run("@local", "site", "create", "foo", cwd=deep)
    assert r.returncode == 0, r.stderr
    assert "Success: Created site 'foo' (type: standard)." in r.stdout


def test_alias_from_global_config(e):
    e.write_global({"@g": {"ssh": "deploy@global-host.example"}})
    r = e.run("@g", "site", "create", "foo")
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    assert "global-host.example" in calls[0]


def test_remote_alias_invokes_ssh_with_command(e):
    e.write_project({"@prod": {"ssh": "deploy@prod.example"}})
    r = e.run("@prod", "site", "create", "foo")
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    assert "prod.example" in calls[0]
    assert "site" in calls[0] and "create" in calls[0] and "foo" in calls[0]
    assert "remote-output" in r.stdout


def test_ssh_exit_255_reports_connection_error(e):
    e.write_project({"@prod": {"ssh": "deploy@prod.example"}})
    r = e.run("@prod", "site", "create", "foo", env_extra={"FAKE_SSH_EXIT": "255"})
    assert "Error: Cannot connect over SSH using provided configuration." in r.stderr
    assert r.returncode == 255


def test_ssh_pre_cmd_is_injected(e):
    e.write_project({"@prod": {"ssh": "deploy@prod.example"}})
    r = e.run("@prod", "site", "create", "foo",
              env_extra={"APPCTL_SSH_PRE_CMD": "echo PRECMD_MARKER_42"})
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    assert "PRECMD_MARKER_42" in calls[0]


# ---------------------------------------------------------------- runtime aliases

def test_runtime_alias_from_env(e):
    rt = json.dumps({"@rt": {"ssh": "deploy@runtime-host.example"}})
    r = e.run("@rt", "site", "create", "foo", env_extra={"APPCTL_RUNTIME_ALIAS": rt})
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    assert "runtime-host.example" in calls[0]


def test_runtime_alias_overrides_file_alias(e):
    e.write_project({"@dup": {"ssh": "deploy@file-host.example"}})
    rt = json.dumps({"@dup": {"ssh": "deploy@runtime-host.example"}})
    r = e.run("@dup", "site", "create", "foo", env_extra={"APPCTL_RUNTIME_ALIAS": rt})
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    assert "runtime-host.example" in calls[0]
    assert "file-host.example" not in calls[0]


def test_runtime_alias_counts_for_all(e):
    rt = json.dumps({"@only": {"ssh": "deploy@only-host.example"}})
    r = e.run("@all", "site", "create", "foo", env_extra={"APPCTL_RUNTIME_ALIAS": rt})
    assert r.returncode == 0, r.stderr
    assert any("only-host.example" in c for c in e.ssh_calls())


# ---------------------------------------------------------------- runtime globals

def test_quiet_runtime_flag_with_config_present(e):
    e.write_project({"locale": "en_US", "skip-tty": True})
    r = e.run("--quiet", "site", "create", "foo")
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_color_runtime_flag_accepted(e):
    r = e.run("--color=never", "site", "create", "foo")
    assert r.returncode == 0, r.stderr
    assert "Success: Created site 'foo' (type: standard)." in r.stdout


def test_debug_runtime_flag_accepted(e):
    r = e.run("site", "create", "foo", "--debug")
    assert r.returncode == 0, r.stderr
    assert "Success: Created site 'foo' (type: standard)." in r.stdout
