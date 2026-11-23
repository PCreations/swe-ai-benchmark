"""QA round 17 (system requirements / CLI management checkpoint, round 3).

What QA's report tells us:

* Backoff: with a runtime whose client answers `--version` but whose
  daemon query (`info`) fails, the command finished in ~0.5 s: no retry /
  backoff happened because the version query was taken as "responsive".
  Responsiveness must be judged by the daemon (`info`) query, retried with
  bounded backoff (QA asserts >= 1 s elapsed).
* All attempts failing: the error printed was the first-run upgrade's
  `Unable to pull ...` instead of the runtime-availability error. A runtime
  whose `info` query fails (in every form) cannot have its images observed
  or pulled; the system-requirement error must be reported.
* checkpoint-4 regression: a runtime failing every command made a plain
  invocation fail with `Unable to pull ...` / `error while migrating`.
* `cli cmd-dump`: QA indexes the top-level JSON by key: the dump is a JSON
  object (the root command) with its `subcommands` list.
* `cli info` list format: the version line is labelled like the other
  tool-specific lines (`appctl root dir`, `appctl packages dir`):
  `appctl version: <version>`; OS stays the first line.
"""
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "appctl.py"

FAKE = r'''#!{python}
import os, sys
here = os.path.dirname(os.path.abspath(__file__))
log = os.path.join(os.path.dirname(here), "docker_calls.log")
prog = os.path.basename(sys.argv[0])
args = sys.argv[1:]
with open(log, "a") as fh:
    fh.write(" ".join([prog] + args) + "\n")
mode = os.environ.get("FAKE_MODE", "")
if mode == "allfail":
    sys.stderr.write("error: something went wrong\n")
    sys.exit(1)
if prog == "docker-compose" or args[:1] == ["compose"]:
    if "version" in args:
        print("2.99.0")
    sys.exit(0)
if args[:1] in (["--version"], ["version"], ["-v"]):
    print("Docker version 99.0.0, build fake")
    sys.exit(0)
if mode == "noinfo" and args[:1] == ["info"]:
    sys.stderr.write("error: something went wrong\n")
    sys.exit(1)
sys.exit(0)
'''


def _setup(tmp_path):
    root = tmp_path / "appctl_root"
    root.mkdir()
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
    env["HOME"] = str(home)
    env["APPCTL_ROOT_DIR"] = str(root)
    env["APPCTL_CACHE_DIR"] = str(tmp_path / "cache")
    env["APPCTL_DISABLE_AUTO_CHECK_UPDATE"] = "1"
    env["PATH"] = str(fakebin) + os.pathsep + env.get("PATH", "/usr/bin:/bin")
    return work, env


def _run(work, env, *args, **extra):
    e = dict(env)
    e.update(extra)
    return subprocess.run([sys.executable, str(APP), *args],
                          capture_output=True, text=True, timeout=50,
                          cwd=str(work), env=e, stdin=subprocess.DEVNULL)


# --------------------------------------------------------------------------
# System requirement checks
# --------------------------------------------------------------------------

FAIL_FIRST = r'''#!{python}
import json, os, sys, time
state = os.environ["BACKOFF_STATE"]
calls = []
if os.path.exists(state):
    with open(state) as fh:
        calls = json.load(fh)
calls.append([time.time()] + sys.argv[1:])
with open(state, "w") as fh:
    json.dump(calls, fh)
if len(calls) == 1:
    sys.stderr.write("error: runtime not ready\n")
    sys.exit(1)
if any("version" in a for a in sys.argv[1:]):
    print("2.99.0" if "--short" in sys.argv else "Docker version 99.0.0")
sys.exit(0)
'''


def test_sysreq_backoff_on_first_run(tmp_path):
    """QA's runtime fails its first invocation only. On a first run, the
    system requirement check is the first thing to query the runtime (the
    first-run setup must not consume the failure), so the check retries
    after a backoff of at least one second and then succeeds."""
    work, env = _setup(tmp_path)
    state = tmp_path / "backoff_state.json"
    for name in ("docker", "docker-compose"):
        p = tmp_path / "fakebin" / name
        p.write_text(FAIL_FIRST.format(python=sys.executable))
    start = time.monotonic()
    r = _run(work, env, "site", "list", BACKOFF_STATE=str(state))
    elapsed = time.monotonic() - start
    calls = json.loads(state.read_text()) if state.exists() else []
    assert r.returncode == 0, r.stdout + r.stderr
    assert elapsed >= 1, elapsed
    assert len(calls) >= 2, calls
    assert calls[1][0] - calls[0][0] >= 1.0, calls
    assert "Unable to pull" not in r.stderr, r.stderr


def test_sysreq_all_attempts_fail_reports_runtime_error(tmp_path):
    work, env = _setup(tmp_path)
    r = _run(work, env, "site", "list", FAKE_MODE="allfail")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "runtime" in r.stderr.lower(), r.stderr
    assert "Unable to pull" not in r.stderr, r.stderr
    assert "error while migrating" not in r.stderr, r.stderr


def test_failing_runtime_does_not_break_plain_invocation(tmp_path):
    work, env = _setup(tmp_path)
    r = _run(work, env, FAKE_MODE="allfail")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "SYNOPSIS" in r.stdout, r.stdout
    assert "Unable to pull" not in r.stderr, r.stderr


# --------------------------------------------------------------------------
# cli cmd-dump / cli info
# --------------------------------------------------------------------------

def test_cmd_dump_is_root_object_with_sorted_subcommands(tmp_path):
    work, env = _setup(tmp_path)
    r = _run(work, env, "cli", "cmd-dump")
    assert r.returncode == 0, r.stdout + r.stderr
    data = json.loads(r.stdout)
    assert isinstance(data, dict), type(data)
    for key in ("name", "description", "longdesc", "subcommands"):
        assert key in data, data.keys()
    names = [c["name"] for c in data["subcommands"]]
    assert "cli" in names and "site" in names, names
    assert names == sorted(names), names
    cli = next(c for c in data["subcommands"] if c["name"] == "cli")
    sub = [c["name"] for c in cli["subcommands"]]
    assert sub == sorted(sub), sub
    version = next(c for c in cli["subcommands"] if c["name"] == "version")
    assert "synopsis" in version


def test_cli_info_list_labels_and_order(tmp_path):
    work, env = _setup(tmp_path)
    v = _run(work, env, "cli", "version").stdout.strip().split()[-1]
    r = _run(work, env, "cli", "info")
    assert r.returncode == 0, r.stdout + r.stderr
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    assert lines[0].startswith("OS"), lines
    assert any(l.lower().startswith("appctl version") and v in l
               for l in lines), lines
