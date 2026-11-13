"""Acceptance tests: compose integration observable via `site config --services`.

A fake container runtime (``docker`` / ``docker-compose``) is placed on PATH so
no real container runtime is needed. The fake answers ``config --services`` by
reading the compose files it is given (``-f`` options, in order, or
``docker-compose.yml`` in the working directory) and printing service names in
order of first appearance. Every other invocation succeeds silently.
"""
import os
import sys
from pathlib import Path

import pytest

from conftest import _run

FAKE_RUNTIME = r'''#!{python}
import os
import sys

args = sys.argv[1:]
log = os.environ.get("FAKE_RUNTIME_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(os.path.basename(sys.argv[0]) + " " + " ".join(args) + "\n")

if args and args[0] in ("--version", "version", "-v"):
    print("Fake runtime version 99.0.0")
    sys.exit(0)


def services_of(path):
    names = []
    in_services = False
    with open(path) as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            indent = len(line) - len(line.lstrip(" "))
            if indent == 0:
                in_services = line.strip() == "services:"
                continue
            if in_services and indent == 2 and line.strip().endswith(":"):
                names.append(line.strip()[:-1].strip("'\""))
    return names


if "config" in args and "--services" in args:
    files = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--file") and i + 1 < len(args):
            files.append(args[i + 1])
            i += 2
            continue
        if a.startswith("--file="):
            files.append(a.split("=", 1)[1])
        i += 1
    if not files:
        files = ["docker-compose.yml"]
    seen = []
    for f in files:
        if not os.path.isfile(f):
            continue
        for n in services_of(f):
            if n not in seen:
                seen.append(n)
    for n in seen:
        print(n)
    sys.exit(0)
sys.exit(0)
'''

BASE_COMPOSE = """\
services:
  web:
    image: nginx
  db:
    image: mariadb
  cache:
    image: redis
"""

OVERRIDE_COMPOSE = """\
services:
  web:
    image: nginx:alpine
  mailer:
    image: mailhog
"""

MISSING_WARNING = ("Warning: File: {} does not exist. Falling back to default "
                   "compose file.")
RUNTIME_MISSING = ("Error: Container runtime is not installed. Please install "
                   "the container runtime to run AppCtl.")


class Env:
    def __init__(self, base: Path):
        self.base = base
        self.bin = base / "bin"
        self.bin.mkdir()
        for name in ("docker", "docker-compose"):
            p = self.bin / name
            p.write_text(FAKE_RUNTIME.replace("{python}", sys.executable))
            p.chmod(0o755)
        self.empty_bin = base / "emptybin"
        self.empty_bin.mkdir()
        self.root = base / "root"
        (self.root / "config").mkdir(parents=True)
        self.global_cfg = base / "global" / "config.yml"
        self.global_cfg.parent.mkdir(parents=True)
        self.project = base / "project"
        self.project.mkdir()
        (self.project / "docker-compose.yml").write_text(BASE_COMPOSE)
        self.log = base / "runtime.log"

    def set_custom_compose(self, value):
        self.global_cfg.write_text("custom-compose: '%s'\n" % value)

    def run(self, *args, runtime=True):
        path = str(self.bin if runtime else self.empty_bin)
        if runtime:
            path = path + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
        env = {
            "APPCTL_ROOT_DIR": str(self.root),
            "APPCTL_CONFIG_PATH": str(self.global_cfg),
            "PATH": path,
            "FAKE_RUNTIME_LOG": str(self.log),
        }
        return _run(*args, env_extra=env, cwd=self.project)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def _lines(text):
    return [l.strip() for l in text.splitlines() if l.strip()]


def test_services_listed_in_configuration_order(env):
    r = env.run("site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert _lines(r.stdout) == ["web", "db", "cache"]


def test_services_one_per_line_exactly(env):
    r = env.run("site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["web", "db", "cache"]


def test_services_output_deterministic(env):
    a = env.run("site", "config", "--services")
    b = env.run("site", "config", "--services")
    assert a.returncode == 0 and b.returncode == 0
    assert a.stdout == b.stdout
    assert a.stdout.strip() != ""


def test_custom_compose_override_is_merged_after_base(env):
    override = env.base / "override" / "custom.yml"
    override.parent.mkdir()
    override.write_text(OVERRIDE_COMPOSE)
    env.set_custom_compose(str(override))
    r = env.run("site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert _lines(r.stdout) == ["web", "db", "cache", "mailer"]
    assert "Warning" not in r.stderr


def test_missing_custom_compose_warns_and_falls_back(env):
    missing = env.base / "nope" / "custom.yml"
    env.set_custom_compose(str(missing))
    r = env.run("site", "config", "--services")
    assert MISSING_WARNING.format(missing) in r.stderr
    assert MISSING_WARNING.format(missing) not in r.stdout
    assert r.returncode == 0, r.stderr
    assert _lines(r.stdout) == ["web", "db", "cache"]


def test_empty_custom_compose_uses_base_without_warning(env):
    env.set_custom_compose("")
    r = env.run("site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert _lines(r.stdout) == ["web", "db", "cache"]
    assert "does not exist" not in r.stderr


def test_runtime_not_installed_errors(env):
    r = env.run("site", "config", "--services", runtime=False)
    assert RUNTIME_MISSING in r.stderr
    assert RUNTIME_MISSING not in r.stdout
    assert r.returncode != 0
