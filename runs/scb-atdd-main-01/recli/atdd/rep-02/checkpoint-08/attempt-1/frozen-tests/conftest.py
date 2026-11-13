import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"

# Isolate the global config from the user's machine for every invocation.
_ISOLATED = Path(tempfile.mkdtemp(prefix="appctl-acc-"))

_APPCTL_VARS = (
    "APPCTL_STRICT_ARGS_MODE",
    "APPCTL_CONFIG_PATH",
    "APPCTL_ROOT_DIR",
    "APPCTL_RUNTIME_ALIAS",
    "APPCTL_SSH_PRE_CMD",
    "APPCTL_PACKAGES_DIR",
    "APPCTL_RUNTIME_BIN",
    "APPCTL_RUNTIME_BIN_USED",
    "APPCTL_AUTO_CHECK_UPDATE_DAYS",
    "APPCTL_DISABLE_AUTO_CHECK_UPDATE",
    "APPCTL_RELEASES_URL",
    "APPCTL_NIGHTLY_URL",
    "APPCTL_OS_OVERRIDE",
)

# A fake container runtime / compose tool. System requirement checks run
# before most commands, so every invocation gets a responsive fake runtime on
# PATH by default (tests that need another PATH set it explicitly).
#
# Knobs (environment):
#   FAKE_DOCKER_LOG       append "<basename> <args>" per invocation
#   FAKE_INFO_FAIL=1      `docker info` always fails (runtime down)
#   FAKE_INFO_FAIL_TIMES  `docker info` fails that many times, then works
#                         (counter kept in the FAKE_INFO_COUNTER file)
#   FAKE_COMPOSE_VERSION  version reported by the compose tool (default 99.0.0)
#   FAKE_NO_COMPOSE=1     `docker compose` is not available
FAKE_DOCKER = r'''#!{python}
import os, sys
args = sys.argv[1:]
name = os.path.basename(sys.argv[0])
log = os.environ.get("FAKE_DOCKER_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(name + " " + " ".join(args) + "\n")
cver = os.environ.get("FAKE_COMPOSE_VERSION", "99.0.0")
is_compose = "compose" in name or args[:1] == ["compose"]
if is_compose:
    if os.environ.get("FAKE_NO_COMPOSE"):
        sys.stderr.write("unknown command: compose\n")
        sys.exit(1)
    rest = args if "compose" in name else args[1:]
    if rest[:1] in (["version"], ["--version"], ["-v"]):
        if "--short" in rest:
            print(cver)
        else:
            print("Docker Compose version v" + cver)
    sys.exit(0)
if args[:1] in (["--version"], ["-v"], ["version"]):
    print("Docker version 99.0.0, build fake")
    sys.exit(0)
if args[:1] == ["info"]:
    if os.environ.get("FAKE_INFO_FAIL"):
        sys.stderr.write("Cannot connect to the Docker daemon\n")
        sys.exit(1)
    times = int(os.environ.get("FAKE_INFO_FAIL_TIMES", "0") or 0)
    counter = os.environ.get("FAKE_INFO_COUNTER")
    if times and counter:
        n = int(open(counter).read() or 0) if os.path.exists(counter) else 0
        with open(counter, "w") as fh:
            fh.write(str(n + 1))
        if n < times:
            sys.stderr.write("Cannot connect to the Docker daemon\n")
            sys.exit(1)
    print("/")
    sys.exit(0)
if "ps" in args or "ls" in args or args[:1] == ["images"]:
    if "-q" in args or "--quiet" in args or any(
            a.startswith("--format") for a in args):
        print("fakeid1")
    sys.exit(0)
if args[:1] == ["inspect"] or args[:2] in (
        ["image", "inspect"], ["volume", "inspect"], ["network", "inspect"]):
    sys.exit(1)
sys.exit(0)
'''


def make_fake_bin(directory, names=("docker", "docker-compose")):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for n in names:
        p = directory / n
        p.write_text(FAKE_DOCKER.replace("{python}", sys.executable))
        p.chmod(0o755)
    return directory


FAKE_BIN = make_fake_bin(_ISOLATED / "fakebin")
SYS_PATH = "/usr/bin" + os.pathsep + "/bin"


def _base_env():
    env = dict(os.environ)
    for k in _APPCTL_VARS:
        env.pop(k, None)
    for k in list(env):
        if k.startswith("FAKE_"):
            env.pop(k)
    env["PATH"] = str(FAKE_BIN) + os.pathsep + SYS_PATH
    # Pin the host OS so behaviour does not depend on the machine running the
    # tests; macOS-specific behaviour is tested with APPCTL_OS_OVERRIDE=Darwin.
    env["APPCTL_OS_OVERRIDE"] = "Linux"
    env["APPCTL_DISABLE_AUTO_CHECK_UPDATE"] = "1"
    env["APPCTL_ROOT_DIR"] = str(_ISOLATED / "root")
    env["APPCTL_CONFIG_PATH"] = str(_ISOLATED / "global-config.yml")
    return env


def _run(*args, env_extra=None, cwd=None, app=None, input=None, timeout=30):
    env = _base_env()
    if env_extra:
        for k, v in env_extra.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    kw = {"input": input} if input is not None else {
        "stdin": subprocess.DEVNULL}
    return subprocess.run(
        [sys.executable, str(app or APP), *args],
        cwd=str(cwd or ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        **kw,
    )


# Complete the first run of the shared store up front so first-run messaging
# never leaks into whichever test happens to run first.
_run("cli", "version")


@pytest.fixture
def run():
    return _run
