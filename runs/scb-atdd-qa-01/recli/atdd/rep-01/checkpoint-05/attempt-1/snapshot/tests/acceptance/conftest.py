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
