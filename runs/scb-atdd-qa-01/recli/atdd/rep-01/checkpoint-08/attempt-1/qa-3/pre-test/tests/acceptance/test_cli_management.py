"""Checkpoint: system requirements, first-run setup, CLI management commands
and tab completion.

Every test runs the public entry point (``python appctl.py``) in an isolated
environment: its own root dir, global config, HOME and a fake container
runtime (``docker`` / ``docker-compose``) on PATH that logs its invocations.
No test touches the network.
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"
SEMVER = re.compile(r"\d+\.\d+\.\d+")

FAKE_DOCKER = r'''#!{python}
import os, sys
args = sys.argv[1:]
with open({log!r}, "a") as fh:
    fh.write(" ".join(["docker"] + args) + "\n")
mode = os.environ.get("FAKE_DOCKER_MODE", "ok")
if mode == "down":
    sys.stderr.write("Cannot connect to the Docker daemon. Is the docker daemon running?\n")
    sys.exit(1)
if args and args[0] in ("version", "--version"):
    print("27.0.0" if "--format" in " ".join(args) else "Docker version 27.0.0, build fake")
    sys.exit(0)
if args and args[0] == "compose":
    sys.stderr.write("docker: 'compose' is not a docker command.\n")
    sys.exit(1)
if args and args[0] == "info":
    print("Server Version: 27.0.0")
    sys.exit(0)
if "-q" in args or "--quiet" in args:
    print("abc123")
    sys.exit(0)
if args and args[0] == "ps":
    print("CONTAINER ID   IMAGE   COMMAND   CREATED   STATUS   PORTS   NAMES")
    sys.exit(0)
if args and args[0] in ("inspect",):
    sys.exit(1)
if len(args) > 1 and args[0] in ("volume", "network", "image") and args[1] == "inspect":
    sys.exit(1)
sys.exit(0)
'''

FAKE_COMPOSE = r'''#!{python}
import os, sys
args = sys.argv[1:]
with open({log!r}, "a") as fh:
    fh.write(" ".join(["docker-compose"] + args) + "\n")
v = os.environ.get("FAKE_COMPOSE_VERSION", "2.29.1")
if "version" in args or "--version" in args:
    print(v if "--short" in args else "Docker Compose version v" + v)
sys.exit(0)
'''

ITEMS = [{"id": 1, "name": "alpha"}, {"id": 2, "name": "beta"}]


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.root_dir = tmp_path / "appctl-root"
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.cfg = tmp_path / "global" / "config.yml"
        self.cfg.parent.mkdir()
        self.cwd = tmp_path / "work"
        self.cwd.mkdir()
        self.bindir = tmp_path / "bin"
        self.bindir.mkdir()
        self.calls = tmp_path / "runtime-calls.log"
        self.items = tmp_path / "items.json"
        self.items.write_text(json.dumps(ITEMS))
        self.app = APP
        self.extra = {}
        self.install_runtime()

    def install_runtime(self, docker=True, compose=True):
        for name, script, wanted in (("docker", FAKE_DOCKER, docker),
                                     ("docker-compose", FAKE_COMPOSE, compose)):
            p = self.bindir / name
            if p.exists():
                p.unlink()
            if wanted:
                p.write_text(script.format(python=sys.executable, log=str(self.calls)))
                p.chmod(0o755)

    def env(self, extra=None, system_path=True):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("APPCTL_") and not k.startswith("FAKE_")}
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root_dir)
        env["APPCTL_CONFIG_PATH"] = str(self.cfg)
        env["APPCTL_DISABLE_AUTO_CHECK_UPDATE"] = "1"
        env["PATH"] = str(self.bindir) + ((os.pathsep + "/usr/bin" + os.pathsep + "/bin")
                                          if system_path else "")
        env.update(self.extra)
        if extra:
            env.update(extra)
        return env

    def run(self, *args, extra=None, input=None, timeout=55, system_path=True):
        return subprocess.run(
            [sys.executable, str(self.app), *args],
            cwd=str(self.cwd), capture_output=True, text=True, timeout=timeout,
            env=self.env(extra, system_path),
            input=input if input is not None else None,
            stdin=None if input is not None else subprocess.DEVNULL,
        )

    def init(self):
        """Perform first-run setup so later invocations are not first runs."""
        r = self.run("item", "list", f"--file={self.items}")
        assert r.returncode == 0, r.stderr
        self.calls.write_text("")
        return r

    def config(self, text):
        self.cfg.write_text(textwrap.dedent(text).lstrip("\n"))

    def call_lines(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def set_stored_version(self, value):
        db = self.root_dir / "db" / "appctl.sqlite"
        assert db.exists()
        conn = sqlite3.connect(str(db))
        with conn:
            conn.execute("INSERT OR REPLACE INTO options (key, value) VALUES ('version', ?)",
                         (value,))
        conn.close()


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


def tool_version(e):
    r = e.run("cli", "version")
    assert r.returncode == 0, r.stderr
    m = SEMVER.search(r.stdout)
    assert m, r.stdout
    return m.group(0)


def flatten(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from flatten(v)
    elif isinstance(value, list):
        for v in value:
            yield from flatten(v)
    else:
        yield value


def find_key(data, needle):
    """Return {key: value} of every (nested) key containing ``needle``."""
    found = {}
    if isinstance(data, dict):
        for k, v in data.items():
            if needle in str(k).lower():
                found[k] = v
            found.update(find_key(v, needle))
    return found


# ---------------------------------------------------------------------------
# System requirement checks
# ---------------------------------------------------------------------------

def test_requirements_pass_with_healthy_runtime(e):
    e.init()
    r = e.run("item", "list", f"--file={e.items}", "--format=json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == ITEMS


def test_missing_container_runtime_is_an_error(e):
    e.init()
    e.install_runtime(docker=False)
    r = e.run("item", "list", f"--file={e.items}", system_path=False)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "alpha" not in r.stdout


def test_unresponsive_runtime_is_retried_then_errors(e):
    e.init()
    r = e.run("item", "list", f"--file={e.items}", extra={"FAKE_DOCKER_MODE": "down"})
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "alpha" not in r.stdout
    docker_calls = [l for l in e.call_lines() if l.startswith("docker ")]
    assert len(docker_calls) >= 2, docker_calls


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS-only install hint")
def test_unresponsive_runtime_on_macos_mentions_package_manager(e):
    e.init()
    r = e.run("item", "list", f"--file={e.items}", extra={"FAKE_DOCKER_MODE": "down"})
    assert r.returncode == 1
    assert "brew" in r.stderr.lower()


def test_missing_compose_tool_is_an_error(e):
    e.init()
    e.install_runtime(compose=False)
    r = e.run("item", "list", f"--file={e.items}", system_path=False)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "alpha" not in r.stdout


def test_outdated_compose_tool_is_an_error(e):
    e.init()
    r = e.run("item", "list", f"--file={e.items}", extra={"FAKE_COMPOSE_VERSION": "1.0.0"})
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "alpha" not in r.stdout


def test_compose_version_compared_semantically(e):
    # 2.10.0 > 2.9.x > 2.0.0 numerically even though "2.10.0" < "2.9" as text.
    e.init()
    r = e.run("item", "list", f"--file={e.items}", "--format=json",
              extra={"FAKE_COMPOSE_VERSION": "2.10.0"})
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == ITEMS


@pytest.mark.parametrize("args", [("cli", "version"), ("help",), ("cli", "info")])
def test_exempt_commands_skip_requirement_checks(e, args):
    e.init()
    e.install_runtime(docker=False, compose=False)
    r = e.run(*args, system_path=False)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip()


# ---------------------------------------------------------------------------
# First-run setup
# ---------------------------------------------------------------------------

def test_first_run_prints_success_and_creates_store(e):
    r = e.run("item", "list", f"--file={e.items}")
    assert r.returncode == 0, r.stderr
    assert "Success" in r.stdout
    assert (e.root_dir / "db" / "appctl.sqlite").exists()


def test_second_run_has_no_first_run_message(e):
    e.init()
    r = e.run("item", "list", f"--file={e.items}")
    assert r.returncode == 0, r.stderr
    assert "Success" not in r.stdout


def test_first_run_records_version(e):
    e.init()
    db = e.root_dir / "db" / "appctl.sqlite"
    conn = sqlite3.connect(str(db))
    row = conn.execute("SELECT value FROM options WHERE key='version'").fetchone()
    conn.close()
    assert row is not None
    assert row[0] == tool_version(e)


def test_first_run_json_output_stays_valid(e):
    r = e.run("item", "list", f"--file={e.items}", "--format=json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == ITEMS


@pytest.mark.parametrize("args", [("cli", "info", "--format=json"), ("cli", "cmd-dump"),
                                  ("cli", "param-dump")])
def test_first_run_machine_readable_cli_output_stays_valid(e, args):
    r = e.run(*args)
    assert r.returncode == 0, r.stderr
    json.loads(r.stdout)


def test_first_run_version_output_is_single_line(e):
    r = e.run("cli", "version")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    assert len(lines) == 1, r.stdout
    assert SEMVER.search(lines[0])


# ---------------------------------------------------------------------------
# Version comparison on startup
# ---------------------------------------------------------------------------

def test_older_binary_than_store_blocks_non_cli_commands(e):
    e.init()
    e.set_stored_version("99.0.0")
    r = e.run("item", "list", f"--file={e.items}")
    assert r.returncode == 1
    assert "update" in r.stderr.lower()
    assert "alpha" not in r.stdout


def test_older_binary_than_store_warns_for_cli_commands(e):
    e.init()
    e.set_stored_version("99.0.0")
    r = e.run("cli", "version")
    assert r.returncode == 0
    assert SEMVER.search(r.stdout)
    assert r.stderr.strip()
    assert "Error" not in r.stderr


def test_stored_version_compared_semantically(e):
    # "0.10.0" is semantically newer than any 0.1.x / 0.9.x release, even
    # though it sorts lower as text; current version must be below 0.10.0
    # for this test to be meaningful.
    e.init()
    current = tuple(int(x) for x in tool_version(e).split("."))
    if current >= (0, 10, 0):
        pytest.skip("current version is not below 0.10.0")
    e.set_stored_version("0.10.0")
    r = e.run("item", "list", f"--file={e.items}")
    assert r.returncode == 1
    assert "update" in r.stderr.lower()


def test_newer_binary_than_store_migrates_and_records_version(e):
    e.init()
    e.set_stored_version("0.0.1")
    r = e.run("item", "list", f"--file={e.items}", "--format=json")
    assert r.returncode == 0, r.stderr
    conn = sqlite3.connect(str(e.root_dir / "db" / "appctl.sqlite"))
    row = conn.execute("SELECT value FROM options WHERE key='version'").fetchone()
    conn.close()
    assert row[0] == tool_version(e)


# ---------------------------------------------------------------------------
# cli version / cli info / runtime binary resolution
# ---------------------------------------------------------------------------

def test_cli_version_plain(e):
    e.init()
    r = e.run("cli", "version")
    assert r.returncode == 0
    assert r.stderr == ""
    assert "\x1b" not in r.stdout
    assert len(r.stdout.strip().splitlines()) == 1
    assert SEMVER.search(r.stdout)


def info_json(e, extra=None):
    r = e.run("cli", "info", "--format=json", extra=extra)
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert isinstance(data, dict)
    return data


def test_cli_info_json_contains_diagnostics(e):
    e.init()
    data = info_json(e)
    values = [str(v) for v in flatten(data)]
    assert str(e.root_dir) in values
    assert any(str(e.cfg) in v for v in values)
    assert tool_version(e) in " ".join(values)
    assert find_key(data, "os") or find_key(data, "system")
    assert find_key(data, "shell")


def test_cli_info_packages_dir_null_when_missing(e):
    e.init()
    data = info_json(e, extra={"APPCTL_PACKAGES_DIR": str(e.tmp / "no-such-packages")})
    found = find_key(data, "packages")
    assert found, data
    assert all(v is None for v in found.values()), found


def test_cli_info_packages_dir_shown_when_present(e):
    e.init()
    pkg = e.tmp / "packages"
    pkg.mkdir()
    data = info_json(e, extra={"APPCTL_PACKAGES_DIR": str(pkg)})
    found = find_key(data, "packages")
    assert str(pkg) in [str(v) for v in found.values()], found


def test_cli_info_list_is_vertical_key_value(e):
    e.init()
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    assert len(lines) >= 5
    assert any(str(e.root_dir) in l for l in lines)
    for l in lines:
        assert "\t" in l or ":" in l, l


def _runtime_links(e):
    a = e.tmp / "rt-a" / "python-a"
    b = e.tmp / "rt-b" / "python-b"
    for p in (a, b):
        p.parent.mkdir()
        os.symlink(sys.executable, p)
    return a, b


def test_runtime_bin_env_takes_precedence(e):
    e.init()
    a, b = _runtime_links(e)
    data = info_json(e, extra={"APPCTL_RUNTIME_BIN": str(a), "APPCTL_RUNTIME_BIN_USED": str(b)})
    values = " ".join(str(v) for v in flatten(data))
    assert str(a) in values
    assert str(b) not in values


def test_runtime_bin_used_env_is_second_choice(e):
    e.init()
    a, b = _runtime_links(e)
    data = info_json(e, extra={"APPCTL_RUNTIME_BIN_USED": str(b)})
    values = " ".join(str(v) for v in flatten(data))
    assert str(b) in values


# ---------------------------------------------------------------------------
# param-dump / cmd-dump / has-command
# ---------------------------------------------------------------------------

def test_param_dump_json_sorted(e):
    e.init()
    r = e.run("cli", "param-dump")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    names = list(data) if isinstance(data, dict) else [p["name"] for p in data]
    assert names == sorted(names)
    for n in ("color", "debug", "quiet"):
        assert n in names


def test_param_dump_with_values_and_var_export(e):
    e.init()
    plain = e.run("cli", "param-dump")
    with_values = e.run("cli", "param-dump", "--with-values")
    exported = e.run("cli", "param-dump", "--format=var_export")
    for r in (plain, with_values, exported):
        assert r.returncode == 0, r.stderr
    a, b = json.loads(plain.stdout), json.loads(with_values.stdout)
    names_a = list(a) if isinstance(a, dict) else [p["name"] for p in a]
    names_b = list(b) if isinstance(b, dict) else [p["name"] for p in b]
    assert names_a == names_b
    assert plain.stdout != with_values.stdout
    assert exported.stdout.strip() and exported.stdout != plain.stdout


def _check_cmd_tree(node):
    for key in ("name", "description", "longdesc", "subcommands"):
        assert key in node, (key, node.get("name"))
    subs = node["subcommands"] or []
    names = [s["name"] for s in subs]
    assert names == sorted(names), names
    if not subs and node["name"] not in (None, "", "appctl"):
        assert "synopsis" in node, node["name"]
    for s in subs:
        _check_cmd_tree(s)


def test_cmd_dump_tree(e):
    e.init()
    r = e.run("cli", "cmd-dump")
    assert r.returncode == 0, r.stderr
    tree = json.loads(r.stdout)
    _check_cmd_tree(tree)
    # Entries may carry their full command path as name (e.g. "cli version");
    # QA round 2 looks commands up by full path.
    top = {s["name"]: s for s in tree["subcommands"]}
    assert "cli" in top and "site" in top
    cli_subs = [s["name"].split()[-1] for s in top["cli"]["subcommands"]]
    for name in ("version", "info", "check-update", "update", "param-dump", "cmd-dump",
                 "has-command", "self-uninstall", "alias", "completions"):
        assert name in cli_subs, cli_subs


@pytest.mark.parametrize("command,code", [
    ("cli version", 0), ("site list", 0), ("cli check-update", 0), ("cli self-uninstall", 0),
    ("cli aliases", 0), ("zzz-not-a-command", 1), ("cli zzz-nope", 1),
])
def test_has_command(e, command, code):
    e.init()
    r = e.run("cli", "has-command", command)
    assert r.returncode == code
    assert r.stdout == ""
    assert r.stderr == ""


# ---------------------------------------------------------------------------
# cli update (macOS refusal)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "darwin", reason="macOS-only behaviour")
def test_update_refused_on_macos(e):
    e.init()
    r = e.run("cli", "update", "--yes")
    assert r.returncode == 1
    assert r.stderr.strip() == ("Error: Self-update is not available. Please use your system "
                                "package manager to update.")


# ---------------------------------------------------------------------------
# self-uninstall
# ---------------------------------------------------------------------------

def _copy_app(e):
    # Run a private copy so the tool can never remove the workspace script.
    appdir = e.tmp / "app"
    appdir.mkdir()
    shutil.copy2(APP, appdir / "appctl.py")
    e.app = appdir / "appctl.py"


def test_self_uninstall_removes_everything(e):
    _copy_app(e)
    e.init()
    assert e.root_dir.exists()
    r = e.run("cli", "self-uninstall", "--yes")
    assert r.returncode == 0, r.stderr
    assert not e.root_dir.exists()
    calls = "\n".join(e.call_lines())
    assert "volume" in calls
    assert "network" in calls
    assert "image" in calls or "rmi" in calls
    assert re.search(r"\brm\b", calls)
    assert e.app.exists()  # not running from an archive


def test_self_uninstall_declined(e):
    _copy_app(e)
    e.init()
    r = e.run("cli", "self-uninstall", input="n\n")
    assert "not a registered" not in r.stderr
    assert "[y/n]" in r.stdout
    assert e.root_dir.exists()
    assert (e.root_dir / "db" / "appctl.sqlite").exists()
    assert not any(re.search(r"\b(rm|rmi|prune)\b", l) for l in e.call_lines())


def test_self_uninstall_confirmed_with_y(e):
    _copy_app(e)
    e.init()
    r = e.run("cli", "self-uninstall", input="y\n")
    assert r.returncode == 0, r.stderr
    assert "[y/n]" in r.stdout
    assert not e.root_dir.exists()


def test_self_uninstall_requires_dependencies(e):
    _copy_app(e)
    e.init()
    r = e.run("cli", "self-uninstall", "--yes", extra={"FAKE_DOCKER_MODE": "down"})
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "not a registered" not in r.stderr
    assert (e.root_dir / "db" / "appctl.sqlite").exists()


# ---------------------------------------------------------------------------
# alias / aliases
# ---------------------------------------------------------------------------

ALIAS_CONFIG = """
"@staging":
  ssh: ssh://deploy@staging.example.com
"@prod":
  ssh: ssh://deploy@prod.example.com
"""


def test_cli_alias_yaml_default(e):
    e.config(ALIAS_CONFIG)
    e.init()
    r = e.run("cli", "alias")
    assert r.returncode == 0, r.stderr
    data = yaml.safe_load(r.stdout)
    assert "@staging" in data and "@prod" in data


def test_cli_alias_json(e):
    e.config(ALIAS_CONFIG)
    e.init()
    r = e.run("cli", "alias", "--format=json")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert "@staging" in data and "@prod" in data
    assert "staging.example.com" in json.dumps(data["@staging"])


def test_cli_aliases_same_as_alias(e):
    e.config(ALIAS_CONFIG)
    e.init()
    for fmt in ([], ["--format=json"]):
        a = e.run("cli", "alias", *fmt)
        b = e.run("cli", "aliases", *fmt)
        assert a.returncode == b.returncode == 0
        assert a.stdout == b.stdout


# ---------------------------------------------------------------------------
# Tab completion
# ---------------------------------------------------------------------------

def complete(e, line, point=None, shell=None):
    args = ["cli", "completions", f"--line={line}",
            f"--point={len(line) if point is None else point}"]
    if shell:
        args.append(f"--shell={shell}")
    r = e.run(*args)
    assert r.returncode == 0, r.stderr
    return [l for l in r.stdout.splitlines() if l.strip()]


def names(lines):
    return [l.split(":", 1)[0].strip() if not l.startswith("--") else l.strip()
            for l in lines]


def test_completion_subcommands_sorted(e):
    out = [l.strip() for l in complete(e, "appctl cli ")]
    for n in ("version", "info", "check-update", "self-uninstall"):
        assert n in out, out
    assert out == sorted(out)


def test_completion_prefix(e):
    out = [l.strip() for l in complete(e, "appctl cli ver")]
    assert out == ["version"]


def test_completion_uses_point(e):
    line = "appctl cli info"
    out = [l.strip() for l in complete(e, line, point=len("appctl cli "))]
    assert "version" in out and "info" in out, out


def test_completion_flags(e):
    out = [l.strip() for l in complete(e, "appctl cli info --")]
    assert any(l.startswith("--format") for l in out), out


def test_completion_root_includes_aliases(e):
    e.config(ALIAS_CONFIG)
    out = [l.strip() for l in complete(e, "appctl ")]
    for n in ("@prod", "@staging", "cli", "site", "help"):
        assert n in out, out
    assert out == sorted(out)


def test_completion_zsh_has_descriptions(e):
    lines = complete(e, "appctl cli ", shell="zsh")
    ver = [l for l in lines if l.strip().startswith("version")]
    assert ver, lines
    assert len(ver[0].strip()) > len("version")
    assert "version" in ver[0].lower()[len("version"):]  # "Print appctl version."
    bash = [l.strip() for l in complete(e, "appctl cli ", shell="bash")]
    assert bash == [l.strip() for l in complete(e, "appctl cli ")]


def test_completion_does_not_write_log(e):
    complete(e, "appctl cli ")
    assert not (e.root_dir / "logs" / "appctl.log").exists()
