"""Acceptance tests: auto-lock, manual lock, erase mode, master key advisory,
config integrity guard (checkpoint 5)."""
import re
import time

import pytest

from conftest import MASTER
from kbd_helpers import base_env
from test_flags_import_export import LiveArgs, run_args

MENU_MARK = "saved in the vault"
BANNER_RE = re.compile(r"^\|\s*Vault Password Manager\s*\|\s*$", re.MULTILINE)
KEY_PROMPT_RE = re.compile(r"master key", re.IGNORECASE)
YN_RE = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.IGNORECASE)
LOCK_RE = re.compile(r"lock", re.IGNORECASE)
MENU_LINE_RE = re.compile(r"\[s\] search.*", re.IGNORECASE)


def default_files(v):
    return v.dir / "vault.dat", v.dir / "config.json"


def banners(text):
    return len(BANNER_RE.findall(text))


# ------------------------------------------------------------- manual lock


def test_main_menu_advertises_lock_command(ready_vault):
    r = ready_vault.session(["q"])
    menu_lines = MENU_LINE_RE.findall(r.out)
    assert menu_lines, r.out
    assert any(re.search(r"\[\s*l\s*\]", m, re.IGNORECASE) for m in menu_lines), menu_lines
    assert any(re.search(r"\block\b", m, re.IGNORECASE) for m in menu_lines), menu_lines
    assert menu_lines


@pytest.mark.parametrize("cmd", ["l", "L"])
def test_manual_lock_requires_reauth_and_returns_to_menu(ready_vault, cmd):
    r = ready_vault.session([cmd, MASTER, "q"])
    assert r.returncode == 0, r.all
    assert "Traceback" not in r.all
    # Banner shown at unlock and again at lock.
    assert banners(r.out) >= 2, r.out
    assert len(KEY_PROMPT_RE.findall(r.out)) >= 2, r.out
    assert r.out.count(MENU_MARK) >= 2, r.out
    after_lock = r.out.split(MENU_MARK, 1)[1]
    assert BANNER_RE.search(after_lock), after_lock
    assert KEY_PROMPT_RE.search(after_lock), after_lock


def test_manual_lock_does_not_return_to_menu_without_key(ready_vault):
    # Locked: closing input before re-authentication must not show the menu again.
    r = ready_vault.session(["l"])
    assert r.out.count(MENU_MARK) == 1, r.out
    after_lock = r.out.split(MENU_MARK, 1)[1]
    assert BANNER_RE.search(after_lock), after_lock
    assert KEY_PROMPT_RE.search(after_lock), after_lock


def test_manual_lock_allows_two_failures_then_success(ready_vault):
    r = ready_vault.session(["l", "wrong-key-1", "wrong-key-2", MASTER, "q"])
    assert r.returncode == 0, r.all
    after_lock = r.out.split(MENU_MARK, 1)[1]
    assert BANNER_RE.search(after_lock), after_lock
    assert "Unknown option" not in r.out, r.out
    assert len(KEY_PROMPT_RE.findall(after_lock)) >= 3, after_lock
    assert MENU_MARK in after_lock, after_lock


def test_manual_lock_three_failures_lock_out(ready_vault):
    r = ready_vault.session(["l", "wrong-key-1", "wrong-key-2", "wrong-key-3",
                             MASTER, "q"])
    assert r.returncode != 0, r.all
    assert "Traceback" not in r.all
    # The fourth (correct) key must not be accepted: menu shown only once.
    assert r.out.count(MENU_MARK) == 1, r.out


def test_manual_lock_keeps_vault_data(populated):
    r = populated.session(["l", MASTER, "q"])
    assert r.returncode == 0, r.all
    counts = re.findall(r"(\d+)[^\n]*saved in the vault", r.out)
    assert counts == ["4", "4"], r.out


# --------------------------------------------------------------- auto-lock


def _live(v, args):
    return LiveArgs(v.home, base_env(v.home), args)


def test_auto_lock_when_idle_at_main_menu(ready_vault):
    v = ready_vault
    s = _live(v, ["-a", "2"])
    try:
        s.send(MASTER)
        m = s.expect(MENU_MARK)
        # Stay idle: the vault must lock on its own.
        lock = s.expect(r"lock", start=m.end(), timeout=25)
        s.expect(r"Vault Password Manager\s*\|", start=lock.start(), timeout=10)
        p = s.expect(r"master key", start=lock.start(), timeout=10)
        s.send(MASTER)
        s.expect(MENU_MARK, start=p.end(), timeout=20)
        rc = s.finish("q")
        assert rc == 0, s.text
    finally:
        s.kill()
    assert "Traceback" not in s.text


def test_auto_lock_uses_persisted_configured_value(ready_vault):
    v = ready_vault
    r = run_args(v, ["-a", "2"], [MASTER, "q"])
    assert r.returncode == 0, r.all
    s = _live(v, [])
    try:
        s.send(MASTER)
        m = s.expect(MENU_MARK)
        lock = s.expect(r"lock", start=m.end(), timeout=25)
        s.expect(r"master key", start=lock.start(), timeout=10)
    finally:
        s.kill()


def test_auto_lock_three_failures_lock_out(ready_vault):
    v = ready_vault
    s = _live(v, ["-a", "2"])
    try:
        s.send(MASTER)
        m = s.expect(MENU_MARK)
        lock = s.expect(r"lock", start=m.end(), timeout=25)
        s.expect(r"master key", start=lock.start(), timeout=10)
        s.send("bad-key-1", "bad-key-2", "bad-key-3")
        rc = s.finish(MASTER, "q", timeout=40)
        assert rc != 0, s.text
        assert s.text.count(MENU_MARK) == 1, s.text
    finally:
        s.kill()


def test_no_auto_lock_while_user_is_active(ready_vault):
    v = ready_vault
    s = _live(v, ["-a", "5"])
    try:
        s.send(MASTER)
        m = s.expect(MENU_MARK)
        start = m.end()
        # Interact every second for ~9 seconds (well beyond the 5 s timeout).
        for _ in range(9):
            time.sleep(1)
            s.send("cat")
            time.sleep(0)
            s.send("b")
        time.sleep(0.5)
        window = s.text[start:]
        assert not LOCK_RE.search(window), window
        # After going idle it eventually locks.
        s.expect(r"lock", start=start, timeout=25)
    finally:
        s.kill()


def test_auto_lock_not_triggered_with_default_timeout(ready_vault):
    r = ready_vault.session(["cat", "b", "q"])
    assert r.returncode == 0, r.all
    after = r.out.split(MENU_MARK, 1)[1]
    assert not BANNER_RE.search(after), after


# ---------------------------------------------------------------- erase


def test_erase_yes_deletes_vault_and_config(ready_vault):
    v = ready_vault
    vault_file, cfg = default_files(v)
    assert vault_file.is_file() and cfg.is_file()
    r = run_args(v, ["-e"], ["y"])
    assert r.returncode == 0, r.all
    assert "Traceback" not in r.all
    assert YN_RE.search(r.out), r.out
    assert not vault_file.exists()
    assert not cfg.exists()
    assert re.search(r"delet|eras|remov", r.out, re.IGNORECASE), r.out
    assert MENU_MARK not in r.out


def test_erase_does_not_ask_for_master_key(ready_vault):
    v = ready_vault
    r = run_args(v, ["-e"], ["y"])
    assert "Enter master key" not in r.out, r.out
    assert not default_files(v)[0].exists()


@pytest.mark.parametrize("answer", ["n", ""])
def test_erase_no_or_default_keeps_files(ready_vault, answer):
    v = ready_vault
    before = v.files()
    r = run_args(v, ["-e"], [answer])
    assert r.returncode == 0, r.all
    assert YN_RE.search(r.out), r.out
    assert v.files() == before
    assert MENU_MARK not in r.out
    # Vault still opens.
    r2 = v.session(["q"])
    assert MENU_MARK in r2.out


def test_erase_reprompts_on_invalid_answer(ready_vault):
    v = ready_vault
    vault_file, cfg = default_files(v)
    r = run_args(v, ["-e"], ["maybe", "yes please", "y"])
    assert r.returncode == 0, r.all
    assert len(YN_RE.findall(r.out)) >= 3, r.out
    assert not vault_file.exists()
    assert not cfg.exists()


def test_erase_reprompt_then_enter_keeps_files(ready_vault):
    v = ready_vault
    before = v.files()
    r = run_args(v, ["-e"], ["x", ""])
    assert len(YN_RE.findall(r.out)) >= 2, r.out
    assert v.files() == before


def test_erase_uses_custom_paths(ready_vault, tmp_path):
    v = ready_vault
    dflt_vault, dflt_cfg = default_files(v)
    cv = tmp_path / "custom" / "my.vault"
    cc = tmp_path / "custom" / "my.cfg"
    r = run_args(v, ["-v", str(cv), "-c", str(cc)], [MASTER, MASTER, MASTER, "q"])
    assert cv.is_file() and cc.is_file(), r.all
    r = run_args(v, ["-e", "-v", str(cv), "-c", str(cc)], ["y"])
    assert r.returncode == 0, r.all
    assert not cv.exists()
    assert not cc.exists()
    assert dflt_vault.is_file()
    assert dflt_cfg.is_file()


def test_erase_default_paths_leave_custom_vault(ready_vault, tmp_path):
    v = ready_vault
    cv = tmp_path / "custom" / "my.vault"
    cc = tmp_path / "custom" / "my.cfg"
    run_args(v, ["-v", str(cv), "-c", str(cc)], [MASTER, MASTER, MASTER, "q"])
    assert cv.is_file() and cc.is_file()
    r = run_args(v, ["-e"], ["y"])
    assert r.returncode == 0, r.all
    dflt_vault, dflt_cfg = default_files(v)
    assert not dflt_vault.exists() and not dflt_cfg.exists()
    assert cv.is_file() and cc.is_file()


# ------------------------------------------------------- change master key


def test_change_key_advisory_prints_guidance_and_exits(ready_vault):
    v = ready_vault
    before = v.files()
    r = run_args(v, ["-k"], [])
    assert r.returncode == 0, r.all
    assert "Traceback" not in r.all
    low = r.out.lower()
    assert "export" in low, r.out
    assert "import" in low, r.out
    assert "json" in low, r.out
    assert re.search(r"new vault", low), r.out
    assert "Enter master key" not in r.out
    assert MENU_MARK not in r.out
    assert v.files() == before


def test_change_key_advisory_ignores_input(ready_vault):
    v = ready_vault
    before = v.files()
    r = run_args(v, ["-k"], [MASTER, "q"])
    assert r.returncode == 0, r.all
    assert MENU_MARK not in r.out, r.out
    assert v.files() == before


# ------------------------------------------------------- integrity guard


def test_missing_config_with_existing_vault_errors(ready_vault):
    v = ready_vault
    vault_file, cfg = default_files(v)
    cfg.unlink()
    before = vault_file.read_bytes()
    r = run_args(v, [], [MASTER, MASTER, MASTER, "q"])
    assert r.returncode != 0, r.all
    assert "Traceback" not in r.all
    low = r.all.lower()
    assert "config" in low, r.all
    assert "restore" in low, r.all
    assert MENU_MARK not in r.out
    assert vault_file.read_bytes() == before
    assert not cfg.exists()


def test_missing_custom_config_with_existing_custom_vault_errors(ready_vault, tmp_path):
    v = ready_vault
    cv = tmp_path / "c" / "v.dat"
    cc = tmp_path / "c" / "c.json"
    run_args(v, ["-v", str(cv), "-c", str(cc)], [MASTER, MASTER, MASTER, "q"])
    assert cv.is_file() and cc.is_file()
    cc.unlink()
    r = run_args(v, ["-v", str(cv), "-c", str(cc)], [MASTER, "q"])
    assert r.returncode != 0, r.all
    assert "restore" in r.all.lower(), r.all
    assert MENU_MARK not in r.out
