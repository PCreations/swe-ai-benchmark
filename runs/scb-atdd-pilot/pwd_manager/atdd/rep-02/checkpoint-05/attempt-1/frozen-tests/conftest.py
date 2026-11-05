import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = Path(os.environ.get("PWD_MANAGER_PROGRAM", ROOT / "pwd_manager.py"))
MASTER = "correct-horse-1"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout or ""
        self.stderr = proc.stderr or ""
        self.output = self.stdout + self.stderr

    def __repr__(self):
        return f"<Result rc={self.returncode}\nOUT:\n{self.output}>"


class Vault:
    def __init__(self, home: Path):
        self.home = home
        self.dir = home / ".vault"

    def run(self, lines, timeout=30, args=(), extra_env=None):
        env = dict(os.environ)
        env["HOME"] = str(self.home)
        env["USERPROFILE"] = str(self.home)
        env["TERM"] = "dumb"
        env["PYTHONIOENCODING"] = "utf-8"
        if extra_env:
            env.update(extra_env)
        data = "".join(line + "\n" for line in lines)
        proc = subprocess.run(
            [sys.executable, str(PROGRAM), *[str(a) for a in args]],
            input=data,
            capture_output=True,
            text=True,
            cwd=str(self.home),
            env=env,
            timeout=timeout,
            # Detach from the controlling terminal so hidden prompts
            # (getpass) fall back to reading piped stdin.
            start_new_session=True,
        )
        return Result(proc)

    def setup(self, key=MASTER):
        res = self.run([key, key, key, "q"])
        assert self.files(), f"setup produced no vault files: {res!r}"
        return res

    def files(self):
        if not self.dir.exists():
            return {}
        return {
            p: p.read_bytes() for p in self.dir.rglob("*") if p.is_file()
        }

    def add(self, name, url, login, password, notes=(), key=MASTER):
        lines = [key, "a", name, url, login, password, *notes, "", "q"]
        return self.run(lines)

    def all_bytes(self):
        return b"".join(self.files().values())


@pytest.fixture
def vault(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return Vault(home)


@pytest.fixture
def ready_vault(vault):
    vault.setup()
    return vault
