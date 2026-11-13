"""Helpers for checkpoint-3 acceptance tests: live interaction and a fake clipboard.

Contract chosen for unspecified details:
  * The system clipboard is reached through standard command-line tools found
    on PATH (pbcopy/pbpaste, xclip, xsel, wl-copy/wl-paste).  The tests put
    fake versions of all of them first on PATH; they store the clipboard in a
    plain file so its content can be inspected and changed by "another app".
  * When none of those tools exists (and no display is available), the program
    has no clipboard mechanism.
"""
import os
import pty
import re
import select
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from conftest import MASTER, PROGRAM

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]|\x1b[=>]|\x07")

SHIM = r'''#!{python}
import os, sys
clip = os.environ["FAKE_CLIPBOARD_FILE"]
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]

def read():
    try:
        with open(clip, "r", encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        return ""

def write(text):
    with open(clip, "w", encoding="utf-8") as fh:
        fh.write(text)

if name in ("pbpaste", "wl-paste"):
    sys.stdout.write(read())
elif name == "xclip" and ("-o" in args or "-out" in args):
    sys.stdout.write(read())
elif name == "xsel" and ("-o" in args or "--output" in args):
    sys.stdout.write(read())
elif name == "xsel" and ("-c" in args or "--clear" in args or "-d" in args or "--delete" in args):
    write("")
elif name == "wl-copy" and ("-c" in args or "--clear" in args):
    write("")
elif name == "wl-copy" and [a for a in args if not a.startswith("-")]:
    write(" ".join(a for a in args if not a.startswith("-")))
else:
    write(sys.stdin.read())
'''

TOOLS = ("pbcopy", "pbpaste", "xclip", "xsel", "wl-copy", "wl-paste")


class FakeClipboard:
    def __init__(self, base: Path):
        self.bin = base / "fakebin"
        self.bin.mkdir(parents=True, exist_ok=True)
        self.file = base / "clipboard.txt"
        for tool in TOOLS:
            p = self.bin / tool
            p.write_text(SHIM.replace("{python}", sys.executable), encoding="utf-8")
            p.chmod(0o755)
        self.set("initial-clipboard-content")

    def get(self) -> str:
        try:
            return self.file.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def set(self, text: str) -> None:
        self.file.write_text(text, encoding="utf-8")

    def env(self, env: dict) -> dict:
        env = dict(env)
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", os.defpath)
        env["FAKE_CLIPBOARD_FILE"] = str(self.file)
        env["DISPLAY"] = ":99"
        env["WAYLAND_DISPLAY"] = "wayland-fake"
        return env


def base_env(home: Path) -> dict:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("TERM", "dumb")
    return env


def no_clipboard_env(home: Path, empty_dir: Path) -> dict:
    env = base_env(home)
    empty_dir.mkdir(parents=True, exist_ok=True)
    env["PATH"] = str(empty_dir)
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "FAKE_CLIPBOARD_FILE"):
        env.pop(var, None)
    return env


class Live:
    """A running program with piped stdin (all input sent up front)."""

    def __init__(self, env: dict, home: Path, stdin: str, key: str = MASTER):
        stdin = f"{key}\n{stdin}"
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=str(home),
            start_new_session=True,
        )
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        self.proc.stdin.write(stdin.encode("utf-8"))
        self.proc.stdin.close()

    def _read(self):
        while True:
            chunk = self.proc.stdout.read1(4096) if hasattr(self.proc.stdout, "read1") \
                else os.read(self.proc.stdout.fileno(), 4096)
            if not chunk:
                return
            with self._lock:
                self._buf.extend(chunk)

    @property
    def output(self) -> str:
        with self._lock:
            return self._buf.decode("utf-8", "replace")

    def expect(self, pattern, timeout=20.0, start=0):
        rx = re.compile(pattern) if isinstance(pattern, str) else pattern
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            m = rx.search(self.output, start)
            if m:
                return m
            if self.proc.poll() is not None:
                self._reader.join(2)
                m = rx.search(self.output, start)
                if m:
                    return m
                break
            time.sleep(0.05)
        raise AssertionError(f"pattern {rx.pattern!r} not seen; output:\n{self.output[-3000:]}")

    def interrupt(self):
        os.kill(self.proc.pid, signal.SIGINT)

    def wait(self, timeout=30.0) -> int:
        try:
            rc = self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            self.kill()
            raise AssertionError(f"program did not exit; output:\n{self.output[-3000:]}")
        self._reader.join(5)
        return rc

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(5)


class PtyLive:
    """A running program attached to a pseudo-terminal (for tab completion)."""

    def __init__(self, env: dict, home: Path):
        env = dict(env)
        env["TERM"] = "xterm"
        env.pop("PYTHONSTARTUP", None)
        try:
            pid, fd = pty.fork()
        except OSError as exc:
            import pytest
            pytest.skip(f"no pseudo-terminal available: {exc}")
        if pid == 0:  # child
            try:
                os.chdir(str(home))
                os.execve(sys.executable, [sys.executable, str(PROGRAM)], env)
            finally:
                os._exit(127)
        self.pid = pid
        self.fd = fd
        try:
            import fcntl
            import struct
            import termios
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 250, 0, 0))
        except Exception:
            pass
        self._raw = bytearray()
        self.status = None

    def _pump(self, wait):
        r, _, _ = select.select([self.fd], [], [], wait)
        if r:
            try:
                data = os.read(self.fd, 4096)
            except OSError:
                data = b""
            if data:
                self._raw.extend(data)
                return True
            return False
        return True

    @property
    def output(self) -> str:
        return ANSI.sub("", self._raw.decode("utf-8", "replace"))

    def mark(self) -> int:
        return len(self.output)

    def expect(self, pattern, timeout=20.0, start=0):
        rx = re.compile(pattern) if isinstance(pattern, str) else pattern
        deadline = time.monotonic() + timeout
        while True:
            m = rx.search(self.output, start)
            if m:
                return m
            left = deadline - time.monotonic()
            if left <= 0:
                break
            if not self._pump(min(left, 0.2)):
                m = rx.search(self.output, start)
                if m:
                    return m
                break
        raise AssertionError(f"pattern {rx.pattern!r} not seen; output:\n{self.output[-3000:]}")

    def send(self, text: str):
        os.write(self.fd, text.encode("utf-8"))

    def close(self, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = status
                break
            self._pump(0.1)
        else:
            try:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
            except OSError:
                pass
        try:
            os.close(self.fd)
        except OSError:
            pass


def unlock_pty(p: PtyLive, key: str = MASTER):
    p.expect(r"Master key:")
    p.send(key + "\n")
    p.expect(r"saved in the vault")
