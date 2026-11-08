"""Helpers for checkpoint 3 tests: fake clipboard tools, interactive and pty sessions."""
import os
import re
import select
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

from conftest import MASTER, PROGRAM, strip_ansi

CLIP_TOOLS = ["pbcopy", "pbpaste", "xclip", "xsel", "wl-copy", "wl-paste"]

FAKE_TOOL = r'''#!{python}
import os, sys
CLIP = {clip!r}
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]

def flags(a):
    return [x for x in a if x.startswith("-")]

def is_paste():
    if name in ("pbpaste", "wl-paste"):
        return True
    if name == "xclip":
        return any(x in ("-o", "-out", "--out") for x in args)
    if name == "xsel":
        for x in args:
            if x in ("-o", "--output"):
                return True
            if x.startswith("-") and not x.startswith("--") and "o" in x[1:]:
                return True
    return False

def is_clear():
    if name == "wl-copy":
        return any(x in ("-c", "--clear") for x in args)
    if name == "xsel":
        for x in args:
            if x in ("-c", "--clear", "-d", "--delete"):
                return True
            if x.startswith("-") and not x.startswith("--") and ("c" in x[1:] or "d" in x[1:]):
                return True
    return False

if is_paste():
    try:
        with open(CLIP, "rb") as f:
            sys.stdout.buffer.write(f.read())
    except FileNotFoundError:
        pass
    sys.stdout.flush()
    sys.exit(0)
if is_clear():
    data = b""
elif name == "wl-copy" and [x for x in args if not x.startswith("-")]:
    data = " ".join(x for x in args if not x.startswith("-")).encode()
else:
    data = sys.stdin.buffer.read()
with open(CLIP + ".tmp", "wb") as f:
    f.write(data)
os.replace(CLIP + ".tmp", CLIP)
'''


class Clipboard:
    """A fake system clipboard backed by a file, reachable via common CLI tools."""

    def __init__(self, base):
        self.bin = base / "fakebin"
        self.bin.mkdir()
        self.file = base / "clipboard.bin"
        script = FAKE_TOOL.format(python=sys.executable, clip=str(self.file))
        for name in CLIP_TOOLS:
            p = self.bin / name
            p.write_text(script)
            p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def read(self):
        try:
            return self.file.read_bytes().decode("utf-8")
        except FileNotFoundError:
            return ""

    def write(self, text):
        self.file.write_bytes(text.encode("utf-8"))


def base_env(home):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = "xterm"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env.pop("PYTHONSTARTUP", None)
    return env


def clip_env(home, clip):
    env = base_env(home)
    env["PATH"] = str(clip.bin) + os.pathsep + env.get("PATH", "")
    env["DISPLAY"] = ":0"
    env["WAYLAND_DISPLAY"] = "wayland-0"
    return env


def no_clip_env(home, empty_dir):
    env = base_env(home)
    env["PATH"] = str(empty_dir)
    for k in ("DISPLAY", "WAYLAND_DISPLAY"):
        env.pop(k, None)
    return env


def run_with_env(vault, lines, env, timeout=60):
    data = "".join(line + "\n" for line in lines)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM)],
        input=data, capture_output=True, text=True, encoding="utf-8",
        errors="replace", cwd=str(vault.home), env=env, timeout=timeout,
        start_new_session=True,
    )
    from conftest import Result
    return Result(proc)


class Live:
    """Interactive session over pipes, allowing signals mid-run."""

    def __init__(self, home, env):
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=str(home), env=env, start_new_session=True,
        )
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        while True:
            chunk = self.proc.stdout.read1(4096)
            if not chunk:
                return
            with self.lock:
                self.buf += chunk

    @property
    def text(self):
        with self.lock:
            return strip_ansi(self.buf.decode("utf-8", "replace"))

    def send(self, *lines):
        for line in lines:
            self.proc.stdin.write((line + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def expect(self, pattern, start=0, timeout=20):
        rx = re.compile(pattern, re.IGNORECASE)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            m = rx.search(self.text, start)
            if m:
                return m
            time.sleep(0.05)
        raise AssertionError(f"timeout waiting for {pattern!r} in:\n{self.text}")

    def sigint(self):
        os.kill(self.proc.pid, signal.SIGINT)

    def finish(self, *lines, timeout=40):
        try:
            if lines:
                self.send(*lines)
            self.proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        self.proc.wait(timeout=timeout)
        self.reader.join(timeout=5)
        return self.proc.returncode

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


class Pty:
    """Session on a pseudo-terminal (needed for readline tab-completion)."""

    def __init__(self, home):
        import fcntl
        import pty
        import struct
        import termios

        try:
            self.master, slave = pty.openpty()
        except OSError as exc:  # environment without pseudo-terminals
            import pytest
            pytest.skip(f"pseudo-terminals unavailable: {exc}")
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 220, 0, 0))
        env = base_env(home)
        env.pop("PYTHONUNBUFFERED", None)

        def make_ctty():
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM)],
            stdin=slave, stdout=slave, stderr=slave, cwd=str(home), env=env,
            start_new_session=True, preexec_fn=make_ctty, close_fds=True,
        )
        os.close(slave)
        self.buf = bytearray()
        self.pos = 0

    def _pump(self, wait):
        r, _, _ = select.select([self.master], [], [], wait)
        if r:
            try:
                data = os.read(self.master, 4096)
            except OSError:
                return False
            if not data:
                return False
            self.buf += data
        return True

    @property
    def text(self):
        t = strip_ansi(self.buf.decode("utf-8", "replace"))
        return t.replace("\r", "")

    def expect(self, pattern, timeout=15, regex=True):
        rx = re.compile(pattern if regex else re.escape(pattern), re.IGNORECASE)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            m = rx.search(self.text, self.pos)
            if m:
                self.pos = m.end()
                return m
            if not self._pump(0.1) and self.proc.poll() is not None:
                break
        raise AssertionError(f"timeout waiting for {pattern!r} in:\n{self.text!r}")

    def type(self, data, settle=0.4):
        time.sleep(settle)
        os.write(self.master, data.encode("utf-8"))

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        try:
            os.close(self.master)
        except OSError:
            pass


def unlock_pty(p):
    p.expect(r"master key")
    p.type(MASTER + "\r")
    p.expect(r"saved in the vault")
