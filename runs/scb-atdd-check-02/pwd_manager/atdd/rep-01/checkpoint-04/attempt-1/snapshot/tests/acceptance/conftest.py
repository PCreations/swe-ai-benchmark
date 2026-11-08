import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "pwd_manager.py"
MASTER = "correct-horse-battery"
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Za-z0-9]|\x1bc|\x1b[=>]")


def strip_ansi(text):
    return ANSI_RE.sub("", text)


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.raw = proc.stdout
        self.out = strip_ansi(proc.stdout)
        self.err = strip_ansi(proc.stderr)
        self.all = self.out + "\n" + self.err


class Vault:
    def __init__(self, home):
        self.home = home
        self.dir = home / ".vault"

    def run(self, lines, timeout=30):
        data = "".join(line + "\n" for line in lines)
        env = dict(os.environ)
        env["HOME"] = str(self.home)
        env["USERPROFILE"] = str(self.home)
        env["TERM"] = "xterm"
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("PYTHONSTARTUP", None)
        proc = subprocess.run(
            [sys.executable, str(PROGRAM)],
            input=data,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(self.home),
            env=env,
            timeout=timeout,
            start_new_session=True,  # no controlling tty -> getpass reads stdin
        )
        return Result(proc)

    def setup(self, key=MASTER):
        # Setup, then unlock and quit (harmless if program exits after setup).
        return self.run([key, key, key, "q"])

    def session(self, lines, key=MASTER):
        return self.run([key] + list(lines))

    def add(self, name, url, login, password, notes=()):
        return self.session(
            ["a", name, url, login, password] + list(notes) + ["", "q"]
        )

    def files(self):
        return {
            p: p.read_bytes() for p in self.dir.rglob("*") if p.is_file()
        }


@pytest.fixture
def vault(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return Vault(home)


@pytest.fixture
def ready_vault(vault):
    r = vault.setup()
    assert vault.dir.is_dir(), r.all
    return vault


@pytest.fixture
def populated(ready_vault):
    v = ready_vault
    v.add("GitHub", "https://github.com", "alice", "pw-github-1", ["gh note"])
    v.add("GitLab", "https://gitlab.com", "bob", "pw-gitlab-2", ["gl note"])
    v.add("mail", "https://mail.example.org", "carol", "pw-mail-3", ["mail note"])
    v.add("srv99", "https://srv.example.net", "dave", "pw-srv-4", ["srv note"])
    return v
