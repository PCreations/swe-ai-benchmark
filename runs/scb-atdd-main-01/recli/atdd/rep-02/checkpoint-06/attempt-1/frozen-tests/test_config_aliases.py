"""Acceptance tests: configuration loading, aliases, global parameters."""
import json
import os
import re
import stat
from pathlib import Path

import pytest

from conftest import _run

VERSION_CMD = ("cli", "version")


class Sandbox:
    """A temporary layout: global config file, root dir and a project dir."""

    def __init__(self, base: Path):
        self.base = base
        self.global_cfg = base / "global" / "config.yml"
        self.global_cfg.parent.mkdir(parents=True)
        self.root = base / "root"
        (self.root / "config").mkdir(parents=True)
        self.project = base / "project"
        self.project.mkdir()
        self.extra_env = {}

    def write(self, path, text):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run(self, *args, cwd=None, env=None, use_config_path=True):
        e = {"APPCTL_ROOT_DIR": str(self.root)}
        if use_config_path:
            e["APPCTL_CONFIG_PATH"] = str(self.global_cfg)
        else:
            e["APPCTL_CONFIG_PATH"] = None
        e.update(self.extra_env)
        if env:
            e.update(env)
        return _run(*args, env_extra=e, cwd=cwd or self.project)


@pytest.fixture
def sb(tmp_path):
    return Sandbox(tmp_path)


def _version_stdout():
    r = _run(*VERSION_CMD)
    assert r.returncode == 0
    return r.stdout.strip()


# ---------------------------------------------------------------------------
# Disabled commands / config precedence
# ---------------------------------------------------------------------------

DISABLED = "Error: The '{}' command has been disabled."


def test_disabled_command_from_project_config(sb):
    sb.write(sb.project / "appctl.yml", "disabled_commands:\n  - site list\n")
    r = sb.run("site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == DISABLED.format("site list")
    assert "No sites found." not in r.stdout


def test_disabled_command_does_not_affect_other_commands(sb):
    sb.write(sb.project / "appctl.yml", "disabled_commands:\n  - site list\n")
    r = sb.run(*VERSION_CMD)
    assert r.returncode == 0
    assert r.stdout.strip() == _version_stdout()


def test_disabled_command_from_global_config(sb):
    sb.write(sb.global_cfg, "disabled_commands:\n  - cli version\n")
    r = sb.run(*VERSION_CMD)
    assert r.returncode == 1
    assert r.stderr.strip() == DISABLED.format("cli version")


def test_global_config_default_path_under_root_dir(sb):
    sb.write(sb.root / "config" / "config.yml",
             "disabled_commands:\n  - cli version\n")
    r = sb.run(*VERSION_CMD, use_config_path=False)
    assert r.returncode == 1
    assert r.stderr.strip() == DISABLED.format("cli version")


def test_project_config_overrides_global(sb):
    sb.write(sb.global_cfg, "disabled_commands:\n  - site list\n")
    sb.write(sb.project / "appctl.yml", "disabled_commands: []\n")
    r = sb.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert "No sites found." in r.stdout


def test_project_config_found_upward(sb):
    sb.write(sb.project / "appctl.yml", "disabled_commands:\n  - site list\n")
    sub = sb.project / "a" / "b"
    sub.mkdir(parents=True)
    r = sb.run("site", "list", cwd=sub)
    assert r.returncode == 1
    assert r.stderr.strip() == DISABLED.format("site list")


def test_upward_search_stops_at_first_directory(sb):
    sb.write(sb.project / "appctl.yml", "disabled_commands:\n  - site list\n")
    sub = sb.project / "child"
    sb.write(sub / "appctl.yml", "disabled_commands:\n  - cli version\n")
    r = sb.run("site", "list", cwd=sub)
    assert r.returncode == 0, r.stderr
    assert "No sites found." in r.stdout
    r2 = sb.run(*VERSION_CMD, cwd=sub)
    assert r2.returncode == 1
    assert r2.stderr.strip() == DISABLED.format("cli version")


def test_local_yml_takes_priority_over_yml(sb):
    sb.write(sb.project / "appctl.yml", "disabled_commands:\n  - site list\n")
    sb.write(sb.project / "appctl.local.yml",
             "disabled_commands:\n  - cli version\n")
    r = sb.run(*VERSION_CMD)
    assert r.returncode == 1
    assert r.stderr.strip() == DISABLED.format("cli version")
    r2 = sb.run("site", "list")
    assert r2.returncode == 0, r2.stderr
    assert "No sites found." in r2.stdout


def test_local_yml_alone_is_discovered(sb):
    sb.write(sb.project / "appctl.local.yml",
             "disabled_commands:\n  - site list\n")
    r = sb.run("site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == DISABLED.format("site list")


# ---------------------------------------------------------------------------
# YAML inheritance
# ---------------------------------------------------------------------------

def test_inherit_loads_base_file(sb):
    base = sb.write(sb.base / "shared" / "base.yml",
                    "disabled_commands:\n  - site list\n")
    sb.write(sb.project / "appctl.yml",
             "_:\n  inherit: %s\n" % json.dumps(str(base)))
    r = sb.run("site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == DISABLED.format("site list")


def test_inherit_derived_values_override_base(sb):
    base = sb.write(sb.base / "shared" / "base.yml",
                    "disabled_commands:\n  - site list\n")
    sb.write(sb.project / "appctl.yml",
             "_:\n  inherit: %s\ndisabled_commands:\n  - cli version\n"
             % json.dumps(str(base)))
    r = sb.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert "No sites found." in r.stdout
    r2 = sb.run(*VERSION_CMD)
    assert r2.returncode == 1
    assert r2.stderr.strip() == DISABLED.format("cli version")


def test_inherit_with_merge_appends_arrays(sb):
    base = sb.write(sb.base / "shared" / "base.yml",
                    "disabled_commands:\n  - site list\n")
    sb.write(sb.project / "appctl.yml",
             "_:\n  inherit: %s\n  merge: true\n"
             "disabled_commands:\n  - cli version\n" % json.dumps(str(base)))
    r = sb.run("site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == DISABLED.format("site list")
    r2 = sb.run(*VERSION_CMD)
    assert r2.returncode == 1
    assert r2.stderr.strip() == DISABLED.format("cli version")


# ---------------------------------------------------------------------------
# Auto-creation of the global config
# ---------------------------------------------------------------------------

def _yaml_scalar(text, key):
    m = re.search(r"^%s\s*:\s*['\"]?([^'\"\n#]*?)['\"]?\s*$" % re.escape(key),
                  text, re.M)
    return m.group(1) if m else None


def test_auto_creates_global_config_defaults(sb):
    assert not sb.global_cfg.exists()
    r = sb.run(*VERSION_CMD)
    assert r.returncode == 0, r.stderr
    assert sb.global_cfg.exists()
    text = sb.global_cfg.read_text()
    assert _yaml_scalar(text, "locale") == "en_US"
    assert _yaml_scalar(text, "installer_version") == "stable"


def test_auto_create_preserves_existing_values(sb):
    sb.write(sb.global_cfg, "locale: fr_FR\ndisabled_commands:\n  - site list\n")
    r = sb.run(*VERSION_CMD)
    assert r.returncode == 0, r.stderr
    text = sb.global_cfg.read_text()
    assert _yaml_scalar(text, "locale") == "fr_FR"
    assert _yaml_scalar(text, "installer_version") == "stable"
    assert "site list" in text
    r2 = sb.run("site", "list")
    assert r2.returncode == 1
    assert r2.stderr.strip() == DISABLED.format("site list")


def test_auto_create_under_root_dir_when_no_config_path(sb):
    target = sb.root / "config" / "config.yml"
    r = sb.run(*VERSION_CMD, use_config_path=False)
    assert r.returncode == 0, r.stderr
    assert target.exists()
    text = target.read_text()
    assert _yaml_scalar(text, "locale") == "en_US"
    assert _yaml_scalar(text, "installer_version") == "stable"


def test_unwritable_global_config_errors(sb):
    blocker = sb.write(sb.base / "blocker", "not a directory\n")
    r = sb.run(*VERSION_CMD,
               env={"APPCTL_CONFIG_PATH": str(blocker / "config.yml")})
    assert r.returncode == 1
    assert r.stderr.strip() != ""


# ---------------------------------------------------------------------------
# Runtime global parameters
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("flag", ["--debug", "--color", "--color=auto"])
def test_runtime_global_flags_accepted(sb, flag):
    r = sb.run(*VERSION_CMD, flag)
    assert r.returncode == 0, r.stderr
    assert "Parameter errors" not in r.stderr


# ---------------------------------------------------------------------------
# Aliases: errors
# ---------------------------------------------------------------------------

ALL_NONE = "Error: Cannot use '@all' when no aliases are registered."


def test_all_with_no_aliases(sb):
    r = sb.run("@all", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == ALL_NONE
    assert "No sites found." not in r.stdout


def test_group_with_invalid_member(sb):
    sb.write(sb.project / "appctl.yml",
             '"@staging":\n  ssh: ssh://deploy@staging.example.com\n'
             '"@deploy-all":\n  - "@staging"\n  - "@nonexistent"\n')
    r = sb.run("@deploy-all", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == ("Error: Group '@deploy-all' contains one or "
                                "more invalid aliases: @nonexistent.")


def test_group_with_several_invalid_members(sb):
    sb.write(sb.project / "appctl.yml",
             '"@staging":\n  ssh: ssh://deploy@staging.example.com\n'
             '"@grp":\n  - "@nope1"\n  - "@staging"\n  - "@nope2"\n')
    r = sb.run("@grp", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == ("Error: Group '@grp' contains one or more "
                                "invalid aliases: @nope1, @nope2.")


def test_unknown_alias_no_suggestion(sb):
    sb.write(sb.project / "appctl.yml",
             '"@staging":\n  ssh: ssh://deploy@staging.example.com\n')
    r = sb.run("@zzqxvbnm", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Alias '@zzqxvbnm' not found."


def test_unknown_alias_no_aliases_at_all(sb):
    r = sb.run("@zzqxvbnm", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Alias '@zzqxvbnm' not found."


def test_unknown_alias_with_suggestion(sb):
    sb.write(sb.project / "appctl.yml",
             '"@staging":\n  ssh: ssh://deploy@staging.example.com\n')
    r = sb.run("@stagin", "site", "list")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    assert lines == ["Error: Alias '@stagin' not found.",
                     "Did you mean '@staging'?"]


def test_unknown_alias_suggestion_from_runtime_alias(sb):
    aliases = {"@production": {"ssh": "ssh://deploy@prod.example.com"}}
    r = sb.run("@productoin", "site", "list",
               env={"APPCTL_RUNTIME_ALIAS": json.dumps(aliases)})
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    assert lines == ["Error: Alias '@productoin' not found.",
                     "Did you mean '@production'?"]


def test_unknown_alias_suggestion_from_global_config(sb):
    sb.write(sb.global_cfg,
             '"@staging":\n  ssh: ssh://deploy@staging.example.com\n')
    r = sb.run("@stagng", "site", "list")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    assert lines == ["Error: Alias '@stagng' not found.",
                     "Did you mean '@staging'?"]


def test_disabled_command_through_alias(sb):
    sb.write(sb.project / "appctl.yml",
             'disabled_commands:\n  - cli version\n'
             '"@here":\n  path: .\n')
    r = sb.run("@here", *VERSION_CMD)
    assert r.returncode == 1
    assert DISABLED.format("cli version") in r.stderr


# ---------------------------------------------------------------------------
# Aliases: local execution
# ---------------------------------------------------------------------------

def test_local_alias_runs_command(sb):
    (sb.project / "site1").mkdir()
    sb.write(sb.project / "appctl.yml", '"@one":\n  path: site1\n')
    r = sb.run("@one", *VERSION_CMD)
    assert r.returncode == 0, r.stderr
    assert _version_stdout() in r.stdout


def test_runtime_alias_runs_command(sb):
    d = sb.base / "rt"
    d.mkdir()
    aliases = {"@rt": {"path": str(d)}}
    r = sb.run("@rt", *VERSION_CMD,
               env={"APPCTL_RUNTIME_ALIAS": json.dumps(aliases)})
    assert r.returncode == 0, r.stderr
    assert _version_stdout() in r.stdout


def test_all_runs_for_each_local_alias(sb):
    for n in ("a", "b", "c"):
        (sb.project / n).mkdir()
    sb.write(sb.project / "appctl.yml",
             '"@a":\n  path: a\n"@b":\n  path: b\n"@c":\n  path: c\n')
    r = sb.run("@all", *VERSION_CMD)
    assert r.returncode == 0, r.stderr
    assert r.stdout.count(_version_stdout()) == 3


def test_group_runs_once_per_unique_member(sb):
    for n in ("a", "b"):
        (sb.project / n).mkdir()
    sb.write(sb.project / "appctl.yml",
             '"@a":\n  path: a\n"@b":\n  path: b\n'
             '"@grp":\n  - "@a"\n  - "@b"\n  - "@a"\n')
    r = sb.run("@grp", *VERSION_CMD)
    assert r.returncode == 0, r.stderr
    assert r.stdout.count(_version_stdout()) == 2


# ---------------------------------------------------------------------------
# Aliases: remote execution (fake ssh on PATH)
# ---------------------------------------------------------------------------

def _fake_ssh(sb, exit_code):
    bindir = sb.base / "fakebin"
    bindir.mkdir(exist_ok=True)
    log = sb.base / "ssh.log"
    script = bindir / "ssh"
    script.write_text(
        "#!/bin/sh\n"
        'for a in "$@"; do printf "%%s\\n" "$a" >> "%s"; done\n'
        "exit %d\n" % (log, exit_code))
    script.chmod(script.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP
                 | stat.S_IXOTH)
    path = str(bindir) + os.pathsep + os.environ.get("PATH", "")
    return {"PATH": path}, log


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell fake ssh")
def test_ssh_exit_255_reports_connection_error(sb):
    env, _ = _fake_ssh(sb, 255)
    sb.write(sb.project / "appctl.yml",
             '"@remote":\n  ssh: deploy@remote.invalid\n')
    r = sb.run("@remote", "site", "list", env=env)
    assert ("Error: Cannot connect over SSH using provided configuration."
            in r.stderr)
    assert r.returncode == 255


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell fake ssh")
def test_ssh_remote_command_and_pre_cmd(sb):
    env, log = _fake_ssh(sb, 0)
    env["APPCTL_SSH_PRE_CMD"] = "echo zzqx-pre-marker"
    sb.write(sb.project / "appctl.yml",
             '"@remote":\n  ssh: deploy@remote.invalid\n')
    r = sb.run("@remote", "site", "list", env=env)
    assert r.returncode == 0, r.stderr
    assert log.exists()
    sent = log.read_text()
    assert "remote.invalid" in sent
    assert "site list" in sent or ("site" in sent and "list" in sent)
    assert "zzqx-pre-marker" in sent
    assert "Cannot connect over SSH" not in r.stderr
