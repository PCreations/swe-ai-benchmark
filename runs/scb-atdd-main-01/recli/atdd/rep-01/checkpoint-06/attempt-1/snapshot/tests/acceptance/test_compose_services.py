"""Acceptance tests: compose integration observable through `site config --services`.

The project compose definition is a `docker-compose.yml` in the current
working directory. A fake container runtime (`docker` and `docker-compose`)
is placed first on PATH so no real runtime is needed. The fake answers
`config --services` by reading the compose files passed via `-f`/`--file`
(or `docker-compose.yml` in its cwd when none are given) and printing the
service names in file order, base first, then new names from overrides.
Every invocation is logged (one JSON array per line) to FAKE_DOCKER_LOG.
"""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"

FAKE_RUNTIME = r'''#!__PY__
import json, os, sys
args = sys.argv[1:]
log = os.environ.get("FAKE_DOCKER_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps([os.path.basename(sys.argv[0])] + args) + "\n")

def services_of(path):
    names = []
    try:
        lines = open(path).read().splitlines()
    except OSError:
        return names
    inside = False
    indent = None
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        lead = len(line) - len(line.lstrip(" "))
        if lead == 0:
            inside = line.strip() == "services:"
            indent = None
            continue
        if inside:
            if indent is None:
                indent = lead
            if lead == indent and line.strip().endswith(":"):
                names.append(line.strip()[:-1].strip("'\""))
    return names

if args[:1] in (["--version"], ["version"]) or args[:2] == ["compose", "version"]:
    print("Docker version 99.0.0, build fake")
    sys.exit(0)
if args[:1] == ["compose"]:
    args = args[1:]
files = []
rest = []
i = 0
while i < len(args):
    a = args[i]
    if a in ("-f", "--file") and i + 1 < len(args):
        files.append(args[i + 1]); i += 2; continue
    if a.startswith("--file="):
        files.append(a.split("=", 1)[1]); i += 1; continue
    rest.append(a); i += 1
if "config" in rest and "--services" in rest:
    if not files:
        files = ["docker-compose.yml"]
    seen = []
    for f in files:
        for n in services_of(f):
            if n not in seen:
                seen.append(n)
    for n in seen:
        print(n)
    sys.exit(0)
if "inspect" in rest:
    sys.exit(1)
sys.exit(0)
'''

BASE_COMPOSE = """version: '3.5'

services:
  web:
    image: example/web
    volumes:
      - ./htdocs:/var/www/htdocs
  db:
    image: example/db
  redis:
    image: example/redis
  alpha:
    image: example/alpha
"""

OVERRIDE_COMPOSE = """version: '3.5'

services:
  web:
    environment:
      - EXTRA=1
  mailhog:
    image: example/mailhog
"""


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.root_dir = tmp_path / "approot"
        (self.root_dir / "config").mkdir(parents=True)
        self.global_config = self.root_dir / "config" / "config.yml"
        self.global_config.write_text("{}")
        self.work = tmp_path / "work"
        self.work.mkdir()
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        script = FAKE_RUNTIME.replace("__PY__", sys.executable)
        for name in ("docker", "docker-compose"):
            p = self.bin / name
            p.write_text(script)
            p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.log = tmp_path / "docker.log"
        (self.work / "docker-compose.yml").write_text(BASE_COMPOSE)

    def write_global(self, data):
        self.global_config.write_text(json.dumps(data))

    def run(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        env["APPCTL_CONFIG_PATH"] = str(self.global_config)
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["FAKE_DOCKER_LOG"] = str(self.log)
        return subprocess.run(
            [sys.executable, str(APP), *args],
            cwd=str(self.work),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def lines(text):
    return [l.strip() for l in text.splitlines() if l.strip()]


def test_site_config_services_lists_in_file_order(env):
    r = env.run("site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert lines(r.stdout) == ["web", "db", "redis", "alpha"]


def test_site_config_services_is_deterministic(env):
    first = env.run("site", "config", "--services")
    second = env.run("site", "config", "--services")
    assert first.returncode == 0 and second.returncode == 0, first.stderr + second.stderr
    assert first.stdout == second.stdout


def test_site_config_services_one_per_line_no_extra_output(env):
    r = env.run("site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["web", "db", "redis", "alpha"]


def test_custom_compose_missing_file_warns_and_falls_back(env):
    missing = env.tmp / "nope" / "override.yml"
    env.write_global({"custom-compose": str(missing)})
    r = env.run("site", "config", "--services")
    assert (f"Warning: File: {missing} does not exist. "
            "Falling back to default compose file.") in r.stderr
    assert r.returncode == 0, r.stderr
    assert lines(r.stdout) == ["web", "db", "redis", "alpha"]


def test_custom_compose_existing_file_is_merged(env):
    override = env.tmp / "custom" / "override.yml"
    override.parent.mkdir()
    override.write_text(OVERRIDE_COMPOSE)
    env.write_global({"custom-compose": str(override)})
    r = env.run("site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert "does not exist" not in r.stderr
    got = lines(r.stdout)
    assert sorted(got) == sorted(["web", "db", "redis", "alpha", "mailhog"])
    assert len(got) == len(set(got))


def test_custom_compose_empty_string_is_ignored(env):
    env.write_global({"custom-compose": ""})
    r = env.run("site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert "Warning" not in r.stderr
    assert lines(r.stdout) == ["web", "db", "redis", "alpha"]


def test_site_config_listed_in_site_help(env):
    r = env.run("help", "site")
    assert r.returncode == 0, r.stderr
    assert "config" in r.stdout
