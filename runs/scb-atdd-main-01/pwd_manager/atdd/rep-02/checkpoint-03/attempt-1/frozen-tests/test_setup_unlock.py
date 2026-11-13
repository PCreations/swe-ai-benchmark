import re

from conftest import MASTER, out_of, saved_count


def find_salt_file(runner, setup_output):
    """Return (token, path) where a token printed during setup appears in a vault file."""
    tokens = set(re.findall(r"[A-Za-z0-9+/=_\-]{12,}", setup_output))
    for path in runner.vault_files():
        try:
            content = path.read_bytes().decode("utf-8", "replace")
        except OSError:
            continue
        for tok in tokens:
            if tok in content:
                return tok, path
    return None, None


def test_first_run_setup_banner_and_welcome(runner):
    res = runner.setup()
    out = out_of(res)
    assert "Vault Password Manager" in out
    assert "welcome" in out.lower()
    assert runner.vault_dir.is_dir()


def test_setup_then_unlock_reaches_empty_menu(vault):
    res = vault.session("q\n")
    out = out_of(res)
    assert "Vault Password Manager" in out
    assert 0 in saved_count(out)
    assert res.returncode == 0


def test_setup_prints_salt_stored_in_config(runner):
    res = runner.setup()
    tok, path = find_salt_file(runner, out_of(res))
    assert tok is not None, "setup output should include the config salt value"
    assert "write" in out_of(res).lower()


def test_salt_reused_across_runs(runner):
    res = runner.setup()
    tok, path = find_salt_file(runner, out_of(res))
    assert path is not None
    runner.add("site", "http://x", "me", "pw12345")
    res2 = runner.session("q\n")
    assert 1 in saved_count(out_of(res2))
    assert path.exists()
    assert tok in path.read_bytes().decode("utf-8", "replace")


def test_short_key_rejected_and_setup_restarts(runner):
    res = runner.run(f"short\nshort\n{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    out = out_of(res)
    assert out.lower().count("welcome") >= 2 or out.count("Vault Password Manager") >= 2
    # The valid key works, the short one never became the master key.
    ok = runner.session("q\n")
    assert 0 in saved_count(out_of(ok))
    bad = runner.run("short\nshort\nshort\n")
    assert not saved_count(out_of(bad))


def test_mismatched_confirmation_rejected_and_setup_restarts(runner):
    res = runner.run(f"firstkey123\notherkey123\n{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    out = out_of(res)
    assert out.lower().count("welcome") >= 2 or out.count("Vault Password Manager") >= 2
    ok = runner.session("q\n")
    assert 0 in saved_count(out_of(ok))
    bad = runner.run("firstkey123\nfirstkey123\nfirstkey123\n")
    assert not saved_count(out_of(bad))


def test_wrong_key_then_correct_unlocks(vault):
    res = vault.run(f"wrongkey1\nwrongkey2\n{MASTER}\nq\n")
    assert 0 in saved_count(out_of(res))


def test_three_failures_lock_out(vault):
    res = vault.run("wrongkey1\nwrongkey2\nwrongkey3\n" + f"{MASTER}\nq\n")
    out = out_of(res)
    low = out.lower()
    assert "lock" in low and "master" in low
    assert not saved_count(out), "must not unlock after three failures"


def test_missing_config_is_error(runner):
    res = runner.setup()
    tok, path = find_salt_file(runner, out_of(res))
    assert path is not None
    assert len(runner.vault_files()) >= 2
    path.unlink()
    res2 = runner.run(f"{MASTER}\nq\n")
    assert res2.returncode != 0
    assert out_of(res2).strip()
    assert not saved_count(out_of(res2))
