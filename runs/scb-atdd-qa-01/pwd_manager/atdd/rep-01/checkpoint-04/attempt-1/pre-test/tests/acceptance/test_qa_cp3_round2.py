"""QA round 2 (checkpoint 3) acceptance tests.

* copy confirmations use the wording QA waits for: "Copied <field> to clipboard."
* the show-password mask must not reveal the length, also for 8-character
  passwords (a fixed 8-star mask gives the length away)
* hidden prompts (master key, password) must read the program's own
  terminal on stdin, not a different controlling terminal behind /dev/tty:
  QA drives the program through a pty that is not its controlling tty, and
  every pty scenario that reached a hidden prompt hung (login completion,
  edit password suggestion, special-character search completion...).
"""
import os
import re
import select
import subprocess
import sys
import time

import pytest

from conftest import MASTER, PROGRAM
from test_keyboard_clipboard import (
    ITEM_PROMPT_RE, LOGIN, PW, URL, Live, base_env, clip_env, full_vault,  # noqa: F401
    make_fake_clipboard, ok, open_item, plain, wait_for,
)


@pytest.mark.parametrize("key,field,value", [
    ("l", "login", LOGIN),
    ("p", "password", PW),
    ("u", "url", URL),
])
def test_copy_confirmation_says_copied_field_to_clipboard(full_vault, tmp_path, key, field, value):
    bindir, clip = make_fake_clipboard(tmp_path)
    live = Live(full_vault.home, clip_env(bindir, clip))
    try:
        open_item(live, "FullItem")
        start = live.pos()
        live.send(key)
        live.expect(r"(?i)copied %s to clipboard\." % field, start)
        assert wait_for(lambda: clip.read_text() == value, 5), clip.read_text()
        live.sigint()
        out = live.finish(["b", "q"])
        assert "Traceback" not in out, out
    finally:
        live.kill()


def test_show_password_mask_differs_from_8_char_password_length(ready_vault):
    v = ready_vault
    pw = "abcd1234"  # 8 characters
    r = v.session(v.add_secret("EightPw", "", "", pw, ["n-eight"])
                  + ["s", "EightPw", "o", "b", "q"])
    ok(r)
    out = plain(r.output)
    i = out.index(pw, out.index("n-eight"))
    m = re.search(r"\*{3,}", out[i + len(pw):])
    assert m, out
    assert len(m.group(0)) != len(pw), m.group(0)


def test_hidden_prompts_read_stdin_terminal_not_other_controlling_tty(ready_vault):
    """stdin/stdout are pty B, the controlling terminal is another pty A."""
    import fcntl
    import pty
    import termios

    ctty_master, ctty_slave = pty.openpty()
    io_master, io_slave = pty.openpty()

    def make_ctty():
        os.setsid()
        try:
            fcntl.ioctl(ctty_slave, termios.TIOCSCTTY, 0)
        except OSError:
            pass

    proc = subprocess.Popen(
        [sys.executable, str(PROGRAM)],
        stdin=io_slave, stdout=io_slave, stderr=io_slave, cwd=str(ready_vault.home),
        env=base_env(ready_vault.home, term="xterm"), preexec_fn=make_ctty,
        pass_fds=(ctty_slave,),
    )
    os.close(io_slave)
    os.close(ctty_slave)
    buf = b""
    deadline = time.monotonic() + 30

    def expect(pattern, timeout=15):
        nonlocal buf
        end = min(time.monotonic() + timeout, deadline)
        pat = re.compile(pattern)
        while True:
            text = plain(buf.decode("utf-8", "replace"))
            if pat.search(text):
                return
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError("did not see %r; output:\n%s" % (pattern, text[-2000:]))
            r, _, _ = select.select([io_master, ctty_master], [], [], min(left, 0.2))
            for fd in r:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    data = b""
                if fd == io_master:
                    buf += data

    try:
        expect(r"(?i)master key")
        time.sleep(0.3)
        os.write(io_master, (MASTER + "\r").encode())
        expect(r"saved in the vault")
        os.write(io_master, b"q\r")
        expect(r"(?i)goodbye")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(5)
        for fd in (io_master, ctty_master):
            try:
                os.close(fd)
            except OSError:
                pass


def test_password_typed_right_after_suggestion_is_not_lost_in_tty(ready_vault):
    """QA waits for the suggestion line (it contains 'password') and types the
    password at once; keystrokes typed before the hidden prompt switched echo
    off must not be discarded (getpass flushes them), else the session hangs."""
    from test_keyboard_clipboard import SUGGEST_RE, PtySession

    v = ready_vault
    typed = "TypedFast-77"
    s = PtySession(v.home)
    try:
        s.expect(r"(?i)master key")
        s.write(MASTER + "\r")
        s.expect(r"saved in the vault")
        s.write("a\r")
        s.expect(r"Name:")
        s.write("FastPw\r")
        s.expect(r"URL:")
        s.write("\r")
        s.expect(r"Login:")
        s.write("\r")
        start = len(s.text)
        s.expect(SUGGEST_RE.pattern.join(["(?i)(?:", ")"]), start)
        s.write(typed + "\r")  # no wait for the "Password:" prompt
        s.expect(r"(?i)notes", start)
        s.write("\r")
        s.expect(r"1 saved in the vault", start)
        s.write("q\r")
        s.expect(r"Goodbye", start)
    finally:
        s.close()
    r = v.session(["s", "FastPw", "o", "b", "q"])
    ok(r)
    assert typed in r.output, r.output
