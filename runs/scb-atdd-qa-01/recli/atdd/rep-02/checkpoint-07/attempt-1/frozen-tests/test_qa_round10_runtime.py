"""QA round 10 (container operations checkpoint, QA round 2).

What QA's report tells us about its scenarios:

* Its fake container runtime logs each invocation as one space-joined line
  (`docker network inspect testexamplecom`) in `<tmp>/docker_calls.log`, and
  by default every call succeeds with no output.
* Compose operations are expected through the standalone `docker-compose`
  executable (`'docker-compose' in <log>` for create and delete).
* Several scenarios never reached the runtime at all (log file never
  written). The configuration parameters `skip-tty` and `custom-compose` are
  only read from the config file; given on the command line
  (`--skip-tty`, `--custom-compose=<path>`) the tool rejects them as unknown
  parameters and exits before running anything.
* `site config --services` parses YAML locally and never asks the compose
  tool, so the merged file order cannot be observed in the call log.
* With an all-success runtime, `network inspect` succeeding was taken as
  "network exists" and the labelled `network create` was never issued.
* `site create` never connects the project network to a container, so a
  failing `network connect` produced no error.
* A runtime that answers `docker inspect` with the textual state
  (`running` / `exited`) was treated as exited and restarted.
* checkpoint-4 regression "exit code negative 1 warning": `site list` now
  depends on the container runtime, yet a runtime process ending with exit
  code -1 produced no warning (the runtime was never spawned).
"""
import os
import signal
import stat
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "appctl.py"
SITE = "test.example.com"

FAKE = r'''#!{python}
import os, signal, sys
here = os.path.dirname(os.path.abspath(__file__))
log = os.path.join(os.path.dirname(here), "docker_calls.log")
prog = os.path.basename(sys.argv[0])
args = sys.argv[1:]
with open(log, "a") as fh:
    fh.write(" ".join([prog] + args) + "\n")
if os.environ.get("FAKE_SIGHUP") == "1" and prog == "docker":
    os.kill(os.getpid(), signal.SIGHUP)
fail = [f.strip() for f in os.environ.get("FAKE_FAIL", "").split(",")
        if f.strip()]
joined = " ".join(args)
for f in fail:
    if joined.startswith(f):
        sys.stderr.write("fake failure\n")
        sys.exit(1)
compose = prog == "docker-compose" or args[:1] == ["compose"]
cargs = args[1:] if (prog == "docker" and compose) else args
state = os.environ.get("FAKE_STATE")
if not compose:
    if state and (args[:1] == ["inspect"] or args[:2] == ["container", "inspect"]
                  or args[:1] == ["ps"] or args[:2] == ["container", "ls"]):
        if state == "missing":
            sys.stderr.write("Error: No such object\n")
            sys.exit(1)
        print(state)
    sys.exit(0)
if "config" in cargs and "--services" in cargs:
    import yaml
    files = []
    i = 0
    while i < len(cargs):
        if cargs[i] in ("-f", "--file") and i + 1 < len(cargs):
            files.append(cargs[i + 1]); i += 2; continue
        i += 1
    names = []
    for f in files:
        with open(f) as fh:
            data = yaml.safe_load(fh) or {{}}
        for n in (data.get("services") or {{}}):
            if n not in names:
                names.append(n)
    for n in names:
        print(n)
sys.exit(0)
'''

BASE = "version: '3.5'\nservices:\n  web:\n    image: nginx\n  db:\n    image: mariadb\n"
OVERRIDE_A = "version: '3.5'\nservices:\n  mailhog:\n    image: mailhog/mailhog\n"
OVERRIDE_B = "version: '3.5'\nservices:\n  redis:\n    image: redis\n"


def _setup(tmp_path, config_text=""):
    root = tmp_path / "appctl_root"
    (root / "config").mkdir(parents=True)
    (root / "services").mkdir()
    (root / "services" / "docker-compose.yml").write_text(BASE)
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
    work = tmp_path / "work"
    work.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("APPCTL_") and not k.startswith("FAKE_")}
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
                          capture_output=True, text=True, timeout=30,
                          cwd=str(work), env=e, stdin=subprocess.DEVNULL)


def _log(tmp_path):
    p = tmp_path / "docker_calls.log"
    assert p.exists(), "the container runtime was never invoked"
    return [l.split(" ") for l in p.read_text().splitlines() if l.strip()]


def _dc(calls):
    """Calls made through the standalone `docker-compose` executable."""
    return [c[1:] for c in calls if c[0] == "docker-compose"]


def _files(args):
    out = []
    for i, a in enumerate(args):
        if a in ("-f", "--file") and i + 1 < len(args):
            out.append(os.path.realpath(args[i + 1]))
    return out


def _ups(calls):
    return [c for c in _dc(calls) if "up" in c and ("-d" in c or "--detach" in c)]


def _create(tmp_path, *extra_args, config_text="", **env_extra):
    root, work, env = _setup(tmp_path, config_text)
    r = _run(work, env, "site", "create", SITE, "--type=html", *extra_args,
             **env_extra)
    return root, r


# --------------------------------------------------------------------------
# docker-compose executable
# --------------------------------------------------------------------------

def test_boot_missing_container_creates_through_docker_compose(tmp_path):
    root, r = _create(tmp_path, FAKE_STATE="missing")
    assert r.returncode == 0, r.stdout + r.stderr
    ups = _ups(_log(tmp_path))
    assert ups, "no `docker-compose ... up -d` call"


def test_site_delete_tears_down_through_docker_compose(tmp_path):
    root, work, env = _setup(tmp_path)
    r = _run(work, env, "site", "delete", SITE, "--yes")
    assert r.returncode == 0, r.stdout + r.stderr
    downs = [c for c in _dc(_log(tmp_path)) if "down" in c]
    assert downs, "no `docker-compose ... down` call"
    assert "-v" in downs[0] or "--volumes" in downs[0]


def test_project_naming_prefix_used_for_compose_project(tmp_path):
    root, r = _create(tmp_path, FAKE_STATE="missing")
    assert r.returncode == 0, r.stdout + r.stderr
    calls = _log(tmp_path)
    nets = [c for c in calls if c[:3] == ["docker", "network", "create"]]
    assert nets
    prefix = nets[0][-1]
    assert any("-p" in c and c[c.index("-p") + 1] == prefix
               for c in _dc(calls)), calls


# --------------------------------------------------------------------------
# custom-compose / skip-tty given on the command line
# --------------------------------------------------------------------------

def test_custom_compose_flag_applies_after_base(tmp_path):
    custom = tmp_path / "custom.yml"
    custom.write_text(OVERRIDE_A)
    root, r = _create(tmp_path, "--custom-compose=%s" % custom,
                      FAKE_STATE="missing")
    assert r.returncode == 0, r.stdout + r.stderr
    ups = _ups(_log(tmp_path))
    assert ups
    assert _files(ups[-1]) == [
        os.path.realpath(root / "services" / "docker-compose.yml"),
        os.path.realpath(custom)]


def test_custom_compose_flag_missing_warns_and_falls_back(tmp_path):
    missing = tmp_path / "appctl_root" / "services" / "missing-compose.yml"
    root, r = _create(tmp_path, "--custom-compose=%s" % missing,
                      FAKE_STATE="missing")
    expected = ("Warning: File: %s does not exist. Falling back to default "
                "compose file." % missing)
    assert expected in r.stderr, r.stdout + r.stderr
    assert r.returncode == 0, r.stdout + r.stderr
    ups = _ups(_log(tmp_path))
    assert ups
    assert _files(ups[-1]) == [
        os.path.realpath(root / "services" / "docker-compose.yml")]


def _exec_calls(tmp_path):
    return [c for c in _dc(_log(tmp_path)) if "exec" in c]


def test_skip_tty_flag_disables_tty(tmp_path):
    root, work, env = _setup(tmp_path)
    r = _run(work, env, "site", "shell", SITE, "--command=ls", "--skip-tty")
    assert r.returncode == 0, r.stdout + r.stderr
    execs = _exec_calls(tmp_path)
    assert execs, "no `docker-compose exec` call"
    assert "-T" in execs[0]


def test_skip_tty_flag_string_truthy_disables_tty(tmp_path):
    root, work, env = _setup(tmp_path)
    r = _run(work, env, "site", "shell", SITE, "--command=ls",
             "--skip-tty=true")
    assert r.returncode == 0, r.stdout + r.stderr
    execs = _exec_calls(tmp_path)
    assert execs, "no `docker-compose exec` call"
    assert "-T" in execs[0]


# --------------------------------------------------------------------------
# site config --services goes through the compose tool
# --------------------------------------------------------------------------

def test_site_config_services_uses_compose_with_ordered_files(tmp_path):
    root, work, env = _setup(tmp_path)
    services = root / "services"
    (services / "b-extra.yml").write_text(OVERRIDE_B)
    (services / "a-extra.yaml").write_text(OVERRIDE_A)
    (services / "README.md").write_text("not compose\n")
    (services / "notes.txt").write_text("services: {}\n")
    r = _run(work, env, "site", "config", "--services")
    assert r.returncode == 0, r.stdout + r.stderr
    cfg = [c for c in _dc(_log(tmp_path)) if "config" in c and "--services" in c]
    assert cfg, "no `docker-compose ... config --services` call"
    assert _files(cfg[0]) == [os.path.realpath(services / "docker-compose.yml"),
                              os.path.realpath(services / "a-extra.yaml"),
                              os.path.realpath(services / "b-extra.yml")]
    assert [l.strip() for l in r.stdout.splitlines() if l.strip()] == \
        ["web", "db", "mailhog", "redis"]


def test_site_config_services_custom_compose_after_base(tmp_path):
    custom = tmp_path / "custom.yml"
    custom.write_text(OVERRIDE_A)
    root, work, env = _setup(tmp_path, "custom-compose: %s\n" % custom)
    r = _run(work, env, "site", "config", "--services")
    assert r.returncode == 0, r.stdout + r.stderr
    cfg = [c for c in _dc(_log(tmp_path)) if "config" in c and "--services" in c]
    assert cfg, "no `docker-compose ... config --services` call"
    files = _files(cfg[0])
    assert files[0] == os.path.realpath(root / "services" / "docker-compose.yml")
    assert files[-1] == os.path.realpath(custom)


# --------------------------------------------------------------------------
# Networks
# --------------------------------------------------------------------------

def test_network_create_with_label_on_all_success_runtime(tmp_path):
    root, r = _create(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    nets = [c for c in _log(tmp_path) if c[:3] == ["docker", "network", "create"]]
    assert nets, "no labelled `docker network create` call"
    assert "--label" in nets[0] or any(a.startswith("--label=") for a in nets[0])


def test_network_connect_failure_reports_error(tmp_path):
    root, r = _create(tmp_path, FAKE_STATE="missing",
                      FAKE_FAIL="network connect")
    calls = _log(tmp_path)
    connects = [c for c in calls if c[:3] == ["docker", "network", "connect"]]
    assert connects, "project network was never connected to a container"
    container = connects[0][-1]
    assert ("There was some error connecting to %s." % container) in \
        r.stdout + r.stderr


# --------------------------------------------------------------------------
# Container status reported as text
# --------------------------------------------------------------------------

def _starts(calls):
    return [c for c in calls if c[:2] == ["docker", "start"]
            or c[:3] == ["docker", "container", "start"]]


def test_container_status_running_text_is_noop(tmp_path):
    root, r = _create(tmp_path, FAKE_STATE="running")
    assert r.returncode == 0, r.stdout + r.stderr
    calls = _log(tmp_path)
    assert [c for c in calls if c[1:2] == ["inspect"] or c[1:3] == ["container", "inspect"]
            or c[1:2] == ["ps"]], "container status never inspected"
    assert not _starts(calls), "running container was started again"


def test_container_status_exited_text_starts(tmp_path):
    root, r = _create(tmp_path, FAKE_STATE="exited")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _starts(_log(tmp_path)), "exited container was not started"


# --------------------------------------------------------------------------
# checkpoint-4 regression: exit code -1 warning
# --------------------------------------------------------------------------

@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="POSIX only")
def test_runtime_process_exit_code_minus_one_warns_on_site_list(tmp_path):
    # The fake runtime dies from signal 1, which the spawner sees as exit
    # code -1: the non-halting signal-handling warning must appear while the
    # table is still printed.
    root, work, env = _setup(tmp_path)
    r = _run(work, env, "site", "list", FAKE_SIGHUP="1")
    assert "Format: table" in r.stdout, r.stdout + r.stderr
    assert "Warning" in r.stderr, r.stderr
