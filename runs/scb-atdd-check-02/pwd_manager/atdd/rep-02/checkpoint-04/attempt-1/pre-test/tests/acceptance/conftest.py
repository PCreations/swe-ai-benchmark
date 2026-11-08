import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROGRAM = Path(os.environ.get("PWD_MANAGER_UNDER_TEST", PROJECT_ROOT / "pwd_manager.py"))
MASTER = "correct-horse-1"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.output = proc.stdout + proc.stderr

    def __repr__(self):
        return f"<rc={self.returncode}\nSTDOUT:\n{self.stdout}\nSTDERR:\n{self.stderr}>"


class Vault:
    def __init__(self, home: Path):
        self.home = home
        self.dir = home / ".vault"

    def run(self, stdin_text: str, timeout: int = 60) -> Result:
        env = dict(os.environ)
        env["HOME"] = str(self.home)
        env["USERPROFILE"] = str(self.home)
        env["TERM"] = "dumb"
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("PYTHONSTARTUP", None)
        proc = subprocess.run(
            [sys.executable, str(PROGRAM)],
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(self.home),
            timeout=timeout,
            start_new_session=True,  # no controlling tty: prompts read from stdin
        )
        return Result(proc)

    def setup(self, key: str = MASTER) -> Result:
        return self.run(f"{key}\n{key}\n")

    def session(self, commands: str, key: str = MASTER) -> Result:
        """Unlock with the key, run commands, then make sure we quit."""
        return self.run(f"{key}\n{commands}q\nq\nq\n")

    def files(self):
        return sorted(p for p in self.dir.rglob("*") if p.is_file())


def add_input(name, url, login, password, notes=()):
    text = f"a\n{name}\n{url}\n{login}\n{password}\n"
    for line in notes:
        text += f"{line}\n"
    text += "\n"
    return text


@pytest.fixture
def vault(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return Vault(home)


@pytest.fixture
def ready_vault(vault):
    vault.setup()
    return vault


@pytest.fixture
def populated(ready_vault):
    """Vault with three secrets, ids 1..3."""
    cmds = (
        add_input("alpha", "https://alpha.example.com", "user2", "pw-alpha-SECRET",
                  ["alpha note one", "alpha note two"])
        + add_input("beta", "https://beta.example.org", "bob", "pw-beta-SECRET")
        + add_input("gamma99", "https://gamma.example.com", "carol", "pw-gamma-SECRET",
                    ["gamma note"])
    )
    r = ready_vault.session(cmds)
    assert "3 saved in the vault" in r.output, r
    return ready_vault


sys.path.insert(0, str(Path(__file__).resolve().parent))
import cp3_support  # noqa: E402

cp3_support.install(Vault, Result, PROGRAM, MASTER)
