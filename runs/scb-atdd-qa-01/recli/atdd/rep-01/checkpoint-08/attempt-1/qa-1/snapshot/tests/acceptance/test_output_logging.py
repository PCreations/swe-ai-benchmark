"""Checkpoint: output formatting, logging and user interaction.

Data-producing commands used by these tests (public interface):

  appctl item list --file=<file> [--format=<format>] [--fields=<fields>] [--field=<field>]
  appctl item get [<id>] --file=<file> [--format=<format>] [--fields=<fields>] [--field=<field>]
  appctl item delete <id>... --file=<file> [--yes]

<file> is a JSON array of objects; the `id` key is the item ID.  The default
column order is the key order of the items.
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

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import mark_setup_done  # noqa: E402

ANSI = re.compile(r"\x1b\[[0-9;]*m")

ITEMS = [
    {"id": 1, "name": "alpha", "type": "blog", "tags": ["a", "b"], "meta": {"k": "v"}},
    {"id": 2, "name": "beta-longer-name", "type": "shop", "tags": [], "meta": {}},
    {"id": 3, "name": 'gamma, "quoted"', "type": "wiki", "tags": ["x"], "meta": {"n": 1}},
]
SIMPLE = [
    {"id": 10, "name": "one", "type": "blog"},
    {"id": 20, "name": "two", "type": "shop"},
]


class Env:
    def __init__(self, tmp):
        self.tmp = tmp
        self.root_dir = tmp / "root"
        self.root_dir.mkdir()
        self.work = tmp / "work"
        self.work.mkdir()
        self.data = tmp / "items.json"
        self.write_items(ITEMS)

    def write_items(self, items):
        self.data.write_text(json.dumps(items))

    @property
    def log_path(self):
        return self.root_dir / "logs" / "appctl.log"

    def log(self):
        return self.log_path.read_text() if self.log_path.exists() else ""

    def write_config(self, text):
        cfg = self.root_dir / "config"
        cfg.mkdir(exist_ok=True)
        (cfg / "config.yml").write_text(text)

    def run(self, *args, input=None, timeout=30):
        env = dict(os.environ)
        for k in ("APPCTL_STRICT_ARGS_MODE", "APPCTL_CONFIG_PATH", "APPCTL_RUNTIME_ALIAS",
                  "APPCTL_PACKAGES_DIR"):
            env.pop(k, None)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        mark_setup_done(self.root_dir)
        kwargs = {"input": input} if input is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run(
            [sys.executable, str(APP), *args],
            cwd=str(self.work), capture_output=True, text=True,
            timeout=timeout, env=env, **kwargs,
        )

    def items(self, sub, *args, **kw):
        return self.run("item", sub, *args, f"--file={self.data}", **kw)


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


# ---------------------------------------------------------------------------
# Formats
# ---------------------------------------------------------------------------

def test_json_format_pretty_four_spaces_preserves_order(e):
    r = e.items("list", "--format=json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == ITEMS
    assert r.stdout.strip() == json.dumps(ITEMS, indent=4)
    first = json.loads(r.stdout)[0]
    assert list(first.keys()) == ["id", "name", "type", "tags", "meta"]


def test_csv_format_header_rows_and_escaping(e):
    r = e.items("list", "--format=csv")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows[0] == ["id", "name", "type", "tags", "meta"]
    assert len(rows) == 4
    assert rows[1][:3] == ["1", "alpha", "blog"]
    assert rows[3][1] == 'gamma, "quoted"'
    # Complex values serialized as JSON strings.
    assert json.loads(rows[1][3]) == ["a", "b"]
    assert json.loads(rows[1][4]) == {"k": "v"}
    assert json.loads(rows[2][3]) == []
    # Standard quote escaping in raw output.
    assert '"gamma, ""quoted"""' in r.stdout


def test_yaml_format_block_style(e):
    e.write_items(SIMPLE)
    r = e.items("list", "--format=yaml")
    assert r.returncode == 0, r.stderr
    assert yaml.safe_load(r.stdout) == SIMPLE
    assert "{" not in r.stdout
    assert any(line.startswith("- ") for line in r.stdout.splitlines())


def test_count_format(e):
    r = e.items("list", "--format=count")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "3"


def test_ids_format(e):
    r = e.items("list", "--format=ids")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "1 2 3"
    assert len(r.stdout.strip().splitlines()) == 1


def _table_lines(stdout):
    return [l for l in stdout.splitlines() if l.strip() and not set(l.strip()) <= set("+-=|")]


def test_table_is_default_and_fixed_width(e):
    e.write_items(SIMPLE + [{"id": 30, "name": "a-much-longer-name", "type": "wiki"}])
    default = e.items("list")
    explicit = e.items("list", "--format=table")
    assert default.returncode == 0, default.stderr
    assert default.stdout == explicit.stdout
    lines = _table_lines(default.stdout)
    assert len(lines) == 4  # header + 3 rows
    header = lines[0]
    assert "id" in header and "name" in header and "type" in header
    # The `type` column starts at the same offset on every line.
    offsets = {header.index("type")}
    for line, t in zip(lines[1:], ["blog", "shop", "wiki"]):
        offsets.add(line.index(t))
    assert len(offsets) == 1
    # Width computed from widest value: the longest name fits before `type`.
    name_off = header.index("name")
    assert offsets.pop() - name_off >= len("a-much-longer-name")
    assert offsets == set()


def test_table_width_tracks_widest_value(e):
    e.write_items(SIMPLE)
    narrow = _table_lines(e.items("list").stdout)
    e.write_items(SIMPLE + [{"id": 30, "name": "x" * 40, "type": "wiki"}])
    wide = _table_lines(e.items("list").stdout)
    gap_narrow = narrow[0].index("type") - narrow[0].index("name")
    gap_wide = wide[0].index("type") - wide[0].index("name")
    assert gap_narrow < 40 <= gap_wide


def test_table_serializes_complex_values_as_json(e):
    r = e.items("list", "--fields=id,tags,meta")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert re.search(r'\["a",\s*"b"\]', out)
    assert re.search(r'\{"k":\s*"v"\}', out)
    assert "[]" in out and "{}" in out


def test_single_item_uses_vertical_layout(e):
    e.write_items([{"id": 7, "name": "solo", "type": "blog"}])
    r = e.items("list")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    # Each field gets its own line holding the field name and its value.
    for key, value in (("id", "7"), ("name", "solo"), ("type", "blog")):
        assert any(key in l and value in l for l in lines), r.stdout
    assert not any("solo" in l and "blog" in l for l in lines), r.stdout


def test_item_get_single_vertical(e):
    r = e.items("get", "2")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert any("name" in l and "beta-longer-name" in l for l in lines)
    assert any("type" in l and "shop" in l for l in lines)
    assert not any("beta-longer-name" in l and "shop" in l for l in lines)


# ---------------------------------------------------------------------------
# Field selection
# ---------------------------------------------------------------------------

def test_field_prints_bare_value(e):
    r = e.items("get", "2", "--field=name")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "beta-longer-name\n"


def test_fields_restrict_and_order_csv(e):
    r = e.items("list", "--format=csv", "--fields=type,id")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows == [["type", "id"], ["blog", "1"], ["shop", "2"], ["wiki", "3"]]


def test_fields_order_in_table(e):
    r = e.items("list", "--fields=type,name")
    assert r.returncode == 0, r.stderr
    lines = _table_lines(r.stdout)
    assert lines[0].index("type") < lines[0].index("name")
    assert "id" not in lines[0].replace("|", " ").split()
    assert "tags" not in r.stdout


def test_fields_order_in_json(e):
    r = e.items("list", "--format=json", "--fields=name,id")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert [list(d.keys()) for d in data] == [["name", "id"]] * 3
    assert data[0] == {"name": "alpha", "id": 1}


def test_fields_case_insensitive(e):
    r = e.items("list", "--format=csv", "--fields=NAME,Id")
    assert r.returncode == 0, r.stderr
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows[0] == ["name", "id"]
    assert rows[1] == ["alpha", "1"]


def test_invalid_field_in_fields(e):
    r = e.items("list", "--fields=name,bogus")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Invalid field: bogus."
    assert r.stdout == ""


def test_invalid_single_field(e):
    r = e.items("get", "1", "--field=nope")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Invalid field: nope."


# ---------------------------------------------------------------------------
# Colorization
# ---------------------------------------------------------------------------

def _prefix_code(text, prefix):
    m = re.search(r"((?:\x1b\[[0-9;]*m)+)" + re.escape(prefix), text)
    return m.group(1) if m else None


def test_piped_output_is_not_colored_by_default(e):
    r = e.run("nosuchcmd")
    assert r.returncode == 1
    assert "\x1b[" not in r.stderr
    assert r.stderr.startswith("Error: ")


def test_color_flag_forces_color_on_error(e):
    r = e.run("--color", "nosuchcmd")
    assert r.returncode == 1
    assert _prefix_code(r.stderr, "Error:") is not None, repr(r.stderr)
    assert ANSI.sub("", r.stderr).startswith("Error: 'nosuchcmd' is not a registered")


def test_no_color_flag_plain(e):
    e.write_config("color: true\n")
    r = e.run("--no-color", "nosuchcmd")
    assert "\x1b[" not in r.stderr
    assert r.stderr.startswith("Error: ")


def test_color_config_key_enables_color(e):
    e.write_config("color: true\n")
    r = e.run("nosuchcmd")
    assert _prefix_code(r.stderr, "Error:") is not None, repr(r.stderr)


def test_prefixes_have_distinct_colors(e):
    err = e.run("--color", "nosuchcmd").stderr
    warn = e.items("delete", "1", "--color", input="n\n").stderr
    succ = e.items("delete", "1", "--color", "--yes").stdout
    dbg = e.run("--color", "--debug", "cli", "version").stderr
    codes = [_prefix_code(err, "Error:"), _prefix_code(warn, "Warning:"),
             _prefix_code(succ, "Success:"), _prefix_code(dbg, "Debug:")]
    assert all(codes), codes
    assert len(set(codes)) == 4, codes


def test_success_plain_without_color(e):
    r = e.items("delete", "1", "--yes")
    assert r.returncode == 0, r.stderr
    assert "Success: " in r.stdout
    assert "\x1b[" not in r.stdout


# ---------------------------------------------------------------------------
# Confirmation prompts / user input
# ---------------------------------------------------------------------------

def test_delete_prompts_and_confirms_with_normalized_y(e):
    r = e.items("delete", "1", input="  Y  \n")
    assert r.returncode == 0, r.stderr
    assert "[y/n]" in r.stdout + r.stderr
    assert "Success:" in r.stdout
    assert [i["id"] for i in json.loads(e.data.read_text())] == [2, 3]


@pytest.mark.parametrize("answer", ["n\n", "yes\n", "\n", ""])
def test_delete_cancelled_on_non_y(e, answer):
    r = e.items("delete", "1", input=answer)
    assert "[y/n]" in r.stdout + r.stderr
    assert "Warning: Operation cancelled." in r.stderr
    assert "Success" not in r.stdout
    assert json.loads(e.data.read_text()) == ITEMS


def test_delete_yes_bypasses_prompt(e):
    r = e.items("delete", "1", "3", "--yes")
    assert r.returncode == 0, r.stderr
    assert "[y/n]" not in r.stdout + r.stderr
    assert r.stdout.count("Success:") >= 1
    assert [i["id"] for i in json.loads(e.data.read_text())] == [2]


def test_quiet_suppresses_success(e):
    r = e.items("delete", "1", "--yes", "--quiet")
    assert r.returncode == 0, r.stderr
    assert "Success" not in r.stdout
    assert [i["id"] for i in json.loads(e.data.read_text())] == [2, 3]


# ---------------------------------------------------------------------------
# STDIN fallback for missing positionals
# ---------------------------------------------------------------------------

def test_missing_positional_read_from_stdin(e):
    r = e.run("site", "create", "--type=blog", input="stdin-site\n")
    assert r.returncode == 0, r.stderr
    assert "Created site 'stdin-site'" in r.stdout


def test_missing_positional_read_from_stdin_item_get(e):
    r = e.items("get", "--field=name", input="3")
    assert r.returncode == 0, r.stderr
    assert r.stdout == 'gamma, "quoted"\n'


def test_stdin_json_parsed_when_format_json(e):
    r = e.items("get", "--format=json", input="2")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["name"] == "beta-longer-name"


def test_stdin_invalid_json(e):
    r = e.items("get", "--format=json", input="{bad")
    assert r.returncode == 1
    assert r.stderr.strip() == "Error: Invalid JSON: {bad"


def test_empty_stdin_still_missing(e):
    r = e.run("site", "create", "--type=blog")
    assert r.returncode == 1
    assert "usage: appctl site create" in r.stdout


# ---------------------------------------------------------------------------
# Debug
# ---------------------------------------------------------------------------

def _debug_lines(stderr):
    return [l for l in stderr.splitlines() if l.startswith("Debug")]


def test_debug_messages_include_elapsed_seconds(e):
    r = e.run("--debug", "cli", "version")
    assert r.returncode == 0, r.stderr
    lines = _debug_lines(r.stderr)
    assert len(lines) >= 2, r.stderr
    decimals = set()
    for l in lines:
        m = re.search(r"(\d+)\.(\d+)\s?s\b", l)
        assert m, l
        decimals.add(len(m.group(2)))
    assert len(decimals) == 1
    assert "appctl 0.1.0" in r.stdout


def test_no_debug_without_flag(e):
    r = e.run("cli", "version")
    assert _debug_lines(r.stderr) == []


def test_debug_messages_logged(e):
    e.run("--debug", "cli", "version")
    assert "Running appctl with arguments" in e.log()


def test_debug_group_filters_and_identifies_group(e):
    r = e.run("--debug=bootstrap", "cli", "version")
    assert r.returncode == 0, r.stderr
    lines = _debug_lines(r.stderr)
    assert lines, r.stderr
    assert all("bootstrap" in l for l in lines)


def test_debug_unknown_group_shows_nothing_untagged(e):
    r = e.run("--debug=zzz-unused-group", "cli", "version")
    assert r.returncode == 0, r.stderr
    assert "Running appctl with arguments" not in r.stderr


# ---------------------------------------------------------------------------
# File logging
# ---------------------------------------------------------------------------

TS = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?(Z|\+00:00|\s?UTC)")


def test_error_appended_to_log_with_utc_timestamp(e):
    r = e.run("nosuchcmd")
    assert r.returncode == 1
    log = e.log()
    lines = [l for l in log.splitlines() if "'nosuchcmd' is not a registered" in l]
    assert lines, log
    assert TS.search(lines[0]), lines[0]
    assert "\x1b[" not in log


def test_warning_appended_to_log(e):
    e.items("delete", "1", input="n\n")
    assert "Operation cancelled." in e.log()


def test_success_not_logged(e):
    r = e.items("delete", "2", "--yes")
    assert "Success" in r.stdout
    log = e.log()
    assert e.log_path.exists()
    assert "Deleted" not in log and "Success" not in log


def test_invocations_separated_by_delimiter(e):
    e.run("nosuch-one")
    first = e.log().splitlines()
    e.run("nosuch-two")
    e.run("nosuch-three")
    log = e.log()
    lines = log.splitlines()
    assert lines[:len(first)] == first  # appended, not overwritten
    i1 = next(i for i, l in enumerate(lines) if "nosuch-one" in l)
    i2 = next(i for i, l in enumerate(lines) if "nosuch-two" in l)
    i3 = next(i for i, l in enumerate(lines) if "nosuch-three" in l)
    assert i1 < i2 < i3
    # Besides one error entry per invocation, each invocation adds a delimiter line.
    nonblank = [l for l in lines if l.strip()]
    errors = [l for l in nonblank if "is not a registered appctl command" in l]
    assert len(errors) == 3
    assert len(nonblank) >= 6
    assert len(first) >= 2
