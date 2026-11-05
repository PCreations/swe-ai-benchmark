import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "pwd_manager.py"
MASTER = "correct-horse-1"


class Result:
    def __init__(self, returncode, out):
        self.returncode = returncode
        self.out = out

    def __repr__(self):
        return f"Result(rc={self.returncode}, out={self.out!r})"


def run(home, stdin_text, timeout=30, args=(), env=None):
    """Run the program with HOME pointed at a temp dir and piped stdin.

    start_new_session detaches the controlling terminal so hidden password
    prompts cannot read from /dev/tty and must fall back to stdin.
    """
    base_env = env
    env = dict(os.environ if base_env is None else base_env)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = "dumb"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *[str(a) for a in args]],
        input=stdin_text.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=str(home),
        env=env,
        timeout=timeout,
        start_new_session=True,
    )
    return Result(proc.returncode, proc.stdout.decode("utf-8", errors="replace"))


def lines(*items):
    return "".join(f"{i}\n" for i in items)


def add_input(name, url, login, password, notes=()):
    return lines("a", name, url, login, password, *notes, "")


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


@pytest.fixture
def vault_home(home):
    """A home directory with a vault already set up using MASTER."""
    r = run(home, lines(MASTER, MASTER, MASTER, "q"))
    assert (home / ".vault").is_dir(), r
    return home


def vault_files(home):
    base = home / ".vault"
    return [p for p in base.rglob("*") if p.is_file()]


def copy_home(src, dst):
    shutil.copytree(src, dst)
    return dst
