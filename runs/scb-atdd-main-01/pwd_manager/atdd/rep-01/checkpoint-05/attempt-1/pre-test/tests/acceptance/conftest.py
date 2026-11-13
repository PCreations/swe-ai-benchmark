import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "pwd_manager.py"
MASTER = "CorrectHorse42"
TIMEOUT = 45


class Result:
    def __init__(self, proc_or_none, out, code):
        self.out = out
        self.code = code

    @property
    def low(self):
        return self.out.lower()


def run_app(home, lines, timeout=TIMEOUT):
    """Run the program with the given stdin lines. Never blocks forever."""
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = "dumb"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    data = "".join(line + "\n" for line in lines)
    try:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT)],
            input=data.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(home),
            env=env,
            timeout=timeout,
            start_new_session=True,
        )
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode("utf-8", "replace")
        pytest.fail("program timed out; output so far:\n" + out)
    return Result(None, proc.stdout.decode("utf-8", "replace"), proc.returncode)


def vault_dir(home):
    return Path(home) / ".vault"


def setup_vault(home, key=MASTER):
    return run_app(home, [key, key])


@pytest.fixture(scope="session")
def _template_home(tmp_path_factory):
    home = tmp_path_factory.mktemp("template_home")
    setup_vault(home)
    assert vault_dir(home).is_dir()
    return home


@pytest.fixture
def home(_template_home, tmp_path):
    """A HOME with an already set-up vault (master key MASTER), no secrets."""
    h = tmp_path / "home"
    shutil.copytree(_template_home, h)
    return h


def add_lines(name, url, login, password, notes=()):
    return ["a", name, url, login, password, *notes, ""]


def unlock_and(home, lines, key=MASTER):
    return run_app(home, [key, *lines])
