import re


def _command_lines(out, names):
    """Return {name: line} for lines whose first token is a given command name."""
    found = {}
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[0] in names and parts[0] not in found:
            found[parts[0]] = line
    return found


# ---------- top-level help ----------

def test_no_args_prints_help_exit_0(run):
    r = run()
    assert r.returncode == 0
    lines = _command_lines(r.stdout, {"cli", "help"})
    assert "cli" in lines and "help" in lines


def test_no_args_help_is_sorted_case_insensitive(run):
    r = run()
    out = r.stdout
    assert out.find("cli") != -1
    # gather candidate command lines: indented "name   description" lines
    names = []
    for line in out.splitlines():
        m = re.match(r"^\s+([A-Za-z][\w-]*)\s{2,}\S", line)
        if m:
            names.append(m.group(1))
    assert "cli" in names and "help" in names
    assert names == sorted(names, key=str.lower)


def test_no_args_help_columns_aligned(run):
    r = run()
    cols = set()
    for line in r.stdout.splitlines():
        m = re.match(r"^(\s+[A-Za-z][\w-]*\s{2,})\S", line)
        if m:
            cols.add(len(m.group(1)))
    assert len(cols) == 1, r.stdout


def test_no_args_help_deterministic(run):
    a, b = run(), run()
    assert a.returncode == 0 and a.stdout.strip()
    assert a.stdout == b.stdout


# ---------- rewrites ----------

def test_version_flag_rewrites_to_cli_version(run):
    a = run("--version")
    b = run("cli", "version")
    assert b.returncode == 0
    assert a.returncode == 0
    assert a.stdout == b.stdout
    assert a.stdout.strip() != ""


def test_help_flag_rewrites_to_help_command(run):
    a = run("cli", "--help")
    b = run("help", "cli")
    assert b.returncode == 0
    assert a.returncode == b.returncode
    assert a.stdout == b.stdout
    assert "version" in a.stdout


# ---------- parent without handler ----------

def test_parent_command_prints_usage_with_subcommands(run):
    r = run("cli")
    assert "version" in (r.stdout + r.stderr)
    assert "usage" in (r.stdout + r.stderr).lower()


# ---------- unknown commands ----------

TOP_MSG = ("Error: '{}' is not a registered appctl command. "
           "See 'appctl help' for available commands.")


def test_unknown_top_level_no_suggestion(run):
    r = run("zzqxvbnmkw")
    assert r.returncode == 1
    assert r.stderr.strip() == TOP_MSG.format("zzqxvbnmkw")
    assert "Did you mean" not in r.stderr


def test_unknown_top_level_with_suggestion(run):
    r = run("helpp")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    assert lines[0] == TOP_MSG.format("helpp")
    assert lines[1] == "Did you mean 'help'?"


def test_unknown_top_level_suggestion_deterministic(run):
    a, b = run("helpp"), run("helpp")
    assert "Did you mean 'help'?" in a.stderr
    assert a.stderr == b.stderr


SUB_MSG = ("Error: '{}' is not a registered subcommand of '{}'. "
           "See 'appctl help {}' for available subcommands.")


def test_unknown_subcommand_no_suggestion(run):
    r = run("cli", "zzqxvbnmkw")
    assert r.returncode == 1
    assert r.stderr.strip() == SUB_MSG.format("zzqxvbnmkw", "cli", "cli")


def test_unknown_subcommand_with_suggestion(run):
    r = run("cli", "versio")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    assert lines[0] == SUB_MSG.format("versio", "cli", "cli")
    assert lines[1] == "Did you mean 'version'?"


# ---------- argument validation ----------

def test_too_many_positional(run):
    r = run("cli", "version", "extra1", "extra2")
    assert r.returncode == 1
    assert "Error: Too many positional arguments: extra1 extra2" in r.stderr


def test_unknown_associative_argument(run):
    r = run("cli", "version", "--zzqxbogus=1")
    assert r.returncode == 1
    assert "Error: Parameter errors:" in r.stderr
    assert "unknown --zzqxbogus parameter" in r.stderr


def test_unknown_flag_argument(run):
    r = run("cli", "version", "--zzqxbogus")
    assert r.returncode == 1
    assert "Parameter errors:" in r.stderr
    assert "unknown --zzqxbogus parameter" in r.stderr


def test_multiple_unknown_associative_each_on_own_line(run):
    r = run("cli", "version", "--zzqxaaa=1", "--zzqxbbb=2")
    assert r.returncode == 1
    lines = [l.strip() for l in r.stderr.splitlines()]
    assert any("Parameter errors:" in l for l in lines)
    assert any(l.endswith("unknown --zzqxaaa parameter") for l in lines)
    assert any(l.endswith("unknown --zzqxbbb parameter") for l in lines)
    ia = next(i for i, l in enumerate(lines) if "zzqxaaa" in l)
    ib = next(i for i, l in enumerate(lines) if "zzqxbbb" in l)
    assert ia != ib


def test_handler_not_run_on_validation_error(run):
    ok = run("cli", "version")
    bad = run("cli", "version", "--zzqxbogus=1")
    assert ok.stdout.strip()
    assert ok.stdout.strip() not in bad.stdout or not bad.stdout.strip()
