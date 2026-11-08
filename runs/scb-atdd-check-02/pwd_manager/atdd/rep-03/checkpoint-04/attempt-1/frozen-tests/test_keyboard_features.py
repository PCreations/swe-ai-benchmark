"""Acceptance tests: clipboard copy, password reveal, password suggestions
and tab-completion.

Clipboard tests put fake clipboard tools (pbcopy/pbpaste, xclip, xsel,
wl-copy/wl-paste) first on PATH; they store the clipboard in a file so the
tests never touch a real clipboard and can observe/alter its contents.
Tab-completion tests drive the program through a pseudo-terminal.
"""
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time

import pytest

from conftest import MASTER, PROGRAM, SAMPLE
from test_categories_edit import discover_edit_keys, rows_with

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Za-z0-9]|\x1b[=>]|\x07")
ITEM_PROMPT = "show password"  # advertised in the item view of any secret with a password


def _restore_sigint():
    # Make sure the program can receive Ctrl-C even if the test runner
    # inherited an ignored SIGINT (e.g. when started in the background).
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def base_env(home, extra=None):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = "dumb"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        env.update(extra)
    return env


# ---------------------------------------------------------------- fake clipboard


FAKE_TOOLS = {
    "pbcopy": 'cat > "$FAKE_CLIP"\n',
    "pbpaste": 'cat "$FAKE_CLIP" 2>/dev/null\nexit 0\n',
    "xclip": (
        'for a in "$@"; do case "$a" in -o|-out) cat "$FAKE_CLIP" 2>/dev/null; exit 0;; esac; done\n'
        'cat > "$FAKE_CLIP"\n'
    ),
    "xsel": (
        'for a in "$@"; do case "$a" in\n'
        '  -o|--output) cat "$FAKE_CLIP" 2>/dev/null; exit 0;;\n'
        '  -c|--clear|-d|--delete) : > "$FAKE_CLIP"; exit 0;;\n'
        'esac; done\n'
        'cat > "$FAKE_CLIP"\n'
    ),
    "wl-copy": (
        'text=""; has_text=0\n'
        'for a in "$@"; do case "$a" in\n'
        '  -c|--clear) : > "$FAKE_CLIP"; exit 0;;\n'
        '  -*) ;;\n'
        '  *) text="$a"; has_text=1;;\n'
        'esac; done\n'
        'if [ $has_text = 1 ]; then printf "%s" "$text" > "$FAKE_CLIP"; else cat > "$FAKE_CLIP"; fi\n'
    ),
    "wl-paste": 'cat "$FAKE_CLIP" 2>/dev/null\nexit 0\n',
}


@pytest.fixture
def fake_clip(tmp_path):
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    for name, body in FAKE_TOOLS.items():
        p = bindir / name
        p.write_text("#!/bin/sh\n" + body)
        p.chmod(0o755)
    clip = tmp_path / "clipboard.txt"
    env = {
        "PATH": str(bindir) + os.pathsep + os.environ.get("PATH", ""),
        "FAKE_CLIP": str(clip),
        "DISPLAY": ":99",
        "WAYLAND_DISPLAY": "wayland-99",
    }
    return clip, env


def clip_text(clip):
    try:
        return clip.read_text()
    except FileNotFoundError:
        return None


def wait_for(cond, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


# ---------------------------------------------------------------- streaming session (pipes)


class Live:
    """Program run with pipes, read incrementally so signals can be timed."""

    def __init__(self, home, extra_env=None):
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=base_env(home, extra_env), cwd=str(home),
            start_new_session=True, preexec_fn=_restore_sigint,
        )
        self.buf = b""
        self.pos = 0
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._reader, daemon=True)
        self.thread.start()

    def _reader(self):
        while True:
            chunk = os.read(self.proc.stdout.fileno(), 4096)
            if not chunk:
                return
            with self.lock:
                self.buf += chunk

    @property
    def text(self):
        with self.lock:
            return self.buf.decode("utf-8", "replace")

    def send(self, text):
        self.proc.stdin.write(text.encode("utf-8"))
        self.proc.stdin.flush()

    def expect(self, pattern, timeout=20.0):
        rx = re.compile(pattern)
        end = time.monotonic() + timeout
        while True:
            m = rx.search(self.text, self.pos)
            if m:
                self.pos = m.end()
                return m
            if time.monotonic() > end:
                self.kill()
                raise AssertionError(f"pattern {pattern!r} not found in output:\n{self.text}")
            time.sleep(0.05)

    def interrupt(self):
        self.proc.send_signal(signal.SIGINT)

    def finish(self, text="", timeout=30):
        try:
            if text:
                self.send(text)
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.proc.wait(timeout=timeout)
        finally:
            self.kill()
        self.thread.join(timeout=5)
        return self.proc.returncode

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


def open_item(home, name, extra_env=None):
    live = Live(home, extra_env)
    live.send(f"{MASTER}\ns\n{name}\n")
    live.expect(re.escape(name))
    live.expect(ITEM_PROMPT)
    return live


COPIED = r"(?i)[^\n]*copied[^\n]*"


# ---------------------------------------------------------------- item view menu


def item_view_output(runner, name):
    r = runner.session(f"s\n{name}\nb\nq\n")
    assert r.returncode == 0, r.all_output
    return r.stdout


def test_item_view_advertises_all_copy_actions_and_show(populated):
    out = item_view_output(populated, "alphamail")
    assert "(l)ogin" in out
    assert "(p)assword" in out
    assert "(u)rl" in out
    assert "show password" in out.lower()
    low = out.lower()
    for word in ("edit", "delete", "search", "back"):
        assert word in low


def test_item_view_omits_missing_login_and_url(ready):
    ready.add_secrets([dict(name="pwonly", url="", login="", password="pw-only-123")])
    out = item_view_output(ready, "pwonly")
    assert "(p)assword" in out
    assert "show password" in out.lower()
    assert "(l)ogin" not in out
    assert "(u)rl" not in out


def test_item_view_omits_password_actions_without_password(ready):
    ready.add_secrets([dict(name="nopw", url="np.example", login="npuser", password="")])
    out = item_view_output(ready, "nopw")
    assert "(l)ogin" in out
    assert "(u)rl" in out
    assert "(p)assword" not in out
    assert "show password" not in out.lower()


def test_item_view_no_copy_section_when_nothing_to_copy(ready):
    ready.add_secrets([dict(name="hollow", url="", login="", password="", notes=["just-a-note"])])
    out = item_view_output(ready, "hollow")
    assert "just-a-note" in out
    assert "(l)ogin" not in out and "(p)assword" not in out and "(u)rl" not in out
    assert "show password" not in out.lower()
    assert not re.search(r"(?i)\bcopy\b", out), out
    low = out.lower()
    for word in ("edit", "delete", "search", "back"):
        assert word in low


# ---------------------------------------------------------------- nothing to copy


def test_copy_empty_fields_says_nothing_to_copy_and_stays(ready, fake_clip):
    clip, env = fake_clip
    ready.add_secrets([dict(name="pwonly", url="", login="", password="pw-only-123"),
                       dict(name="keeper", url="k.example", login="kuser", password="pw-keep")])
    live = Live(ready.home, env)
    # l and u are empty for this secret; then delete it from the item view.
    live.send(f"{MASTER}\ns\npwonly\nl\nu\nd\ny\n")
    rc = live.finish("q\n")
    out = live.text
    assert rc == 0, out
    assert len(re.findall(r"(?i)nothing to copy", out)) >= 2, out
    assert "Traceback" not in out
    assert clip_text(clip) in (None, "")
    # Still in the item view after the refusals: the delete was applied.
    r = ready.session("all\nb\nq\n")
    assert "pwonly" not in r.stdout
    assert "keeper" in r.stdout


def test_copy_password_when_no_password_says_nothing_to_copy(ready, fake_clip):
    clip, env = fake_clip
    ready.add_secrets([dict(name="hollow", url="", login="", password="")])
    live = Live(ready.home, env)
    live.send(f"{MASTER}\ns\nhollow\np\nl\nu\nd\ny\n")
    rc = live.finish("q\n")
    out = live.text
    assert rc == 0, out
    assert len(re.findall(r"(?i)nothing to copy", out)) >= 3, out
    assert "Traceback" not in out
    assert clip_text(clip) in (None, "")
    assert "hollow" not in ready.session("all\nb\nq\n").stdout


# ---------------------------------------------------------------- copy to clipboard


def test_copy_password_then_ctrl_c_clears_clipboard(populated, fake_clip):
    clip, env = fake_clip
    live = open_item(populated.home, "alphamail", env)
    live.send("p\n")
    line = live.expect(COPIED).group(0)
    assert "password" in line.lower(), line
    assert wait_for(lambda: clip_text(clip) == "SecretPw-ALPHA-777", 5), clip_text(clip)
    live.expect(r"15")  # countdown starts at the default time-to-live
    time.sleep(0.3)
    live.interrupt()
    assert wait_for(lambda: clip_text(clip) == "", 5), clip_text(clip)
    live.expect(ITEM_PROMPT)  # back in the item view
    rc = live.finish("b\nq\n")
    assert rc == 0, live.text
    assert "Traceback" not in live.text
    assert "Goodbye" in live.text


def test_copy_login_and_url(populated, fake_clip):
    clip, env = fake_clip
    live = open_item(populated.home, "alphamail", env)
    live.send("l\n")
    line = live.expect(COPIED).group(0)
    assert "login" in line.lower(), line
    assert wait_for(lambda: clip_text(clip) == "alice", 5), clip_text(clip)
    time.sleep(0.3)
    live.interrupt()
    assert wait_for(lambda: clip_text(clip) == "", 5), clip_text(clip)
    live.expect(ITEM_PROMPT)
    live.send("u\n")
    line = live.expect(COPIED).group(0)
    assert "url" in line.lower(), line
    assert wait_for(lambda: clip_text(clip) == "https://mail.example.com", 5), clip_text(clip)
    time.sleep(0.3)
    live.interrupt()
    assert wait_for(lambda: clip_text(clip) == "", 5), clip_text(clip)
    live.expect(ITEM_PROMPT)
    rc = live.finish("b\nq\n")
    assert rc == 0, live.text
    assert "Traceback" not in live.text


def test_ctrl_c_leaves_changed_clipboard_alone(populated, fake_clip):
    clip, env = fake_clip
    live = open_item(populated.home, "betabank", env)
    live.send("p\n")
    live.expect(COPIED)
    assert wait_for(lambda: clip_text(clip) == "SecretPw-BETA-888", 5), clip_text(clip)
    clip.write_text("someone-else")  # another application changed the clipboard
    time.sleep(0.3)
    live.interrupt()
    live.expect(ITEM_PROMPT)
    rc = live.finish("b\nq\n")
    assert rc == 0, live.text
    assert clip_text(clip) == "someone-else"


def test_clipboard_cleared_when_countdown_ends(populated, fake_clip):
    clip, env = fake_clip
    live = open_item(populated.home, "gammashop", env)
    live.send("p\n")
    live.expect(COPIED)
    start = time.monotonic()
    assert wait_for(lambda: clip_text(clip) == "SecretPw-GAMMA-999", 5), clip_text(clip)
    assert wait_for(lambda: clip_text(clip) == "", 30), clip_text(clip)
    assert time.monotonic() - start >= 10  # default time-to-live is 15 seconds
    live.expect(ITEM_PROMPT, timeout=10)
    rc = live.finish("b\nq\n")
    assert rc == 0, live.text
    assert "Traceback" not in live.text


def test_countdown_end_leaves_changed_clipboard_alone(populated, fake_clip):
    clip, env = fake_clip
    live = open_item(populated.home, "gammashop", env)
    live.send("p\n")
    live.expect(COPIED)
    assert wait_for(lambda: clip_text(clip) == "SecretPw-GAMMA-999", 5), clip_text(clip)
    clip.write_text("someone-else")
    live.expect(ITEM_PROMPT, timeout=30)  # countdown over, back in the item view
    rc = live.finish("b\nq\n")
    assert rc == 0, live.text
    assert clip_text(clip) == "someone-else"


def test_copy_without_clipboard_prints_error(populated, tmp_path):
    empty_bin = tmp_path / "emptybin"
    empty_bin.mkdir()
    env = {"PATH": str(empty_bin), "DISPLAY": "", "WAYLAND_DISPLAY": ""}
    live = open_item(populated.home, "alphamail", env)
    live.send("p\n")
    live.expect(r"(?i)error|unavailable|not available|no clipboard|could not|cannot|failed")
    live.expect(ITEM_PROMPT, timeout=10)  # still in the item view, no countdown
    rc = live.finish("b\nq\n")
    assert rc == 0, live.text
    assert "Traceback" not in live.text
    assert "Goodbye" in live.text


# ---------------------------------------------------------------- show password


def masks_after(out, pos):
    return [len(m) for m in re.findall(r"\*{3,}", out[pos:])]


def test_show_password_then_masked(populated):
    start = time.monotonic()
    r = populated.session("s\nalphamail\no\nb\nq\n")
    elapsed = time.monotonic() - start
    out = r.stdout
    assert r.returncode == 0, r.all_output
    pw = "SecretPw-ALPHA-777"
    assert pw in out
    pos = out.find(pw) + len(pw)
    masks = masks_after(out, pos)
    assert masks, out
    assert len(pw) not in masks  # mask does not reveal the length
    assert elapsed >= 4.5  # default hide delay is 5 seconds
    assert ITEM_PROMPT in out[pos:].lower()  # back in the item view


def test_show_password_ctrl_c_hides_immediately(populated):
    live = open_item(populated.home, "betabank")
    live.send("o\n")
    pw = "SecretPw-BETA-888"
    live.expect(re.escape(pw))
    time.sleep(0.3)
    sent = time.monotonic()
    live.interrupt()
    live.expect(r"\*{3,}", timeout=10)
    assert time.monotonic() - sent < 3.5
    live.expect(ITEM_PROMPT)
    rc = live.finish("b\nq\n")
    out = live.text
    assert rc == 0, out
    assert "Traceback" not in out
    pos = out.find(pw) + len(pw)
    assert len(pw) not in masks_after(out, pos)


# ---------------------------------------------------------------- password suggestions


SUGGEST = re.compile(r"(?i)suggest|generated password")


def suggestion_lines(out):
    return [l for l in out.splitlines() if SUGGEST.search(l)]


def test_add_shows_suggestion_before_password_prompt(ready):
    r = ready.add_secrets([
        dict(name="first", url="f.example", login="fuser", password="typed-pw-1"),
        dict(name="second", url="s.example", login="suser", password="typed-pw-2"),
    ])
    assert r.returncode == 0, r.all_output
    out = r.stdout
    lines = suggestion_lines(out)
    assert len(lines) >= 2, out
    assert lines[-1] != lines[-2]  # consecutive suggestions differ
    m = SUGGEST.search(out)
    assert out.lower().rfind("login", 0, m.start()) >= 0
    after = out[m.end():]
    assert "password" in after.lower()  # real password prompt still shown
    assert out.lower().find("notes", m.end()) >= 0
    # The typed value, not the suggestion, is saved.
    r2 = ready.session("s\nfirst\no\nb\nq\n")
    assert "typed-pw-1" in r2.stdout


def test_edit_password_shows_suggestion_and_keeps_typed(populated):
    keys, r = discover_edit_keys(populated)
    assert "password" in keys, r.stdout
    k = keys["password"]
    r = populated.session(f"s\nbetabank\ne\n{k}\nNewPw-BETA-424242\no\nb\nq\n")
    assert r.returncode == 0, r.all_output
    out = r.stdout
    edit_pos = out.find("Edit") if "Edit" in out else 0
    assert SUGGEST.search(out, edit_pos), out
    assert "NewPw-BETA-424242" in out
    assert "SecretPw-BETA-888" not in out


def test_suggestions_differ_across_add_and_edit(populated):
    keys, _ = discover_edit_keys(populated)
    k = keys["password"]
    r = populated.session(
        "a\ndelta\nd.example\ndan\npw-delta-1\n\n"
        f"s\nbetabank\ne\n{k}\npw-beta-new\nb\n"
        "s\ngammashop\ne\n" + f"{k}\npw-gamma-new\nb\nq\n")
    assert r.returncode == 0, r.all_output
    lines = suggestion_lines(r.stdout)
    assert len(lines) >= 3, r.stdout
    for a, b in zip(lines, lines[1:]):
        assert a != b


# ---------------------------------------------------------------- tab completion (pty)


class PtySession:
    def __init__(self, home):
        import fcntl
        import struct
        import termios

        try:
            self.master, slave = os.openpty()
        except OSError as exc:  # e.g. sandbox without pseudo-terminals
            pytest.skip(f"pseudo-terminal unavailable: {exc}")
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))

        def child_setup():
            _restore_sigint()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        env = base_env(home, {"TERM": "xterm"})
        env.pop("PYTHONIOENCODING", None)
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM)],
            stdin=slave, stdout=slave, stderr=slave, env=env, cwd=str(home),
            start_new_session=True, preexec_fn=child_setup, close_fds=True,
        )
        os.close(slave)
        self.raw = b""
        self.pos = 0
        self.eof = False

    @property
    def text(self):
        return ANSI.sub("", self.raw.decode("utf-8", "replace")).replace("\r", "")

    def _pump(self, timeout):
        if self.eof:
            time.sleep(timeout)
            return
        r, _, _ = select.select([self.master], [], [], timeout)
        if r:
            try:
                data = os.read(self.master, 4096)
            except OSError:
                data = b""
            if not data:
                self.eof = True
            self.raw += data

    def expect(self, pattern, timeout=20.0, at_end=False):
        rx = re.compile(pattern)
        end = time.monotonic() + timeout
        while True:
            text = self.text
            for m in rx.finditer(text, self.pos):
                if not at_end or not text[m.end():].strip():
                    self.pos = m.end()
                    return m
            if time.monotonic() > end:
                self.close()
                raise AssertionError(f"pattern {pattern!r} not found in output:\n{text}")
            self._pump(0.1)

    def send(self, text):
        os.write(self.master, text.encode("utf-8"))

    def close(self):
        if self.proc.poll() is None:
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        try:
            os.close(self.master)
        except OSError:
            pass

    def unlock(self):
        self.expect(r"(?i)master key[^\n]*:\s*", at_end=True)
        self.send(MASTER + "\r")
        self.expect(r"(?i)quit")
        self.expect(r">\s*", at_end=True)

    def quit(self):
        self.send("q\r")
        self.expect(r"Goodbye")
        self.close()
        return self.proc.returncode


TARGET = "Team Wiki @dev #7?"
DECOY = "Old Team Wiki @dev #9"


@pytest.fixture
def wiki(ready):
    r = ready.add_secrets(SAMPLE[:1] + [
        dict(name=DECOY, url="old.example", login="olduser", password="pw-old-1",
             notes=["note-OLDWIKI"]),
        dict(name=TARGET, url="wiki.example", login="wikiuser", password="pw-wiki-1",
             notes=["note-TEAMWIKI"]),
    ])
    assert r.returncode == 0, r.all_output
    return ready


def complete_search(home, partial):
    s = PtySession(home)
    s.unlock()
    s.send("s\r")
    s.expect(r"(?i)(search|query)[^\n]*[:>?]\s*", at_end=True)
    time.sleep(0.3)
    s.send(partial)
    time.sleep(0.3)
    s.send("\t")
    time.sleep(0.5)
    s.send("\r")
    # Plain substring search on the partial would match both secrets; the
    # completed full name matches only the target, opening its item view.
    s.expect(r"note-TEAMWIKI")
    assert "note-OLDWIKI" not in s.text
    s.expect(r"(?i)show password")
    time.sleep(0.3)
    s.send("b\r")
    s.expect(r"(?i)quit")
    s.expect(r">\s*", at_end=True)
    assert s.quit() == 0, s.text


@pytest.mark.parametrize("partial", ["Team W", "Team Wiki @dev #", "Team Wiki @dev #7"])
def test_search_tab_completes_secret_name(wiki, partial):
    complete_search(wiki.home, partial)


def test_login_prompt_tab_completes_existing_login(ready):
    ready.add_secrets([dict(name="corp", url="c.example", login="zed.user@corp #3?",
                            password="pw-corp-1"),
                       dict(name="other", url="o.example", login="amy", password="pw-o")])
    s = PtySession(ready.home)
    s.unlock()
    s.send("a\r")
    s.expect(r"(?i)name[^\n]*:\s*", at_end=True)
    s.send("newsite\r")
    s.expect(r"(?i)url[^\n]*:\s*", at_end=True)
    s.send("n.example\r")
    s.expect(r"(?i)login[^\n]*:\s*", at_end=True)
    time.sleep(0.3)
    s.send("zed.u")
    time.sleep(0.3)
    s.send("\t")
    time.sleep(0.5)
    s.send("\r")
    s.expect(r"(?i)password[^\n]*:\s*", at_end=True)
    time.sleep(0.2)
    s.send("pw-new-1\r")
    s.expect(r"(?i)notes")
    time.sleep(0.2)
    s.send("\r")
    s.expect(r"(?i)quit")
    s.expect(r">\s*", at_end=True)
    assert s.quit() == 0, s.text
    r = ready.session("all\nb\nq\n")
    rows = rows_with(r.stdout, "newsite")
    assert rows, r.stdout
    assert "zed.user@corp #3?" in rows[-1], r.stdout
