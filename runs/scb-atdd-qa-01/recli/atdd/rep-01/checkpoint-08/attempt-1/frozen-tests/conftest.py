import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"


def run_cli(*args, env_extra=None, timeout=30):
    env = dict(os.environ)
    env.pop("APPCTL_STRICT_ARGS_MODE", None)
    if env_extra:
        env.update(env_extra)
    # Isolate every invocation from the user's real ~/.appctl state: commands
    # such as `site create` persist data under the root directory.
    with tempfile.TemporaryDirectory() as root:
        if not (env_extra and "APPCTL_ROOT_DIR" in env_extra):
            env["APPCTL_ROOT_DIR"] = root
        return subprocess.run(
            [sys.executable, str(APP), *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            stdin=subprocess.DEVNULL,
        )


@pytest.fixture
def cli():
    return run_cli


# A quiet fake container runtime placed on PATH for every test. The
# container-operations checkpoint makes a missing runtime a hard error for
# site commands, so tests that exercise site commands must not depend on a
# real engine being installed on the machine running the suite. Tests that
# need a specific runtime (or none) set PATH explicitly for their subprocess.
_QUIET_DOCKER = r'''#!{python}
import os, sys
args = sys.argv[1:]
_name = os.path.basename(sys.argv[0])
# System requirement checks (compose version, runtime responsiveness) need a
# runtime that reports a recent version.
if _name == "docker-compose" and ("version" in args or "--version" in args):
    print("2.29.1" if "--short" in args else "Docker Compose version v2.29.1")
    sys.exit(0)
if _name == "docker" and args and args[0] in ("version", "--version"):
    print("27.0.0" if "--format" in " ".join(args) else "Docker version 27.0.0, build fake")
    sys.exit(0)
if _name == "docker" and args and args[0] == "ps":
    print("CONTAINER ID   IMAGE   COMMAND   CREATED   STATUS   PORTS   NAMES")
if args and args[0] in ("inspect",):
    sys.exit(1)
if len(args) > 1 and args[0] in ("volume", "network") and args[1] == "inspect":
    sys.exit(1)
sys.exit(0)
'''


@pytest.fixture(autouse=True)
def _fake_container_runtime(tmp_path_factory, monkeypatch):
    bindir = tmp_path_factory.mktemp("fake-runtime-bin")
    script = _QUIET_DOCKER.format(python=sys.executable)
    for name in ("docker", "docker-compose"):
        p = bindir / name
        p.write_text(script)
        p.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    yield
