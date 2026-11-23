"""Acceptance tests: compose integration via `site config --services`.

The command is run from a project directory containing a `docker-compose.yml`.
Fake `docker` / `docker-compose` executables are placed first on PATH. They
emulate `config --services` by reading the compose files passed with `-f`
(or COMPOSE_FILE, or the default `docker-compose.yml` in the working
directory), merging services in order and printing service names in the order
they first appear. Every other invocation exits 0 silently. This way the tests
hold whether the implementation shells out to the container runtime or reads
the compose files itself.
"""
import os
import stat
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "appctl.py"

FAKE = r'''#!{python}
import os, sys
import yaml

args = sys.argv[1:]
if os.path.basename(sys.argv[0]) == "docker" and args[:1] == ["compose"]:
    args = args[1:]
elif os.path.basename(sys.argv[0]) == "docker":
    sys.exit(0)
if "config" not in args or "--services" not in args:
    sys.exit(0)
files = []
i = 0
while i < len(args):
    a = args[i]
    if a in ("-f", "--file") and i + 1 < len(args):
        files.append(args[i + 1]); i += 2; continue
    if a.startswith("--file="):
        files.append(a.split("=", 1)[1])
    i += 1
if not files and os.environ.get("COMPOSE_FILE"):
    files = [f for f in os.environ["COMPOSE_FILE"].split(os.pathsep) if f]
if not files:
    files = ["docker-compose.yml"]
names = []
for f in files:
    with open(f) as fh:
        data = yaml.safe_load(fh) or {{}}
    for name in (data.get("services") or {{}}):
        if name not in names:
            names.append(name)
for n in names:
    print(n)
'''

BASE = """\
version: '3.5'
services:
  web:
    image: nginx
  db:
    image: mariadb
  cache:
    image: redis
"""

OVERRIDE = """\
version: '3.5'
services:
  mailhog:
    image: mailhog/mailhog
  web:
    environment:
      - FOO=bar
"""


def _setup(tmp_path, config_text=""):
    root = tmp_path / "appctl_root"
    (root / "config").mkdir(parents=True)
    cfg = root / "config" / "config.yml"
    cfg.write_text("locale: en_US\ninstaller_version: stable\n" + config_text)
    home = tmp_path / "home"
    home.mkdir()
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    for name in ("docker", "docker-compose"):
        p = fakebin / name
        p.write_text(FAKE.format(python=sys.executable))
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    project = tmp_path / "project"
    project.mkdir()
    (project / "docker-compose.yml").write_text(BASE)
    env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
    env.pop("COMPOSE_FILE", None)
    env["HOME"] = str(home)
    env["APPCTL_ROOT_DIR"] = str(root)
    env["APPCTL_CONFIG_PATH"] = str(cfg)
    env["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    env["PATH"] = str(fakebin) + os.pathsep + env.get("PATH", "/usr/bin:/bin")
    return project, env


def _run(project, env, *args):
    return subprocess.run([sys.executable, str(APP), *args],
                          capture_output=True, text=True, timeout=30,
                          cwd=str(project), env=env,
                          stdin=subprocess.DEVNULL)


def _lines(text):
    return [l.strip() for l in text.splitlines() if l.strip()]


def test_site_config_services_lists_in_file_order(tmp_path):
    project, env = _setup(tmp_path)
    r = _run(project, env, "site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert _lines(r.stdout) == ["web", "db", "cache"]


def test_site_config_services_applies_custom_compose_after_base(tmp_path):
    override = tmp_path / "custom" / "override.yml"
    override.parent.mkdir()
    override.write_text(OVERRIDE)
    project, env = _setup(tmp_path, "custom-compose: %s\n" % override)
    r = _run(project, env, "site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert _lines(r.stdout) == ["web", "db", "cache", "mailhog"]
    assert "does not exist" not in r.stderr


def test_missing_custom_compose_warns_and_falls_back(tmp_path):
    missing = tmp_path / "nope" / "missing-compose.yml"
    project, env = _setup(tmp_path, "custom-compose: %s\n" % missing)
    r = _run(project, env, "site", "config", "--services")
    expected = ("Warning: File: %s does not exist. Falling back to default "
                "compose file." % missing)
    assert expected in r.stderr
    assert expected not in r.stdout
    assert r.returncode == 0, r.stderr
    assert _lines(r.stdout) == ["web", "db", "cache"]


def test_empty_custom_compose_is_ignored(tmp_path):
    project, env = _setup(tmp_path, "custom-compose: ''\n")
    r = _run(project, env, "site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert "does not exist" not in r.stderr
    assert _lines(r.stdout) == ["web", "db", "cache"]


def test_site_config_services_is_deterministic(tmp_path):
    project, env = _setup(tmp_path)
    r1 = _run(project, env, "site", "config", "--services")
    r2 = _run(project, env, "site", "config", "--services")
    assert r1.returncode == 0 and r2.returncode == 0
    assert r1.stdout == r2.stdout
