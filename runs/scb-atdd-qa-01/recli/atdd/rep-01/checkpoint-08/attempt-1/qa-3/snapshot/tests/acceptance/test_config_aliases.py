"""Acceptance tests: configuration loading, aliases and global parameters."""

import json
import os
import re
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import mark_setup_done  # noqa: E402

LIST_OUT = "No sites found (format: table)."


class Env:
    """Isolated environment: own global config, own cwd, optional fake ssh."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.root_dir = tmp_path / "appctl-root"
        self.root_dir.mkdir()
        self.global_cfg = tmp_path / "global" / "config.yml"
        self.global_cfg.parent.mkdir()
        self.cwd = tmp_path / "project"
        self.cwd.mkdir()
        self.extra = {}
        self.ssh_log = None

    def write(self, path, text):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text).lstrip("\n"))
        return path

    def project(self, text, name="appctl.yml", directory=None):
        return self.write((directory or self.cwd) / name, text)

    def global_config(self, text):
        return self.write(self.global_cfg, text)

    def fake_ssh(self, exit_code=0):
        bindir = self.tmp / "fakebin"
        bindir.mkdir(exist_ok=True)
        self.ssh_log = self.tmp / "ssh.log"
        script = bindir / "ssh"
        script.write_text(
            "#!" + sys.executable + "\n"
            "import sys\n"
            f"with open({str(self.ssh_log)!r}, 'a') as f:\n"
            "    f.write(' '.join(sys.argv[1:]) + '\\n')\n"
            f"sys.exit({exit_code})\n"
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.extra["PATH"] = str(bindir) + os.pathsep + os.environ.get("PATH", "")

    def ssh_calls(self):
        if self.ssh_log is None or not self.ssh_log.exists():
            return []
        return self.ssh_log.read_text().splitlines()

    def run(self, *args, cwd=None, env_extra=None, use_config_path=True, timeout=30):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        mark_setup_done(self.root_dir)
        if use_config_path:
            env["APPCTL_CONFIG_PATH"] = str(self.global_cfg)
        env.update(self.extra)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(APP), *args],
            cwd=str(cwd or self.cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            stdin=subprocess.DEVNULL,
        )


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


def disabled_msg(cmd):
    return f"Error: The '{cmd}' command has been disabled."


# ---------------------------------------------------------------------------
# Baseline: commands still work in an isolated environment
# ---------------------------------------------------------------------------

def test_command_runs_without_any_config(e):
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == LIST_OUT


# ---------------------------------------------------------------------------
# Disabled commands and config sources / precedence
# ---------------------------------------------------------------------------

def test_disabled_command_from_project_config(e):
    e.project("""
        disabled_commands:
          - site list
    """)
    r = e.run("site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == disabled_msg("site list")
    assert LIST_OUT not in r.stdout


def test_disabled_command_does_not_affect_other_commands(e):
    e.project("""
        disabled_commands:
          - site list
    """)
    # QA round 1: site delete is destructive and prompts; blank STDIN cancels, so pass --yes.
    r = e.run("site", "delete", "foo", "--yes")
    assert r.returncode == 0, r.stderr
    assert "Deleted site 'foo'" in r.stdout


def test_disabled_command_from_global_config_path(e):
    e.global_config("""
        disabled_commands:
          - site list
    """)
    r = e.run("site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == disabled_msg("site list")


def test_global_config_falls_back_to_root_dir(e):
    e.write(e.root_dir / "config" / "config.yml", """
        disabled_commands:
          - site list
    """)
    r = e.run("site", "list", use_config_path=False)
    assert r.returncode == 1
    assert r.stderr.strip() == disabled_msg("site list")


def test_project_config_found_by_searching_upward(e):
    e.project("""
        disabled_commands:
          - site list
    """)
    sub = e.cwd / "a" / "b"
    sub.mkdir(parents=True)
    r = e.run("site", "list", cwd=sub)
    assert r.returncode == 1
    assert r.stderr.strip() == disabled_msg("site list")


def test_upward_search_stops_at_first_directory_with_config(e):
    e.project("""
        disabled_commands:
          - site list
    """)
    sub = e.cwd / "child"
    e.project("""
        disabled_commands: []
    """, directory=sub)
    r = e.run("site", "list", cwd=sub)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == LIST_OUT


def test_local_yml_takes_priority_over_yml(e):
    e.project("""
        disabled_commands:
          - site list
    """)
    e.project("""
        disabled_commands: []
    """, name="appctl.local.yml")
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == LIST_OUT


def test_local_yml_alone_is_used(e):
    e.project("""
        disabled_commands:
          - site list
    """, name="appctl.local.yml")
    r = e.run("site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == disabled_msg("site list")


def test_project_config_overrides_global_config(e):
    e.global_config("""
        disabled_commands:
          - site list
    """)
    e.project("""
        disabled_commands: []
    """)
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == LIST_OUT


def test_project_array_replaces_global_array_by_default(e):
    e.global_config("""
        disabled_commands:
          - site list
    """)
    e.project("""
        disabled_commands:
          - site create
    """)
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    r = e.run("site", "create", "x", "--type=blog")
    assert r.returncode == 1
    assert r.stderr.strip() == disabled_msg("site create")


# ---------------------------------------------------------------------------
# YAML inheritance
# ---------------------------------------------------------------------------

def test_inherit_loads_base_file(e):
    e.write(e.tmp / "base.yml", """
        disabled_commands:
          - site list
    """)
    e.project(f"""
        _:
          inherit: {e.tmp / 'base.yml'}
    """)
    r = e.run("site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == disabled_msg("site list")


def test_inherit_current_file_overrides_base(e):
    e.write(e.tmp / "base.yml", """
        disabled_commands:
          - site list
    """)
    e.project(f"""
        _:
          inherit: {e.tmp / 'base.yml'}
        disabled_commands:
          - site create
    """)
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == LIST_OUT
    r = e.run("site", "create", "x", "--type=blog")
    assert r.returncode == 1
    assert r.stderr.strip() == disabled_msg("site create")


def test_merge_true_appends_arrays(e):
    e.write(e.tmp / "base.yml", """
        disabled_commands:
          - site list
    """)
    e.project(f"""
        _:
          inherit: {e.tmp / 'base.yml'}
          merge: true
        disabled_commands:
          - site create
    """)
    r = e.run("site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == disabled_msg("site list")
    r = e.run("site", "create", "x", "--type=blog")
    assert r.returncode == 1
    assert r.stderr.strip() == disabled_msg("site create")


# ---------------------------------------------------------------------------
# Auto-creation of global config defaults
# ---------------------------------------------------------------------------

def _assert_defaults_written(path):
    assert path.exists()
    text = path.read_text()
    assert re.search(r"^['\"]?locale['\"]?\s*:\s*['\"]?en_US['\"]?\s*$", text, re.M), text
    assert re.search(r"^['\"]?installer_version['\"]?\s*:\s*['\"]?stable['\"]?\s*$", text, re.M), text


def test_auto_creates_missing_global_config(e):
    assert not e.global_cfg.exists()
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    _assert_defaults_written(e.global_cfg)


def test_auto_creates_defaults_in_existing_global_config_preserving_values(e):
    e.global_config("""
        disabled_commands:
          - site delete
    """)
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    _assert_defaults_written(e.global_cfg)
    assert "site delete" in e.global_cfg.read_text()
    r = e.run("site", "delete", "x")
    assert r.returncode == 1
    assert r.stderr.strip() == disabled_msg("site delete")


def test_auto_creation_does_not_override_existing_locale(e):
    e.global_config("""
        locale: fr_FR
        installer_version: stable
    """)
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    text = e.global_cfg.read_text()
    assert "fr_FR" in text
    assert "en_US" not in text


def test_auto_creation_with_root_dir_fallback(e):
    r = e.run("site", "list", use_config_path=False)
    assert r.returncode == 0, r.stderr
    _assert_defaults_written(e.root_dir / "config" / "config.yml")


def test_unwritable_global_config_is_an_error(e):
    blocker = e.tmp / "blocker"
    blocker.write_text("not a directory\n")
    r = e.run("site", "list", env_extra={"APPCTL_CONFIG_PATH": str(blocker / "config.yml")})
    assert r.returncode == 1
    assert r.stderr.strip().startswith("Error:")


# ---------------------------------------------------------------------------
# Alias errors
# ---------------------------------------------------------------------------

def test_all_with_no_aliases(e):
    r = e.run("@all", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Cannot use '@all' when no aliases are registered."
    assert r.stdout == ""


def test_group_with_invalid_member(e):
    e.project("""
        "@staging":
          ssh: ssh://deploy@staging.example.com
        "@deploy-all":
          - "@staging"
          - "@nonexistent"
    """)
    r = e.run("@deploy-all", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == (
        "Error: Group '@deploy-all' contains one or more invalid aliases: @nonexistent."
    )


def test_group_with_several_invalid_members_lists_them(e):
    e.project("""
        "@staging":
          ssh: ssh://deploy@staging.example.com
        "@grp":
          - "@nope1"
          - "@staging"
          - "@nope2"
    """)
    r = e.run("@grp", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == (
        "Error: Group '@grp' contains one or more invalid aliases: @nope1, @nope2."
    )


def test_unknown_alias_without_suggestion(e):
    e.project("""
        "@staging":
          ssh: ssh://deploy@staging.example.com
    """)
    r = e.run("@zzzzqqq", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Alias '@zzzzqqq' not found."


def test_unknown_alias_with_no_aliases_at_all(e):
    r = e.run("@prod", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Alias '@prod' not found."


def test_unknown_alias_with_suggestion(e):
    e.project("""
        "@staging":
          ssh: ssh://deploy@staging.example.com
    """)
    r = e.run("@stagign", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip().splitlines() == [
        "Error: Alias '@stagign' not found.",
        "Did you mean '@staging'?",
    ]


def test_alias_defined_in_global_config(e):
    e.global_config("""
        "@staging":
          ssh: ssh://deploy@staging.example.com
    """)
    r = e.run("@stagin", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip().splitlines() == [
        "Error: Alias '@stagin' not found.",
        "Did you mean '@staging'?",
    ]


# ---------------------------------------------------------------------------
# Local aliases
# ---------------------------------------------------------------------------

def test_local_alias_runs_command(e):
    (e.cwd / "web").mkdir()
    e.project("""
        "@local":
          path: web
    """)
    r = e.run("@local", "site", "list")
    assert r.returncode == 0, r.stderr
    assert LIST_OUT in r.stdout


def test_local_alias_from_subdirectory(e):
    (e.cwd / "web").mkdir()
    e.project("""
        "@local":
          path: web
    """)
    sub = e.cwd / "deep" / "er"
    sub.mkdir(parents=True)
    r = e.run("@local", "site", "list", cwd=sub)
    assert r.returncode == 0, r.stderr
    assert LIST_OUT in r.stdout


def test_all_runs_for_each_local_alias(e):
    for d in ("one", "two", "three"):
        (e.cwd / d).mkdir()
    e.project("""
        "@one":
          path: one
        "@two":
          path: two
        "@three":
          path: three
    """)
    r = e.run("@all", "site", "list")
    assert r.returncode == 0, r.stderr
    assert r.stdout.count(LIST_OUT) == 3


def test_group_of_local_aliases_dedupes(e):
    for d in ("one", "two"):
        (e.cwd / d).mkdir()
    e.project("""
        "@one":
          path: one
        "@two":
          path: two
        "@grp":
          - "@one"
          - "@two"
          - "@one"
    """)
    r = e.run("@grp", "site", "list")
    assert r.returncode == 0, r.stderr
    assert r.stdout.count(LIST_OUT) == 2


def test_disabled_command_through_alias(e):
    (e.cwd / "web").mkdir()
    e.project("""
        disabled_commands:
          - site list
        "@local":
          path: web
    """)
    r = e.run("@local", "site", "list")
    assert r.returncode == 1
    assert disabled_msg("site list") in r.stderr


def test_runtime_alias_registered_from_env(e):
    (e.cwd / "web").mkdir()
    rt = json.dumps({"@rt": {"path": str(e.cwd / "web")}})
    r = e.run("@rt", "site", "list", env_extra={"APPCTL_RUNTIME_ALIAS": rt})
    assert r.returncode == 0, r.stderr
    assert LIST_OUT in r.stdout


def test_all_uses_runtime_aliases(e):
    (e.cwd / "web").mkdir()
    rt = json.dumps({"@rt": {"path": str(e.cwd / "web")}})
    r = e.run("@all", "site", "list", env_extra={"APPCTL_RUNTIME_ALIAS": rt})
    assert r.returncode == 0, r.stderr
    assert r.stdout.count(LIST_OUT) == 1


# ---------------------------------------------------------------------------
# Remote execution (fake ssh transport on PATH)
# ---------------------------------------------------------------------------

def test_ssh_exit_255_reports_connection_error(e):
    e.fake_ssh(exit_code=255)
    e.project("""
        "@staging":
          ssh: deploy@staging.example.com
    """)
    r = e.run("@staging", "site", "list")
    assert "Error: Cannot connect over SSH using provided configuration." in r.stderr
    assert r.returncode == 255
    calls = e.ssh_calls()
    assert len(calls) == 1
    assert "staging.example.com" in calls[0]


def test_remote_alias_invokes_ssh_with_host_and_command(e):
    e.fake_ssh(exit_code=0)
    e.project("""
        "@staging":
          ssh: deploy@staging.example.com
    """)
    r = e.run("@staging", "site", "list")
    assert r.returncode == 0, r.stderr
    assert "Cannot connect over SSH" not in r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    assert "staging.example.com" in calls[0]
    assert "site list" in calls[0]


def test_remote_nonzero_exit_code_propagated(e):
    e.fake_ssh(exit_code=3)
    e.project("""
        "@staging":
          ssh: deploy@staging.example.com
    """)
    r = e.run("@staging", "site", "list")
    assert r.returncode == 3
    assert "Cannot connect over SSH" not in r.stderr


def test_ssh_pre_cmd_is_injected(e):
    e.fake_ssh(exit_code=0)
    e.project("""
        "@staging":
          ssh: deploy@staging.example.com
    """)
    r = e.run("@staging", "site", "list",
              env_extra={"APPCTL_SSH_PRE_CMD": "echo zzpremarker"})
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    line = calls[0]
    assert "zzpremarker" in line
    assert line.index("zzpremarker") < line.index("site list")


def test_all_runs_remote_aliases_in_case_insensitive_order(e):
    e.fake_ssh(exit_code=0)
    e.project("""
        "@charlie":
          ssh: deploy@host-charlie.example.com
        "@Bravo":
          ssh: deploy@host-bravo.example.com
        "@alpha":
          ssh: deploy@host-alpha.example.com
    """)
    r = e.run("@all", "site", "list")
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    hosts = [re.search(r"host-(\w+)", c).group(1) for c in calls]
    assert hosts == ["alpha", "bravo", "charlie"]


def test_group_runs_in_first_appearance_order_without_duplicates(e):
    e.fake_ssh(exit_code=0)
    e.project("""
        "@a":
          ssh: deploy@host-a.example.com
        "@b":
          ssh: deploy@host-b.example.com
        "@c":
          ssh: deploy@host-c.example.com
        "@grp":
          - "@c"
          - "@a"
          - "@c"
          - "@b"
          - "@a"
    """)
    r = e.run("@grp", "site", "list")
    assert r.returncode == 0, r.stderr
    hosts = [re.search(r"host-(\w+)", c).group(1) for c in e.ssh_calls()]
    assert hosts == ["c", "a", "b"]


def test_runtime_alias_overrides_file_alias(e):
    e.fake_ssh(exit_code=0)
    e.project("""
        "@staging":
          ssh: deploy@host-file.example.com
    """)
    rt = json.dumps({"@staging": {"ssh": "deploy@host-runtime.example.com"}})
    r = e.run("@staging", "site", "list", env_extra={"APPCTL_RUNTIME_ALIAS": rt})
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    assert "host-runtime" in calls[0]
    assert "host-file" not in calls[0]


def test_project_alias_overrides_global_alias(e):
    e.fake_ssh(exit_code=0)
    e.global_config("""
        "@staging":
          ssh: deploy@host-global.example.com
    """)
    e.project("""
        "@staging":
          ssh: deploy@host-project.example.com
    """)
    r = e.run("@staging", "site", "list")
    assert r.returncode == 0, r.stderr
    calls = e.ssh_calls()
    assert len(calls) == 1
    assert "host-project" in calls[0]


# ---------------------------------------------------------------------------
# Runtime global flags
# ---------------------------------------------------------------------------

def test_quiet_runtime_flag_still_works_with_config(e):
    e.project("""
        disabled_commands: []
    """)
    # QA round 1: site delete prompts; --yes avoids the (cancelling) blank answer.
    r = e.run("site", "delete", "x", "--quiet", "--yes")
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
