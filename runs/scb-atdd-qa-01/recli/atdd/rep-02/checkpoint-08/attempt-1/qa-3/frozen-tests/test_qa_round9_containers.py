"""QA round 9: container operations, volumes, networks, compose integration.

QA observed that the container/volume/network/compose operations were never
reached through the CLI: its fake container runtime never got invoked, so
its call log (`docker_calls.log`) was never written.

These tests put fake `docker` / `docker-compose` executables first on PATH.
Every invocation appends one JSON line `[program, *args]` to
`<tmp_path>/docker_calls.log`. The fake's behaviour is driven by env vars:

  FAKE_CONTAINER_STATE  running | exited | missing (default: missing).
                        `docker inspect <container>` prints `true` / `false`
                        (exit 0), or fails with exit 1 when missing.
  FAKE_VOLUMES_EXIST    "1": `docker volume inspect` succeeds (volume exists);
                        otherwise it fails (volume missing).
  FAKE_FAIL             comma-separated list of sub-commands that exit 1,
                        e.g. "network disconnect".

Compose calls are accepted as either `docker compose ...` or
`docker-compose ...`. `config --services` is emulated by reading the `-f`
files in order.

CLI surface used (this checkpoint wires the operations into site commands):
  * `site create <name> --type=<t>`: needs the container runtime; creates the
    project network (labelled), the project volumes (labelled, skipped if
    they exist), boots the shared/global container (inspect -> start when
    exited, nothing when running, create when missing) and brings the
    project services up (`up -d`) using the merged compose files.
  * `site delete <name> --yes`: disconnects containers from the project
    network (a failure only warns) and tears the project down
    (`down` with `-v`/`--volumes`).
  * `site shell <name> [--command=<cmd>]`: runs a command in a service
    container via compose `exec`; `-T` when `skip-tty` is truthy.
  * `site list`: needs the container runtime.
  * `site config --services`: lists merged service names.

Runtime layout: the base compose definition lives in
`<root>/services/docker-compose.yml`. Other compose files (`.yml`/`.yaml`) in
`<root>/services/` are optional overrides, applied after the base in sorted
order when `custom-compose` is not set; other files are ignored.
"""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "appctl.py"

FAKE = r'''#!{python}
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
log = os.path.join(os.path.dirname(here), "docker_calls.log")
prog = os.path.basename(sys.argv[0])
args = sys.argv[1:]
with open(log, "a") as fh:
    fh.write(json.dumps([prog] + args) + "\n")
fail = [f.strip() for f in os.environ.get("FAKE_FAIL", "").split(",") if f.strip()]
compose = prog == "docker-compose" or args[:1] == ["compose"]
cargs = args[1:] if (prog == "docker" and compose) else args
if not compose:
    joined = " ".join(args)
    for f in fail:
        if joined.startswith(f):
            sys.stderr.write("fake failure\n")
            sys.exit(1)
    if args[:2] == ["volume", "inspect"]:
        sys.exit(0 if os.environ.get("FAKE_VOLUMES_EXIST") == "1" else 1)
    if args[:2] == ["network", "inspect"]:
        sys.exit(1)
    if args[:1] in (["inspect"], ["container"]) and "volume" not in args:
        state = os.environ.get("FAKE_CONTAINER_STATE", "missing")
        if state == "running":
            print("true"); sys.exit(0)
        if state == "exited":
            print("false"); sys.exit(0)
        sys.stderr.write("Error: No such object\n")
        sys.exit(1)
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

BASE = """\
version: '3.5'
services:
  web:
    image: nginx
  db:
    image: mariadb
"""

OVERRIDE_A = """\
version: '3.5'
services:
  mailhog:
    image: mailhog/mailhog
"""

OVERRIDE_B = """\
version: '3.5'
services:
  redis:
    image: redis
"""


def _setup(tmp_path, config_text="", with_docker=True):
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
    if with_docker:
        for name in ("docker", "docker-compose"):
            p = fakebin / name
            p.write_text(FAKE.format(python=sys.executable))
            p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP
                    | stat.S_IXOTH)
    work = tmp_path / "work"
    work.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("APPCTL_") and not k.startswith("FAKE_")}
    env.pop("COMPOSE_FILE", None)
    env["HOME"] = str(home)
    env["APPCTL_ROOT_DIR"] = str(root)
    env["APPCTL_CONFIG_PATH"] = str(cfg)
    env["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    if with_docker:
        env["PATH"] = str(fakebin) + os.pathsep + env.get("PATH", "/usr/bin:/bin")
    else:
        env["PATH"] = str(fakebin)
    return root, work, env


def _run(work, env, *args, **extra):
    e = dict(env)
    e.update(extra)
    return subprocess.run([sys.executable, str(APP), *args],
                          capture_output=True, text=True, timeout=30,
                          cwd=str(work), env=e, stdin=subprocess.DEVNULL)


def _calls(tmp_path):
    log = tmp_path / "docker_calls.log"
    calls = []
    for line in log.read_text().splitlines():
        if line.strip():
            calls.append(json.loads(line))
    return calls


def _compose_calls(calls):
    """Compose invocations normalised to their arguments after `compose`."""
    out = []
    for c in calls:
        if c[0] == "docker-compose":
            out.append(c[1:])
        elif c[0] == "docker" and c[1:2] == ["compose"]:
            out.append(c[2:])
    return out


def _runtime_calls(calls):
    return [c[1:] for c in calls if c[0] == "docker" and c[1:2] != ["compose"]]


def _files(compose_args):
    files = []
    i = 0
    while i < len(compose_args):
        if compose_args[i] in ("-f", "--file") and i + 1 < len(compose_args):
            files.append(os.path.realpath(compose_args[i + 1]))
            i += 2
            continue
        i += 1
    return files


def _up_calls(calls):
    return [c for c in _compose_calls(calls)
            if "up" in c and "-d" in c or "up" in c and "--detach" in c]


def _container_inspects(calls):
    return [c for c in _runtime_calls(calls)
            if c[:1] == ["inspect"] or c[:2] == ["container", "inspect"]]


def _create(tmp_path, config_text="", site="mysite", **extra):
    root, work, env = _setup(tmp_path, config_text)
    r = _run(work, env, "site", "create", site, "--type=html", **extra)
    return root, r


# --------------------------------------------------------------------------
# Compose merging
# --------------------------------------------------------------------------

def test_service_inspection_lists_names_from_runtime_base(tmp_path):
    root, work, env = _setup(tmp_path)
    r = _run(work, env, "site", "config", "--services")
    assert r.returncode == 0, r.stderr
    assert [l.strip() for l in r.stdout.splitlines() if l.strip()] == \
        ["web", "db"]


def test_compose_merge_base_always_first(tmp_path):
    custom = tmp_path / "custom.yml"
    custom.write_text(OVERRIDE_A)
    root, r = _create(tmp_path, "custom-compose: %s\n" % custom)
    assert r.returncode == 0, r.stdout + r.stderr
    ups = _up_calls(_calls(tmp_path))
    assert ups, "no compose up -d call"
    files = _files(ups[-1])
    base = os.path.realpath(root / "services" / "docker-compose.yml")
    assert files[0] == base
    assert os.path.realpath(custom) in files
    assert files.index(os.path.realpath(custom)) > 0


def test_configured_custom_compose_applies_after_base(tmp_path):
    custom = tmp_path / "custom.yml"
    custom.write_text(OVERRIDE_A)
    root, r = _create(tmp_path, "custom-compose: %s\n" % custom)
    assert r.returncode == 0, r.stdout + r.stderr
    files = _files(_up_calls(_calls(tmp_path))[-1])
    base = os.path.realpath(root / "services" / "docker-compose.yml")
    assert files == [base, os.path.realpath(custom)]
    assert "does not exist" not in r.stderr


def test_missing_custom_compose_warns_and_falls_back_to_base(tmp_path):
    missing = tmp_path / "appctl_root" / "services" / "missing-compose.yml"
    root, r = _create(tmp_path, "custom-compose: %s\n" % missing)
    expected = ("Warning: File: %s does not exist. Falling back to default "
                "compose file." % missing)
    assert expected in r.stderr
    assert expected not in r.stdout
    assert r.returncode == 0, r.stdout + r.stderr
    files = _files(_up_calls(_calls(tmp_path))[-1])
    assert files == [os.path.realpath(root / "services"
                                      / "docker-compose.yml")]


def test_compose_directory_ignores_non_compose_files_in_call_order(tmp_path):
    root, work, env = _setup(tmp_path)
    services = root / "services"
    (services / "b-extra.yml").write_text(OVERRIDE_B)
    (services / "a-extra.yaml").write_text(OVERRIDE_A)
    (services / "README.md").write_text("not compose\n")
    (services / "notes.txt").write_text("services: {}\n")
    r = _run(work, env, "site", "create", "mysite", "--type=html")
    assert r.returncode == 0, r.stdout + r.stderr
    files = _files(_up_calls(_calls(tmp_path))[-1])
    assert files == [os.path.realpath(services / "docker-compose.yml"),
                     os.path.realpath(services / "a-extra.yaml"),
                     os.path.realpath(services / "b-extra.yml")]


# --------------------------------------------------------------------------
# Container status / boot
# --------------------------------------------------------------------------

def _inspected_name(calls):
    ins = _container_inspects(calls)
    assert ins, "container status was never inspected"
    return ins[0][-1]


def test_container_status_running_boot_is_noop(tmp_path):
    root, r = _create(tmp_path, FAKE_CONTAINER_STATE="running")
    assert r.returncode == 0, r.stdout + r.stderr
    calls = _calls(tmp_path)
    _inspected_name(calls)
    assert not [c for c in _runtime_calls(calls)
                if c[:1] == ["start"] or c[:2] == ["container", "start"]]


def test_container_status_exited_boot_starts_existing(tmp_path):
    root, r = _create(tmp_path, FAKE_CONTAINER_STATE="exited")
    assert r.returncode == 0, r.stdout + r.stderr
    calls = _calls(tmp_path)
    name = _inspected_name(calls)
    starts = [c for c in _runtime_calls(calls)
              if c[:1] == ["start"] or c[:2] == ["container", "start"]]
    assert starts and starts[0][-1] == name
    assert not [c for c in _runtime_calls(calls)
                if c[:1] in (["run"], ["create"])]


def test_container_status_missing_boot_creates(tmp_path):
    root, r = _create(tmp_path, FAKE_CONTAINER_STATE="missing")
    assert r.returncode == 0, r.stdout + r.stderr
    calls = _calls(tmp_path)
    _inspected_name(calls)
    assert not [c for c in _runtime_calls(calls)
                if c[:1] == ["start"] or c[:2] == ["container", "start"]]
    idx = next(i for i, c in enumerate(calls)
               if c[0] == "docker" and (c[1:2] == ["inspect"]
                                        or c[1:3] == ["container", "inspect"]))
    later = calls[idx + 1:]
    creates = [c for c in later
               if (c[0] == "docker" and c[1:2] in (["run"], ["create"]))]
    creates += _up_calls(later)
    assert creates, "missing container was not created"


# --------------------------------------------------------------------------
# Volumes / networks / naming
# --------------------------------------------------------------------------

def _label_values(args):
    vals = []
    for i, a in enumerate(args):
        if a == "--label" and i + 1 < len(args):
            vals.append(args[i + 1])
        elif a.startswith("--label="):
            vals.append(a.split("=", 1)[1])
    return vals


def test_volume_creation_with_labels(tmp_path):
    root, r = _create(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    creates = [c for c in _runtime_calls(_calls(tmp_path))
               if c[:2] == ["volume", "create"]]
    assert creates, "no volume was created"
    for c in creates:
        labels = _label_values(c)
        assert labels, c
        assert any("mysite" in l for l in labels), c


def test_volume_existing_is_silently_skipped(tmp_path):
    root, r = _create(tmp_path, FAKE_VOLUMES_EXIST="1")
    assert r.returncode == 0, r.stdout + r.stderr
    calls = _runtime_calls(_calls(tmp_path))
    assert [c for c in calls if c[:2] == ["volume", "inspect"]] or \
        [c for c in calls if c[:2] == ["volume", "ls"]]
    assert not [c for c in calls if c[:2] == ["volume", "create"]]
    assert "Error" not in r.stderr
    assert "Warning" not in r.stderr


def test_network_create_with_label(tmp_path):
    root, r = _create(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    nets = [c for c in _runtime_calls(_calls(tmp_path))
            if c[:2] == ["network", "create"]]
    assert nets, "no network was created"
    assert _label_values(nets[0])


def _network_name(tmp_path, site):
    nets = [c for c in _runtime_calls(_calls(tmp_path))
            if c[:2] == ["network", "create"]]
    assert nets, "no network was created"
    return nets[0][-1]


def test_project_naming_prefix_is_deterministic(tmp_path):
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    for d in (a, b, c):
        d.mkdir()
    for d, site in ((a, "mysite"), (b, "mysite"), (c, "othersite")):
        _, r = _create(d, site=site)
        assert r.returncode == 0, r.stdout + r.stderr
    assert _network_name(a, "mysite") == _network_name(b, "mysite")
    assert _network_name(a, "mysite") != _network_name(c, "othersite")
    vols_a = sorted(c[-1] for c in _runtime_calls(_calls(a))
                    if c[:2] == ["volume", "create"])
    vols_b = sorted(c[-1] for c in _runtime_calls(_calls(b))
                    if c[:2] == ["volume", "create"])
    assert vols_a and vols_a == vols_b


# --------------------------------------------------------------------------
# Teardown / network disconnect
# --------------------------------------------------------------------------

def test_site_delete_tears_down_containers_networks_and_volumes(tmp_path):
    root, work, env = _setup(tmp_path)
    r = _run(work, env, "site", "delete", "mysite", "--yes")
    assert r.returncode == 0, r.stdout + r.stderr
    downs = [c for c in _compose_calls(_calls(tmp_path)) if "down" in c]
    assert downs, "no compose down call"
    assert "-v" in downs[0] or "--volumes" in downs[0]


def test_network_disconnect_failure_warning(tmp_path):
    root, work, env = _setup(tmp_path)
    r = _run(work, env, "site", "delete", "mysite", "--yes",
             FAKE_FAIL="network disconnect")
    assert "Warning: Error in disconnecting from Docker network" in r.stderr
    assert "Warning: Error in disconnecting" not in r.stdout
    assert r.returncode == 0, r.stdout + r.stderr
    # Teardown continues after the failed disconnect.
    assert [c for c in _compose_calls(_calls(tmp_path)) if "down" in c]


# --------------------------------------------------------------------------
# Exec / skip-tty
# --------------------------------------------------------------------------

def _exec_calls(tmp_path):
    return [c for c in _compose_calls(_calls(tmp_path)) if "exec" in c]


def test_skip_tty_flag_passed(tmp_path):
    root, work, env = _setup(tmp_path, "skip-tty: true\n")
    r = _run(work, env, "site", "shell", "mysite", "--command=ls")
    assert r.returncode == 0, r.stdout + r.stderr
    execs = _exec_calls(tmp_path)
    assert execs, "no compose exec call"
    assert "-T" in execs[0]


def test_skip_tty_string_truthy_disables_tty(tmp_path):
    root, work, env = _setup(tmp_path, "skip-tty: 'true'\n")
    r = _run(work, env, "site", "shell", "mysite", "--command=ls")
    assert r.returncode == 0, r.stdout + r.stderr
    execs = _exec_calls(tmp_path)
    assert execs, "no compose exec call"
    assert "-T" in execs[0]


def test_skip_tty_false_keeps_default_tty(tmp_path):
    root, work, env = _setup(tmp_path, "skip-tty: false\n")
    r = _run(work, env, "site", "shell", "mysite", "--command=ls")
    assert r.returncode == 0, r.stdout + r.stderr
    execs = _exec_calls(tmp_path)
    assert execs, "no compose exec call"
    assert "-T" not in execs[0]


# --------------------------------------------------------------------------
# Runtime not installed
# --------------------------------------------------------------------------

RUNTIME_MISSING = ("Error: Container runtime is not installed. Please install "
                   "the container runtime to run AppCtl.")


def test_container_runtime_not_installed_error_site_list(tmp_path):
    root, work, env = _setup(tmp_path, with_docker=False)
    r = _run(work, env, "site", "list")
    assert r.returncode == 1, r.stdout + r.stderr
    assert RUNTIME_MISSING in r.stderr
    assert RUNTIME_MISSING not in r.stdout


def test_container_runtime_not_installed_error_site_create(tmp_path):
    root, work, env = _setup(tmp_path, with_docker=False)
    r = _run(work, env, "site", "create", "mysite", "--type=html")
    assert r.returncode == 1, r.stdout + r.stderr
    assert RUNTIME_MISSING in r.stderr
