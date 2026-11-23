from pathlib import Path

from conftest import MASTER, run_app, vault_files, add_cmds


def test_startup_creates_vault_dir(app):
    r = app.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert (app.home / ".vault").is_dir()


def test_setup_banner_welcome_and_salt_reminder(app):
    r = app.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert "Vault Password Manager" in r.out
    assert "welcome" in r.out.lower()
    assert "salt" in r.out.lower()
    assert "write" in r.out.lower()
    assert vault_files(app.home)


def test_setup_does_not_leave_vault_open(app):
    # Only the two setup entries: main menu must not be reached.
    r = app.run([MASTER, MASTER])
    assert not r.timed_out, r.out
    assert "saved in the vault" not in r.out
    assert vault_files(app.home)


def test_setup_rejects_short_key_and_restarts(app):
    r = app.run(["short", "short", MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert r.out.lower().count("welcome") >= 2 or r.out.count("Vault Password Manager") >= 2
    assert vault_files(app.home)
    # The valid key works, the short one does not create a vault key
    r2 = app.session(["q"])
    assert "0 saved in the vault" in r2.out


def test_setup_rejects_mismatch_and_restarts(app):
    r = app.run([MASTER, MASTER + "x", MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert r.out.lower().count("welcome") >= 2 or r.out.count("Vault Password Manager") >= 2
    r2 = app.session(["q"])
    assert "0 saved in the vault" in r2.out


def test_seven_char_key_rejected_eight_accepted(app):
    r = app.run(["abcdefg", "abcdefg", "abcdefgh", "abcdefgh", "abcdefgh", "q"])
    assert not r.timed_out, r.out
    r2 = app.session(["q"], key="abcdefgh")
    assert "0 saved in the vault" in r2.out
    r3 = app.session(["q", "q", "q"], key="abcdefg")
    assert "saved in the vault" not in r3.out


def test_unlock_shows_banner_and_menu(ready_app):
    r = ready_app.session(["q"])
    assert "Vault Password Manager" in r.out
    assert "0 saved in the vault" in r.out
    assert r.returncode == 0


def test_wrong_key_then_right_key(ready_app):
    r = ready_app.run(["wrong-key-1", MASTER, "q"])
    assert not r.timed_out, r.out
    assert "0 saved in the vault" in r.out
    assert r.returncode == 0


def test_two_wrong_then_right_still_unlocks(ready_app):
    r = ready_app.run(["wrong-key-1", "wrong-key-2", MASTER, "q"])
    assert not r.timed_out, r.out
    assert "0 saved in the vault" in r.out


def test_lockout_after_three_failures(ready_app):
    r = ready_app.run(["wrong-key-1", "wrong-key-2", "wrong-key-3", MASTER, "q"])
    assert not r.timed_out, r.out
    low = r.out.lower()
    assert "lock" in low and "master" in low
    assert "saved in the vault" not in r.out


def test_vault_persists_across_runs(ready_app):
    ready_app.session(add_cmds("Persisted", "p.example", "puser", "ppass") + ["q"])
    r = ready_app.session(["q"])
    assert "1 saved in the vault" in r.out


def test_missing_config_errors_nonzero(ready_app):
    before = vault_files(ready_app.home)
    ready_app.session(add_cmds("Changer", "c.example", "cuser", "cpass") + ["q"])
    after = vault_files(ready_app.home)
    changed = {p for p in after if before.get(p) != after[p]}
    assert changed, "no vault file changed after adding a secret"
    unchanged = [p for p in after if p not in changed]
    assert unchanged, "could not distinguish config file from payload"
    for p in unchanged:
        p.unlink()
    r = ready_app.run([MASTER, "q", "q"])
    assert not r.timed_out, r.out
    assert r.returncode not in (0, None)
    assert r.out.strip()
    assert "saved in the vault" not in r.out


def test_secrets_not_stored_in_plaintext(ready_app):
    pw = "Pl41nT3xtPassw0rdZ"
    note = "TopSecretNoteContentQ"
    ready_app.session(add_cmds("Bank", "bank.example", "me", pw, [note]) + ["q"])
    for p, data in vault_files(ready_app.home).items():
        assert pw.encode() not in data, p
        assert note.encode() not in data, p
    for p in ready_app.home.rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            assert pw.encode() not in data, p
            assert note.encode() not in data, p
