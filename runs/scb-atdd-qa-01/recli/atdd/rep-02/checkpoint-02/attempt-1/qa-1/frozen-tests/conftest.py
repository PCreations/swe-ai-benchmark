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
