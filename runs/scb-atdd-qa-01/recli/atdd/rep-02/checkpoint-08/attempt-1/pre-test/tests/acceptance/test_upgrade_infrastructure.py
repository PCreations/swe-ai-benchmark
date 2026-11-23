"""Version upgrade infrastructure (checkpoint: upgrade orchestration).

Black-box conventions used here (kept as implementation-neutral as possible):

* The tool version is written to persistent state, i.e. the SQLite store
  under `<APPCTL_ROOT_DIR>/db/`. After a run, some row of the `options`
  table holds the current tool version (as printed by `cli version`).
  A "version change" is simulated by rewriting that value to an older
  version before the next run.
* A fake container runtime (`docker` / `docker-compose` first on PATH) logs
  every invocation as one space-joined line. It reports no local images (so
  every image managed by the tool needs to be pulled on upgrade), and
  reports its data root directory through `docker info`.
* Failures are injected with environment variables read by the fake:
  FAKE_FAIL_PULL=1 makes every pull fail, FAKE_FAIL_PRUNE=1 makes every
  prune / image removal / network removal fail, FAKE_DATA_ROOT sets the
  reported runtime data root directory.
"""
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "appctl.py"
SQLITE_HEADER = b"SQLite format 3\x00"
OLD_VERSION = "0.0.1"
GiB = 1024 ** 3

UPGRADE_ERR = "Error: There was some error while migrating. Please check logs."
PULL_ERR_RE = re.compile(
    r"Unable to pull (\S+)\. Please check logs for more details\.")

FAKE = r'''#!{python}
import json, os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
base = os.path.dirname(here)
log = os.path.join(base, "docker_calls.log")
prog = os.path.basename(sys.argv[0])
args = sys.argv[1:]
with open(log, "a") as fh:
    fh.write(" ".join([prog] + args) + "\n")
compose = prog == "docker-compose" or args[:1] == ["compose"]
cargs = args[1:] if (prog == "docker" and compose) else args
if compose:
    if cargs[:1] == ["version"] or "--version" in cargs or "-v" in cargs:
        print("2.99.0" if "--short" in cargs else
              "Docker Compose version v2.99.0")
    sys.exit(0)
is_pull = "pull" in args[:2]
if is_pull:
    # Detect concurrent pulls: a marker file exists while a pull runs.
    marker = os.path.join(base, "pull_in_progress")
    if os.path.exists(marker):
        with open(os.path.join(base, "pull_overlap"), "a") as fh:
            fh.write(" ".join(args) + "\n")
    open(marker, "w").close()
    time.sleep(0.2)
    os.remove(marker)
    if os.environ.get("FAKE_FAIL_PULL") == "1":
        sys.stderr.write("fake pull failure\n")
        sys.exit(1)
    sys.exit(0)
removal = ("prune" in args[:3] or args[:1] == ["rmi"]
           or args[:2] in (["image", "rm"], ["network", "rm"]))
if removal and os.environ.get("FAKE_FAIL_PRUNE") == "1":
    sys.stderr.write("fake prune failure\n")
    sys.exit(1)
if args[:1] == ["info"] or args[:2] == ["system", "info"]:
    root = os.environ.get("FAKE_DATA_ROOT", base)
    if any("json" in a for a in args):
        print(json.dumps({{"DockerRootDir": root}}))
    elif any("DockerRootDir" in a for a in args):
        print(root)
    else:
        print(" Docker Root Dir: " + root)
    sys.exit(0)
if args[:1] == ["inspect"] or args[:2] in (["image", "inspect"],
                                           ["container", "inspect"]):
    sys.stderr.write("Error: No such object\n")
    sys.exit(1)
if args[:1] == ["version"] or args[:1] == ["--version"]:
    print("Docker version 99.0.0, build fake")
    sys.exit(0)
sys.exit(0)
'''


def _setup(tmp_path):
    root = tmp_path / "appctl_root"
    (root / "config").mkdir(parents=True)
    cfg = root / "config" / "config.yml"
    cfg.write_text("locale: en_US\ninstaller_version: stable\n")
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
                          capture_output=True, text=True, timeout=50,
                          cwd=str(work), env=e, stdin=subprocess.DEVNULL)


def _calls(tmp_path):
    p = tmp_path / "docker_calls.log"
    if not p.exists():
        return []
    return [l.split(" ") for l in p.read_text().splitlines() if l.strip()]


def _clear_log(tmp_path):
    p = tmp_path / "docker_calls.log"
    if p.exists():
        p.unlink()


def _pulls(calls):
    return [c for c in calls if c[0] == "docker" and "pull" in c[1:3]]


def _image_prunes(calls):
    out = []
    for c in calls:
        a = c[1:]
        if c[0] != "docker":
            continue
        if (a[:2] == ["image", "prune"] or a[:1] == ["rmi"]
                or a[:2] == ["image", "rm"]):
            out.append(c)
    return out


def _network_prunes(calls):
    return [c for c in calls if c[0] == "docker"
            and c[1:3] in (["network", "prune"], ["network", "rm"])]


def _db(root):
    d = root / "db"
    files = sorted(p for p in d.iterdir()
                   if p.is_file() and p.read_bytes()[:16] == SQLITE_HEADER)
    assert len(files) == 1, files
    return files[0]


def _options(root):
    con = sqlite3.connect(str(_db(root)))
    try:
        return dict(con.execute("SELECT key, value FROM options"))
    finally:
        con.close()


def _tool_version(work, env):
    r = _run(work, env, "cli", "version")
    assert r.returncode == 0, r.stdout + r.stderr
    m = re.match(r"appctl (\S+)", r.stdout)
    assert m, r.stdout
    return m.group(1)


def _version_keys(root, version):
    return sorted(k for k, v in _options(root).items() if v == version)


def _installed(tmp_path):
    """Fresh install, then simulate an older recorded tool version."""
    root, work, env = _setup(tmp_path)
    version = _tool_version(work, env)
    keys = _version_keys(root, version)
    assert keys, ("tool version %r not written to the options table: %r"
                  % (version, _options(root)))
    con = sqlite3.connect(str(_db(root)))
    try:
        for k in keys:
            con.execute("UPDATE options SET value = ? WHERE key = ?",
                        (OLD_VERSION, k))
        con.commit()
    finally:
        con.close()
    _clear_log(tmp_path)
    return root, work, env, version, keys


# --------------------------------------------------------------------------
# Version tracking
# --------------------------------------------------------------------------

def test_tool_version_written_to_persistent_state(tmp_path):
    root, work, env = _setup(tmp_path)
    version = _tool_version(work, env)
    assert _version_keys(root, version), _options(root)


def test_version_change_runs_upgrade_and_records_new_version(tmp_path):
    root, work, env, version, keys = _installed(tmp_path)
    r = _run(work, env, "cli", "version")
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.startswith("appctl ")
    opts = _options(root)
    for k in keys:
        assert opts[k] == version, opts
    assert OLD_VERSION not in opts.values(), opts


def test_version_change_pulls_images(tmp_path):
    root, work, env, version, keys = _installed(tmp_path)
    r = _run(work, env, "cli", "version")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _pulls(_calls(tmp_path)), _calls(tmp_path)


def test_unchanged_version_does_not_upgrade(tmp_path):
    root, work, env = _setup(tmp_path)
    version = _tool_version(work, env)
    before = _options(root)
    _clear_log(tmp_path)
    r = _run(work, env, "cli", "version")
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stderr == ""
    calls = _calls(tmp_path)
    assert _pulls(calls) == [], calls
    assert _image_prunes(calls) == [], calls
    assert _network_prunes(calls) == [], calls
    assert _options(root) == before


def test_image_pulls_are_sequential(tmp_path):
    root, work, env, version, keys = _installed(tmp_path)
    r = _run(work, env, "cli", "version")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _pulls(_calls(tmp_path))
    assert not (tmp_path / "pull_overlap").exists(), \
        (tmp_path / "pull_overlap").read_text()


def test_upgrade_calls_are_deterministic(tmp_path):
    seqs = []
    for i in range(2):
        sub = tmp_path / ("r%d" % i)
        sub.mkdir()
        root, work, env, version, keys = _installed(sub)
        r = _run(work, env, "cli", "version")
        assert r.returncode == 0, r.stdout + r.stderr
        norm = [" ".join(c).replace(str(sub), "<T>") for c in _calls(sub)]
        seqs.append(([" ".join(c) for c in _pulls(_calls(sub))], norm,
                     r.stdout))
    assert seqs[0] == seqs[1]


# --------------------------------------------------------------------------
# Image pull failure
# --------------------------------------------------------------------------

def test_pull_failure_reports_error_and_exits_1(tmp_path):
    root, work, env, version, keys = _installed(tmp_path)
    r = _run(work, env, "cli", "version", FAKE_FAIL_PULL="1")
    assert r.returncode == 1, r.stdout + r.stderr
    m = PULL_ERR_RE.search(r.stderr)
    assert m, r.stderr
    image = m.group(1)
    pulls = _pulls(_calls(tmp_path))
    assert pulls, _calls(tmp_path)
    assert any(image in " ".join(c) for c in pulls), (image, pulls)
    assert UPGRADE_ERR in r.stderr, r.stderr


def test_pull_failure_keeps_old_version_and_skips_finalization(tmp_path):
    root, work, env, version, keys = _installed(tmp_path)
    r = _run(work, env, "cli", "version", FAKE_FAIL_PULL="1")
    assert r.returncode == 1, r.stdout + r.stderr
    opts = _options(root)
    for k in keys:
        assert opts[k] == OLD_VERSION, opts
    calls = _calls(tmp_path)
    assert _image_prunes(calls) == [], calls
    assert _network_prunes(calls) == [], calls


def test_pull_failure_then_retry_succeeds(tmp_path):
    root, work, env, version, keys = _installed(tmp_path)
    r = _run(work, env, "cli", "version", FAKE_FAIL_PULL="1")
    assert r.returncode == 1, r.stdout + r.stderr
    _clear_log(tmp_path)
    r = _run(work, env, "cli", "version")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _pulls(_calls(tmp_path))
    opts = _options(root)
    for k in keys:
        assert opts[k] == version, opts


# --------------------------------------------------------------------------
# Post-upgrade finalization
# --------------------------------------------------------------------------

def test_upgrade_prunes_old_images_and_networks(tmp_path):
    root, work, env, version, keys = _installed(tmp_path)
    r = _run(work, env, "cli", "version")
    assert r.returncode == 0, r.stdout + r.stderr
    calls = _calls(tmp_path)
    assert _image_prunes(calls), calls
    assert _network_prunes(calls), calls
    # Cleanup happens after the images were pulled.
    first_pull = calls.index(_pulls(calls)[0])
    assert calls.index(_image_prunes(calls)[-1]) > first_pull
    assert calls.index(_network_prunes(calls)[-1]) > first_pull


def test_prune_failures_are_not_fatal(tmp_path):
    root, work, env, version, keys = _installed(tmp_path)
    r = _run(work, env, "cli", "version", FAKE_FAIL_PRUNE="1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.startswith("appctl ")
    assert UPGRADE_ERR not in r.stderr
    opts = _options(root)
    for k in keys:
        assert opts[k] == version, opts


# --------------------------------------------------------------------------
# Disk space requirement (runtime data root)
# --------------------------------------------------------------------------

def _small_filesystem_dir():
    for p in ("/dev", "/proc", "/sys", "/dev/shm", "/run"):
        try:
            s = os.statvfs(p)
        except OSError:
            continue
        if os.path.isdir(p) and s.f_bavail * s.f_frsize < 5 * GiB:
            return p
    return None


def test_insufficient_runtime_disk_space_aborts_before_mutation(tmp_path):
    small = _small_filesystem_dir()
    if small is None:
        pytest.skip("no filesystem with less than 5 GiB free available")
    s = os.statvfs(str(tmp_path))
    if s.f_bavail * s.f_frsize < 6 * GiB:
        pytest.skip("not enough disk space for the success-path setup")
    root, work, env, version, keys = _installed(tmp_path)
    before = _options(root)
    r = _run(work, env, "cli", "version", FAKE_DATA_ROOT=small)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "5GB" in r.stderr, r.stderr
    calls = _calls(tmp_path)
    assert _pulls(calls) == [], calls
    assert _image_prunes(calls) == [], calls
    assert _network_prunes(calls) == [], calls
    assert _options(root) == before
