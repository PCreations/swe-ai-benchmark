import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "pwd_manager.py"

MASTER = "masterkey123"
TIMEOUT = 30


class Runner:
    def __init__(self, home: Path):
        self.home = home

    @property
    def vault_dir(self) -> Path:
        return self.home / ".vault"

    def run(self, stdin_text: str):
        env = dict(os.environ)
        env["HOME"] = str(self.home)
        env["USERPROFILE"] = str(self.home)
        env["TERM"] = "dumb"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.run(
            [sys.executable, str(PROGRAM)],
            input=stdin_text,
            capture_output=True,
            text=True,
            env=env,
            cwd=str(self.home),
            timeout=TIMEOUT,
            # No controlling terminal: hidden prompts must fall back to stdin.
            start_new_session=True,
        )
        proc.all_output = proc.stdout + proc.stderr
        return proc

    def setup(self, key: str = MASTER):
        # Setup, then (if the program proceeds to unlock in-process) unlock and quit.
        return self.run(f"{key}\n{key}\n{key}\nq\n")

    def session(self, commands: str, key: str = MASTER):
        return self.run(f"{key}\n{commands}")

    def add_secrets(self, secrets):
        """secrets: list of dicts with name,url,login,password,notes(list)."""
        cmds = ""
        for s in secrets:
            cmds += add_cmd(**s)
        return self.session(cmds + "q\n")


def add_cmd(name, url, login, password, notes=()):
    text = f"a\n{name}\n{url}\n{login}\n{password}\n"
    for line in notes:
        text += f"{line}\n"
    text += "\n"
    return text


@pytest.fixture
def runner(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return Runner(home)


@pytest.fixture
def ready(runner):
    """A runner with a vault already set up."""
    r = runner.setup()
    assert runner.vault_dir.is_dir(), r.all_output
    return runner


SAMPLE = [
    dict(name="alphamail", url="https://mail.example.com", login="alice",
         password="SecretPw-ALPHA-777", notes=["recovery-code-ALPHA", "second-note-ALPHA"]),
    dict(name="betabank", url="https://bank.example.org", login="bob",
         password="SecretPw-BETA-888", notes=["pin-hint-BETA"]),
    dict(name="gammashop", url="https://shop.example.net", login="alice.g",
         password="SecretPw-GAMMA-999", notes=[]),
]


@pytest.fixture
def populated(ready):
    r = ready.add_secrets(SAMPLE)
    assert r.returncode == 0, r.all_output
    return ready
