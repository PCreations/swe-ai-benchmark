"""Acceptance tests: auto-lock on inactivity, manual lock command, erase mode
(-e), master-key change advisory (-k) and the startup integrity guard."""
import re
import time

import pytest

from conftest import MASTER, SAMPLE, add_cmd
from test_cli_import_export import _live_with_args, run_args, snapshot

MENU = "saved in the vault"
PROMPT = "Master key"
WRONG = "wrong-key-000"


def banner_marker(runner):
    """First non-empty line printed by a plain unlock run (the app banner)."""
    r = runner.session("q\n")
    lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    assert lines, r.all_output
    return lines[0]


def live(home, args=()):
    return _live_with_args(home, None, list(args))


# ---------------------------------------------------------------- auto-lock (idle)


def test_idle_at_menu_locks_without_input(ready):
    marker = banner_marker(ready)
    lv = live(ready.home, ["-a", "2"])
    lv.send(f"{MASTER}\n")
    lv.expect(MENU)
    after_menu = lv.pos
    # No further input: the program must lock on its own and ask for the key.
    lv.expect(PROMPT, timeout=15)
    tail = lv.text[after_menu:]
    assert re.search(r"(?i)lock", tail), lv.text
    assert marker in tail, lv.text
    lv.send(f"{MASTER}\n")
    lv.expect(MENU, timeout=10)
    assert lv.finish("q\n") == 0, lv.text


def test_idle_lock_three_failures_lockout(ready):
    lv = live(ready.home, ["-a", "2"])
    lv.send(f"{MASTER}\n")
    lv.expect(MENU)
    lv.expect(PROMPT, timeout=15)
    lv.send(f"{WRONG}\n{WRONG}\n{WRONG}\n")
    code = lv.finish()
    assert code != 0, lv.text
    after = lv.text[lv.pos:]
    assert MENU not in after, lv.text
    assert "Goodbye" not in after, lv.text


def test_idle_lock_two_failures_then_success(ready):
    lv = live(ready.home, ["-a", "2"])
    lv.send(f"{MASTER}\n")
    lv.expect(MENU)
    lv.expect(PROMPT, timeout=15)
    lv.send(f"{WRONG}\n{WRONG}\n{MASTER}\n")
    lv.expect(MENU, timeout=15)
    assert lv.finish("q\n") == 0, lv.text


def test_auto_lock_value_persisted_from_flag(ready):
    run_args(ready.home, ["-a", "2"], f"{MASTER}\nq\n")
    lv = live(ready.home)
    lv.send(f"{MASTER}\n")
    lv.expect(MENU)
    lv.expect(PROMPT, timeout=15)
    lv.send(f"{MASTER}\n")
    lv.expect(MENU, timeout=10)
    assert lv.finish("q\n") == 0, lv.text


def test_activity_resets_inactivity_timer(ready):
    lv = live(ready.home, ["-a", "4"])
    lv.send(f"{MASTER}\n")
    lv.expect(MENU)
    start = lv.pos
    # Interact every second for ~7s (longer than the timeout in total).
    for _ in range(7):
        time.sleep(1)
        lv.send("x\n")
        lv.expect(MENU, timeout=10)
    assert lv.finish("q\n") == 0, lv.text
    assert PROMPT not in lv.text[start:], lv.text


def test_default_timeout_does_not_lock_short_session(ready):
    lv = live(ready.home)
    lv.send(f"{MASTER}\n")
    lv.expect(MENU)
    start = lv.pos
    time.sleep(3)
    assert lv.finish("q\n") == 0, lv.text
    assert PROMPT not in lv.text[start:], lv.text


# ---------------------------------------------------------------- manual lock


def test_menu_advertises_lock_command(ready):
    r = ready.session("q\n")
    menu_part = r.stdout.split(MENU, 1)[1]
    menu_part = menu_part.split(">", 1)[0]
    assert re.search(r"(?i)\bl\b", menu_part), r.stdout
    assert re.search(r"(?i)lock", menu_part), r.stdout


@pytest.mark.parametrize("cmd", ["l", "L"])
def test_lock_command_reprompts_and_returns_to_menu(ready, cmd):
    marker = banner_marker(ready)
    r = ready.session(f"{cmd}\n{MASTER}\nq\n")
    assert r.returncode == 0, r.all_output
    assert r.stdout.count(PROMPT) == 2, r.all_output
    after_lock = r.stdout.split(MENU, 1)[1]
    assert marker in after_lock, r.all_output
    assert MENU in after_lock.split(PROMPT, 1)[1], r.all_output
    assert "Goodbye" in r.stdout


def test_lock_command_keeps_vault_contents(populated):
    r = populated.session(f"l\n{MASTER}\nq\n")
    assert r.returncode == 0, r.all_output
    assert r.stdout.count("3 saved in the vault") == 2, r.all_output


def test_lock_command_three_failures_lockout(ready):
    r = ready.session(f"l\n{WRONG}\n{WRONG}\n{WRONG}\nq\n")
    assert r.returncode != 0, r.all_output
    assert r.stdout.count(MENU) == 1, r.all_output
    assert "Goodbye" not in r.stdout


def test_lock_command_two_failures_then_success(ready):
    r = ready.session(f"l\n{WRONG}\n{WRONG}\n{MASTER}\nq\n")
    assert r.returncode == 0, r.all_output
    assert r.stdout.count(MENU) == 2, r.all_output


# ---------------------------------------------------------------- erase (-e)


def default_files(runner):
    return runner.vault_dir / "vault.dat", runner.vault_dir / "config.json"


def test_erase_yes_deletes_vault_and_config(ready):
    vault, conf = default_files(ready)
    assert vault.exists() and conf.exists()
    r = run_args(ready.home, ["-e"], "y\n")
    assert "Traceback" not in r.all_output, r.all_output
    assert "y / n" in r.stdout, r.all_output
    assert not vault.exists(), r.all_output
    assert not conf.exists(), r.all_output
    after = r.stdout.split("y / n", 1)[1]
    assert after.strip(), r.all_output  # a confirmation is printed
    assert MENU not in r.stdout
    assert PROMPT not in r.stdout


def test_erase_then_startup_creates_new_vault(ready):
    run_args(ready.home, ["-e"], "y\n")
    r = ready.run(f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert "Welcome" in r.stdout, r.all_output


@pytest.mark.parametrize("answer", ["\n", "n\n"])
def test_erase_no_or_empty_keeps_files(populated, answer):
    before = snapshot(populated)
    r = run_args(populated.home, ["-e"], answer)
    assert "Traceback" not in r.all_output, r.all_output
    assert "y / n" in r.stdout
    assert snapshot(populated) == before
    assert MENU not in r.stdout
    assert PROMPT not in r.stdout


def test_erase_invalid_answer_reprompts(populated):
    before = snapshot(populated)
    r = run_args(populated.home, ["-e"], "maybe\nyes\nn\n")
    assert r.stdout.count("y / n") == 3, r.all_output
    assert snapshot(populated) == before


def test_erase_invalid_then_yes_deletes(ready):
    vault, conf = default_files(ready)
    r = run_args(ready.home, ["-e"], "what\ny\n")
    assert r.stdout.count("y / n") == 2, r.all_output
    assert not vault.exists() and not conf.exists()


def test_erase_custom_paths_only(ready, tmp_path):
    vault = tmp_path / "cv" / "v.dat"
    conf = tmp_path / "cv" / "c.json"
    args = ["-v", vault, "-c", conf]
    run_args(ready.home, args, f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert vault.is_file() and conf.is_file()
    default_before = snapshot(ready)
    r = run_args(ready.home, [*args, "-e"], "y\n")
    assert "Traceback" not in r.all_output, r.all_output
    assert not vault.exists(), r.all_output
    assert not conf.exists(), r.all_output
    assert snapshot(ready) == default_before


# ---------------------------------------------------------------- change key (-k)


def test_change_key_prints_guidance_and_exits(populated):
    before = snapshot(populated)
    r = run_args(populated.home, ["-k"], "")
    assert "Traceback" not in r.all_output, r.all_output
    assert r.returncode == 0, r.all_output
    out = r.stdout.lower()
    assert "export" in out, r.stdout
    assert "json" in out, r.stdout
    assert "import" in out, r.stdout
    assert "new vault" in out, r.stdout
    assert PROMPT not in r.stdout
    assert MENU not in r.stdout
    assert snapshot(populated) == before


def test_change_key_guidance_order(populated):
    r = run_args(populated.home, ["-k"], "")
    out = r.stdout.lower()
    exp = out.find("export")
    new = out.find("new vault")
    imp = out.rfind("import")
    assert -1 < exp < imp, r.stdout
    assert new != -1 and exp < imp and new < imp, r.stdout


# ---------------------------------------------------------------- integrity guard


def test_missing_config_errors_and_advises_restore(populated):
    vault, conf = default_files(populated)
    conf.unlink()
    r = populated.run(f"{MASTER}\nq\n")
    assert r.returncode != 0, r.all_output
    out = r.all_output.lower()
    assert "config" in out, r.all_output
    assert "restor" in out, r.all_output
    assert MENU not in r.stdout
    assert vault.exists()


def test_missing_custom_config_errors_and_advises_restore(runner, tmp_path):
    vault = tmp_path / "g" / "v.dat"
    conf = tmp_path / "g" / "c.json"
    args = ["-v", vault, "-c", conf]
    run_args(runner.home, args, f"{MASTER}\n{MASTER}\n{MASTER}\n"
             + add_cmd(**SAMPLE[0]) + "q\n")
    conf.unlink()
    r = run_args(runner.home, args, f"{MASTER}\nq\n")
    assert r.returncode != 0, r.all_output
    out = r.all_output.lower()
    assert "config" in out and "restor" in out, r.all_output
    assert MENU not in r.stdout
    assert vault.exists()
