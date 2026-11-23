"""QA round 3 (system requirements / CLI management checkpoint).

Reproduces the QA report:

* Regressions of checkpoints 2 and 3 still abort with
  ``Error: Container runtime is not running or not responding.``  Two earlier
  rounds tried runtime stubs answering ``docker version`` (and ``ps``); QA kept
  failing, so QA's runtime behaves like a container-runtime CLI that is
  installed but whose daemon is unreachable for the probes we use: only the
  client-side ``docker --version`` answers.  Commands of earlier checkpoints
  must keep working there.
* System-requirement retries must use a real backoff: QA measured ~0.45 s
  between two consecutive runtime checks and expects at least 1 s.
* ``cli cmd-dump``: QA flattens the tree by joining the ``name`` of each
  ancestor with the entry's ``name`` and looks up ``cli version``; entries must
  therefore carry their own (last-word) name, not the full path.
* ``cli info`` list format: version metadata must be labelled like the other
  tool diagnostics (``AppCtl version``), and the host runtime version line is
  labelled as runtime version.
"""
import json
import os
import subprocess
import sys
import time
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

# Behaves like an installed docker CLI whose daemon cannot be probed: only the
# client-side `--version` answers.  Every invocation is logged with a
# timestamp when FAKE_DOCKER_LOG is set.  FAKE_DOCKER_ALL_FAIL makes even
# `--version` fail.
FAKE_DOCKER = r'''#!{python}
import os, sys, time, json
args = sys.argv[1:]
name = os.path.basename(sys.argv[0])
log = os.environ.get("FAKE_DOCKER_LOG")
if log and name == "docker":
    with open(log, "a") as fh:
        fh.write(json.dumps([time.monotonic(), args]) + "\n")
if name == "docker-compose":
    if "version" in args or "--version" in args:
        print("2.29.1" if "--short" in args else "Docker Compose version v2.29.1")
    sys.exit(0)
if args == ["--version"] and not os.environ.get("FAKE_DOCKER_ALL_FAIL"):
    print("Docker version 27.0.0, build fake")
    sys.exit(0)
sys.stderr.write("Cannot connect to the Docker daemon. Is the docker daemon running?\n")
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
        self.log = tmp / "docker.log"
        for n in ("docker", "docker-compose"):
            p = self.bindir / n
            p.write_text(FAKE_DOCKER.format(python=sys.executable))
            p.chmod(0o755)

    def run(self, *args, cwd=None, input=None, extra=None, setup=True, timeout=55):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env.pop("FAKE_DOCKER_ALL_FAIL", None)
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        env["APPCTL_CONFIG_PATH"] = str(self.tmp / "global" / "config.yml")
        env["APPCTL_DISABLE_AUTO_CHECK_UPDATE"] = "1"
        env["PATH"] = str(self.bindir) + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
        env["FAKE_DOCKER_LOG"] = str(self.log)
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

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(l) for l in self.log.read_text().splitlines() if l.strip()]


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


# ---------------------------------------------------------------------------
# Regressions with a daemon-less runtime CLI (only `--version` answers)
# ---------------------------------------------------------------------------

def test_table_format_default_with_daemonless_runtime(e):
    r = e.items("list", setup=False)
    assert r.returncode == 0, r.stderr
    assert "alpha" in r.stdout and "beta" in r.stdout


def test_json_format_with_daemonless_runtime(e):
    r = e.items("list", "--format=json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == ITEMS


def test_count_format_with_daemonless_runtime(e):
    r = e.items("list", "--format=count")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "2"


def test_field_raw_output_with_daemonless_runtime(e):
    r = e.items("get", "1", "--field=name")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "alpha"


def test_invalid_field_with_daemonless_runtime(e):
    r = e.items("list", "--fields=name,bogus")
    assert r.returncode == 1
    assert "Invalid field" in r.stderr


def test_confirmation_cancel_with_daemonless_runtime(e):
    r = e.items("delete", "1", input="n\n")
    assert "Warning: Operation cancelled." in r.stderr
    assert json.loads(e.data.read_text()) == ITEMS


def test_project_local_yml_override_with_daemonless_runtime(e):
    (e.cwd / "appctl.yml").write_text("disabled_commands:\n  - site list\n")
    (e.cwd / "appctl.local.yml").write_text("disabled_commands: []\n")
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert "not running" not in r.stderr


def test_project_search_stops_at_first_dir_with_daemonless_runtime(e):
    (e.cwd / "appctl.yml").write_text("disabled_commands:\n  - site list\n")
    sub = e.cwd / "child"
    sub.mkdir()
    (sub / "appctl.yml").write_text("disabled_commands: []\n")
    r = e.run("site", "list", cwd=sub)
    assert r.returncode == 0, r.stderr


# ---------------------------------------------------------------------------
# Runtime check backoff: at least 1 second between consecutive checks
# ---------------------------------------------------------------------------

def test_runtime_check_backoff_at_least_one_second(e):
    r = e.items("list", extra={"FAKE_DOCKER_ALL_FAIL": "1"})
    assert r.returncode == 1
    assert "Error" in r.stderr
    calls = e.calls()
    # Group runtime invocations by argv; every probe repeated across attempts
    # must be separated by the backoff delay.
    first = {}
    gaps = []
    for ts, args in calls:
        key = tuple(args)
        if key in first and len(first[key]) == 1:
            gaps.append(ts - first[key][0])
        first.setdefault(key, []).append(ts)
    assert gaps, calls  # the check was retried
    assert min(gaps) >= 1, gaps


# ---------------------------------------------------------------------------
# cli cmd-dump: full path is built from the names along the tree
# ---------------------------------------------------------------------------

def _flatten(node, prefix, out):
    name = node.get("name") or ""
    path = f"{prefix} {name}".strip()
    out[path] = node
    for s in node.get("subcommands") or []:
        _flatten(s, path, out)


def test_cmd_dump_full_paths_from_nested_names(e):
    r = e.run("cli", "cmd-dump")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    nodes = {}
    if isinstance(data, list):
        tops = data
    elif data.get("name") in (None, "", "appctl"):
        tops = data.get("subcommands") or []
    else:
        tops = [data]
    for top in tops:
        _flatten(top, "", nodes)
    entry = nodes["cli version"]
    assert entry["name"] == "version"
    for key in ("name", "description", "longdesc", "subcommands", "synopsis"):
        assert key in entry, key
    assert "site list" in nodes
    assert "cli" in nodes
    cli_paths = [p for p in nodes if p.startswith("cli ")]
    assert cli_paths == sorted(cli_paths)


# ---------------------------------------------------------------------------
# cli info list format: labels
# ---------------------------------------------------------------------------

def test_cli_info_list_labels_version_metadata(e):
    import re
    version = re.search(r"\d+\.\d+\.\d+", e.run("cli", "version").stdout).group(0)
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    labels = [l.split(":", 1)[0].strip().lower() for l in lines]
    assert labels[0] == "os"
    assert labels[1] == "shell"
    assert labels[-1] == "appctl version", lines[-1]
    assert version in lines[-1]
    assert "runtime version" in labels, labels
