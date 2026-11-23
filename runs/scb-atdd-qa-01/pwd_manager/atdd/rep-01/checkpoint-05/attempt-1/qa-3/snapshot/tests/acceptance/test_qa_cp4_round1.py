"""QA round 1 for checkpoint 4.

Reproduced observations:
  * `-c PATH` alone: the payload must stay at its default location,
    `~/.vault/.secure.db` (QA checks that exact file).
  * importing an empty JSON array is a successful import of zero items and
    must print "0 items have been imported." without touching the vault.
  * item-view prompt pollution: QA drives the program with stdin attached to
    a terminal while stdout is captured through a pipe. The terminal echoes
    the typed key on its own side, so nothing ends the prompt line in the
    captured output and the next message ("Nothing to copy: ...") lands on
    the prompt line, which makes absent actions look advertised.
"""
import os
import re
import select
import subprocess
import sys
import threading
import time

import pytest

from conftest import MASTER, PROGRAM

ANSI = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|\][^\x07]*\x07|[()][A-Za-z0-9]|[=>c])")


def plain(text):
    return ANSI.sub("", text).replace("\r", "")


def ok(r):
    assert not r.timed_out, r.output
    assert "Traceback" not in r.output, r.output
    return r


# ------------------------------------------------------------ -c only

def test_c_flag_only_uses_custom_config_with_default_payload(vault, tmp_path):
    cfg = tmp_path / "custom" / "nested" / "meta.json"
    r = ok(vault.run([MASTER, MASTER, MASTER, "q"], args=["-c", str(cfg)]))
    assert cfg.is_file(), r.output
    assert (vault.dir / ".secure.db").is_file(), (r.output, vault.files())
    assert not (vault.dir / "config.json").exists()
    # a second run with the same flag unlocks the same vault
    r = ok(vault.run([MASTER, "q"], args=["-c", str(cfg)]))
    assert "saved in the vault" in r.output, r.output


def test_default_run_stores_payload_in_secure_db(vault):
    r = ok(vault.setup())
    assert (vault.dir / ".secure.db").is_file(), (r.output, vault.files())


# ------------------------------------------------------------ empty import

def test_import_empty_array_reports_zero_items_and_preserves_data(ready_vault, tmp_path):
    v = ready_vault
    ok(v.session(v.add_secret("Keep", "https://k.example", "kim", "Kk-1") + ["q"]))
    before = {p: p.read_bytes() for p in v.files()}
    src = tmp_path / "empty.json"
    src.write_text("[]", encoding="utf-8")
    r = ok(v.run([MASTER, "y", "q"], args=["-i", str(src)]))
    out = plain(r.output)
    assert re.search(r"\b0 items have been imported\.", out), out
    assert "saved in the vault" not in out
    assert {p: p.read_bytes() for p in v.files()} == before
    r = ok(v.session(["s", "Keep", "b", "q"]))
    assert "kim" in r.output


# ------------------------------------------------------------ stdin on a terminal, stdout piped

class TtyIn:
    """stdin is a pseudo-terminal, stdout/stderr are a pipe (QA's setup)."""

    def __init__(self, home, args=()):
        import pty
        self.master, slave = pty.openpty()
        env = dict(os.environ)
        env.update(HOME=str(home), USERPROFILE=str(home), TERM="dumb",
                   PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM), *args],
            stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=str(home), env=env, start_new_session=True,
        )
        os.close(slave)
        self.buf = b""
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain_echo, daemon=True).start()
        self.deadline = time.monotonic() + 45

    def _read(self):
        while True:
            chunk = self.proc.stdout.read1(4096)
            if not chunk:
                return
            with self.lock:
                self.buf += chunk

    def _drain_echo(self):
        while True:
            try:
                r, _, _ = select.select([self.master], [], [], 0.2)
                if r and not os.read(self.master, 4096):
                    return
            except OSError:
                return
            if self.proc.poll() is not None:
                return

    @property
    def text(self):
        with self.lock:
            return self.buf.decode("utf-8", "replace")

    def wait(self, pattern, start=0):
        rx = re.compile(pattern, re.I)
        while time.monotonic() < self.deadline:
            m = rx.search(plain(self.text), start)
            if m:
                return m.end()
            if self.proc.poll() is not None:
                time.sleep(0.2)
                m = rx.search(plain(self.text), start)
                if m:
                    return m.end()
                break
            time.sleep(0.05)
        raise AssertionError(f"pattern {pattern!r} not seen:\n{plain(self.text)[-2000:]}")

    def send(self, line):
        os.write(self.master, (line + "\r").encode())

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=10)
        try:
            os.close(self.master)
        except OSError:
            pass


PW = "Qa4-Pass-77zz"
LOGIN = "erin@example.net"
URL = "https://qa4.example"


@pytest.fixture
def item_vault(ready_vault):
    v = ready_vault
    lines = (v.add_secret("LoginOnly", "", LOGIN, "", ["n1"])
             + v.add_secret("PassOnly", "", "", PW, ["n2"])
             + v.add_secret("UrlOnly", URL, "", "", ["n3"])
             + v.add_secret("NoneSet", "", "", "", ["n4"])
             + ["q"])
    ok(v.session(lines))
    return v


@pytest.mark.parametrize("name,key,absent", [
    ("LoginOnly", "p", ["password", "url"]),
    ("PassOnly", "u", ["login", "url"]),
    ("UrlOnly", "l", ["login", "password"]),
    ("NoneSet", "p", ["copy", "login", "password", "url"]),
])
def test_item_prompt_line_clean_when_stdin_is_terminal(item_vault, name, key, absent):
    s = TtyIn(item_vault.home)
    try:
        pos = s.wait(r"Master key:")
        s.send(MASTER)
        pos = s.wait(r"saved in the vault", pos)
        s.send("s")
        pos = s.wait(r"search query", pos)
        s.send(name)
        pos = s.wait(r"\(e\)dit[^\n]*", pos)
        s.send(key)
        # QA cp5 round 3: an unavailable copy key is an invalid choice and
        # must not print a "nothing to copy" message (QA asserts "copy" is
        # never shown for such items); wait for the invalid-choice answer.
        s.wait(r"please enter", pos)
        s.send("q")
        s.proc.wait(timeout=20)
    finally:
        s.close()
    lines = [ln.lower() for ln in plain(s.text).split("\n") if re.search(r"\(e\)dit", ln, re.I)]
    assert lines, plain(s.text)
    for ln in lines:
        for word in absent:
            assert word not in ln, (word, ln)


def _open_item_tty(s, name):
    pos = s.wait(r"Master key:")
    s.send(MASTER)
    pos = s.wait(r"saved in the vault", pos)
    s.send("s")
    pos = s.wait(r"search query", pos)
    s.send(name)
    return s.wait(r"\(e\)dit[^\n]*", pos)


def test_edit_prompt_line_lists_options_when_stdin_is_terminal(item_vault):
    s = TtyIn(item_vault.home)
    try:
        pos = _open_item_tty(s, "LoginOnly")
        s.send("e")
        pos = s.wait(r"\(b\)ack[^\n]*:", pos)
        s.send("b")
        s.wait(r"\(e\)dit", pos)
        s.send("q")
        s.proc.wait(timeout=20)
    finally:
        s.close()
    text = plain(s.text)
    prompt = [ln for ln in text.split("\n") if "(n)ame" in ln and "(b)ack" in ln]
    assert prompt, text
    for opt in ("(c)ategory", "(n)ame", "(u)rl", "(l)ogin", "(p)assword", "n(o)tes"):
        assert opt in prompt[-1], (opt, prompt[-1])


def test_search_tab_completion_echoes_when_stdin_is_terminal(ready_vault):
    v = ready_vault
    ok(v.session(v.add_secret("portal@work", "", "", "", ["n-work"])
                 + v.add_secret("portal#prod", "", "", "", ["n-prod"]) + ["q"]))
    s = TtyIn(v.home)
    try:
        pos = s.wait(r"Master key:")
        s.send(MASTER)
        pos = s.wait(r"saved in the vault", pos)
        s.send("s")
        pos = s.wait(r"search query", pos)
        os.write(s.master, b"portal@\t")
        pos = s.wait(r"portal@work", pos)
        os.write(s.master, b"\r")
        pos = s.wait(r"\(e\)dit", pos)
        s.send("q")
        s.proc.wait(timeout=20)
    finally:
        s.close()
    assert "n-work" in plain(s.text)
