"""QA round (checkpoint: containers, volumes, networks, compose).

QA observed that the container/compose/volume/network operations were not
wired into the CLI: `site create` / `site delete` never invoked the container
runtime (no `docker_calls.log` was written by QA's fake runtime), compose
operations only ever issued `docker ps`, `site config --services` only looked
for a compose file in the current directory (instead of the tool's runtime
layout), a missing runtime only produced a warning, and network
connect/disconnect failures were not reported.

These tests drive the program through `python appctl.py` with a fake
container runtime (`docker` and `docker-compose`) placed first on PATH. Every
invocation is appended to `docker_calls.log` (one line per call, program name
followed by its arguments). Behaviour of the fake is controlled through
environment variables:

  FAKE_STATUS          running | exited | missing  (container inspect result)
  FAKE_FAIL            space separated list of failing sub-operations:
                       "network-connect", "network-disconnect"
  FAKE_VOLUMES_EXIST   "1": `volume inspect` / `volume ls` report existing

Runtime layout assumed for compose discovery: the base project compose
definition lives at `<APPCTL_ROOT_DIR>/services/docker-compose.yml` (QA's
paths point at `appctl_root/services/...`); other compose files found in
that directory are optional overrides applied after the base, in sorted
order, non-compose files being ignored.
"""
import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"

FAKE = r'''#!{python}
import os, sys
log = {log!r}
prog = os.path.basename(sys.argv[0])
args = sys.argv[1:]
with open(log, "a") as fh:
    fh.write(" ".join([prog] + args) + "\n")
fail = os.environ.get("FAKE_FAIL", "").split()
status = os.environ.get("FAKE_STATUS", "running")
vol_exist = os.environ.get("FAKE_VOLUMES_EXIST") == "1"
if prog == "docker" and args and args[0] == "compose":
    args = args[1:]
    prog = "docker-compose"
if prog == "docker-compose":
    sys.exit(0)
if not args:
    sys.exit(0)
cmd = args[0]
if cmd in ("ps",):
    print("CONTAINER ID   IMAGE   COMMAND   CREATED   STATUS   PORTS   NAMES")
    sys.exit(0)
if cmd in ("inspect", "container") :
    if cmd == "container":
        args = args[1:]
    if status == "missing":
        sys.stderr.write("Error: No such object\n")
        sys.exit(1)
    joined = " ".join(args)
    if "Running" in joined:
        print("true" if status == "running" else "false")
    else:
        print(status)
    sys.exit(0)
if cmd == "volume":
    sub = args[1] if len(args) > 1 else ""
    if sub == "inspect":
        if vol_exist:
            print("[{{}}]")
            sys.exit(0)
        sys.stderr.write("Error: No such volume\n")
        sys.exit(1)
    if sub == "ls":
        if vol_exist:
            for a in args:
                pass
        sys.exit(0)
    sys.exit(0)
if cmd == "network":
    sub = args[1] if len(args) > 1 else ""
    if sub == "connect" and "network-connect" in fail:
        sys.stderr.write("Error response from daemon: connect failed\n")
        sys.exit(1)
    if sub == "disconnect" and "network-disconnect" in fail:
        sys.stderr.write("Error response from daemon: disconnect failed\n")
        sys.exit(1)
    if sub == "inspect" and status == "missing":
        sys.exit(1)
    sys.exit(0)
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
"""

OVERRIDE_COMPOSE = """\
services:
  mailhog:
    image: mailhog/mailhog
"""

SITE = "test.example.com"


class Env:
    def __init__(self, tmp_path, with_runtime=True):
        self.tmp = tmp_path
        self.log = tmp_path / "docker_calls.log"
        self.bindir = tmp_path / "bin"
        self.bindir.mkdir()
        if with_runtime:
            script = FAKE.format(python=sys.executable, log=str(self.log))
            for name in ("docker", "docker-compose"):
                p = self.bindir / name
                p.write_text(script)
                p.chmod(0o755)
        self.root = tmp_path / "appctl_root"
        self.services = self.root / "services"
        self.services.mkdir(parents=True)
        self.base = self.services / "docker-compose.yml"
        self.base.write_text(BASE_COMPOSE)
        self.cwd = tmp_path / "work"
        self.cwd.mkdir()
        self.with_runtime = with_runtime

    def project_config(self, text):
        (self.cwd / "appctl.yml").write_text(text)

    def run(self, *args, extra=None, timeout=45):
        env = dict(os.environ)
        for k in ("APPCTL_STRICT_ARGS_MODE", "APPCTL_CONFIG_PATH", "APPCTL_RUNTIME_ALIAS",
                  "APPCTL_PACKAGES_DIR", "FAKE_STATUS", "FAKE_FAIL", "FAKE_VOLUMES_EXIST"):
            env.pop(k, None)
        env["APPCTL_ROOT_DIR"] = str(self.root)
        if self.with_runtime:
            env["PATH"] = str(self.bindir) + os.pathsep + env.get("PATH", "/usr/bin:/bin")
        else:
            env["PATH"] = str(self.bindir)
        env.update(extra or {})
        return subprocess.run(
            [sys.executable, str(APP), *args],
            cwd=str(self.cwd), capture_output=True, text=True,
            timeout=timeout, env=env, stdin=subprocess.DEVNULL,
        )

    def calls(self):
        if not self.log.exists():
            return []
        return [l for l in self.log.read_text().splitlines() if l.strip()]

    def compose_calls(self):
        return [c for c in self.calls()
                if c.startswith("docker-compose ") or c.startswith("docker compose ")]

    def create(self, extra=None):
        return self.run("site", "create", SITE, "--type=html", extra=extra)


def file_args(call):
    toks = call.split()
    out = []
    for i, t in enumerate(toks):
        if t in ("-f", "--file") and i + 1 < len(toks):
            out.append(toks[i + 1])
        elif t.startswith("--file="):
            out.append(t.split("=", 1)[1])
    return out


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


# --- compose merging -----------------------------------------------------------

def test_compose_merge_base_always_first(e):
    r = e.create()
    assert r.returncode == 0, r.stderr
    calls = e.compose_calls()
    assert calls, f"site create must run compose; calls: {e.calls()}"
    up = [c for c in calls if " up" in f" {c} "]
    assert up, calls
    assert " -d" in up[0] or "--detach" in up[0]
    files = file_args(up[0])
    assert files and files[0] == str(e.base), up[0]


def test_configured_custom_compose_applies_after_base(e):
    custom = e.tmp / "custom-compose.yml"
    custom.write_text(OVERRIDE_COMPOSE)
    e.project_config(f"custom-compose: {custom}\n")
    r = e.create()
    assert r.returncode == 0, r.stderr
    up = [c for c in e.compose_calls() if " up" in f" {c} "]
    assert up, f"Compose-driven operations must invoke compose; calls: {e.calls()}"
    files = file_args(up[0])
    assert files == [str(e.base), str(custom)], up[0]


def test_missing_custom_compose_warns_and_falls_back_to_base(e):
    missing = e.services / "missing-compose.yml"
    e.project_config(f"custom-compose: {missing}\n")
    r = e.create()
    msg = f"Warning: File: {missing} does not exist. Falling back to default compose file."
    assert msg in r.stderr, r.stderr
    assert r.returncode == 0, r.stderr
    up = [c for c in e.compose_calls() if " up" in f" {c} "]
    assert up, e.calls()
    assert file_args(up[0]) == [str(e.base)]


def test_compose_directory_ignores_non_compose_files_in_call_order(e):
    (e.services / "zz-extra.yml").write_text(OVERRIDE_COMPOSE)
    (e.services / "README.txt").write_text("not a compose file\n")
    (e.services / "notes.md").write_text("# notes\n")
    r = e.create()
    assert r.returncode == 0, r.stderr
    up = [c for c in e.compose_calls() if " up" in f" {c} "]
    assert up, f"Compose-driven operations must invoke compose; calls: {e.calls()}"
    files = file_args(up[0])
    assert files[0] == str(e.base)
    assert str(e.services / "zz-extra.yml") in files
    assert not any(f.endswith((".txt", ".md")) for f in files), files


def test_compose_calls_are_deterministic(tmp_path):
    outs = []
    for i in range(2):
        d = tmp_path / f"run{i}"
        d.mkdir()
        env = Env(d)
        (env.services / "b-extra.yml").write_text(OVERRIDE_COMPOSE)
        (env.services / "a-extra.yml").write_text(OVERRIDE_COMPOSE)
        r = env.create()
        assert r.returncode == 0, r.stderr
        up = [c for c in env.compose_calls() if " up" in f" {c} "]
        assert up, env.calls()
        outs.append([os.path.relpath(f, d) for f in file_args(up[0])])
    assert outs[0] == outs[1]


# --- service inspection ------------------------------------------------------------

def test_service_inspection_lists_names_from_runtime_layout(e):
    r = e.run("site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["nginx", "php", "db"]


# --- naming, volumes, networks --------------------------------------------------------

def test_project_naming_prefix(tmp_path):
    names = []
    for i in range(2):
        d = tmp_path / f"run{i}"
        d.mkdir()
        env = Env(d)
        r = env.create()
        assert r.returncode == 0, r.stderr
        created = [c for c in env.calls()
                   if c.startswith("docker network create") or c.startswith("docker volume create")]
        assert created, env.calls()
        names.append([c.split()[-1] for c in created])
    assert names[0] == names[1]
    prefixes = {n.replace("-network", "").split("_")[0] for n in names[0]}
    assert len(prefixes) == 1, names[0]


def test_volume_creation_with_labels(e):
    r = e.create()
    assert r.returncode == 0, r.stderr
    vols = [c for c in e.calls() if c.startswith("docker volume create")]
    assert vols, e.calls()
    for c in vols:
        assert "--label" in c, c
        assert SITE in c or SITE.replace(".", "") in c, c


def test_volume_existing_is_silently_skipped(e):
    r = e.create(extra={"FAKE_VOLUMES_EXIST": "1"})
    assert r.returncode == 0, r.stderr
    assert any(c.startswith("docker") for c in e.calls()), "runtime never invoked"
    assert not [c for c in e.calls() if c.startswith("docker volume create")], e.calls()
    assert "volume" not in r.stderr.lower(), r.stderr


def test_network_create_with_label(e):
    r = e.create()
    assert r.returncode == 0, r.stderr
    nets = [c for c in e.calls() if c.startswith("docker network create")]
    assert nets, e.calls()
    assert "--label" in nets[0], nets[0]


def test_network_connect_success_message(e):
    r = e.create()
    assert r.returncode == 0, r.stderr
    assert [c for c in e.calls() if c.startswith("docker network connect")], e.calls()
    assert "connect" in r.stdout.lower(), r.stdout


def test_network_connect_failure_raises(e):
    r = e.create(extra={"FAKE_FAIL": "network-connect"})
    assert [c for c in e.calls() if c.startswith("docker network connect")], e.calls()
    assert "There was some error connecting to" in r.stderr, r.stderr
    assert r.returncode != 0


def test_network_disconnect_failure_warning(e):
    assert e.create().returncode == 0
    r = e.run("site", "delete", SITE, "--yes", extra={"FAKE_FAIL": "network-disconnect"})
    assert "Warning: Error in disconnecting from Docker network" in r.stderr, r.stderr
    assert r.returncode == 0, r.stderr


def test_site_delete_tears_down_containers_networks_and_volumes(e):
    assert e.create().returncode == 0
    before = len(e.calls())
    r = e.run("site", "delete", SITE, "--yes")
    assert r.returncode == 0, r.stderr
    down = [c for c in e.calls()[before:] if " down" in f" {c} "
            and (c.startswith("docker-compose") or c.startswith("docker compose"))]
    assert down, e.calls()
    assert " -v" in down[0] or "--volumes" in down[0], down[0]


# --- container lifecycle -----------------------------------------------------------

def test_boot_container_exited_starts(e):
    r = e.create(extra={"FAKE_STATUS": "exited"})
    assert r.returncode == 0, r.stderr
    assert any(c.startswith("docker start") or c.startswith("docker container start")
               for c in e.calls()), e.calls()


def test_boot_container_running_no_start(e):
    r = e.create(extra={"FAKE_STATUS": "running"})
    assert r.returncode == 0, r.stderr
    assert any(c.startswith("docker inspect") or c.startswith("docker container inspect")
               for c in e.calls()), e.calls()
    assert not any(c.startswith("docker start") for c in e.calls()), e.calls()


def test_boot_container_not_exists_creates(e):
    r = e.create(extra={"FAKE_STATUS": "missing"})
    assert r.returncode == 0, r.stderr
    calls = e.calls()
    assert any(c.startswith("docker inspect") or c.startswith("docker container inspect")
               for c in calls), calls
    assert any(c.startswith("docker run") or c.startswith("docker create")
               or c.startswith("docker container create")
               or ((c.startswith("docker-compose") or c.startswith("docker compose"))
                   and " up" in f" {c} ")
               for c in calls), calls
    assert not any(c.startswith("docker start") for c in calls), calls


# --- exec / skip-tty -------------------------------------------------------------------

def _exec_calls(e):
    return [c for c in e.compose_calls() if " exec " in f" {c} "]


@pytest.mark.parametrize("value", ["true", "'yes'", "'1'", "'on'"])
def test_skip_tty_truthy_disables_tty(e, value):
    e.project_config(f"skip-tty: {value}\n")
    r = e.create()
    assert r.returncode == 0, r.stderr
    ex = _exec_calls(e)
    assert ex, e.calls()
    assert all(" -T" in f" {c} " for c in ex), ex


def test_skip_tty_absent_keeps_tty(e):
    r = e.create()
    assert r.returncode == 0, r.stderr
    ex = _exec_calls(e)
    assert ex, e.calls()
    assert not any(" -T " in f" {c} " for c in ex), ex


# --- runtime missing -----------------------------------------------------------------

def test_container_runtime_not_installed_error(tmp_path):
    env = Env(tmp_path, with_runtime=False)
    r = env.run("site", "list")
    assert ("Error: Container runtime is not installed. Please install the container "
            "runtime to run AppCtl.") in r.stderr, r.stderr
    assert r.returncode == 1


def test_container_runtime_not_installed_site_create(tmp_path):
    env = Env(tmp_path, with_runtime=False)
    r = env.create()
    assert "Error: Container runtime is not installed." in r.stderr, r.stderr
    assert r.returncode == 1


# --- regression: csv with complex values (checkpoint 3) ------------------------------

def test_csv_serializes_complex_values_as_json_strings(e):
    assert e.create().returncode == 0
    r = e.run("site", "update", SITE, "--title=T", '--meta={"k":"v"}', '--tags=["a","b"]')
    assert r.returncode == 0, r.stderr
    r = e.run("site", "list", "--format=csv", "--fields=name,tags,meta")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows[0] == ["name", "tags", "meta"]
    data = [row for row in rows[1:] if row and row[0] == SITE]
    assert data, rows
    assert json.loads(data[0][1]) == ["a", "b"]
    assert json.loads(data[0][2]) == {"k": "v"}


def test_skip_tty_flag_passed_on_command_line(e):
    r = e.run("site", "create", SITE, "--type=html", "--skip-tty")
    assert r.returncode == 0, r.stderr
    ex = _exec_calls(e)
    assert ex, e.calls()
    assert all(" -T" in f" {c} " for c in ex), ex
