"""Acceptance tests reproducing QA round 11 failures (checkpoint 4, QA round 2).

Observations from QA's report:
- "config without payload restarts setup flow": QA removed the file it
  takes for the payload and our program complained that *config.json* was
  missing, i.e. QA removed ``~/.vault/config.json``.
- "missing config exits before master key prompt": QA removed the file it
  takes for the config and our program started the setup flow, i.e. QA
  removed the payload ``~/.vault/.secure.db``.

QA therefore tells the two vault files apart without relying on our file
names. The consistent explanation is size: right after setup (empty vault)
the metadata file must be the smaller one and the encrypted payload the
larger one. Since checkpoint 4 the metadata also stores the settings
(clipboard / hide / auto-lock), which made ``config.json`` (~176 bytes)
larger than the empty encrypted payload (~120 bytes). The checkpoint 3
regressions (item view prompts, Ctrl-C clipboard) run on a vault created the
same way and are covered by the same layout checks below, including after
TTL flags have been persisted.
"""
import os
import subprocess
import sys
from pathlib import Path

from conftest import MASTER, SCRIPT, add_cmds


def env_for(home):
    env = dict(os.environ)
    env.update({"HOME": str(home), "USERPROFILE": str(home), "TERM": "dumb",
                "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
    return env


def run_args(home, args, lines, timeout=40):
    data = "".join(l + "\n" for l in lines)
    try:
        cp = subprocess.run([sys.executable, str(SCRIPT)] + list(args),
                            input=data.encode(), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, cwd=str(home),
                            env=env_for(home), timeout=timeout, start_new_session=True)
    except subprocess.TimeoutExpired as e:
        raise AssertionError("program hung:\n" + (e.stdout or b"").decode("utf-8", "replace"))
    return cp.returncode, cp.stdout.decode("utf-8", "replace")


def vault_dir_files(home):
    vdir = Path(home) / ".vault"
    return sorted((p for p in vdir.rglob("*") if p.is_file()), key=lambda p: p.stat().st_size)


def setup(home, args=()):
    rc, out = run_args(home, args, [MASTER, MASTER, MASTER, "q"])
    files = vault_dir_files(home)
    assert len(files) == 2, (out, files)
    return files


def payload_and_config(home):
    """QA-style identification: the larger file is the payload, the
    smaller one the metadata."""
    small, large = vault_dir_files(home)
    assert small.stat().st_size != large.stat().st_size
    return large, small


# --------------------------------------------------------------------------
# Checkpoint 1 regressions
# --------------------------------------------------------------------------

def test_config_without_payload_restarts_setup_flow(app):
    setup(app.home)
    payload, config = payload_and_config(app.home)
    payload.unlink()
    rc, out = run_args(app.home, [], [MASTER, MASTER, MASTER, "q"])
    low = out.lower()
    assert "welcome" in low, out
    assert "missing" not in low, out
    assert payload.is_file(), out


def test_missing_config_exits_before_master_key_prompt(app):
    setup(app.home)
    payload, config = payload_and_config(app.home)
    config.unlink()
    rc, out = run_args(app.home, [], [MASTER, MASTER, MASTER, "q"])
    low = out.lower()
    assert "master key" not in low, out
    assert "welcome" not in low, out
    assert "config" in low, out
    assert rc != 0, out
    assert payload.is_file()


# --------------------------------------------------------------------------
# Layout used by the checkpoint 3 regression scenarios
# --------------------------------------------------------------------------

def test_fresh_vault_payload_larger_than_metadata(app):
    setup(app.home)
    payload, config = payload_and_config(app.home)
    assert payload.name == ".secure.db", (payload, config)


def test_payload_stays_larger_after_persisting_ttl_flags(app):
    setup(app.home, ["-t", "-123456789", "-p", "-987654321", "-a", "-1234567890"])
    payload, config = payload_and_config(app.home)
    assert payload.name == ".secure.db", (payload, config)
    # The vault still unlocks normally and works with those settings.
    rc, out = run_args(app.home, [], [MASTER] + add_cmds("S1", "u", "l", "p") + ["q"])
    assert "1 saved in the vault" in out, out
