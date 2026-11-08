"""Checkpoint 3 test support: fake clipboard, background runs (Ctrl-C), pty runs.

A fake system clipboard is put first on PATH for every program run, so the
tests never touch the real clipboard.  It impersonates the usual command-line
clipboard tools (pbcopy/pbpaste, xclip, xsel, wl-copy/wl-paste) and stores the
content in a file; every write is appended to a JSON-lines log.
"""
import json
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

FAKE_CLIP_SCRIPT = r'''#!{python}
import json, os, sys
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
store = os.environ["FAKE_CLIP_FILE"]
log = os.environ["FAKE_CLIP_LOG"]
paste = (
    name.endswith("paste")
    or "-o" in args or "-out" in args or "--output" in args or "-output" in args
)
if paste:
    foreign = os.environ.get("FAKE_CLIP_FOREIGN")
    if foreign is not None:
        sys.stdout.write(foreign)
    elif os.path.exists(store):
        with open(store, encoding="utf-8") as f:
            sys.stdout.write(f.read())
    sys.exit(0)
if "--clear" in args or "--delete" in args or (name == "wl-copy" and "-c" in args):
    data = ""
else:
    data = sys.stdin.read()
with open(store, "w", encoding="utf-8") as f:
    f.write(data)
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"tool": name, "args": args, "data": data}}) + "\n")
'''
FAKE_CLIP_TOOLS = ("pbcopy", "pbpaste", "xclip", "xsel", "wl-copy", "wl-paste")


class Clipboard:
    def __init__(self, root: Path):
        self.bindir = root / "fakebin"
        self.file = root / "clipboard.txt"
        self.log = root / "clipboard.log"
        self.bindir.mkdir(parents=True, exist_ok=True)
        for tool in FAKE_CLIP_TOOLS:
            path = self.bindir / tool
            path.write_text(FAKE_CLIP_SCRIPT.format(python=sys.executable), encoding="utf-8")
            path.chmod(0o755)

    def content(self):
        return self.file.read_text(encoding="utf-8") if self.file.exists() else None

    def writes(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)["data"]
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


def program_env(home: Path, clipboard=None, extra=None, no_clipboard=False, term="dumb"):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = term
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env.pop("PYTHONSTARTUP", None)
    if no_clipboard:
        empty = home.parent / "emptybin"
        empty.mkdir(exist_ok=True)
        env["PATH"] = str(empty)
        for var in ("DISPLAY", "WAYLAND_DISPLAY", "FAKE_CLIP_FILE", "FAKE_CLIP_LOG"):
            env.pop(var, None)
    elif clipboard is not None:
        env["PATH"] = str(clipboard.bindir) + os.pathsep + env.get("PATH", "")
        env["FAKE_CLIP_FILE"] = str(clipboard.file)
        env["FAKE_CLIP_LOG"] = str(clipboard.log)
        env.setdefault("DISPLAY", ":0")
        env.setdefault("WAYLAND_DISPLAY", "wayland-0")
    if extra:
        env.update(extra)
    return env


class Spawned:
    """A running program fed with all of its stdin up front; output is collected
    in the background so the test can wait for events and send Ctrl-C."""

    def __init__(self, argv, stdin_text, env, cwd):
        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
        self._chunks = []
        self._lock = threading.Lock()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        self.proc.stdin.write(stdin_text.encode("utf-8"))
        self.proc.stdin.close()

    def _read(self):
        while True:
            data = self.proc.stdout.read1(4096)
            if not data:
                return
            with self._lock:
                self._chunks.append(data)

    @property
    def output(self):
        with self._lock:
            return b"".join(self._chunks).decode("utf-8", "replace")

    def wait_for(self, predicate, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return True
            if self.proc.poll() is not None:
                self._reader.join(2)
                return bool(predicate())
            time.sleep(0.05)
        return False

    def interrupt(self):
        if self.proc.poll() is None:
            os.kill(self.proc.pid, signal.SIGINT)

    def finish(self, timeout=60):
        try:
            self.proc.wait(timeout)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait()
        self._reader.join(5)
        return self.output


_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][0-9A-Za-z]|\x1b[=>]|[\x07\x08]")


class PtySession:
    """The program attached to a pseudo-terminal, driven key by key."""

    def __init__(self, argv, env, cwd):
        import pty

        pid, fd = pty.fork()
        if pid == 0:  # child
            try:
                os.chdir(cwd)
                os.execve(argv[0], argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        self.raw = b""
        self.mark = 0

    @property
    def text(self):
        t = self.raw.decode("utf-8", "replace")
        return _ANSI.sub("", t).replace("\r", "")

    def _pump(self, timeout):
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return True
        try:
            data = os.read(self.fd, 4096)
        except OSError:
            return False
        if not data:
            return False
        self.raw += data
        return True

    def expect(self, pattern, timeout=20):
        """Wait until `pattern` (regex) appears in the output after the mark."""
        rx = re.compile(pattern, re.I)
        end = time.monotonic() + timeout
        while True:
            m = rx.search(self.text, self.mark)
            if m:
                self.mark = m.end()
                return True
            left = end - time.monotonic()
            if left <= 0 or not self._pump(min(left, 0.2)):
                m = rx.search(self.text, self.mark)
                if m:
                    self.mark = m.end()
                    return True
                return False

    def send(self, s):
        self.mark = len(self.text)
        os.write(self.fd, s.encode("utf-8"))

    def settle(self, seconds=0.5):
        end = time.monotonic() + seconds
        while time.monotonic() < end and self._pump(0.05):
            pass

    def close(self):
        try:
            os.kill(self.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            os.waitpid(self.pid, 0)
        except OSError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass


def pty_available():
    try:
        import pty  # noqa: F401
        master, slave = os.openpty()
        os.close(master)
        os.close(slave)
        return True
    except (ImportError, OSError):
        return False


def install(Vault, Result, PROGRAM, MASTER):
    """Patch the shared Vault helper so every run uses the fake clipboard."""

    def run(self, stdin_text, timeout=60, extra_env=None, no_clipboard=False):
        env = program_env(self.home, self.clipboard, extra_env, no_clipboard)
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

    def session(self, commands, key=MASTER, **kw):
        return self.run(f"{key}\n{commands}q\nq\nq\n", **kw)

    def spawn(self, commands, key=MASTER, extra_env=None):
        env = program_env(self.home, self.clipboard, extra_env)
        return Spawned([sys.executable, str(PROGRAM)], f"{key}\n{commands}q\nq\nq\n",
                       env, str(self.home))

    def pty_session(self):
        env = program_env(self.home, self.clipboard)
        return PtySession([sys.executable, str(PROGRAM)], env, str(self.home))

    def clipboard(self):
        if not hasattr(self, "_clipboard"):
            self._clipboard = Clipboard(self.home.parent)
        return self._clipboard

    Vault.run = run
    Vault.session = session
    Vault.spawn = spawn
    Vault.pty_session = pty_session
    Vault.clipboard = property(clipboard)
