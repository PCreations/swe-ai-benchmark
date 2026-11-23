"""Acceptance tests: output formatting, colorization, messages, logging,
confirmation prompts and STDIN input.

Data source for the formatter tests is the `cli alias list` command, which
lists the explicitly configured aliases (the implicit `@all` group is not
listed), sorted by alias name, one result item per alias:

    appctl cli alias list [--format=<format>] [--fields=<fields>] [--field=<field>]

Handler field order: alias, ssh, user, path, members
  * alias   - alias name (also the item ID used by --format=ids)
  * ssh     - ssh value or "" when absent
  * user    - user value or "" when absent
  * path    - path value or "" when absent
  * members - list of member aliases for groups, [] otherwise

    appctl cli alias get <alias> [--format=<format>]

prints the alias definition (the positional may come from STDIN).
"""
import csv
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

APP = Path(__file__).resolve().parents[2] / "appctl.py"

ESC = "\x1b["
TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00|\+0000| UTC)")
DELIM_RE = re.compile(r"^\s*([-=#*~_])\1{2,}.*$")

ALIASES = """\
"@beta":
  ssh: beta.example
  user: bob
"@alpha":
  ssh: alpha.example
  user: alice
"@grp":
  - "@alpha"
  - "@beta"
"""


class Env:
    def __init__(self, tmp):
        self.project = tmp / "project"
        self.project.mkdir()
        self.root_dir = tmp / "root"
        self.root_dir.mkdir()
        self.global_cfg = tmp / "global" / "config.yml"
        self.global_cfg.parent.mkdir()
        self.home = tmp / "home"
        self.home.mkdir()

    @property
    def log_path(self):
        return self.root_dir / "logs" / "appctl.log"

    def log(self):
        return self.log_path.read_text() if self.log_path.exists() else ""

    def config(self, text):
        (self.project / "appctl.yml").write_text(text)

    def run(self, *args, input=None, extra=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        env["APPCTL_CONFIG_PATH"] = str(self.global_cfg)
        if extra:
            env.update(extra)
        kw = {"input": input} if input is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run(
            [sys.executable, str(APP), *args],
            capture_output=True, text=True, timeout=30,
            cwd=str(self.project), env=env, **kw,
        )


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def ea(e):
    e.config(ALIASES)
    return e


def ok(r):
    assert r.returncode == 0, (r.stdout, r.stderr)
    return r


# ---------------------------------------------------------------- formats

def test_json_format_pretty_printed_with_key_order(ea):
    r = ok(ea.run("cli", "alias", "list", "--format=json"))
    data = json.loads(r.stdout)
    assert [d["alias"] for d in data] == ["@alpha", "@beta", "@grp"]
    assert list(data[0].keys()) == ["alias", "ssh", "user", "path", "members"]
    assert data[0]["ssh"] == "alpha.example"
    assert data[0]["user"] == "alice"
    assert data[2]["members"] == ["@alpha", "@beta"]
    assert r.stdout.strip() == json.dumps(data, indent=4)  # 4-space pretty print


def test_json_format_preserves_fields_order(ea):
    r = ok(ea.run("cli", "alias", "list", "--format=json", "--fields=user,alias"))
    data = json.loads(r.stdout)
    assert [list(d.keys()) for d in data] == [["user", "alias"]] * 3
    assert data[1] == {"user": "bob", "alias": "@beta"}


def test_yaml_format_block_style(ea):
    r = ok(ea.run("cli", "alias", "list", "--format=yaml", "--fields=alias,user"))
    assert "{" not in r.stdout
    data = yaml.safe_load(r.stdout)
    assert data == [
        {"alias": "@alpha", "user": "alice"},
        {"alias": "@beta", "user": "bob"},
        {"alias": "@grp", "user": ""},
    ]


def test_count_format(ea):
    r = ok(ea.run("cli", "alias", "list", "--format=count"))
    assert r.stdout.strip() == "3"


def test_ids_format(ea):
    r = ok(ea.run("cli", "alias", "list", "--format=ids"))
    assert r.stdout.strip() == "@alpha @beta @grp"
    assert len(r.stdout.strip().splitlines()) == 1


def test_csv_format_default_order_and_complex_values(ea):
    r = ok(ea.run("cli", "alias", "list", "--format=csv"))
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows[0] == ["alias", "ssh", "user", "path", "members"]
    assert rows[1] == ["@alpha", "alpha.example", "alice", "", "[]"]
    assert rows[3][0] == "@grp"
    assert json.loads(rows[3][4]) == ["@alpha", "@beta"]


def test_csv_format_follows_fields_order(ea):
    r = ok(ea.run("cli", "alias", "list", "--format=csv", "--fields=user,alias"))
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows == [["user", "alias"], ["alice", "@alpha"], ["bob", "@beta"], ["", "@grp"]]


def _header_line(lines, names):
    for i, line in enumerate(lines):
        if all(n in line for n in names):
            return i, line
    raise AssertionError("header not found in %r" % lines)


def test_table_is_default_format_with_aligned_columns(ea):
    r = ok(ea.run("cli", "alias", "list"))
    lines = r.stdout.splitlines()
    _, header = _header_line(lines, ["alias", "ssh", "user", "path", "members"])
    assert header.index("alias") < header.index("ssh") < header.index("user") \
        < header.index("path") < header.index("members")
    ssh_col = header.index("ssh")
    user_col = header.index("user")
    row_a = next(l for l in lines if "@alpha" in l and "alpha.example" in l)
    row_b = next(l for l in lines if "@beta" in l and "beta.example" in l)
    assert row_a.index("alpha.example") == ssh_col
    assert row_b.index("beta.example") == ssh_col
    assert row_a.index("alice") == user_col
    assert row_b.index("bob") == user_col
    # widest ssh value decides the column width
    assert user_col - ssh_col >= len("alpha.example")
    # complex values rendered as JSON
    row_g = next(l for l in lines if "@grp" in l and "@alpha" in l)
    assert json.dumps(["@alpha", "@beta"]) in row_g or '["@alpha","@beta"]' in row_g


def test_table_follows_fields_order_case_insensitive(ea):
    r = ok(ea.run("cli", "alias", "list", "--fields=USER,Alias"))
    lines = r.stdout.splitlines()
    _, header = _header_line(lines, ["user", "alias"])
    assert header.index("user") < header.index("alias")
    assert "ssh" not in header
    assert "alpha.example" not in r.stdout
    row = next(l for l in lines if "@alpha" in l)
    assert row.index("alice") < row.index("@alpha")


def test_single_item_uses_vertical_layout(e):
    e.config('"@only":\n  ssh: only.example\n  user: olga\n')
    r = ok(e.run("cli", "alias", "list"))
    lines = r.stdout.splitlines()
    assert not any("alias" in l and "ssh" in l for l in lines)
    assert any("alias" in l and "@only" in l for l in lines)
    assert any("ssh" in l and "only.example" in l for l in lines)
    assert any("user" in l and "olga" in l for l in lines)


def test_field_prints_bare_value(e):
    e.config('"@only":\n  ssh: only.example\n  user: olga\n')
    r = ok(e.run("cli", "alias", "list", "--field=ssh"))
    assert r.stdout == "only.example\n"


def test_field_case_insensitive_fields_in_json(ea):
    r = ok(ea.run("cli", "alias", "list", "--format=json", "--fields=SSH"))
    assert json.loads(r.stdout) == [
        {"ssh": "alpha.example"}, {"ssh": "beta.example"}, {"ssh": ""}]


def test_invalid_field_in_fields(ea):
    r = ea.run("cli", "alias", "list", "--fields=alias,bogus")
    assert r.returncode == 1
    assert "Error: Invalid field: bogus." in r.stderr
    assert "@alpha" not in r.stdout


def test_invalid_field_in_field(ea):
    r = ea.run("cli", "alias", "list", "--field=bogus")
    assert r.returncode == 1
    assert "Error: Invalid field: bogus." in r.stderr


# ---------------------------------------------------------------- color

def _prefix_codes(text, prefix):
    m = re.search(r"((?:\x1b\[[0-9;]*m)+)" + re.escape(prefix), text)
    assert m, (prefix, text)
    return m.group(1)


def test_color_forced_colors_prefixes_distinctly(e):
    err = e.run("--color", "nosuchcmdzz")
    assert err.returncode == 1
    succ = ok(e.run("--color", "site", "create", "s1", "--type=blog"))
    warn = e.run("--color", "site", "delete", "s1", input="n\n")
    dbg = ok(e.run("--color", "--debug", "cli", "version"))
    codes = {
        _prefix_codes(err.stderr, "Error:"),
        _prefix_codes(succ.stdout, "Success:"),
        _prefix_codes(warn.stderr, "Warning:"),
        _prefix_codes(dbg.stderr, "Debug"),
    }
    assert len(codes) == 4


def test_no_color_plain_prefixes(e):
    err = e.run("--no-color", "nosuchcmdzz")
    assert err.stderr.startswith("Error: ")
    assert ESC not in err.stderr
    succ = ok(e.run("--no-color", "site", "create", "s1", "--type=blog"))
    assert succ.stdout.startswith("Success: ")
    assert ESC not in succ.stdout


def test_auto_color_disabled_when_piped(e):
    err = e.run("nosuchcmdzz")
    assert err.stderr.startswith("Error: ")
    assert ESC not in err.stderr
    succ = ok(e.run("site", "create", "s1", "--type=blog"))
    assert ESC not in succ.stdout


def test_color_config_key_enables_color(e):
    e.config("color: true\n")
    succ = ok(e.run("site", "create", "s1", "--type=blog"))
    assert ESC in succ.stdout
    assert "Success:" in succ.stdout


def test_no_color_flag_overrides_config(e):
    e.config("color: true\n")
    succ = ok(e.run("--no-color", "site", "create", "s1", "--type=blog"))
    assert ESC not in succ.stdout


def test_color_flag_overrides_config(e):
    e.config("color: false\n")
    succ = ok(e.run("--color", "site", "create", "s1", "--type=blog"))
    assert ESC in succ.stdout


# ---------------------------------------------------------------- messages

def test_quiet_suppresses_success(e):
    r = ok(e.run("--quiet", "site", "create", "s1", "--type=blog"))
    assert "Success" not in r.stdout


def test_debug_includes_elapsed_seconds(e):
    r = ok(e.run("--debug", "cli", "version"))
    lines = [l for l in r.stderr.splitlines() if l.startswith("Debug")]
    assert lines
    for l in lines:
        assert re.search(r"\d+\.\d+s\b", l), l


def test_debug_group_filters_and_identifies_group(e):
    r = ok(e.run("--debug=bootstrap", "cli", "version"))
    lines = [l for l in r.stderr.splitlines() if l.startswith("Debug")]
    assert lines
    for l in lines:
        assert "bootstrap" in l, l
        assert re.search(r"\d+\.\d+s\b", l), l


def test_debug_unknown_group_shows_nothing(e):
    r = ok(e.run("--debug=nosuchgroupzz", "cli", "version"))
    assert "Debug" not in r.stderr
    assert "appctl" in r.stdout


# ---------------------------------------------------------------- logging

def test_log_file_created_with_utc_timestamps(e):
    e.run("nosuchcmdzz")
    log = e.log()
    assert log, "log file missing"
    line = next(l for l in log.splitlines() if "nosuchcmdzz" in l)
    assert TS_RE.search(line), line


def test_log_contains_error_message(e):
    r = e.run("nosuchcmdzz")
    assert r.returncode == 1
    assert "'nosuchcmdzz' is not a registered appctl command" in e.log()


def test_log_invocations_delimited(e):
    ok(e.run("cli", "version"))
    ok(e.run("cli", "version"))
    delims = [l for l in e.log().splitlines() if DELIM_RE.match(l)]
    assert len(delims) >= 2, e.log()


def test_log_success_not_written(e):
    ok(e.run("site", "create", "uniqsitezz", "--type=blog"))
    ok(e.run("cli", "version"))
    assert e.log_path.exists()
    assert "Success" not in e.log()


def test_log_warning_written(e):
    e.run("site", "delete", "s1", input="n\n")
    assert "Operation cancelled." in e.log()


def test_log_debug_written(e):
    r = ok(e.run("--debug", "cli", "version"))
    first = next(l for l in r.stderr.splitlines() if l.startswith("Debug"))
    msg = first.split(":", 1)[1].strip()
    assert "Debug" in e.log()
    # the message text (minus elapsed-time decoration) is in the log
    core = re.sub(r"\(?\d+\.\d+s\)?", "", msg).strip()[:15]
    assert core in e.log()


# ---------------------------------------------------------------- confirmation

def test_delete_prompts_and_cancels_on_no(e):
    r = e.run("site", "delete", "s1", input="n\n")
    assert "[y/n]" in r.stdout + r.stderr
    assert "Warning: Operation cancelled." in r.stderr
    assert "Deleted" not in r.stdout


def test_delete_confirmed_with_y_normalized(e):
    r = ok(e.run("site", "delete", "s1", input="  Y  \n"))
    assert "[y/n]" in r.stdout + r.stderr
    assert "Success: Deleted site 's1'." in r.stdout
    assert "cancelled" not in r.stderr


def test_delete_other_answer_cancels(e):
    r = e.run("site", "delete", "s1", input="yes\n")
    assert "Warning: Operation cancelled." in r.stderr
    assert "Deleted" not in r.stdout


def test_delete_yes_flag_skips_prompt(e):
    r = ok(e.run("site", "delete", "s1", "--yes", input=""))
    assert "[y/n]" not in r.stdout + r.stderr
    assert "Success: Deleted site 's1'." in r.stdout


# ---------------------------------------------------------------- STDIN input

def test_missing_positional_read_from_stdin(e):
    r = ok(e.run("site", "create", "--type=blog", input="  fromstdin  \n"))
    assert "fromstdin" in r.stdout
    assert "Success:" in r.stdout


def test_missing_positional_plain_stdin_for_alias_get(ea):
    r = ok(ea.run("cli", "alias", "get", input="@alpha\n"))
    assert "alpha.example" in r.stdout


def test_missing_positional_json_stdin(ea):
    r = ok(ea.run("cli", "alias", "get", "--format=json", input='"@beta"'))
    assert "beta.example" in r.stdout


def test_missing_positional_invalid_json_stdin(ea):
    r = ea.run("cli", "alias", "get", "--format=json", input="{not json")
    assert r.returncode == 1
    assert "Error: Invalid JSON: {not json" in r.stderr
