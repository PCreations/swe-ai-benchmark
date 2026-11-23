"""Interactive (pty) check of tab completion, Ctrl-C and password reveal."""
import os
import pty
import re
import select
import signal
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "pwd_manager.py")
FAKEBIN = os.environ.get("FAKEBIN")


class Proc:
    def __init__(self, home):
        env = dict(os.environ, HOME=home, PWD_MANAGER_CLIPBOARD_TTL="30",
                   PWD_MANAGER_HIDE_DELAY="30", TERM="xterm")
        if FAKEBIN:
            env["PATH"] = FAKEBIN + ":" + env["PATH"]
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execve(sys.executable, [sys.executable, PROG], env)
        self.buf = ""

    def expect(self, pattern, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            m = re.search(pattern, self.buf)
            if m:
                self.buf = self.buf[m.end():]
                return m
            r, _, _ = select.select([self.fd], [], [], 0.2)
            if r:
                try:
                    self.buf += os.read(self.fd, 4096).decode("utf-8", "replace")
                except OSError:
                    break
        raise AssertionError("timeout waiting for %r; got %r"
                             % (pattern, self.buf[-500:]))

    def send(self, s):
        os.write(self.fd, s.encode())


home = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
p = Proc(home)
p.expect(r"Choose a master key: $"); p.send("password1\n")
p.expect("Confirm master key: "); p.send("password1\n")
p.expect("Enter master key: "); p.send("password1\n")
for name, login in [("My site #1? @x", "alice@example.com"),
                    ("Other one", "bob")]:
    p.expect("> "); p.send("a\n")
    p.expect("Name: "); p.send(name + "\n")
    p.expect("URL: "); p.send("http://u\n")
    p.expect("Login: ")
    if name == "Other one":
        p.send("al\t\n")  # should complete to alice@example.com
    else:
        p.send(login + "\n")
    p.expect("(?i)suggest")
    p.expect("Password: "); p.send("pw12345\n")
    p.expect("blank line"); p.send("\n")
p.expect("> "); p.send("all\n")
p.expect(r"Login\s*\r?\n")
p.expect("alice@example.com")
p.expect("alice@example.com")  # second secret got the completed login
p.expect("Enter search query: "); p.send("My site #1\t\n")
p.expect(r"My site #1\? @x")
p.expect("show password")
p.expect(r"\(b\)ack to vault: "); p.send("o\n")
p.expect("Password: pw12345")
time.sleep(0.5)
os.kill(p.pid, signal.SIGINT)
m = p.expect(r"Password: (\*+)")
assert len(m.group(1)) != 7, m.group(1)
p.expect(r"\(b\)ack to vault: "); p.send("l\n")
p.expect(r"copied|Error")
time.sleep(0.5)
os.kill(p.pid, signal.SIGINT)
p.expect(r"(?i)clipboard cleared|left untouched|could not clear")
p.expect(r"\(b\)ack to vault: "); p.send("b\n")
p.expect("> "); p.send("q\n")
p.expect("Goodbye")
print("PTY CHECK OK")
