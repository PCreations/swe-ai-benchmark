import re

import pytest

from conftest import run_cli

ENTRY_RE = re.compile(r"^(\s+)([A-Za-z0-9][\w-]*)(\s{2,})(\S.*)$")


def listing_entries(text):
    entries = []
    for line in text.splitlines():
        m = ENTRY_RE.match(line)
        if m:
            entries.append((m.group(2), len(m.group(1)) + len(m.group(2)) + len(m.group(3)), m.group(4)))
    return entries


def top_level_names():
    r = run_cli()
    return [e[0] for e in listing_entries(r.stdout)]


# ---------- help listing ----------

def test_no_args_prints_help_and_exits_zero():
    r = run_cli()
    assert r.returncode == 0, r.stderr
    names = [e[0] for e in listing_entries(r.stdout)]
    assert "cli" in names
    assert "help" in names


def test_no_args_listing_sorted_case_insensitively():
    r = run_cli()
    names = [e[0] for e in listing_entries(r.stdout)]
    assert len(names) >= 2
    assert names == sorted(names, key=str.lower)


def test_no_args_listing_column_aligned_with_descriptions():
    r = run_cli()
    entries = listing_entries(r.stdout)
    assert len(entries) >= 2
    cols = {e[1] for e in entries}
    assert len(cols) == 1, entries
    for name, _, desc in entries:
        assert desc.strip(), name


def test_no_args_output_is_deterministic():
    assert run_cli().stdout == run_cli().stdout


# ---------- unknown commands ----------

def test_unknown_top_level_command():
    r = run_cli("zzqxwvnotacommand")
    assert r.returncode == 1
    assert (
        "Error: 'zzqxwvnotacommand' is not a registered appctl command. "
        "See 'appctl help' for available commands."
    ) in r.stderr
    assert "Did you mean" not in r.stderr


@pytest.mark.parametrize("typo,expected", [("hlep", "help"), ("clii", "cli")])
def test_unknown_top_level_command_with_suggestion(typo, expected):
    r = run_cli(typo)
    assert r.returncode == 1
    lines = [l for l in r.stderr.splitlines() if l.strip()]
    msg = (
        f"Error: '{typo}' is not a registered appctl command. "
        "See 'appctl help' for available commands."
    )
    assert msg in lines
    idx = lines.index(msg)
    assert lines[idx + 1].strip() == f"Did you mean '{expected}'?"


def test_suggestion_is_deterministic():
    a = run_cli("hlep")
    b = run_cli("hlep")
    assert a.stderr == b.stderr
    assert a.returncode == b.returncode == 1


def test_unknown_subcommand():
    r = run_cli("cli", "zzqxwvnotasub")
    assert r.returncode == 1
    assert (
        "Error: 'zzqxwvnotasub' is not a registered subcommand of 'cli'. "
        "See 'appctl help cli' for available subcommands."
    ) in r.stderr
    assert "Did you mean" not in r.stderr


def test_unknown_subcommand_with_suggestion():
    r = run_cli("cli", "versoin")
    assert r.returncode == 1
    lines = [l for l in r.stderr.splitlines() if l.strip()]
    msg = (
        "Error: 'versoin' is not a registered subcommand of 'cli'. "
        "See 'appctl help cli' for available subcommands."
    )
    assert msg in lines
    assert lines[lines.index(msg) + 1].strip() == "Did you mean 'version'?"


# ---------- parent command without handler / rewrites ----------

def test_parent_command_prints_usage_with_subcommands():
    r = run_cli("cli")
    out = r.stdout + r.stderr
    assert "version" in out
    assert "usage" in out.lower()


def test_version_flag_rewritten_to_cli_version():
    a = run_cli("--version")
    b = run_cli("cli", "version")
    assert b.returncode == 0, b.stderr
    assert b.stdout.strip()
    assert a.returncode == b.returncode
    assert a.stdout == b.stdout


def test_command_help_flag_rewritten_to_help_command():
    a = run_cli("cli", "--help")
    b = run_cli("help", "cli")
    assert b.returncode == 0, b.stderr
    assert "version" in b.stdout
    assert a.returncode == b.returncode
    assert a.stdout == b.stdout


# ---------- argument validation ----------

def test_unknown_associative_argument_rejected():
    r = run_cli("cli", "version", "--zzqxwvbogus=1")
    assert r.returncode == 1
    assert "Parameter errors:" in r.stderr
    assert "unknown --zzqxwvbogus parameter" in r.stderr


def test_unknown_flag_rejected():
    r = run_cli("cli", "version", "--zzqxwvbogus")
    assert r.returncode == 1
    assert "unknown --zzqxwvbogus parameter" in r.stderr


def test_multiple_unknown_associative_arguments_each_on_own_line():
    r = run_cli("cli", "version", "--zzqaaa=1", "--zzqbbb=2")
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert any("Parameter errors:" in l for l in lines)
    assert any("unknown --zzqaaa parameter" in l for l in lines)
    assert any("unknown --zzqbbb parameter" in l for l in lines)
    assert not any("zzqaaa" in l and "zzqbbb" in l for l in lines)


def test_too_many_positional_arguments():
    r = run_cli("cli", "version", "extra1")
    assert r.returncode == 1
    assert "Error: Too many positional arguments: extra1" in r.stderr


def test_strict_mode_still_dispatches_commands():
    r = run_cli("cli", "version", env_extra={"APPCTL_STRICT_ARGS_MODE": "1"})
    assert r.returncode == 0, r.stderr
    assert r.stdout == run_cli("cli", "version").stdout


# ---------- site create (only if registered) ----------

def _require_site_create():
    if "site" not in top_level_names():
        pytest.skip("site command not registered")
    if "create" not in run_cli("help", "site").stdout:
        pytest.skip("site create not registered")


def test_site_create_missing_positional_prints_usage():
    _require_site_create()
    r = run_cli("site", "create")
    assert r.returncode == 1
    assert "usage: appctl site create" in r.stdout


def test_site_create_unknown_param_suggestion():
    _require_site_create()
    help_text = run_cli("help", "site", "create").stdout
    if "--type" not in help_text:
        pytest.skip("site create has no --type parameter")
    r = run_cli("site", "create", "mysite", "--tpye=x")
    assert r.returncode == 1
    assert "Parameter errors:" in r.stderr
    assert "unknown --tpye parameter" in r.stderr
    assert "Did you mean" in r.stderr and "--type" in r.stderr
