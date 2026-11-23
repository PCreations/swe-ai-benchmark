"""QA round 1 for the system-requirements / CLI-management checkpoint.

Reproduces QA's rejected scenarios through ``python appctl.py``:

* QA's container runtime stub answers ``docker version`` / ``docker ps`` but
  not ``docker info``; commands from earlier checkpoints must keep working.
* Version comparison (older binary) must be reported before system checks.
* ``help`` / parent-command usage / ``cli info`` must not mix the first-run
  success message into their documented STDOUT.
* ``cli check-update`` / ``cli update --stable`` must not hard-fail when the
  releases source is unavailable (no releases => up to date).
* ``cli cmd-dump`` entry keys are sorted; ``cli param-dump --with-values``
  exposes ``value``; ``--format=var_export`` is a ``{``-delimited dump.

No test touches the network: release sources point at non-existent files.
"""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"

# Runtime stub modelled on QA's: no daemon behind ``info``, but version and
# listing commands answer.
STUB_DOCKER = r'''#!{python}
import os, sys
args = sys.argv[1:]
if args and args[0] == "info":
    sys.stderr.write("Cannot connect to the Docker daemon.\n")
    sys.exit(1)
if args and args[0] in ("version", "--version"):
    print("27.0.0" if "--format" in " ".join(args) else "Docker version 27.0.0, build fake")
    sys.exit(0)
if args and args[0] == "ps":
    print("CONTAINER ID   IMAGE   COMMAND   CREATED   STATUS   PORTS   NAMES")
    sys.exit(0)
if args and args[0] == "inspect":
    sys.exit(1)
if len(args) > 1 and args[0] in ("volume", "network", "image") and args[1] == "inspect":
    sys.exit(1)
sys.exit(0)
'''

STUB_COMPOSE = r'''#!{python}
import sys
args = sys.argv[1:]
if "version" in args or "--version" in args:
    print("2.29.1" if "--short" in args else "Docker Compose version v2.29.1")
sys.exit(0)
'''

UNREACHABLE = {
    "APPCTL_RELEASES_URL": "file:///nonexistent-appctl-qa/releases.json",
    "APPCTL_NIGHTLY_URL": "file:///nonexistent-appctl-qa/nightly.txt",
}

# On macOS self-update is refused by design; QA ran on Linux, so emulate it.
_LINUX_WRAPPER = ("import runpy, sys; sys.platform = 'linux'; "
                  "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')")


class Env:
    def __init__(self, tmp_path, runtime=True):
        self.root_dir = tmp_path / "root"
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.cfg = tmp_path / "cfg" / "config.yml"
        self.cfg.parent.mkdir()
        self.cwd = tmp_path / "work"
        self.cwd.mkdir()
        self.bindir = tmp_path / "bin"
        self.bindir.mkdir()
        self.items = tmp_path / "items.json"
        self.items.write_text(json.dumps([{"id": 1, "name": "alpha"}]))
        if runtime:
            for name, script in (("docker", STUB_DOCKER), ("docker-compose", STUB_COMPOSE)):
                p = self.bindir / name
                p.write_text(script.format(python=sys.executable))
                p.chmod(0o755)

    def env(self, extra=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        env["APPCTL_CONFIG_PATH"] = str(self.cfg)
        env["APPCTL_DISABLE_AUTO_CHECK_UPDATE"] = "1"
        env["PATH"] = str(self.bindir) + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
        env.update(UNREACHABLE)
        if extra:
            env.update(extra)
        return env

    def run(self, *args, extra=None, input=None, linux=False, timeout=50):
        cmd = [sys.executable]
        if linux and sys.platform == "darwin":
            cmd += ["-c", _LINUX_WRAPPER]
        cmd += [str(APP), *args]
        return subprocess.run(
            cmd, cwd=str(self.cwd), capture_output=True, text=True, timeout=timeout,
            env=self.env(extra), input=input,
            stdin=None if input is not None else subprocess.DEVNULL,
        )

    def set_stored_version(self, version):
        db = self.root_dir / "db" / "appctl.sqlite"
        assert db.exists()
        conn = sqlite3.connect(str(db))
        with conn:
            conn.execute("UPDATE options SET value=? WHERE key='version'", (version,))
        conn.close()

    def setup_done(self):
        r = self.run("cli", "version")
        assert r.returncode == 0, r.stderr
        assert (self.root_dir / "db" / "appctl.sqlite").exists()


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def no_runtime(tmp_path):
    return Env(tmp_path, runtime=False)


# ---------------------------------------------------------------------------
# System requirement checks must accept QA's runtime stub
# ---------------------------------------------------------------------------

def test_site_list_works_with_runtime_answering_version_and_ps(e):
    e.setup_done()
    r = e.run("site", "list", "--format=json")
    assert r.returncode == 0, r.stderr
    assert "not running" not in r.stderr
    assert json.loads(r.stdout) == []


def test_item_list_works_with_runtime_answering_version_and_ps(e):
    e.setup_done()
    r = e.run("item", "list", f"--file={e.items}", "--format=json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [{"id": 1, "name": "alpha"}]


def test_parent_command_without_handler_lists_subcommands_without_runtime(no_runtime):
    no_runtime.setup_done()
    r = no_runtime.run("site")
    out = (r.stdout + r.stderr).lower()
    assert "not running" not in out and "not installed" not in out, out
    assert "create" in out


# ---------------------------------------------------------------------------
# Version comparison precedes system checks
# ---------------------------------------------------------------------------

def test_older_binary_error_for_non_cli_even_when_runtime_down(no_runtime):
    no_runtime.setup_done()
    no_runtime.set_stored_version("99.0.0")
    r = no_runtime.run("site", "list")
    assert r.returncode == 1
    assert "update" in r.stderr.lower(), r.stderr


# ---------------------------------------------------------------------------
# First-run message must not pollute documented stdout
# ---------------------------------------------------------------------------

def test_help_on_first_run_prints_only_usage(e):
    r = e.run("help", "site")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("usage: appctl site"), r.stdout
    assert "Success" not in r.stdout


def test_help_multi_level_on_first_run_prints_only_usage(e):
    r = e.run("help", "site", "create")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("usage: appctl site create"), r.stdout
    assert "Success" not in r.stdout


def _info_keys(stdout):
    keys = []
    for line in stdout.splitlines():
        if ":" in line:
            keys.append(line.split(":", 1)[0].strip().lower())
    return keys


def test_cli_info_list_on_first_run_has_only_diagnostic_keys(e):
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    keys = _info_keys(r.stdout)
    assert "success" not in keys, r.stdout
    assert "os" in keys and "shell" in keys


def test_cli_info_list_has_version_key(e):
    e.setup_done()
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    # The spec only requires "version metadata"; QA round 3 rejected the bare
    # "Version" label, so any tool-version label (e.g. "AppCtl version") counts.
    keys = _info_keys(r.stdout)
    assert any(k == "version" or k.endswith(" version") for k in keys), r.stdout


# ---------------------------------------------------------------------------
# check-update / update with no available releases
# ---------------------------------------------------------------------------

def test_check_update_no_updates_success(e):
    e.setup_done()
    r = e.run("cli", "check-update")
    assert r.returncode == 0, r.stderr
    assert "Success" in r.stdout
    assert "up to date" in r.stdout.lower() or "latest" in r.stdout.lower()


def test_check_update_table_format_no_updates_success(e):
    e.setup_done()
    r = e.run("cli", "check-update", "--format=table")
    assert r.returncode == 0, r.stderr
    assert "Success" in r.stdout


def test_check_update_filtered_no_updates_mentions_filter(e):
    e.setup_done()
    r = e.run("cli", "check-update", "--patch")
    assert r.returncode == 0, r.stderr
    assert "Success" in r.stdout
    assert "patch" in r.stdout.lower()


def test_check_update_last_filter_wins(e):
    e.setup_done()
    r = e.run("cli", "check-update", "--patch", "--minor")
    assert r.returncode == 0, r.stderr
    assert "minor" in r.stdout.lower()
    assert "patch" not in r.stdout.lower()


def test_check_update_json_no_updates_is_empty_list(e):
    e.setup_done()
    r = e.run("cli", "check-update", "--format=json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == []


def test_cli_update_stable_requires_confirmation(e):
    e.setup_done()
    r = e.run("cli", "update", "--stable", input="n\n", linux=True)
    assert "[y/n]" in (r.stdout + r.stderr), r.stdout + r.stderr


# ---------------------------------------------------------------------------
# cmd-dump / param-dump formats
# ---------------------------------------------------------------------------

def _walk(node):
    yield node
    for s in node.get("subcommands") or []:
        yield from _walk(s)


def test_cmd_dump_entry_keys_sorted(e):
    e.setup_done()
    r = e.run("cli", "cmd-dump")
    assert r.returncode == 0, r.stderr
    tree = json.loads(r.stdout)
    for node in _walk(tree):
        assert list(node) == sorted(node), list(node)
    assert list(tree) == ["description", "longdesc", "name", "subcommands"]


def test_param_dump_with_values_exposes_value(e):
    e.setup_done()
    r = e.run("cli", "param-dump", "--with-values", "--no-color")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    for name, entry in data.items():
        assert "value" in entry, name
    assert data["color"]["value"] is False
    assert data["debug"]["value"] is False


def test_param_dump_var_export_output(e):
    e.setup_done()
    r = e.run("cli", "param-dump", "--format=var_export")
    assert r.returncode == 0, r.stderr
    out = r.stdout.strip()
    assert out.startswith("{"), out[:80]
    assert out.endswith("}")
    assert "color" in out
