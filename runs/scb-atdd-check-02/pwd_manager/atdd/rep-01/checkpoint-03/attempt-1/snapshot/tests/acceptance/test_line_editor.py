"""Unit tests for the terminal line editor's Tab completion (no pty needed)."""
import importlib.util
import io
import sys

import pytest

from conftest import PROGRAM, strip_ansi


@pytest.fixture
def pm(monkeypatch):
    spec = importlib.util.spec_from_file_location("pwd_manager_ut", PROGRAM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    termios = pytest.importorskip("termios")
    monkeypatch.setattr(termios, "tcgetattr", lambda fd: [0, 0, 0, 0, 0, 0, [0] * 32])
    monkeypatch.setattr(termios, "tcsetattr", lambda *a: None)
    return mod


def drive(pm, monkeypatch, keys, completions):
    data = io.BytesIO(keys.encode("utf-8"))
    monkeypatch.setattr(pm.os, "read", lambda fd, n: data.read(n))
    monkeypatch.setattr(sys.stdin, "fileno", lambda: 0, raising=False)
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    line = pm._tty_read_line("Query: ", lambda: completions)
    return line, strip_ansi(out.getvalue()).replace("\r", "")


NAMES = ["Team Wiki @home #1?", "Bank", "Shop #42 ?promo"]


@pytest.mark.parametrize("partial,full", [
    ("Ban", "Bank"),
    ("Team W", "Team Wiki @home #1?"),
    ("Team Wiki @h", "Team Wiki @home #1?"),
    ("Shop #4", "Shop #42 ?promo"),
])
def test_tab_completes_full_name(pm, monkeypatch, partial, full):
    line, shown = drive(pm, monkeypatch, partial + "\t\r", NAMES)
    assert line == full
    assert full in shown[shown.find(partial) + len(partial):]


def test_backspace_and_no_match(pm, monkeypatch):
    line, _ = drive(pm, monkeypatch, "Zx\x7fz\t\r", NAMES)
    assert line == "Zz"
