"""QA round 1 (configuration/alias checkpoint): regressions reported by QA."""

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import mark_setup_done  # noqa: E402

LIST_OUT = "No sites found (format: table)."


def _env(tmp_path, extra=None, config_path=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    root = tmp_path / "appctl_root"
    root.mkdir(exist_ok=True)
    env["APPCTL_ROOT_DIR"] = str(root)
    mark_setup_done(root)
    if config_path is not None:
        env["APPCTL_CONFIG_PATH"] = str(config_path)
    if extra:
        env.update(extra)
    return env


def _run(tmp_path, *args, extra=None, config_path=None, cwd=None):
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(cwd or project),
        capture_output=True,
        text=True,
        timeout=30,
        env=_env(tmp_path, extra, config_path),
        stdin=subprocess.DEVNULL,
    )


def _write_root_global_config(tmp_path, text):
    cfg = tmp_path / "appctl_root" / "config" / "config.yml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(text)
    return cfg


# ---------------------------------------------------------------------------
# Global config written as a flow mapping (e.g. "{}") must stay valid YAML
# after auto-creation of locale / installer_version.
# ---------------------------------------------------------------------------

def test_all_no_aliases_error_with_flow_mapping_global_config(tmp_path):
    _write_root_global_config(tmp_path, "{}\n")
    r = _run(tmp_path, "@all", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Cannot use '@all' when no aliases are registered.", r.stderr
    assert r.stdout == ""


def test_unknown_alias_error_with_flow_mapping_global_config(tmp_path):
    _write_root_global_config(tmp_path, "{}\n")
    r = _run(tmp_path, "@nonexistent", "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Alias '@nonexistent' not found.", r.stderr


def test_flow_mapping_global_config_gets_defaults_and_stays_loadable(tmp_path):
    cfg = _write_root_global_config(tmp_path, "{disabled_commands: [site list]}\n")
    r = _run(tmp_path, "site", "list")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: The 'site list' command has been disabled.", r.stderr
    # Second run must still parse the (possibly rewritten) global config.
    # site delete prompts for confirmation (blank STDIN cancels), so pass --yes.
    r2 = _run(tmp_path, "site", "delete", "foo", "--yes")
    assert r2.returncode == 0, r2.stderr
    text = cfg.read_text()
    assert "locale" in text and "en_US" in text
    assert "installer_version" in text and "stable" in text


def test_unknown_alias_suggestion_with_flow_mapping_global_config(tmp_path):
    _write_root_global_config(tmp_path, '{"@staging": {"ssh": "deploy@staging.example.com"}}\n')
    r = _run(tmp_path, "@stagin", "site", "list")
    assert r.returncode == 1
    assert r.stderr.splitlines() == [
        "Error: Alias '@stagin' not found.",
        "Did you mean '@staging'?",
    ], r.stderr


# ---------------------------------------------------------------------------
# APPCTL_SSH_PRE_CMD is chained with `&&` before the remote command
# ---------------------------------------------------------------------------

def _fake_ssh(tmp_path):
    bindir = tmp_path / "fakebin"
    bindir.mkdir(exist_ok=True)
    log = tmp_path / "ssh.log"
    script = bindir / "ssh"
    script.write_text(
        "#!" + sys.executable + "\n"
        "import sys\n"
        f"with open({str(log)!r}, 'a') as f:\n"
        "    f.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "sys.exit(0)\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return bindir, log


def test_ssh_pre_cmd_injected_before_remote_command(tmp_path):
    bindir, log = _fake_ssh(tmp_path)
    cfg = tmp_path / "global.yml"
    project = tmp_path / "project"
    project.mkdir()
    (project / "appctl.yml").write_text('"@remote":\n  ssh: user@host\n')
    r = _run(
        tmp_path, "@remote", "site", "list",
        config_path=cfg,
        extra={
            "PATH": str(bindir) + os.pathsep + os.environ.get("PATH", ""),
            "APPCTL_SSH_PRE_CMD": "echo prepare",
        },
    )
    assert r.returncode == 0, r.stderr
    calls = log.read_text().splitlines()
    assert len(calls) == 1
    assert "echo prepare && appctl site list" in calls[0], calls[0]


# ---------------------------------------------------------------------------
# --debug produces "Debug:" output on STDERR; strict mode restricts position
# ---------------------------------------------------------------------------

def test_debug_flag_after_command_emits_debug_output(tmp_path):
    r = _run(tmp_path, "site", "list", "--debug", config_path=tmp_path / "g.yml")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == LIST_OUT
    assert "Debug:" in r.stderr


def test_debug_flag_before_command_emits_debug_output(tmp_path):
    r = _run(tmp_path, "--debug", "site", "list", config_path=tmp_path / "g.yml")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == LIST_OUT
    assert "Debug:" in r.stderr


def test_debug_flag_in_strict_mode_before_command_emits_debug_output(tmp_path):
    r = _run(tmp_path, "--debug", "site", "list", config_path=tmp_path / "g.yml",
             extra={"APPCTL_STRICT_ARGS_MODE": "1"})
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == LIST_OUT
    assert "Debug:" in r.stderr


def test_no_debug_output_without_flag(tmp_path):
    r = _run(tmp_path, "site", "list", config_path=tmp_path / "g.yml")
    assert r.returncode == 0, r.stderr
    assert "Debug:" not in r.stderr
