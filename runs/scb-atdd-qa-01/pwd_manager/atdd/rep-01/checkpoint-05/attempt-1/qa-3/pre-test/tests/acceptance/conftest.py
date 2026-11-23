import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "pwd_manager.py"
MASTER = "CorrectHorse99"
RUN_TIMEOUT = 45


class Result:
    def __init__(self, returncode, stdout, stderr, timed_out=False):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.output = stdout + stderr
        self.timed_out = timed_out


class Vault:
    def __init__(self, home: Path):
        self.home = home
        self.dir = home / ".vault"

    def run(self, lines, timeout=RUN_TIMEOUT, args=()):
        data = "".join(line + "\n" for line in lines)
        env = dict(os.environ)
        env["HOME"] = str(self.home)
        env["USERPROFILE"] = str(self.home)
        env["TERM"] = "dumb"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, str(PROGRAM), *[str(a) for a in args]],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(self.home),
            env=env,
            start_new_session=True,  # no controlling tty -> getpass reads stdin
        )
        try:
            out, err = proc.communicate(data.encode(), timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            timed_out = True
        return Result(
            proc.returncode,
            out.decode("utf-8", "replace"),
            err.decode("utf-8", "replace"),
            timed_out,
        )

    def setup(self, key=MASTER, args=()):
        # Setup, then (if the program continues) unlock once and quit.
        r = self.run([key, key, key, "q"], args=args)
        assert not r.timed_out, r.output
        return r

    def session(self, lines, key=MASTER, args=()):
        r = self.run([key] + list(lines), args=args)
        assert not r.timed_out, r.output
        return r

    def add_secret(self, name, url, login, password, notes=()):
        return ["a", name, url, login, password, *notes, ""]

    def files(self):
        return [p for p in self.dir.rglob("*") if p.is_file()]


@pytest.fixture
def vault(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return Vault(home)


@pytest.fixture
def ready_vault(vault):
    r = vault.setup()
    assert vault.dir.is_dir()
    return vault
