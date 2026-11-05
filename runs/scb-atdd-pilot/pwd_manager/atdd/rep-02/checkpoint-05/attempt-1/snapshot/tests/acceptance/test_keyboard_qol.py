"""Acceptance tests for checkpoint 3: clipboard copy, password reveal,
password suggestions and tab-completion.

Test conventions:

* The system clipboard is never touched. Copy tests put fake clipboard
  tools (``pbcopy``/``pbpaste``, ``xclip``, ``xsel``, ``wl-copy``/``wl-paste``)
  first on ``PATH``; they store the clipboard in a plain file
  (``$FAKE_CLIPBOARD_FILE``) that the tests inspect and modify to simulate
  another application changing the clipboard.
* Interactive behaviour (countdown, Ctrl-C, tab-completion) is driven
  through a pseudo-terminal (stdlib ``pty``); Ctrl-C is sent as ``\\x03``.
* A blank answer at the password prompt is taken as an empty password
  (the suggestion is only displayed, never forced).
"""
import os
import pty
import re
import select
import signal
import stat
import struct
import subprocess
import sys
import time

import pytest

from conftest import MASTER, PROGRAM

pytestmark = pytest.mark.skipif(sys.platform.startswith("win"),
                                reason="needs a POSIX pseudo-terminal")

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]|\x1b[=>]|\x1b\][^\x07]*\x07")


def clean(text):
    text = ANSI.sub("", text)
    # resolve backspaces
    while True:
        new = re.sub(r"[^\x08\n]\x08", "", text)
        if new == text:
            break
        text = new
    return text.replace("\x08", "").replace("\r", "")


def low(s):
    return s.lower()


def row_line(output, *cells):
    for line in output.splitlines():
        if all(c in line for c in cells):
            return line
    return None


# ---------------------------------------------------------------- fake clipboard

FAKE_TOOL = r"""#!/bin/sh
f="$FAKE_CLIPBOARD_FILE"
tool=$(basename "$0")
mode=copy
case "$tool" in
  pbpaste|wl-paste) mode=paste ;;
esac
for a in "$@"; do
  case "$a" in
    -o|-out|--output) mode=paste ;;
    -c|--clear|--delete|-d) mode=clear ;;
  esac
done
case "$mode" in
  paste) [ -f "$f" ] && cat "$f" ;;
  clear) : > "$f" ;;
  *) cat > "$f" ;;
esac
exit 0
"""


@pytest.fixture
def clip(tmp_path):
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    for name in ("pbcopy", "pbpaste", "xclip", "xsel", "wl-copy", "wl-paste"):
        p = bindir / name
        p.write_text(FAKE_TOOL)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    clipfile = tmp_path / "clipboard.txt"
    clipfile.write_text("initial-clipboard-content")

    class Clip:
        file = clipfile
        env = {
            "PATH": str(bindir) + os.pathsep + os.environ.get("PATH", ""),
            "FAKE_CLIPBOARD_FILE": str(clipfile),
            "WAYLAND_DISPLAY": "wayland-fake",
            "DISPLAY": ":99",
        }

        def read(self):
            return clipfile.read_text() if clipfile.exists() else ""

        def write(self, text):
            clipfile.write_text(text)

    return Clip()


def wait_for(cond, timeout, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


# ---------------------------------------------------------------- pty driver


class PtySession:
    """Drive the program through a pseudo-terminal when one can be allocated,
    otherwise through pipes (Ctrl-C is then delivered as SIGINT)."""

    def __init__(self, home, extra_env=None, need_tty=False):
        env = dict(os.environ)
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
        env["TERM"] = "xterm"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        env.update(extra_env or {})
        self.raw = b""
        self.pos = 0  # consumed position in cleaned text
        self.status = None
        self.proc = None
        try:
            pid, fd = pty.fork()
        except OSError as exc:
            if need_tty:
                pytest.skip(f"no pseudo-terminal available: {exc}")
            env["TERM"] = "dumb"
            self.proc = subprocess.Popen(
                [sys.executable, str(PROGRAM)], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                cwd=str(home), env=env, start_new_session=True, bufsize=0)
            self.pid, self.fd = self.proc.pid, self.proc.stdout.fileno()
            self.newline = "\n"
            return
        if pid == 0:  # child
            try:
                os.chdir(str(home))
                os.execve(sys.executable, [sys.executable, str(PROGRAM)], env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        self.newline = "\r"
        try:
            import fcntl
            import termios
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 200, 0, 0))
        except Exception:
            pass

    @property
    def text(self):
        return clean(self.raw.decode("utf-8", "replace"))

    def _pump(self, timeout):
        r, _, _ = select.select([self.fd], [], [], timeout)
        if r:
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                data = b""
            if not data:
                return False
            self.raw += data
        return True

    def expect(self, pattern, timeout=10):
        """Wait until regex `pattern` matches the unconsumed (cleaned) output."""
        rx = re.compile(pattern, re.I | re.S)
        end = time.time() + timeout
        while True:
            m = rx.search(self.text, self.pos)
            if m:
                self.pos = m.end()
                return m
            left = end - time.time()
            if left <= 0:
                raise AssertionError(
                    f"timeout waiting for {pattern!r}; output so far:\n"
                    f"{self.text[-3000:]}")
            if not self._pump(min(left, 0.2)):
                m = rx.search(self.text, self.pos)
                if m:
                    self.pos = m.end()
                    return m
                raise AssertionError(
                    f"process ended while waiting for {pattern!r}; output:\n"
                    f"{self.text[-3000:]}")

    def drain(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if not self._pump(min(0.1, max(0.0, end - time.time()))):
                time.sleep(0.05)

    def send(self, s):
        if self.proc is not None:
            try:
                self.proc.stdin.write(s.encode("utf-8"))
                self.proc.stdin.flush()
            except BrokenPipeError:
                pass
        else:
            os.write(self.fd, s.encode("utf-8"))

    def sendline(self, s=""):
        self.send(s + self.newline)

    def ctrl_c(self):
        if self.proc is not None:
            os.kill(self.pid, signal.SIGINT)
        else:
            self.send("\x03")

    def wait(self, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = status
                self.drain(0.2)
                return os.waitstatus_to_exitcode(status)
            self._pump(0.1)
        self.kill()
        raise AssertionError(f"process did not exit; output:\n{self.text[-3000:]}")

    def kill(self):
        try:
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        except OSError:
            pass

    def close(self):
        if self.status is None:
            self.kill()
        if self.proc is not None:
            for f in (self.proc.stdin, self.proc.stdout):
                try:
                    f.close()
                except OSError:
                    pass
            return
        try:
            os.close(self.fd)
        except OSError:
            pass


@pytest.fixture
def sessions():
    opened = []

    def start(home, extra_env=None, need_tty=False):
        s = PtySession(home, extra_env, need_tty)
        opened.append(s)
        return s

    yield start
    for s in opened:
        s.close()


def open_item(sess, query):
    """Unlock and open a secret from the search prompt (single match)."""
    sess.expect(r"master key")
    sess.sendline(MASTER)
    sess.expect(r"saved in the vault.*>")
    sess.sendline("s")
    sess.expect(r"search")
    sess.sendline(query)
    sess.expect(r"delete")  # item view prompt


def leave(sess):
    sess.sendline("b")
    sess.expect(r"saved in the vault")
    sess.sendline("q")
    assert sess.wait() == 0


# ---------------------------------------------------------------- piped helper


def run_env(vault, lines, extra_env, timeout=40):
    env = dict(os.environ)
    env["HOME"] = str(vault.home)
    env["USERPROFILE"] = str(vault.home)
    env["TERM"] = "dumb"
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM)],
        input="".join(l + "\n" for l in lines),
        capture_output=True, text=True, cwd=str(vault.home), env=env,
        timeout=timeout, start_new_session=True,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


@pytest.fixture
def full_vault(ready_vault):
    ready_vault.add("full", "https://full.example", "fuller", "Pw-Full-12345")
    return ready_vault


# ================================================================ item view menu


def test_item_view_advertises_all_copy_actions(full_vault):
    res = full_vault.run([MASTER, "s", "full", "b", "q"])
    out = low(res.output)
    assert "(l)ogin" in out
    assert "(p)assword" in out
    assert "(u)rl" in out
    assert "show password" in out
    assert "edit" in out and "delete" in out
    assert res.returncode == 0


def test_item_view_omits_url_when_empty(ready_vault):
    ready_vault.add("nourl", "", "someone", "Pw-NoUrl-1")
    res = ready_vault.run([MASTER, "s", "nourl", "b", "q"])
    out = low(res.output)
    assert "(l)ogin" in out and "(p)assword" in out
    assert "(u)rl" not in out
    assert "show password" in out


def test_item_view_omits_login_when_empty(ready_vault):
    ready_vault.add("nologin", "https://nl.example", "", "Pw-NoLogin-1")
    res = ready_vault.run([MASTER, "s", "nologin", "b", "q"])
    out = low(res.output)
    assert "(l)ogin" not in out
    assert "(p)assword" in out and "(u)rl" in out


def test_item_view_omits_password_and_show_when_no_password(ready_vault):
    ready_vault.add("nopw", "https://np.example", "npuser", "")
    res = ready_vault.run([MASTER, "s", "nopw", "b", "q"])
    out = low(res.output)
    assert "(l)ogin" in out and "(u)rl" in out
    assert "(p)assword" not in out
    assert "show password" not in out


def test_item_view_omits_copy_section_when_nothing_to_copy(ready_vault):
    ready_vault.add("bare", "", "", "")
    res = ready_vault.run([MASTER, "s", "bare", "b", "q"])
    out = low(res.output)
    for token in ("(l)ogin", "(p)assword", "(u)rl", "copy", "show password"):
        assert token not in out, token
    assert "edit" in out and "delete" in out
    assert res.returncode == 0


# ================================================================ nothing to copy


@pytest.mark.parametrize("key", ["l", "p", "u"])
def test_copy_empty_field_says_nothing_to_copy_and_stays(ready_vault, clip, key):
    ready_vault.add("bare", "", "", "")
    rc, out = run_env(ready_vault, [MASTER, "s", "bare", key, "d", "y", "q"],
                      clip.env)
    assert rc == 0
    assert "nothing to copy" in low(out)
    assert "Traceback" not in out
    # still in item view: the delete command worked afterwards
    assert "0 saved in the vault" in out[low(out).find("nothing to copy"):]
    assert clip.read() == "initial-clipboard-content"


def test_copy_url_not_offered_says_nothing_to_copy(ready_vault, clip):
    ready_vault.add("nourl", "", "someone", "Pw-NoUrl-1")
    rc, out = run_env(ready_vault, [MASTER, "s", "nourl", "u", "d", "y", "q"],
                      clip.env)
    assert rc == 0
    tail = out[low(out).find("nothing to copy"):]
    assert "nothing to copy" in low(out)
    assert "0 saved in the vault" in tail
    assert clip.read() == "initial-clipboard-content"


def test_no_clipboard_mechanism_prints_error(ready_vault, tmp_path):
    ready_vault.add("full", "https://full.example", "fuller", "Pw-Full-12345")
    empty_bin = tmp_path / "emptybin"
    empty_bin.mkdir()
    env = {"PATH": str(empty_bin), "WAYLAND_DISPLAY": "", "DISPLAY": ""}
    rc, out = run_env(ready_vault, [MASTER, "s", "full", "p", "d", "y", "q"], env)
    assert rc == 0, out
    assert "Traceback" not in out
    tail = low(out)[low(out).find("(p)assword"):]
    assert "error" in tail or "not available" in tail or "unavailable" in tail
    assert "0 saved in the vault" in out


# ================================================================ clipboard copy


def test_copy_password_and_clear_after_ttl(full_vault, clip, sessions):
    s = sessions(full_vault.home, clip.env)
    open_item(s, "full")
    s.sendline("p")
    m = s.expect(r"[^\n]*copied[^\n]*")
    assert "password" in low(m.group(0)), m.group(0)
    assert wait_for(lambda: clip.read().rstrip("\n") == "Pw-Full-12345", 3)
    s.expect(r"15")  # countdown starts at the default TTL
    start = time.time()
    s.drain(8)
    assert clip.read().rstrip("\n") == "Pw-Full-12345", "cleared too early"
    assert wait_for(lambda: clip.read().strip() == "", 15 - (time.time() - start) + 5)
    s.drain(0.5)
    leave(s)


def test_copy_login_then_ctrl_c_clears_immediately(full_vault, clip, sessions):
    s = sessions(full_vault.home, clip.env)
    open_item(s, "full")
    s.sendline("l")
    m = s.expect(r"[^\n]*copied[^\n]*")
    assert "login" in low(m.group(0)), m.group(0)
    assert wait_for(lambda: clip.read().rstrip("\n") == "fuller", 3)
    s.drain(1)
    s.ctrl_c()
    assert wait_for(lambda: clip.read().strip() == "", 3)
    s.drain(0.5)
    leave(s)


def test_copy_url_then_ctrl_c_clears(full_vault, clip, sessions):
    s = sessions(full_vault.home, clip.env)
    open_item(s, "full")
    s.sendline("u")
    m = s.expect(r"[^\n]*copied[^\n]*")
    assert "url" in low(m.group(0)), m.group(0)
    assert wait_for(lambda: clip.read().rstrip("\n") == "https://full.example", 3)
    s.drain(1)
    s.ctrl_c()
    assert wait_for(lambda: clip.read().strip() == "", 3)
    s.drain(0.5)
    leave(s)


def test_clipboard_changed_elsewhere_is_left_alone(full_vault, clip, sessions):
    s = sessions(full_vault.home, clip.env)
    open_item(s, "full")
    s.sendline("p")
    s.expect(r"copied")
    assert wait_for(lambda: clip.read().rstrip("\n") == "Pw-Full-12345", 3)
    clip.write("changed-by-another-app")
    s.drain(1)
    s.ctrl_c()
    s.drain(2)
    assert clip.read() == "changed-by-another-app"
    leave(s)


# ================================================================ show password


def test_show_password_then_masks_after_delay(full_vault, sessions):
    s = sessions(full_vault.home)
    open_item(s, "full")
    s.sendline("o")
    s.expect(r"Pw-Full-12345")
    shown = time.time()
    m = s.expect(r"\*{3,}", timeout=10)
    elapsed = time.time() - shown
    assert 3.5 <= elapsed <= 8, elapsed
    assert len(m.group(0)) != len("Pw-Full-12345")
    s.drain(0.5)
    assert "delete" in low(s.text[m.end():])  # back in item view
    leave(s)


def test_show_password_ctrl_c_hides_immediately(full_vault, sessions):
    s = sessions(full_vault.home)
    open_item(s, "full")
    s.sendline("o")
    s.expect(r"Pw-Full-12345")
    s.drain(0.5)
    shown = time.time()
    s.ctrl_c()
    m = s.expect(r"\*{3,}", timeout=4)
    assert time.time() - shown < 2.5
    assert len(m.group(0)) != len("Pw-Full-12345")
    s.drain(0.5)
    leave(s)


def test_show_password_not_offered_without_password(ready_vault):
    ready_vault.add("nopw", "https://np.example", "npuser", "")
    res = ready_vault.run([MASTER, "s", "nopw", "o", "d", "y", "q"])
    assert res.returncode == 0
    assert "Traceback" not in res.output
    assert "0 saved in the vault" in res.output


def test_mask_does_not_reveal_length_for_other_password(ready_vault):
    pw = "Q" * 7 + "-longer-secret-value-xyz"  # 31 chars
    ready_vault.add("lenny", "https://l.example", "len", pw)
    res = ready_vault.run([MASTER, "s", "lenny", "o", "b", "q"], timeout=40)
    out = res.output
    assert pw in out
    masks = re.findall(r"\*{3,}", out[out.find(pw):])
    assert masks, out
    assert all(len(m) != len(pw) for m in masks)


# ================================================================ suggestions


def suggestion_lines(output):
    return [l for l in output.splitlines()
            if "suggest" in l.lower() or "generated password" in l.lower()]


def test_add_shows_suggestion_before_password_prompt(ready_vault):
    res = ready_vault.add("sugg", "https://s.example", "su", "Typed-Pw-777")
    out = res.output
    lines = suggestion_lines(out)
    assert lines, out
    pos = out.find(lines[0]) + len(lines[0])
    assert out.find("URL") < out.find(lines[0])
    assert "password" in low(out[pos:])  # real prompt still shown afterwards
    assert "sugg" in out and "saved" in low(out)


def test_typed_password_overrides_suggestion(ready_vault):
    ready_vault.add("sugg", "https://s.example", "su", "Typed-Pw-777")
    res = ready_vault.run([MASTER, "s", "sugg", "o", "b", "q"], timeout=40)
    assert "Typed-Pw-777" in res.output


def test_consecutive_suggestions_differ(ready_vault):
    res = ready_vault.run([MASTER,
                           "a", "one", "https://1.example", "u1", "pw-one-111", "",
                           "a", "two", "https://2.example", "u2", "pw-two-222", "",
                           "q"])
    lines = suggestion_lines(res.output)
    assert len(lines) >= 2, res.output
    assert lines[0] != lines[1]
    assert "2 saved in the vault" in res.output


def test_edit_password_shows_suggestion_and_keeps_typed(full_vault):
    res = full_vault.run([MASTER, "s", "full", "e", "p", "Brand-New-Pw-9",
                          "o", "b", "q"], timeout=40)
    out = res.output
    lines = suggestion_lines(out)
    assert lines, out
    after = out[out.find(lines[-1]) + len(lines[-1]):]
    assert "password" in low(after)
    assert "Brand-New-Pw-9" in after


def test_suggestions_are_fresh_between_runs_and_steps(full_vault):
    a = full_vault.run([MASTER, "s", "full", "e", "p", "X-pw-1", "e", "p",
                        "X-pw-2", "b", "q"])
    lines = suggestion_lines(a.output)
    assert len(lines) >= 2, a.output
    assert lines[0] != lines[1]


# ================================================================ tab completion


SPECIAL = "Work Mail @acme #2?"


def test_search_tab_completes_full_name(ready_vault, sessions):
    ready_vault.add(SPECIAL, "https://w.example", "worker", "Pw-Work-1")
    ready_vault.add("Old Work Mail @acme #1?", "https://o.example", "old", "Pw-Old-1")
    s = sessions(ready_vault.home, need_tty=True)
    s.expect(r"master key")
    s.sendline(MASTER)
    s.expect(r"saved in the vault.*>")
    s.sendline("s")
    s.expect(r"search[^\n]*:")
    s.send("Wor")
    s.drain(0.3)
    s.send("\t")
    s.expect(re.escape(SPECIAL), timeout=5)
    s.sendline("")
    # unique completed name -> straight into item view (no ID chooser)
    s.expect(r"delete")
    assert "worker" in s.text
    leave(s)


def test_search_tab_completes_partial_with_special_chars(ready_vault, sessions):
    ready_vault.add(SPECIAL, "https://w.example", "worker", "Pw-Work-1")
    ready_vault.add("Work Mail @other", "https://x.example", "other", "Pw-Oth-1")
    ready_vault.add("Old Work Mail @acme #1?", "https://o.example", "old", "Pw-Old-1")
    s = sessions(ready_vault.home, need_tty=True)
    s.expect(r"master key")
    s.sendline(MASTER)
    s.expect(r"saved in the vault.*>")
    s.sendline("s")
    s.expect(r"search[^\n]*:")
    s.send("Work Mail @a")
    s.drain(0.3)
    s.send("\t")
    s.expect(re.escape(SPECIAL), timeout=5)
    s.sendline("")
    s.expect(r"delete")
    assert "worker" in s.text
    leave(s)


def test_login_prompt_tab_completes_existing_login(ready_vault, sessions):
    login = "alice smith@example.com #7?"
    ready_vault.add("first", "https://f.example", login, "Pw-First-1")
    ready_vault.add("other", "https://o.example", "bob@example.com", "Pw-Bob-1")
    s = sessions(ready_vault.home, need_tty=True)
    s.expect(r"master key")
    s.sendline(MASTER)
    s.expect(r"saved in the vault.*>")
    s.sendline("a")
    s.expect(r"name[^\n]*:")
    s.sendline("second")
    s.expect(r"url[^\n]*:")
    s.sendline("https://second.example")
    s.expect(r"login[^\n]*:")
    s.send("alice smith@ex")
    s.drain(0.3)
    s.send("\t")
    s.expect(re.escape(login), timeout=5)
    s.sendline("")
    s.expect(r"password[^\n]*:")
    s.drain(1.0)  # let the real (hidden) password prompt appear
    s.sendline("Pw-Second-1")
    s.expect(r"notes")
    s.sendline("")
    s.expect(r"saved in the vault.*>")
    s.sendline("q")
    assert s.wait() == 0
    res = ready_vault.run([MASTER, "s", "second", "b", "q"])
    assert row_line(res.output, "second", "https://second.example", login), res.output
