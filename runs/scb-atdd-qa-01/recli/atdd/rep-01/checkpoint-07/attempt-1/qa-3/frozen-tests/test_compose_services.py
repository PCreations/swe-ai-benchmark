"""Acceptance tests for compose integration observable via the CLI:
`site config --services` and custom-compose override merging."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"

# A fake container runtime so that tests never touch a real engine. It
# understands `docker compose [-f FILE]... config --services` (and the
# legacy `docker-compose` binary), merging services in file order.
FAKE_DOCKER = r'''#!{python}
import os, sys
import yaml

args = sys.argv[1:]
prog = os.path.basename(sys.argv[0])
if prog == "docker" and args and args[0] == "compose":
    args = args[1:]
elif prog != "docker-compose":
    if args and args[0] in ("ps", "info", "version", "--version"):
        print("CONTAINER ID   IMAGE   COMMAND   CREATED   STATUS   PORTS   NAMES")
        sys.exit(0)
    if args and args[0] == "inspect":
        sys.exit(1)
    sys.exit(0)

files = []
project_dir = os.getcwd()
i = 0
rest = []
while i < len(args):
    a = args[i]
    if a in ("-f", "--file") and i + 1 < len(args):
        files.append(args[i + 1]); i += 2; continue
    if a.startswith("--file="):
        files.append(a.split("=", 1)[1]); i += 1; continue
    if a == "--project-directory" and i + 1 < len(args):
        project_dir = args[i + 1]; i += 2; continue
    if a.startswith("--project-directory="):
        project_dir = a.split("=", 1)[1]; i += 1; continue
    if a in ("-p", "--project-name") and i + 1 < len(args):
        i += 2; continue
    rest.append(a); i += 1

if not files:
    for name in ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"):
        p = os.path.join(project_dir, name)
        if os.path.isfile(p):
            files.append(p)
            break

services = {{}}
for f in files:
    path = f if os.path.isabs(f) else os.path.join(project_dir, f)
    if not os.path.isfile(path):
        sys.stderr.write("open %s: no such file or directory\n" % path)
        sys.exit(1)
    with open(path) as fh:
        data = yaml.safe_load(fh) or {{}}
    for name, body in (data.get("services") or {{}}).items():
        services.setdefault(name, {{}})
        if isinstance(body, dict):
            services[name].update(body)

if "config" in rest:
    if "--services" in rest:
        for name in services:
            print(name)
    else:
        print(yaml.safe_dump({{"services": services}}, sort_keys=False))
sys.exit(0)
'''

BASE_COMPOSE = """\
services:
  nginx:
    image: nginx:latest
  php:
    image: php:8.2-fpm
  db:
    image: mariadb:10
  adminer:
    image: adminer
"""

OVERRIDE_COMPOSE = """\
services:
  php:
    environment:
      - EXTRA=1
  mailhog:
    image: mailhog/mailhog
"""


@pytest.fixture
def env_dirs():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        bindir = tmp / "bin"
        bindir.mkdir()
        script = FAKE_DOCKER.format(python=sys.executable)
        for name in ("docker", "docker-compose"):
            p = bindir / name
            p.write_text(script)
            p.chmod(0o755)
        project = tmp / "project"
        project.mkdir()
        (project / "docker-compose.yml").write_text(BASE_COMPOSE)
        root = tmp / "root"
        root.mkdir()
        yield tmp, bindir, project, root


def run(env_dirs, *args, timeout=30):
    tmp, bindir, project, root = env_dirs
    env = dict(os.environ)
    env.pop("APPCTL_STRICT_ARGS_MODE", None)
    env.pop("APPCTL_CONFIG_PATH", None)
    env["APPCTL_ROOT_DIR"] = str(root)
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(project),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        stdin=subprocess.DEVNULL,
    )


def service_lines(stdout):
    return [line.strip() for line in stdout.splitlines() if line.strip()]


def test_site_config_services_lists_in_compose_order(env_dirs):
    r = run(env_dirs, "site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert service_lines(r.stdout) == ["nginx", "php", "db", "adminer"]


def test_site_config_services_one_per_line_no_extra_output(env_dirs):
    r = run(env_dirs, "site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "nginx\nphp\ndb\nadminer\n"


def test_site_config_services_is_deterministic(env_dirs):
    first = run(env_dirs, "site", "config", "--services")
    second = run(env_dirs, "site", "config", "--services")
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout


def test_site_config_services_applies_custom_compose_override(env_dirs):
    tmp, bindir, project, root = env_dirs
    override = tmp / "override.yml"
    override.write_text(OVERRIDE_COMPOSE)
    (project / "appctl.yml").write_text(f"custom-compose: {override}\n")
    r = run(env_dirs, "site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert service_lines(r.stdout) == ["nginx", "php", "db", "adminer", "mailhog"]
    assert "Warning: File:" not in r.stderr


def test_site_config_services_missing_custom_compose_warns_and_falls_back(env_dirs):
    tmp, bindir, project, root = env_dirs
    missing = tmp / "does-not-exist.yml"
    (project / "appctl.yml").write_text(f"custom-compose: {missing}\n")
    r = run(env_dirs, "site", "config", "--services")
    assert (
        f"Warning: File: {missing} does not exist. Falling back to default compose file."
        in r.stderr
    )
    assert f"Falling back to default compose file." not in r.stdout
    assert r.returncode == 0, r.stderr
    assert service_lines(r.stdout) == ["nginx", "php", "db", "adminer"]


def test_site_config_services_empty_custom_compose_uses_base(env_dirs):
    tmp, bindir, project, root = env_dirs
    (project / "appctl.yml").write_text('custom-compose: ""\n')
    r = run(env_dirs, "site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert "does not exist" not in r.stderr
    assert service_lines(r.stdout) == ["nginx", "php", "db", "adminer"]


def test_site_help_lists_config_subcommand(env_dirs):
    r = run(env_dirs, "help", "site")
    assert r.returncode == 0, r.stderr
    assert "config" in r.stdout
