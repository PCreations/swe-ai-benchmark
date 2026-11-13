import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"


def _run(*args, env_extra=None):
    env = dict(os.environ)
    env.pop("APPCTL_STRICT_ARGS_MODE", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        stdin=subprocess.DEVNULL,
    )


@pytest.fixture
def run():
    return _run
