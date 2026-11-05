import io
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pwd_manager as pm  # noqa: E402


@pytest.fixture
def paths(tmp_path, monkeypatch):
    vfile, cfile = tmp_path / "v.dat", tmp_path / "c.json"
    pm.set_custom_paths(str(vfile), str(cfile))
    yield vfile, cfile
    pm.set_custom_paths(None, None)


def feed(monkeypatch, text):
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


def test_erase_deletes_both_files(paths, monkeypatch, capsys):
    vfile, cfile = paths
    vfile.write_bytes(b"x")
    cfile.write_text("{}")
    feed(monkeypatch, "y\n")
    assert pm.erase_flow() == 0
    assert not vfile.exists() and not cfile.exists()
    assert "[y / n]" in capsys.readouterr().out


def test_erase_default_is_no(paths, monkeypatch):
    vfile, cfile = paths
    vfile.write_bytes(b"x")
    cfile.write_text("{}")
    feed(monkeypatch, "\n")
    assert pm.erase_flow() == 0
    assert vfile.exists() and cfile.exists()


def test_missing_config_guard(paths, capsys):
    vfile, _ = paths
    vfile.write_bytes(b"x")
    assert pm.main(["-v", str(vfile), "-c", str(paths[1])]) != 0
    assert "restore" in capsys.readouterr().err


@pytest.mark.skipif(not pm.HAVE_ALARM, reason="needs SIGALRM")
def test_idle_guard_raises_when_enabled(monkeypatch):
    monkeypatch.setitem(pm.SETTINGS, "auto_lock", 1)
    pm.set_idle_guard(True)
    try:
        start = time.monotonic()
        with pytest.raises(pm.VaultLocked):
            with pm.idle_guard():
                time.sleep(5)
        assert time.monotonic() - start < 3
    finally:
        pm.set_idle_guard(False)


def test_idle_guard_inactive_when_disabled(monkeypatch):
    monkeypatch.setitem(pm.SETTINGS, "auto_lock", 1)
    pm.set_idle_guard(False)
    with pm.idle_guard():
        time.sleep(1.2)
