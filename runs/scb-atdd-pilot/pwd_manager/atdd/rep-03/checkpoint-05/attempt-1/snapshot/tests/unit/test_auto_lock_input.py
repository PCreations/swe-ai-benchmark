import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pwd_manager as pm  # noqa: E402


@pytest.fixture
def pipe_stdin(monkeypatch):
    r, w = os.pipe()
    monkeypatch.setattr(sys, "stdin", os.fdopen(r, "r"))
    monkeypatch.setattr(pm, "_in_buf", b"")
    monkeypatch.setattr(pm, "_in_eof", False)
    yield w
    pm.disarm_auto_lock()
    os.close(w)


def test_read_line_raises_locked_when_idle(pipe_stdin, monkeypatch):
    monkeypatch.setattr(pm, "AUTO_LOCK", 1)
    pm.arm_auto_lock()
    start = time.monotonic()
    with pytest.raises(pm.Locked):
        pm.read_line("> ")
    assert time.monotonic() - start >= 0.9


def test_buffered_lines_are_served_without_waiting(pipe_stdin, monkeypatch):
    monkeypatch.setattr(pm, "AUTO_LOCK", 1)
    os.write(pipe_stdin, b"one\ntwo\n")
    pm.arm_auto_lock()
    assert pm.read_line() == "one"
    assert pm.read_line() == "two"


def test_no_timeout_when_disarmed(pipe_stdin):
    pm.disarm_auto_lock()
    os.write(pipe_stdin, "é\n".encode())
    assert pm.read_line() == "é"
