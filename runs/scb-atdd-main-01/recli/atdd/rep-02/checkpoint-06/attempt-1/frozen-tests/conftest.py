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
)


def _base_env():
    env = dict(os.environ)
    for k in _APPCTL_VARS:
        env.pop(k, None)
    env["APPCTL_ROOT_DIR"] = str(_ISOLATED / "root")
    env["APPCTL_CONFIG_PATH"] = str(_ISOLATED / "global-config.yml")
    return env


def _run(*args, env_extra=None, cwd=None):
    env = _base_env()
    if env_extra:
        for k, v in env_extra.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(cwd or ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        stdin=subprocess.DEVNULL,
    )


@pytest.fixture
def run():
    return _run
