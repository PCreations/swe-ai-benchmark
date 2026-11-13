"""End-to-end checks of system requirements, first run and cli management commands."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "appctl.py")

FAKE = r"""#!/bin/sh
echo "$@" >> "$FAKE_LOG"
case "$1 $2" in
  "compose version") echo "${FAKE_COMPOSE_VER:-2.20.0}"; exit 0;;
  "info ") [ -n "$FAKE_DOWN" ] && exit 1; exit 0;;
esac
exit 0
"""


def setup():
    d = tempfile.mkdtemp(prefix="cli-", dir=os.environ.get("TMPDIR"))
    os.makedirs(os.path.join(d, "bin"))
    fake = os.path.join(d, "bin", "docker")
    with open(fake, "w") as fh:
        fh.write(FAKE)
    os.chmod(fake, 0o755)
    rel = os.path.join(d, "rel.json")
    with open(rel, "w") as fh:
        json.dump([{"tag_name": "v2.0.0", "assets": [{"browser_download_url": "U2"}]},
                   {"tag_name": "v1.1.0", "assets": [{"browser_download_url": "U11"}]},
                   {"tag_name": "v1.0.5", "assets": [{"browser_download_url": "U105"}]}], fh)
    env = dict(os.environ, APPCTL_ROOT_DIR=os.path.join(d, "root"), FAKE_LOG=os.path.join(d, "log"),
               APPCTL_CONTAINER_RUNTIME=fake, APPCTL_CONFIG_PATH=os.path.join(d, "cfg.yml"),
               APPCTL_PLATFORM="linux", APPCTL_RELEASES_URL=rel,
               APPCTL_RUNTIME_CHECK_BACKOFF="0.01", APPCTL_DISABLE_AUTO_CHECK_UPDATE="1")
    env.pop("APPCTL_VERSION", None)
    return d, env


def run(env, *args, **extra):
    return subprocess.run([sys.executable, APP] + list(args), env=dict(env, **extra),
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)


def test_first_run_preserves_machine_output():
    d, env = setup()
    r = run(env, "cli", "version")
    assert r.returncode == 0 and r.stdout == "appctl 1.0.0\n", r
    assert "set up successfully" in r.stderr


def test_first_run_message_on_stdout():
    d, env = setup()
    r = run(env, "site", "list")
    assert r.returncode == 0 and r.stdout.startswith("Success:"), r


def test_runtime_down_darwin_hint():
    d, env = setup()
    r = run(env, "site", "list", FAKE_DOWN="1", APPCTL_PLATFORM="darwin")
    assert r.returncode == 1 and "brew" in r.stderr, r
    with open(os.path.join(d, "log")) as fh:
        assert fh.read().count("info") == 3


def test_cli_exempt_and_compose_min():
    d, env = setup()
    assert run(env, "cli", "info", FAKE_DOWN="1").returncode == 0
    r = run(env, "site", "list", FAKE_COMPOSE_VER="1.29.0")
    assert r.returncode == 1 and "compose" in r.stderr


def test_older_binary():
    d, env = setup()
    run(env, "cli", "version", APPCTL_VERSION="2.0.0")
    r = run(env, "site", "list")
    assert r.returncode == 1 and "update" in r.stderr
    r = run(env, "cli", "version")
    assert r.returncode == 0 and r.stderr.startswith("Warning:")
    r = run(env, "cli", "has-command", "site list")
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    r = run(env, "cli", "has-command", "site nope")
    assert (r.returncode, r.stdout, r.stderr) == (1, "", "")


def test_check_update_last_filter_wins():
    d, env = setup()
    run(env, "cli", "version")
    r = run(env, "cli", "check-update", "--format=json")
    assert [u["update_type"] for u in json.loads(r.stdout)] == ["major", "minor", "patch"]
    r = run(env, "cli", "check-update", "--major", "--patch", "--format=json")
    assert [u["version"] for u in json.loads(r.stdout)] == ["1.0.5"]
    r = run(env, "cli", "check-update", APPCTL_VERSION="2.0.0")
    assert "latest version" in r.stdout
    r = run(env, "cli", "check-update", "--minor", APPCTL_VERSION="2.0.0")
    assert "latest minor version" in r.stdout


def test_update_darwin_refused():
    d, env = setup()
    r = run(env, "cli", "update", "--yes", APPCTL_PLATFORM="darwin")
    assert r.returncode == 1
    assert r.stderr.strip().endswith("Self-update is not available. Please use your system "
                                     "package manager to update.")


def test_dumps_and_completion():
    d, env = setup()
    run(env, "cli", "version")
    names = list(json.loads(run(env, "cli", "param-dump").stdout))
    assert names == sorted(names)
    tree = json.loads(run(env, "cli", "cmd-dump").stdout)
    subs = [c["name"] for c in tree["subcommands"]]
    assert subs == sorted(subs)
    r = run(env, "cli", "completions", "--line=appctl cli ve", "--point=16")
    assert r.stdout == "version\n", r
    r = run(env, "cli", "completions", "--line=appctl cli ve", "--point=16", "--shell=zsh")
    assert r.stdout == "version:Print appctl version.\n", r


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
