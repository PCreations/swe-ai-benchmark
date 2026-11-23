"""QA round 2 (system requirements / CLI management checkpoint).

Reproduces the QA report:

* Regressions of checkpoints 2 and 3: in QA's environment a ``docker`` CLI is
  on PATH and answers ``docker version`` but ``docker ps`` / ``docker info``
  fail.  Commands of earlier checkpoints (``site list`` with project config
  overrides, data commands with ``--format`` / ``--fields`` / ``--field`` and
  confirmation prompts) then aborted with
  ``Error: Container runtime is not running or not responding.``
* ``cli cmd-dump``: commands must be addressable by their full command path
  (e.g. ``cli version``) in the dumped tree.
* ``cli info`` list format: fields must come in diagnostic order, starting with
  OS and ending with the version metadata.
* ``cli update`` without ``--yes`` must ask for confirmation (``[y/n]``).
"""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import mark_setup_done  # noqa: E402

ITEMS = [
    {"id": 1, "name": "alpha", "type": "blog", "tags": ["a", "b"], "meta": {"k": "v"}},
    {"id": 2, "name": "beta", "type": "shop", "tags": [], "meta": {}},
]

# Runtime CLI that reports its version but whose ps/info probes fail.
VERSION_ONLY_DOCKER = r'''#!{python}
import os, sys
args = sys.argv[1:]
name = os.path.basename(sys.argv[0])
if name == "docker-compose":
    if "version" in args or "--version" in args:
        print("2.29.1" if "--short" in args else "Docker Compose version v2.29.1")
    sys.exit(0)
if args and args[0] in ("version", "--version"):
    print("27.0.0" if "--format" in " ".join(args) else "Docker version 27.0.0, build fake")
    sys.exit(0)
sys.exit(1)
'''


class Env:
    def __init__(self, tmp):
        self.tmp = tmp
        self.root_dir = tmp / "root"
        self.root_dir.mkdir()
        self.home = tmp / "home"
        self.home.mkdir()
        self.cwd = tmp / "work"
        self.cwd.mkdir()
        self.data = tmp / "items.json"
        self.data.write_text(json.dumps(ITEMS))
        self.bindir = tmp / "bin"
        self.bindir.mkdir()
        for n in ("docker", "docker-compose"):
            p = self.bindir / n
            p.write_text(VERSION_ONLY_DOCKER.format(python=sys.executable))
            p.chmod(0o755)

    def run(self, *args, cwd=None, input=None, extra=None, setup=True, timeout=55):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        env["APPCTL_CONFIG_PATH"] = str(self.tmp / "global" / "config.yml")
        env["APPCTL_DISABLE_AUTO_CHECK_UPDATE"] = "1"
        env["PATH"] = str(self.bindir) + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
        if extra:
            env.update(extra)
        if setup:
            mark_setup_done(self.root_dir)
        kwargs = {"input": input} if input is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run([sys.executable, str(APP), *args], cwd=str(cwd or self.cwd),
                              capture_output=True, text=True, timeout=timeout, env=env,
                              **kwargs)

    def items(self, sub, *args, **kw):
        return self.run("item", sub, *args, f"--file={self.data}", **kw)


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


# ---------------------------------------------------------------------------
# Regressions: earlier-checkpoint commands with a runtime that only answers
# `version`.
# ---------------------------------------------------------------------------

def test_json_format_works_when_runtime_answers_version(e):
    r = e.items("list", "--format=json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == ITEMS


def test_table_format_on_first_run_when_runtime_answers_version(e):
    r = e.items("list", setup=False)
    assert r.returncode == 0, r.stderr
    assert "alpha" in r.stdout


def test_single_field_raw_output_when_runtime_answers_version(e):
    r = e.items("get", "1", "--field=name")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "alpha"


def test_invalid_field_error_when_runtime_answers_version(e):
    r = e.items("list", "--fields=name,bogus")
    assert r.returncode == 1
    assert "Invalid field" in r.stderr


def test_confirmation_cancel_when_runtime_answers_version(e):
    r = e.items("delete", "1", input="n\n")
    assert "Warning: Operation cancelled." in r.stderr
    assert json.loads(e.data.read_text()) == ITEMS


def test_project_local_yml_override_when_runtime_answers_version(e):
    (e.cwd / "appctl.yml").write_text("disabled_commands:\n  - site list\n")
    (e.cwd / "appctl.local.yml").write_text("disabled_commands: []\n")
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert "not running" not in r.stderr


def test_project_search_stops_at_first_dir_when_runtime_answers_version(e):
    (e.cwd / "appctl.yml").write_text("disabled_commands:\n  - site list\n")
    sub = e.cwd / "child"
    sub.mkdir()
    (sub / "appctl.yml").write_text("disabled_commands: []\n")
    r = e.run("site", "list", cwd=sub)
    assert r.returncode == 0, r.stderr


# ---------------------------------------------------------------------------
# cli cmd-dump: addressable by full command path
# ---------------------------------------------------------------------------

def _collect(node, out, prefix=""):
    # QA round 3 showed the full command path is built by joining the names
    # of the ancestors (each entry carries its own name only); the root entry
    # ("appctl") is not part of the path.
    name = node.get("name") or ""
    if name == "appctl" and not prefix:
        path = ""
    else:
        path = f"{prefix} {name}".strip()
        out[path] = node
    for s in node.get("subcommands") or []:
        _collect(s, out, path)
    return out


def test_cmd_dump_entries_keyed_by_full_command_path(e):
    r = e.run("cli", "cmd-dump")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    nodes = {}
    for root in (data if isinstance(data, list) else [data]):
        _collect(root, nodes)
    entry = nodes["cli version"]
    for key in ("name", "description", "longdesc", "subcommands", "synopsis"):
        assert key in entry, key
    assert "site list" in nodes
    assert "cli" in nodes


# ---------------------------------------------------------------------------
# cli info list format: field order
# ---------------------------------------------------------------------------

def test_cli_info_list_field_order(e):
    import re
    version = re.search(r"\d+\.\d+\.\d+", e.run("cli", "version").stdout).group(0)
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    assert lines[0].startswith("OS")
    assert any(l.lower().startswith("shell") for l in lines[1:2])
    # Version metadata closes the diagnostics.
    assert "version" in lines[-1].lower() and version in lines[-1], lines[-1]


# ---------------------------------------------------------------------------
# cli update: confirmation
# ---------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform == "darwin", reason="self-update is refused on macOS")
def test_cli_update_requires_confirmation(e):
    r = e.run("cli", "update", input="n\n",
              extra={"APPCTL_RELEASES_URL": "http://127.0.0.1:9/releases",
                     "APPCTL_NIGHTLY_URL": "http://127.0.0.1:9/nightly"})
    assert "[y/n]" in r.stdout + r.stderr
    assert "Updated AppCtl" not in r.stdout
