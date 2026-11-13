"""Acceptance tests: manual/automatic locking, erase mode (-e), master-key
change advisory (-k) and the missing-config integrity guard."""
import re
import time
from pathlib import Path

import pytest

from conftest import MASTER, add_lines, setup_vault
from test_cli_import_export import run_args
from test_quick_actions import Live, base_env, live_procs  # noqa: F401 (fixture)

MENU_MARK = "[s] search"
BANNER_TEXT = "Vault Password Manager"


def files(home):
    d = Path(home) / ".vault"
    return d / "vault.dat", d / "config.json"


def snapshot(*paths):
    return {str(p): p.read_bytes() for p in paths}


def segment_before_key_prompt(out, start):
    """Text from `start` up to (excluding) the next master-key prompt."""
    tail = out[start:]
    idx = tail.lower().find("master key")
    assert idx >= 0, out
    return tail[:idx]


# ---------------------------------------------------------------- manual lock

def test_main_menu_advertises_lock_command(home):
    res = run_args(home, [], [MASTER, "q"])
    assert res.code == 0, res.out
    menu_line = next(l for l in res.out.splitlines() if MENU_MARK in l)
    assert re.search(r"\[l\]\s*lock", menu_line, re.I), menu_line


@pytest.mark.parametrize("cmd", ["l", "L"])
def test_lock_command_locks_and_requires_reauth(home, cmd):
    res = run_args(home, [], [MASTER, cmd, MASTER, "q"])
    assert res.code == 0, res.out
    first_menu = res.out.find(MENU_MARK)
    assert first_menu >= 0, res.out
    before_prompt = segment_before_key_prompt(res.out, first_menu)
    assert "lock" in before_prompt.lower(), res.out
    assert BANNER_TEXT in before_prompt, res.out
    # After the successful re-authentication, the main menu is shown again.
    assert res.out.count(MENU_MARK) == 2, res.out
    assert "goodbye" in res.out.lower()


def test_lock_command_three_wrong_keys_locks_out(home):
    res = run_args(home, [], [MASTER, "l", "wrong-1x", "wrong-2x", "wrong-3x", "q"])
    assert res.code != 0, res.out
    assert res.out.count(MENU_MARK) == 1, res.out
    assert "goodbye" not in res.out.lower()


def test_lock_command_two_wrong_then_correct_returns_to_menu(home):
    res = run_args(home, [], [MASTER, "l", "wrong-1x", "wrong-2x", MASTER, "q"])
    assert res.code == 0, res.out
    assert res.out.count(MENU_MARK) == 2, res.out


def test_lock_command_preserves_vault_contents(home):
    lines = add_lines("GitHub", "https://github.com", "octo", "pw-SECRET-1")
    res = run_args(home, [], [MASTER, *lines, "l", MASTER, "all", "b", "q"])
    assert res.code == 0, res.out
    assert res.out.lower().count("master key") >= 2, res.out
    tail = res.out[res.out.lower().rfind("master key"):]
    assert "GitHub" in tail, res.out


# ---------------------------------------------------------------- auto lock

def start_live(home, live_procs, args=()):
    live = Live.__new__(Live)
    # Re-implement Live construction with extra command-line arguments.
    import subprocess
    import sys
    import threading
    from conftest import SCRIPT
    live.proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=str(home),
        env=base_env(home),
        start_new_session=True,
    )
    live._buf = b""
    live._lock = threading.Lock()
    live._t = threading.Thread(target=live._reader, daemon=True)
    live._t.start()
    live_procs.append(live)
    return live


def set_auto_lock(home, seconds):
    res = run_args(home, ["-a", str(seconds)], [MASTER, "q"])
    assert res.code == 0, res.out


def test_idle_at_main_menu_locks_without_further_input(home, live_procs):
    set_auto_lock(home, 2)
    live = start_live(home, live_procs)
    live.send(MASTER)
    assert live.wait_for(lambda o: MENU_MARK in o), live.out
    menu_at = live.out.find(MENU_MARK)
    # No input is sent: the vault must lock by itself and ask for the key.
    assert live.wait_for(
        lambda o: "master key" in o[menu_at:].lower(), timeout=25
    ), live.out
    before_prompt = segment_before_key_prompt(live.out, menu_at)
    assert "lock" in before_prompt.lower(), live.out
    assert BANNER_TEXT in before_prompt, live.out
    live.send(MASTER)
    assert live.wait_for(lambda o: o.count(MENU_MARK) >= 2, timeout=20), live.out
    live.send("q")
    assert live.finish() == 0, live.out
    assert "goodbye" in live.out.lower()


def test_auto_lock_flag_applies_in_same_session(home, live_procs):
    live = start_live(home, live_procs, ["-a", "2"])
    live.send(MASTER)
    assert live.wait_for(lambda o: MENU_MARK in o), live.out
    menu_at = live.out.find(MENU_MARK)
    assert live.wait_for(
        lambda o: "master key" in o[menu_at:].lower(), timeout=25
    ), live.out
    assert "lock" in segment_before_key_prompt(live.out, menu_at).lower()
    live.kill()


def test_auto_lock_wrong_keys_three_times_locks_out(home, live_procs):
    set_auto_lock(home, 2)
    live = start_live(home, live_procs)
    live.send(MASTER)
    assert live.wait_for(lambda o: MENU_MARK in o), live.out
    menu_at = live.out.find(MENU_MARK)
    assert live.wait_for(
        lambda o: "master key" in o[menu_at:].lower(), timeout=25
    ), live.out
    live.send("wrong-1x", "wrong-2x", "wrong-3x")
    code = live.finish()
    assert code != 0, live.out
    assert live.out.count(MENU_MARK) == 1, live.out


def test_auto_lock_rearms_after_reauthentication(home, live_procs):
    set_auto_lock(home, 2)
    live = start_live(home, live_procs)
    live.send(MASTER)
    assert live.wait_for(lambda o: MENU_MARK in o), live.out
    assert live.wait_for(
        lambda o: o.lower().count("master key") >= 2, timeout=25
    ), live.out
    live.send(MASTER)
    assert live.wait_for(lambda o: o.count(MENU_MARK) >= 2, timeout=20), live.out
    second_menu = live.out.rfind(MENU_MARK)
    # Idle again: a second automatic lock happens.
    assert live.wait_for(
        lambda o: "master key" in o[second_menu:].lower(), timeout=25
    ), live.out
    assert "lock" in segment_before_key_prompt(live.out, second_menu).lower()
    live.kill()


def test_activity_resets_inactivity_timer(home, live_procs):
    set_auto_lock(home, 6)
    live = start_live(home, live_procs)
    live.send(MASTER)
    assert live.wait_for(lambda o: MENU_MARK in o), live.out
    menu_at = live.out.find(MENU_MARK)
    # Interact every second for ~10 seconds (longer than the timeout).
    for _ in range(10):
        time.sleep(1)
        live.send("cat")
        live.send("b")
    time.sleep(0.5)
    assert "master key" not in live.out[menu_at:].lower(), live.out
    live.send("q")
    assert live.finish() == 0, live.out


def test_idle_in_submenu_locks_on_next_input(home, live_procs):
    set_auto_lock(home, 2)
    live = start_live(home, live_procs)
    live.send(MASTER, "cat")
    assert live.wait_for(lambda o: "[b] back" in o), live.out
    menu_at = live.out.find("[b] back")
    time.sleep(4)
    live.send("b")
    assert live.wait_for(
        lambda o: "master key" in o[menu_at:].lower(), timeout=25
    ), live.out
    assert "lock" in segment_before_key_prompt(live.out, menu_at).lower()
    live.kill()


# ---------------------------------------------------------------- erase mode

def test_erase_confirmed_deletes_vault_and_config(home):
    vault, config = files(home)
    assert vault.is_file() and config.is_file()
    res = run_args(home, ["-e"], ["y"])
    assert res.code == 0, res.out
    assert "y / n" in res.out, res.out
    assert not vault.exists() and not config.exists()
    assert re.search(r"delet|eras|remov", res.out, re.I), res.out
    assert MENU_MARK not in res.out


@pytest.mark.parametrize("answer", ["", "n", "N"])
def test_erase_default_and_no_keep_files(home, answer):
    vault, config = files(home)
    before = snapshot(vault, config)
    res = run_args(home, ["-e"], [answer])
    assert "y / n" in res.out, res.out
    assert snapshot(vault, config) == before
    assert MENU_MARK not in res.out


def test_erase_invalid_answer_reprompts(home):
    vault, config = files(home)
    res = run_args(home, ["-e"], ["maybe", "yes please", "y"])
    assert res.code == 0, res.out
    assert res.out.count("y / n") >= 3, res.out
    assert not vault.exists() and not config.exists()


def test_erase_invalid_then_empty_keeps_files(home):
    vault, config = files(home)
    before = snapshot(vault, config)
    res = run_args(home, ["-e"], ["x", ""])
    assert res.out.count("y / n") >= 2, res.out
    assert snapshot(vault, config) == before


def test_erase_uses_custom_paths(home, tmp_path):
    vpath = tmp_path / "custom" / "my.vault"
    cpath = tmp_path / "custom" / "meta.json"
    args = ["-v", str(vpath), "-c", str(cpath)]
    res = run_args(home, args, [MASTER, MASTER, MASTER, "q"])
    assert res.code == 0, res.out
    assert vpath.is_file() and cpath.is_file()
    dvault, dconfig = files(home)
    before = snapshot(dvault, dconfig)
    res = run_args(home, [*args, "-e"], ["y"])
    assert res.code == 0, res.out
    assert not vpath.exists() and not cpath.exists()
    assert snapshot(dvault, dconfig) == before


def test_erase_then_next_run_offers_setup(home):
    res = run_args(home, ["-e"], ["y"])
    assert res.code == 0, res.out
    res = run_args(home, [], [MASTER, MASTER, MASTER, "q"])
    assert res.code == 0, res.out
    assert "welcome" in res.out.lower()


# ---------------------------------------------------------------- change key advisory

def test_change_key_flag_prints_guidance_and_exits(home):
    vault, config = files(home)
    before = snapshot(vault, config)
    res = run_args(home, ["-k"], [MASTER, "q"])
    assert res.code == 0, res.out
    low = res.out.lower()
    assert "export" in low and "import" in low and "json" in low, res.out
    assert "new vault" in low, res.out
    assert low.find("export") < low.rfind("import"), res.out
    assert MENU_MARK not in res.out
    assert "saved in the vault" not in res.out
    assert snapshot(vault, config) == before


# ---------------------------------------------------------------- integrity guard

def test_missing_config_with_existing_vault_errors(home):
    vault, config = files(home)
    config.unlink()
    before = snapshot(vault)
    res = run_args(home, [], [MASTER, "q"])
    assert res.code != 0, res.out
    low = res.out.lower()
    assert "config" in low and "restore" in low, res.out
    assert MENU_MARK not in res.out
    assert "welcome" not in low
    assert snapshot(vault) == before
    assert not config.exists()


def test_missing_custom_config_with_existing_vault_errors(tmp_path):
    home = tmp_path / "h"
    home.mkdir()
    vpath = tmp_path / "v" / "x.vault"
    cpath = tmp_path / "v" / "x.json"
    args = ["-v", str(vpath), "-c", str(cpath)]
    res = run_args(home, args, [MASTER, MASTER, MASTER, "q"])
    assert res.code == 0, res.out
    cpath.unlink()
    res = run_args(home, args, [MASTER, "q"])
    assert res.code != 0, res.out
    assert "restore" in res.out.lower(), res.out
    assert not cpath.exists()
