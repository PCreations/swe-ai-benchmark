"""Acceptance tests for appctl CLI entry point, command tree, and argument parsing.

Assumed registered commands (taken from the specification):
  - `help`         top-level command
  - `cli version`  (`cli` is a parent with subcommand `version`)
  - `site create`  (`site` is a parent with subcommand `create`; takes one
                    required positional `<site-name>`, no repeating positional,
                    and a required keyed parameter `--type=<type>`)
"""
import re

TOP_ERR = ("Error: '{0}' is not a registered appctl command. "
           "See 'appctl help' for available commands.")
SUB_ERR = ("Error: '{0}' is not a registered subcommand of '{1}'. "
           "See 'appctl help {1}' for available subcommands.")


def _listed_commands(stdout, candidates):
    """Return (name, description_column) for lines listing a command."""
    found = []
    for line in stdout.splitlines():
        m = re.match(r"^(\s+)(\S+)(\s{2,})(\S.*)$", line)
        if m and m.group(2) in candidates:
            found.append((m.group(2), len(m.group(1)) + len(m.group(2)) + len(m.group(3))))
    return found


# ---------------------------------------------------------------- no args help

def test_no_args_prints_help_exit_0(run):
    r = run()
    assert r.returncode == 0
    assert "help" in r.stdout
    assert "cli" in r.stdout
    assert "site" in r.stdout


def test_no_args_help_sorted_and_aligned(run):
    r = run()
    assert r.returncode == 0
    listed = _listed_commands(r.stdout, {"cli", "help", "site"})
    names = [n for n, _ in listed]
    assert set(names) == {"cli", "help", "site"}
    assert names == sorted(names, key=str.lower)
    cols = {c for _, c in listed}
    assert len(cols) == 1, f"descriptions not column aligned: {listed}"


def test_no_args_is_deterministic(run):
    assert run().stdout == run().stdout


# ---------------------------------------------------------------- rewrites

def test_version_flag_rewrites_to_cli_version(run):
    a = run("--version")
    b = run("cli", "version")
    assert b.returncode == 0
    assert b.stdout.strip() != ""
    assert a.returncode == b.returncode
    assert a.stdout == b.stdout


def test_command_help_flag_rewrites_to_help_command(run):
    a = run("cli", "--help")
    b = run("help", "cli")
    assert b.returncode == 0
    assert "version" in b.stdout
    assert a.returncode == b.returncode
    assert a.stdout == b.stdout


def test_subcommand_help_flag_rewrite(run):
    a = run("site", "create", "--help")
    b = run("help", "site", "create")
    assert b.returncode == 0
    assert a.stdout == b.stdout
    assert a.returncode == b.returncode


# ---------------------------------------------------------------- parent usage

def test_parent_without_handler_prints_subcommands(run):
    r = run("cli")
    assert "version" in r.stdout


def test_parent_site_lists_create(run):
    r = run("site")
    assert "create" in r.stdout


# ---------------------------------------------------------------- unknown commands

def test_unknown_top_level_command(run):
    r = run("zzqqxx")
    assert r.returncode == 1
    assert TOP_ERR.format("zzqqxx") in r.stderr
    assert "Did you mean" not in r.stderr


def test_unknown_top_level_with_suggestion(run):
    r = run("helpp")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    idx = lines.index(TOP_ERR.format("helpp"))
    assert lines[idx + 1] == "Did you mean 'help'?"


def test_unknown_top_level_suggestion_deterministic(run):
    a = run("sitee")
    b = run("sitee")
    assert a.returncode == 1
    assert "Did you mean 'site'?" in a.stderr
    assert a.stderr == b.stderr


def test_unknown_subcommand(run):
    r = run("cli", "zzqqxx")
    assert r.returncode == 1
    assert SUB_ERR.format("zzqqxx", "cli") in r.stderr
    assert "Did you mean" not in r.stderr


def test_unknown_subcommand_with_suggestion(run):
    r = run("cli", "versoin")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    idx = lines.index(SUB_ERR.format("versoin", "cli"))
    assert lines[idx + 1] == "Did you mean 'version'?"


def test_unknown_subcommand_of_site_with_suggestion(run):
    r = run("site", "craete")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    idx = lines.index(SUB_ERR.format("craete", "site"))
    assert lines[idx + 1] == "Did you mean 'create'?"


def test_unknown_errors_go_to_stderr_only(run):
    r = run("zzqqxx")
    assert "is not a registered" not in r.stdout


# ---------------------------------------------------------------- validation

def test_missing_required_positional_prints_usage(run):
    r = run("site", "create")
    assert r.returncode == 1
    assert re.search(r"usage: appctl site create\b", r.stdout)
    assert "<site-name>" in r.stdout


def test_too_many_positional_arguments(run):
    r = run("site", "create", "mysite", "extra1", "extra2", "--type=blog")
    assert r.returncode == 1
    assert "Error: Too many positional arguments: extra1 extra2" in r.stderr


def test_too_many_positional_for_cli_version(run):
    r = run("cli", "version", "extra")
    assert r.returncode == 1
    assert "Error: Too many positional arguments: extra" in r.stderr


def test_unknown_associative_argument(run):
    r = run("cli", "version", "--zzqqxx=1")
    assert r.returncode == 1
    assert "Error: Parameter errors:" in r.stderr
    assert "unknown --zzqqxx parameter" in r.stderr


def test_unknown_flag_argument(run):
    r = run("cli", "version", "--zzqqxx")
    assert r.returncode == 1
    assert "Error: Parameter errors:" in r.stderr
    assert "unknown --zzqqxx parameter" in r.stderr


def test_multiple_parameter_errors_each_on_own_line(run):
    r = run("cli", "version", "--aaqqxx=1", "--bbqqxx=2")
    assert r.returncode == 1
    lines = [l.strip() for l in r.stderr.splitlines()]
    hdr = next(i for i, l in enumerate(lines) if "Error: Parameter errors:" in l)
    rest = lines[hdr + 1:]
    assert any(l.startswith("unknown --aaqqxx parameter") for l in rest)
    assert any(l.startswith("unknown --bbqqxx parameter") for l in rest)
    assert r.stderr.count("Parameter errors:") == 1


def test_handler_not_run_when_validation_fails(run):
    ok = run("cli", "version")
    bad = run("cli", "version", "--zzqqxx=1")
    assert bad.returncode == 1
    assert ok.stdout.strip()
    assert ok.stdout.strip() not in bad.stdout
