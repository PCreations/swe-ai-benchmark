import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = Path(os.environ.get("PWD_MANAGER_PROGRAM", str(ROOT / "pwd_manager.py")))
MASTER = "correct-horse-battery"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.out = (proc.stdout or "") + (proc.stderr or "")

    def __repr__(self):
        return "<Result rc=%s out=%r>" % (self.returncode, self.out[-3000:])


def run_program(home, lines, timeout=30):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = "dumb"
    env["PYTHONIOENCODING"] = "utf-8"
    data = "".join(line + "\n" for line in lines)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM)],
        input=data,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(home),
        timeout=timeout,
        start_new_session=True,  # no controlling tty: hidden prompts read stdin
    )
    return Result(proc)


def vault_dir(home):
    return Path(home) / ".vault"


def vault_files(home):
    d = vault_dir(home)
    if not d.exists():
        return []
    return sorted(p for p in d.rglob("*") if p.is_file())


def snapshot(home):
    return {str(p.relative_to(vault_dir(home))): p.read_bytes() for p in vault_files(home)}


def add_lines(name, url, login, password, notes=()):
    return ["a", name, url, login, password, *notes, ""]


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


@pytest.fixture
def initialized_home(home):
    """A home where setup has been completed with MASTER."""
    r = run_program(home, [MASTER, MASTER, MASTER, "q"])
    assert vault_files(home), r
    return home


@pytest.fixture
def run():
    return run_program


@pytest.fixture
def copy_home(tmp_path):
    counter = [0]

    def _copy(src):
        counter[0] += 1
        dst = tmp_path / ("copy%d" % counter[0])
        shutil.copytree(str(src), str(dst), symlinks=True)
        return dst

    return _copy
