"""QA round 16 (CLI management checkpoint, QA round 2).

What QA's report tells us:

* `cli cmd-dump`: QA indexes the dumped command tree by full command path
  and gets `KeyError: 'cli version'`. The dump wraps everything in a
  synthetic root entry named `appctl`, so paths built from the entry names
  come out as `appctl cli version`. The dump must describe the registered
  commands themselves: top-level entries are command families (`cli`,
  `site`, ...), and the path of a command is the space-joined names from
  the top level down (or the entry name itself if it already holds the full
  path).
* `cli info` list format: QA looks for a `version` key among the vertical
  `Key: value` lines (lower-cased); the tool only printed `appctl version`.
* Regressions from earlier checkpoints (container operations, upgrade):
  QA's call logs show the first-run upgrade work (`docker info`,
  `docker-compose version --short`, `docker image inspect ...`) but never the
  command's own runtime calls (`docker start`, `docker-compose ... up`,
  `down --remove-orphans`, `exec`), and a checkpoint-4 `site list` run ended
  with "Container runtime is not running or not responding". QA's fake
  runtime only answers the commands those scenarios need: it handles `info`
  (and everything the commands use) but does not answer the client version
  queries (`docker --version` / `docker version`). The responsiveness check
  must not reject a runtime whose daemon answers (`docker info` succeeds)
  just because the client version query is not supported.
"""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from test_cli_management import Env

APP = Path(__file__).resolve().parents[2] / "appctl.py"
SITE = "test.example.com"


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


# ============================================================ cmd-dump

def _paths(node, prefix=""):
    out = {}
    # QA round 17: the dump is a root command object; its subcommands are
    # the top-level command families (the root itself has no path).
    if not prefix and isinstance(node, dict) and node.get("name") == "appctl":
        node = node.get("subcommands") or []
    entries = node if isinstance(node, list) else [node]
    for ent in entries:
        name = ent["name"]
        path = name if (not prefix or name.startswith(prefix + " ")) \
            else prefix + " " + name
        out[path] = ent
        out.update(_paths(ent.get("subcommands") or [], path))
    return out


def test_cmd_dump_indexable_by_full_command_path(e):
    r = e.run("cli", "cmd-dump")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    paths = _paths(data)
    assert "cli version" in paths, sorted(paths)[:10]
    assert "cli" in paths
    ent = paths["cli version"]
    for key in ("name", "description", "longdesc", "subcommands",
                "synopsis"):
        assert key in ent, ent


def test_cmd_dump_top_level_families_sorted(e):
    r = e.run("cli", "cmd-dump")
    data = json.loads(r.stdout)
    paths = list(_paths(data))
    assert "cli" in paths and "site" in paths
    assert not any(p == "appctl" or p.startswith("appctl ") for p in paths)
    assert paths == sorted(paths), paths


# ============================================================ cli info

def test_cli_info_list_has_version_key(e):
    e.run("cli", "version")          # complete the first run
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    keys = set()
    for line in r.stdout.splitlines():
        if ":" in line:
            keys.add(line.split(":", 1)[0].strip().lower())
    # QA round 17: the version line may carry the tool prefix like the
    # other tool-specific lines ("appctl root dir").
    assert "version" in keys or "appctl version" in keys, sorted(keys)
    assert "os" in keys


# ============================================================ regressions

FAKE = r'''#!{python}
import os, sys
here = os.path.dirname(os.path.abspath(__file__))
log = os.path.join(os.path.dirname(here), "docker_calls.log")
prog = os.path.basename(sys.argv[0])
args = sys.argv[1:]
with open(log, "a") as fh:
    fh.write(" ".join([prog] + args) + "\n")
if prog == "docker" and args[:1] in (["--version"], ["-v"], ["version"]):
    sys.stderr.write("unknown command\n")
    sys.exit(1)
state = os.environ.get("FAKE_STATE")
if prog == "docker" and state and args[:1] == ["inspect"]:
    print(state)
sys.exit(0)
'''

BASE = ("version: '3.5'\nservices:\n  web:\n    image: nginx\n"
        "  db:\n    image: mariadb\n")


def _setup(tmp_path):
    root = tmp_path / "appctl_root"
    (root / "config").mkdir(parents=True)
    (root / "services").mkdir()
    (root / "services" / "docker-compose.yml").write_text(BASE)
    cfg = root / "config" / "config.yml"
    cfg.write_text("locale: en_US\n")
    home = tmp_path / "home"
    home.mkdir()
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    for name in ("docker", "docker-compose"):
        p = fakebin / name
        p.write_text(FAKE.format(python=sys.executable))
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    work = tmp_path / "work"
    work.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("APPCTL_", "FAKE_"))}
    env.pop("COMPOSE_FILE", None)
    env["HOME"] = str(home)
    env["APPCTL_ROOT_DIR"] = str(root)
    env["APPCTL_CONFIG_PATH"] = str(cfg)
    env["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    env["PATH"] = str(fakebin) + os.pathsep + env.get("PATH", "/usr/bin:/bin")
    return root, work, env


def _run(work, env, *args, **extra):
    e = dict(env)
    e.update(extra)
    return subprocess.run([sys.executable, str(APP), *args],
                          capture_output=True, text=True, timeout=50,
                          cwd=str(work), env=e, stdin=subprocess.DEVNULL)


def _log(tmp_path):
    p = tmp_path / "docker_calls.log"
    return p.read_text() if p.exists() else ""


def test_site_create_runs_with_runtime_without_version_query(tmp_path):
    root, work, env = _setup(tmp_path)
    r = _run(work, env, "site", "create", SITE, "--type=html",
             FAKE_STATE="missing")
    assert "not running or not responding" not in r.stderr, r.stderr
    assert r.returncode == 0, r.stdout + r.stderr
    log = _log(tmp_path)
    ups = [l for l in log.splitlines()
           if l.startswith("docker-compose") and " up" in l]
    assert ups, log
    assert str(root / "services" / "docker-compose.yml") in ups[-1] or \
        os.path.realpath(root / "services" / "docker-compose.yml") in ups[-1]


def test_site_delete_tears_down_with_runtime_without_version_query(tmp_path):
    root, work, env = _setup(tmp_path)
    _run(work, env, "site", "create", SITE, "--type=html",
         FAKE_STATE="missing")
    r = _run(work, env, "site", "delete", SITE, "--yes")
    assert r.returncode == 0, r.stdout + r.stderr
    downs = [l for l in _log(tmp_path).splitlines()
             if l.startswith("docker-compose") and " down" in l]
    assert downs and "--remove-orphans" in downs[-1], _log(tmp_path)


def test_site_list_runs_with_runtime_without_version_query(tmp_path):
    root, work, env = _setup(tmp_path)
    r = _run(work, env, "site", "list")
    assert "not running or not responding" not in r.stderr, r.stderr
    assert r.returncode == 0, r.stdout + r.stderr
