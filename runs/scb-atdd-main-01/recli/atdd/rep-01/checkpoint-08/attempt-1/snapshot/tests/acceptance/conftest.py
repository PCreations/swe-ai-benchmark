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
import stat
import tempfile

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


# Generic fake container runtime / compose tool that answers every call with
# success.  Since system-requirement checks run before most commands, it is put
# first on PATH for the whole session so earlier tests keep a working runtime.
GENERIC_FAKE = r'''#!__PY__
import os, sys
args = sys.argv[1:]
prog = os.path.basename(sys.argv[0])
if "version" in args or "--version" in args:
    if "--short" in args:
        print("99.0.0")
    elif prog == "docker-compose" or args[:1] == ["compose"]:
        print("Docker Compose version v99.0.0")
    else:
        print("Docker version 99.0.0, build fake")
sys.exit(0)
'''

_FAKE_BIN = Path(tempfile.mkdtemp(prefix="appctl-fakebin-"))
for _name in ("docker", "docker-compose"):
    _p = _FAKE_BIN / _name
    _p.write_text(GENERIC_FAKE.replace("__PY__", sys.executable))
    _p.chmod(_p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
os.environ["PATH"] = str(_FAKE_BIN) + os.pathsep + os.environ.get("PATH", "")
os.environ["APPCTL_DISABLE_AUTO_CHECK_UPDATE"] = "1"


@pytest.fixture
def appctl():
    return run
