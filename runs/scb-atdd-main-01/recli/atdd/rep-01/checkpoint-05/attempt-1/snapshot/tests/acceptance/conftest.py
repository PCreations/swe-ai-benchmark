"""Shared helpers for appctl acceptance tests.

Command tree assumed by these tests (implemented in the next phase):

  cli version                         -- prints version
  help [<command>...]                 -- prints help
  site create <site-name> [--type=<type>] [--force]   (alias: add; type defaults to 'standard')
       prints: Success: Created site '<name>' (type: <type>).
  site delete <site-name>...          -- prints: Success: Deleted site '<name>'. per name
  user create <login> --email=<email>
       prints: Success: Created user '<login>' (<email>).
Global runtime flag: --quiet
Synonym suggestion: 'site new' -> 'create'
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"


def run(*args, env_extra=None):
    env = {k: v for k, v in os.environ.items() if k != "APPCTL_STRICT_ARGS_MODE"}
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(APP), *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )


@pytest.fixture
def appctl():
    return run
