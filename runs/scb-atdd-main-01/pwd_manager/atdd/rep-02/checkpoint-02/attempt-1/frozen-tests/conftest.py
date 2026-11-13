import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = Path(os.environ.get("PWD_MANAGER_UNDER_TEST", ROOT / "pwd_manager.py"))
MASTER = "masterkey1"
TIMEOUT = 45


class Runner:
    def __init__(self, home: Path):
        self.home = home

    @property
    def vault_dir(self) -> Path:
        return self.home / ".vault"

    def run(self, stdin: str, timeout: int = TIMEOUT) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["HOME"] = str(self.home)
        env["USERPROFILE"] = str(self.home)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        env.setdefault("TERM", "dumb")
        try:
            return subprocess.run(
                [sys.executable, str(PROGRAM)],
                input=stdin,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                cwd=str(self.home),
                timeout=timeout,
                # Detach from any controlling terminal so hidden prompts
                # (getpass) fall back to reading piped stdin.
                start_new_session=True,
            )
        except subprocess.TimeoutExpired as exc:  # pragma: no cover
            out = exc.stdout or b""
            if isinstance(out, bytes):
                out = out.decode("utf-8", "replace")
            pytest.fail(f"program timed out; output so far:\n{out[-3000:]}")

    def setup(self, key: str = MASTER) -> subprocess.CompletedProcess:
        # Works whether the program exits after setup or proceeds to unlock.
        return self.run(f"{key}\n{key}\n{key}\nq\n")

    def session(self, commands: str, key: str = MASTER) -> subprocess.CompletedProcess:
        return self.run(f"{key}\n{commands}")

    def add_input(self, name, url, login, password, notes=()):
        lines = ["a", name, url, login, password, *notes, ""]
        return "\n".join(lines) + "\n"

    def add(self, name, url, login, password, notes=()):
        res = self.session(self.add_input(name, url, login, password, notes) + "q\n")
        return res

    def vault_files(self):
        if not self.vault_dir.exists():
            return []
        return [p for p in self.vault_dir.rglob("*") if p.is_file()]


@pytest.fixture
def runner(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return Runner(home)


@pytest.fixture
def vault(runner):
    res = runner.setup()
    assert runner.vault_files(), f"setup created no vault files:\n{res.stdout}"
    return runner


def out_of(res) -> str:
    return res.stdout + res.stderr


def saved_count(text: str):
    return [int(m) for m in re.findall(r"(\d+) saved in the vault", text)]
