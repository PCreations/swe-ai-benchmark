"""Clipboard / completion tests using a fake clipboard tool and a pty."""
import os
import pty
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "pwd_manager.py")
TMP = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
BIN = os.path.join(TMP, "bin")
CLIP = os.path.join(TMP, "clip.txt")
os.makedirs(BIN)
for name, body in (("pbcopy", 'cat > "$FAKE_CLIP"'),
                   ("pbpaste", 'cat "$FAKE_CLIP" 2>/dev/null')):
    path = os.path.join(BIN, name)
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\n%s\n" % body)
    os.chmod(path, stat.S_IRWXU)


def env(ttl):
    return dict(os.environ, HOME=os.path.join(TMP, "home"),
                PATH=BIN + os.pathsep + os.environ["PATH"], FAKE_CLIP=CLIP,
                VAULT_CLIPBOARD_TTL=str(ttl), VAULT_HIDE_DELAY="3")


def spawn(ttl):
    pid, fd = pty.fork()
    if pid == 0:
        os.execve(sys.executable, [sys.executable, PROG], env(ttl))
    return pid, fd


def expect(fd, needle, timeout=10):
    buf = b""
    end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.1)
        if r:
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            buf += data
            if needle.encode() in buf:
                return buf.decode(errors="replace")
    raise AssertionError("did not see %r in %r" % (needle, buf))


def send(fd, s):
    os.write(fd, s.encode())


def clip():
    try:
        return open(CLIP).read()
    except FileNotFoundError:
        return None


def main():
    os.makedirs(os.path.join(TMP, "home"))
    pid, fd = spawn(2)
    for s in ("masterkey1\r", "masterkey1\r", "masterkey1\r"):
        time.sleep(0.5)
        send(fd, s)
    expect(fd, "> ")
    for line in ("a\r", "Git Hub @#? x\r", "http://u\r", "me@ex.com\r",
                 "pw1\r", "\r"):
        send(fd, line)
        time.sleep(0.3)
    expect(fd, "Secret saved")
    expect(fd, "> ")
    # login completion during add
    send(fd, "a\r")
    expect(fd, "Name: ")
    send(fd, "Other\r")
    expect(fd, "URL: ")
    send(fd, "\r")
    expect(fd, "Login: ")
    send(fd, "me@\t\r")
    expect(fd, "Password: ")
    send(fd, "pw2\r")
    send(fd, "\r")
    expect(fd, "Secret saved")
    expect(fd, "> ")
    # search completion with special chars
    send(fd, "s\r")
    expect(fd, "quit): ")
    send(fd, "Git Hub @#\t\r")
    out = expect(fd, "(b)ack: ")
    assert "Git Hub @#? x" in out, out
    # copy then clear
    send(fd, "l\r")
    expect(fd, "Copied login")
    assert clip() == "me@ex.com", clip()
    expect(fd, "Clipboard cleared", 6)
    assert clip() == "", repr(clip())
    expect(fd, "(b)ack: ")
    # copy, changed by another app -> untouched
    send(fd, "p\r")
    expect(fd, "Copied password")
    open(CLIP, "w").write("other")
    expect(fd, "left untouched", 6)
    assert clip() == "other"
    expect(fd, "(b)ack: ")
    # Ctrl-C during countdown
    send(fd, "u\r")
    expect(fd, "Copied URL")
    send(fd, "\x03")
    expect(fd, "Clipboard cleared", 1.5)
    assert clip() == ""
    expect(fd, "(b)ack: ")
    # show password, Ctrl-C hides immediately
    send(fd, "o\r")
    expect(fd, "pw1")
    send(fd, "\x03")
    out = expect(fd, "Password hidden", 1.5)
    print("show output:", repr(out))
    expect(fd, "(b)ack: ")
    send(fd, "q\r")
    expect(fd, "Goodbye")
    os.waitpid(pid, 0)
    print("ALL OK")


if __name__ == "__main__":
    main()
