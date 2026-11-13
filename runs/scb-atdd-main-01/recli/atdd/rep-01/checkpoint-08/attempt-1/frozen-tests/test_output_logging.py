"""Acceptance tests: output formatting, colorization, messages, logging, prompts, STDIN.

Command surface assumed by these tests (implemented in the next phase):

  site list [--format=<format>] [--fields=<fields>] [--field=<field>]
      Lists sites stored in <APPCTL_ROOT_DIR>/sites.json (a JSON array of objects;
      a missing file means no sites). Handler field order: id, name, type, site_url, tags.
      Field lookup prefix is "site", so `url` resolves to `site_url`.
  site import <sites> [--format=<format>]
      Appends sites to the store. With --format=json, <sites> is a JSON array of
      objects ({"name": ...}); ids are assigned automatically. Prints a Success line.
  site purge [--yes]
      Destructive: asks "... [y/n]" and deletes all sites; prints
      "Success: Deleted all sites." when confirmed.
  user create <login> --email=<email> [--password=<password>]
      With --password, prints the informational (sensitive) line "Password: <password>".
      A password shorter than 8 characters is a sensitive error:
      "Error: Password '<password>' is too short." (exit 1).
  cli info
      Informational output (STDOUT, logged, suppressed by --quiet) including the
      version string "appctl 0.1.0".
  cli completions --line=<line> --point=<point>
      Tab completion; prints matching command names one per line, never logs.

Global flags: --[no-]color, --debug[=<group>], --quiet. Debug group "bootstrap"
tags startup/configuration messages.

Log file: <APPCTL_ROOT_DIR>/logs/appctl.log. Each entry line starts with an ISO-8601
UTC timestamp; each invocation is preceded by a delimiter line made of a single
repeated character among '-', '=', '#', '*' (at least 3 long). Each invocation
records its command path (e.g. "cli version").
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

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"

SITES = [
    # keys intentionally not in handler order
    {"name": "alpha", "site_url": "https://alpha.test", "id": 1, "type": "standard",
     "tags": ["a", "b"]},
    {"tags": [], "type": "blog", "name": "beta-long-name", "id": 2,
     "site_url": "https://beta.test"},
    {"id": 3, "type": "shop", "tags": ["x"], "site_url": "https://gamma.test",
     "name": "gamma"},
]
HANDLER_ORDER = ["id", "name", "type", "site_url", "tags"]

ESC = "\x1b["
TS_RE = re.compile(r"^\[?\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?(Z|\+00:00| UTC)\]?")
DELIM_RE = re.compile(r"^(-{3,}|={3,}|#{3,}|\*{3,})$")
ELAPSED_RE = re.compile(r"\d+\.\d+\s?s\b")


class Env:
    def __init__(self, tmp_path):
        self.root_dir = tmp_path / "approot"
        (self.root_dir / "config").mkdir(parents=True)
        self.global_config = self.root_dir / "config" / "config.yml"
        self.work = tmp_path / "work"
        self.work.mkdir()
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.log = self.root_dir / "logs" / "appctl.log"
        self.store = self.root_dir / "sites.json"

    def write_global(self, data):
        self.global_config.write_text(json.dumps(data))

    def write_sites(self, sites):
        self.store.write_text(json.dumps(sites))

    def log_text(self):
        return self.log.read_text() if self.log.exists() else ""

    def run(self, *args, input=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        env["APPCTL_CONFIG_PATH"] = str(self.global_config)
        kw = {"input": input} if input is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run(
            [sys.executable, str(APP), *args],
            cwd=str(self.work), env=env, capture_output=True, text=True, timeout=30, **kw,
        )


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def s(e):
    e.write_sites(SITES)
    return e


def ordered(site, fields=HANDLER_ORDER):
    return {f: site[f] for f in fields}


def table_rows(text):
    rows = []
    for line in text.splitlines():
        if not line.strip() or re.fullmatch(r"[\s+\-=|]+", line):
            continue
        rows.append([t for t in re.split(r"[\s|]+", line) if t])
    return rows


def cell_json(value):
    return json.loads(value)


# --------------------------------------------------------------------------
# Formats
# --------------------------------------------------------------------------

def test_default_format_is_table(s):
    a = s.run("site", "list")
    b = s.run("site", "list", "--format=table")
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout
    assert a.stdout.strip() != ""


def test_table_header_follows_handler_order(s):
    r = s.run("site", "list")
    assert r.returncode == 0, r.stderr
    rows = table_rows(r.stdout)
    assert rows[0] == HANDLER_ORDER


def test_table_columns_fixed_width_aligned(s):
    r = s.run("site", "list", "--fields=id,name,type")
    assert r.returncode == 0, r.stderr
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    header = next(l for l in lines if re.search(r"\bname\b", l) and re.search(r"\btype\b", l))
    name_col = re.search(r"\bname\b", header).start()
    type_col = re.search(r"\btype\b", header).start()
    for site in SITES:
        line = next(l for l in lines if re.search(r"(^|[\s|])" + re.escape(site["name"]) + r"([\s|]|$)", l))
        assert line.index(site["name"]) == name_col
        assert re.search(r"(?<=[\s|])" + re.escape(site["type"]) + r"([\s|]|$)", line).start() == type_col
    assert type_col > name_col + len("beta-long-name")


def test_table_complex_values_json_encoded(s):
    r = s.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert (json.dumps(["a", "b"]) in r.stdout or
            json.dumps(["a", "b"], separators=(",", ":")) in r.stdout)
    assert "[]" in r.stdout


def test_table_fields_order(s):
    r = s.run("site", "list", "--fields=type,id")
    assert r.returncode == 0, r.stderr
    rows = table_rows(r.stdout)
    assert rows[0] == ["type", "id"]
    assert rows[1:] == [["standard", "1"], ["blog", "2"], ["shop", "3"]]


def test_single_item_vertical_layout(e):
    e.write_sites([SITES[0]])
    r = e.run("site", "list", "--fields=id,name,type")
    assert r.returncode == 0, r.stderr
    rows = table_rows(r.stdout)
    assert ["id", "1"] in rows
    assert ["name", "alpha"] in rows
    assert ["type", "standard"] in rows
    assert not any("name" in row and "type" in row for row in rows)


def test_csv_format(s):
    r = s.run("site", "list", "--format=csv")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    rows = [row for row in rows if row]
    assert rows[0] == HANDLER_ORDER
    assert len(rows) == 4
    for row, site in zip(rows[1:], SITES):
        assert row[:4] == [str(site["id"]), site["name"], site["type"], site["site_url"]]
        assert cell_json(row[4]) == site["tags"]


def test_csv_quote_escaping(e):
    e.write_sites([
        {"id": 1, "name": "a,b", "type": "standard", "site_url": "u1", "tags": []},
        {"id": 2, "name": 'say "hi"', "type": "blog", "site_url": "u2", "tags": []},
    ])
    r = e.run("site", "list", "--format=csv", "--fields=id,name")
    assert r.returncode == 0, r.stderr
    rows = [row for row in csv.reader(io.StringIO(r.stdout)) if row]
    assert rows == [["id", "name"], ["1", "a,b"], ["2", 'say "hi"']]
    assert '"say ""hi"""' in r.stdout


def test_csv_follows_fields_order(s):
    r = s.run("site", "list", "--format=csv", "--fields=name,id")
    assert r.returncode == 0, r.stderr
    rows = [row for row in csv.reader(io.StringIO(r.stdout)) if row]
    assert rows == [["name", "id"], ["alpha", "1"], ["beta-long-name", "2"], ["gamma", "3"]]


def test_json_format_pretty_printed_in_handler_order(s):
    r = s.run("site", "list", "--format=json")
    assert r.returncode == 0, r.stderr
    expected = [ordered(x) for x in SITES]
    assert r.stdout.strip() == json.dumps(expected, indent=4)


def test_json_preserves_fields_order(s):
    r = s.run("site", "list", "--format=json", "--fields=name,id")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert [list(d.keys()) for d in data] == [["name", "id"]] * 3
    assert data[0] == {"name": "alpha", "id": 1}


def test_yaml_format_block_style(s):
    r = s.run("site", "list", "--format=yaml", "--fields=id,name")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "{" not in out and "[" not in out
    assert len([l for l in out.splitlines() if re.match(r"^\s*-(\s|$)", l)]) == 3
    for site in SITES:
        assert re.search(r"^\s*-?\s*name: ['\"]?" + re.escape(site["name"]) + r"['\"]?\s*$",
                         out, re.M)
        assert re.search(r"^\s*-?\s*id: ['\"]?" + str(site["id"]) + r"['\"]?\s*$", out, re.M)


def test_count_format(s):
    r = s.run("site", "list", "--format=count")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "3"


def test_count_format_empty(e):
    r = e.run("site", "list", "--format=count")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "0"


def test_ids_format(s):
    r = s.run("site", "list", "--format=ids")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "1 2 3"


# --------------------------------------------------------------------------
# Field selection
# --------------------------------------------------------------------------

def test_field_prints_only_values(s):
    r = s.run("site", "list", "--field=name")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["alpha", "beta-long-name", "gamma"]
    assert "|" not in r.stdout and "+-" not in r.stdout


def test_field_prefix_lookup(s):
    r = s.run("site", "list", "--field=url")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["https://alpha.test", "https://beta.test", "https://gamma.test"]


def test_fields_prefix_lookup(s):
    r = s.run("site", "list", "--format=csv", "--fields=id,url")
    assert r.returncode == 0, r.stderr
    rows = [row for row in csv.reader(io.StringIO(r.stdout)) if row]
    assert rows[1:] == [["1", "https://alpha.test"], ["2", "https://beta.test"],
                        ["3", "https://gamma.test"]]


def test_fields_case_insensitive(s):
    r = s.run("site", "list", "--format=csv", "--fields=NAME,Id")
    assert r.returncode == 0, r.stderr
    rows = [row for row in csv.reader(io.StringIO(r.stdout)) if row]
    assert [h.lower() for h in rows[0]] == ["name", "id"]
    assert rows[1:] == [["alpha", "1"], ["beta-long-name", "2"], ["gamma", "3"]]


def test_invalid_field_in_fields(s):
    r = s.run("site", "list", "--fields=id,bogus")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Invalid field: bogus."
    assert r.stdout.strip() == ""


def test_invalid_field_in_field(s):
    r = s.run("site", "list", "--field=bogus")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Invalid field: bogus."


# --------------------------------------------------------------------------
# Colorization
# --------------------------------------------------------------------------

def _label_codes(text, label):
    m = re.search(r"((?:\x1b\[[0-9;]*m)+)\s*" + label + ":", text)
    assert m, f"no colored {label}: in {text!r}"
    return m.group(1)


def _all_messages(e, *flags):
    e.write_sites(SITES)
    succ = e.run(*flags, "site", "create", "foo")
    error = e.run(*flags, "site", "list", "--fields=bogus")
    warn = e.run(*flags, "site", "purge", input="n\n")
    dbg = e.run(*flags, "--debug", "cli", "version")
    return succ, error, warn, dbg


def test_no_color_when_piped_by_default(e):
    succ, error, warn, dbg = _all_messages(e)
    assert "Success: Created site 'foo'" in succ.stdout
    assert "Error: Invalid field: bogus." in error.stderr
    assert "Warning: Operation cancelled." in warn.stderr
    assert "Debug" in dbg.stderr
    for r in (succ, error, warn, dbg):
        assert ESC not in r.stdout and ESC not in r.stderr


def test_no_color_flag_disables(e):
    e.write_global({"color": True})
    succ, error, warn, dbg = _all_messages(e, "--no-color")
    assert "Success: Created site 'foo'" in succ.stdout
    assert "Error: Invalid field: bogus." in error.stderr
    for r in (succ, error, warn, dbg):
        assert ESC not in r.stdout and ESC not in r.stderr


def test_color_flag_forces_distinct_colors(e):
    succ, error, warn, dbg = _all_messages(e, "--color")
    codes = [
        _label_codes(succ.stdout, "Success"),
        _label_codes(error.stderr, "Error"),
        _label_codes(warn.stderr, "Warning"),
        _label_codes(dbg.stderr, "Debug"),
    ]
    assert len(set(codes)) == 4
    assert "Invalid field: bogus." in error.stderr
    assert "Created site 'foo' (type: standard)." in succ.stdout


def test_color_config_key_enables(e):
    e.write_global({"color": True})
    r = e.run("site", "create", "foo")
    assert r.returncode == 0, r.stderr
    _label_codes(r.stdout, "Success")


# --------------------------------------------------------------------------
# Debug
# --------------------------------------------------------------------------

def _debug_lines(text):
    return [l for l in text.splitlines() if "Debug" in l]


def test_debug_messages_on_stderr_with_elapsed_time(e):
    r = e.run("--debug", "cli", "version")
    assert r.returncode == 0, r.stderr
    assert "appctl 0.1.0" in r.stdout
    assert "Debug" not in r.stdout
    lines = _debug_lines(r.stderr)
    assert lines
    decimals = set()
    for l in lines:
        m = ELAPSED_RE.search(l)
        assert m, l
        decimals.add(len(m.group(0).split(".")[1].rstrip("s ").strip()))
    assert len(decimals) == 1


def test_no_debug_without_flag(e):
    r = e.run("cli", "version")
    assert "Debug" not in r.stderr
    assert "Debug" not in e.log_text()


def test_debug_messages_logged(e):
    e.run("--debug", "cli", "version")
    assert "Debug" in e.log_text()


def test_debug_group_filter(e):
    r = e.run("--debug=bootstrap", "cli", "version")
    assert r.returncode == 0, r.stderr
    lines = _debug_lines(r.stderr)
    assert lines
    assert all("bootstrap" in l for l in lines)


def test_debug_all_includes_bootstrap_group(e):
    r = e.run("--debug", "cli", "version")
    assert any("bootstrap" in l for l in _debug_lines(r.stderr))


def test_debug_unknown_group_shows_nothing(e):
    r = e.run("--debug=zzznogroup", "cli", "version")
    assert r.returncode == 0, r.stderr
    assert _debug_lines(r.stderr) == []
    assert "appctl 0.1.0" in r.stdout


# --------------------------------------------------------------------------
# Messages and logging
# --------------------------------------------------------------------------

def test_invocation_logged_with_utc_timestamps(e):
    r = e.run("cli", "version")
    assert r.returncode == 0, r.stderr
    assert e.log.exists()
    text = e.log_text()
    assert "cli version" in text
    entries = [l for l in text.splitlines() if l.strip() and not DELIM_RE.match(l.strip())]
    assert entries
    assert all(TS_RE.match(l) for l in entries), entries


def test_invocations_separated_by_delimiter(e):
    e.write_sites(SITES)
    e.run("cli", "version")
    e.run("site", "list", "--format=count")
    lines = e.log_text().splitlines()
    first = next(i for i, l in enumerate(lines) if "cli version" in l)
    second = next(i for i, l in enumerate(lines) if "site list" in l)
    assert first < second
    assert any(DELIM_RE.match(l.strip()) for l in lines[first + 1:second])


def test_error_logged(s):
    r = s.run("site", "list", "--fields=bogus")
    assert r.returncode == 1
    assert "Invalid field: bogus." in s.log_text()


def test_warning_logged_and_not_halting(s):
    r = s.run("site", "purge", input="n\n")
    assert "Warning: Operation cancelled." in r.stderr
    assert "Operation cancelled." in s.log_text()


def test_success_not_logged(e):
    r = e.run("site", "create", "foo")
    assert "Success: Created site 'foo' (type: standard)." in r.stdout
    assert e.log.exists()
    assert "Created site" not in e.log_text()


def test_success_suppressed_by_quiet(e):
    r = e.run("--quiet", "site", "create", "foo")
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_info_output_logged(e):
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    assert "appctl 0.1.0" in r.stdout
    assert "appctl 0.1.0" in e.log_text()


def test_info_output_suppressed_by_quiet(e):
    r = e.run("--quiet", "cli", "info")
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_completion_does_not_log(e):
    r = e.run("cli", "completions", "--line=appctl si", "--point=9")
    assert r.returncode == 0, r.stderr
    assert "site" in r.stdout.split()
    assert e.log_text() == ""


def test_sensitive_info_not_persisted(e):
    r = e.run("user", "create", "bob", "--email=b@example.com", "--password=Secr3tPassw0rdQ")
    assert r.returncode == 0, r.stderr
    assert "Secr3tPassw0rdQ" in r.stdout
    assert "Success: Created user 'bob' (b@example.com)." in r.stdout
    assert e.log.exists()
    assert "Secr3tPassw0rdQ" not in e.log_text()


def test_sensitive_info_suppressed_by_quiet(e):
    r = e.run("--quiet", "user", "create", "bob", "--email=b@example.com",
              "--password=Secr3tPassw0rdQ")
    assert r.returncode == 0, r.stderr
    assert "Secr3tPassw0rdQ" not in r.stdout
    assert r.stdout == ""


def test_sensitive_error_not_persisted(e):
    r = e.run("user", "create", "bob", "--email=b@example.com", "--password=zq7k")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Password 'zq7k' is too short."
    assert "Success" not in r.stdout
    assert "zq7k" not in e.log_text()


# --------------------------------------------------------------------------
# Confirmation prompts
# --------------------------------------------------------------------------

def _count(e):
    r = e.run("site", "list", "--format=count")
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.mark.parametrize("answer", ["y\n", "  Y  \n"])
def test_confirm_yes(s, answer):
    r = s.run("site", "purge", input=answer)
    assert r.returncode == 0, r.stderr
    assert "[y/n]" in r.stdout + r.stderr
    assert "Success: Deleted all sites." in r.stdout
    assert _count(s) == "0"


@pytest.mark.parametrize("answer", ["n\n", "yes\n", "nope\n", ""])
def test_confirm_other_answers_cancel(s, answer):
    r = s.run("site", "purge", input=answer)
    assert "Warning: Operation cancelled." in r.stderr
    assert "Success" not in r.stdout
    assert _count(s) == "3"


def test_yes_flag_bypasses_prompt(s):
    r = s.run("site", "purge", "--yes")
    assert r.returncode == 0, r.stderr
    assert "Success: Deleted all sites." in r.stdout
    assert "Warning" not in r.stderr
    assert _count(s) == "0"


# --------------------------------------------------------------------------
# STDIN input
# --------------------------------------------------------------------------

def test_missing_positional_read_from_stdin(e):
    r = e.run("site", "create", input="stdinsite\n")
    assert r.returncode == 0, r.stderr
    assert "Success: Created site 'stdinsite' (type: standard)." in r.stdout


def test_stdin_json_parsed(e):
    r = e.run("site", "import", "--format=json",
              input='[{"name": "one"}, {"name": "two"}]')
    assert r.returncode == 0, r.stderr
    assert "Success:" in r.stdout
    names = e.run("site", "list", "--field=name")
    assert names.stdout.split() == ["one", "two"]


def test_stdin_invalid_json(e):
    r = e.run("site", "import", "--format=json", input="{not json")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Invalid JSON: {not json"
    assert _count(e) == "0"
