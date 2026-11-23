import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(os.environ.get("PWD_MANAGER_SCRIPT", str(ROOT / "pwd_manager.py")))
MASTER = "correct-horse-battery"
TIMEOUT = 30


class Result:
    def __init__(self, returncode, out, timed_out=False):
        self.returncode = returncode
        self.out = out
        self.timed_out = timed_out


def run_app(home, lines, timeout=TIMEOUT):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = "dumb"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    data = "".join(line + "\n" for line in lines)
    try:
        cp = subprocess.run(
            [sys.executable, str(SCRIPT)],
            input=data.encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(home),
            env=env,
            timeout=timeout,
            start_new_session=True,
        )
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace")
        return Result(None, out, timed_out=True)
    return Result(cp.returncode, cp.stdout.decode("utf-8", "replace"))


def vault_files(home):
    vdir = Path(home) / ".vault"
    if not vdir.exists():
        return {}
    return {p: p.read_bytes() for p in vdir.rglob("*") if p.is_file()}


class App:
    def __init__(self, home):
        self.home = Path(home)

    def run(self, lines, timeout=TIMEOUT):
        return run_app(self.home, lines, timeout)

    def setup(self, key=MASTER):
        # Setup (twice the key). If the program continues into unlock in
        # the same session, the extra key + "q" unlocks and quits.
        r = self.run([key, key, key, "q"])
        assert not r.timed_out, r.out
        assert vault_files(self.home), "setup did not create vault files:\n" + r.out
        return r

    def session(self, commands, key=MASTER):
        r = self.run([key] + list(commands))
        assert not r.timed_out, "program hung:\n" + r.out
        return r

    def add(self, commands, name, url, login, password, notes=()):
        commands += ["a", name, url, login, password] + list(notes) + [""]
        return commands


@pytest.fixture
def app(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return App(home)


@pytest.fixture
def ready_app(app):
    app.setup()
    return app


def add_cmds(name, url, login, password, notes=()):
    return ["a", name, url, login, password] + list(notes) + [""]
