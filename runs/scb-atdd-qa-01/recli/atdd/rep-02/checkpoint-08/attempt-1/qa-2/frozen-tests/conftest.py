import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"


def _run(*args, env_extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(APP), *args],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
    )


@pytest.fixture
def run():
    return _run


# The container runtime is required by site commands (checkpoint: container
# operations). Tests from earlier checkpoints that run `site create/list/
# delete` don't care about the runtime, so give them a no-op stub `docker`
# / `docker-compose` first on PATH. Tests that need a specific runtime (or
# none) build their own PATH explicitly.
@pytest.fixture(scope="session")
def _stub_runtime_bin(tmp_path_factory):
    d = tmp_path_factory.mktemp("stub_runtime_bin")
    # The stub reports a recent version when asked (system requirement
    # checks compare the compose tool version against a minimum) and
    # otherwise succeeds silently.
    script = (
        "#!/bin/sh\n"
        "for a in \"$@\"; do\n"
        "  case \"$a\" in\n"
        "    version|--version|-v)\n"
        "      case \"$(basename \"$0\") $*\" in\n"
        "        *compose*) echo 'Docker Compose version v2.99.0' ;;\n"
        "        *) echo 'Docker version 99.0.0, build stub' ;;\n"
        "      esac\n"
        "      exit 0 ;;\n"
        "  esac\n"
        "done\n"
        "exit 0\n"
    )
    for name in ("docker", "docker-compose"):
        p = d / name
        p.write_text(script)
        p.chmod(0o755)
    return d


@pytest.fixture(autouse=True)
def _stub_runtime_on_path(_stub_runtime_bin, monkeypatch):
    monkeypatch.setenv(
        "PATH", str(_stub_runtime_bin) + os.pathsep + os.environ.get("PATH", ""))
