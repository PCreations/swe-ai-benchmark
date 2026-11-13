"""Acceptance tests: system requirements, first run, version checks and the
`cli` management / tab-completion commands.

Contract assumed by these tests (beyond the specification text):

* The container runtime binary is taken from `APPCTL_RUNTIME_BIN`.  It is a
  fake (see FAKE_RUNTIME) that logs each call as a JSON array to
  FAKE_DOCKER_LOG.  With FAKE_RUNTIME_DOWN set, every call exits 1 (runtime
  installed but not responsive).  The compose tool is either the
  `docker-compose` binary on PATH or `<runtime> compose`; its version is
  FAKE_COMPOSE_VERSION (default 99.0.0).  With FAKE_COMPOSE_MISSING set, no
  `docker-compose` binary is on PATH and `<runtime> compose ...` exits 1.
* The releases source for `cli check-update` / `cli update` is the URL in
  `APPCTL_RELEASES_URL` (a `file://` URL here).  It holds a GitHub-style JSON
  array of releases: `[{"tag_name": "v1.2.3", "prerelease": false,
  "assets": [{"name": ..., "browser_download_url": ...}]}]`.
* The persisted version lives in the `options` table (key `version`) of the
  SQLite store under `<APPCTL_ROOT_DIR>/db/`.
* The running version is 0.1.0 (`cli version` prints `appctl 0.1.0`).
"""
import csv
import io
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "appctl.py"
IS_MAC = sys.platform == "darwin"

FAKE_RUNTIME = r'''#!__PY__
import json, os, sys
args = sys.argv[1:]
prog = os.path.basename(sys.argv[0])
log = os.environ.get("FAKE_DOCKER_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps([prog] + args) + "\n")
if os.environ.get("FAKE_RUNTIME_DOWN"):
    sys.stderr.write("Cannot connect to the Docker daemon.\n")
    sys.exit(1)
is_compose = prog == "docker-compose" or args[:1] == ["compose"]
if is_compose and os.environ.get("FAKE_COMPOSE_MISSING"):
    sys.stderr.write("docker: 'compose' is not a docker command.\n")
    sys.exit(1)
if "version" in args or "--version" in args:
    if is_compose:
        v = os.environ.get("FAKE_COMPOSE_VERSION", "99.0.0")
        print(v if "--short" in args else "Docker Compose version v" + v)
    else:
        print("Docker version 99.0.0, build fake")
    sys.exit(0)
sys.exit(0)
'''

NOT_SYSTEM_COMPOSE = not any(os.path.lexists(p) for p in
                             ("/usr/local/bin/docker-compose", "/usr/bin/docker-compose",
                              "/opt/homebrew/bin/docker-compose"))


class Env:
    def __init__(self, tmp, compose_missing=False, init=True):
        self.tmp = tmp
        self.root = tmp / "approot"
        self.root.mkdir()
        (self.root / "config").mkdir()
        self.global_config = self.root / "config" / "config.yml"
        self.global_config.write_text("{}")
        self.home = tmp / "home"
        self.home.mkdir()
        self.work = tmp / "work"
        self.work.mkdir()
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.rtbin = tmp / "rtbin"
        self.rtbin.mkdir()
        self.log = tmp / "docker.log"
        self.log.write_text("")
        script = FAKE_RUNTIME.replace("__PY__", sys.executable)
        self.docker = self.rtbin / "docker"
        names = [self.docker]
        if not compose_missing:
            names.append(self.bin / "docker-compose")
        for p in names:
            p.write_text(script)
            p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.releases = tmp / "releases.json"
        self.set_releases([])
        path_dirs = [str(self.bin), os.path.dirname(sys.executable), "/usr/bin", "/bin"]
        e = {k: v for k, v in os.environ.items() if not k.startswith("APPCTL_")}
        e.update({
            "HOME": str(self.home),
            "PATH": os.pathsep.join(path_dirs),
            "APPCTL_ROOT_DIR": str(self.root),
            "APPCTL_CONFIG_PATH": str(self.global_config),
            "APPCTL_CACHE_DIR": str(tmp / "cache"),
            "APPCTL_PACKAGES_DIR": str(tmp / "packages"),
            "APPCTL_RUNTIME_BIN": str(self.docker),
            "APPCTL_RELEASES_URL": self.releases.as_uri(),
            "APPCTL_DISABLE_AUTO_CHECK_UPDATE": "1",
            "FAKE_DOCKER_LOG": str(self.log),
        })
        if compose_missing:
            e["FAKE_COMPOSE_MISSING"] = "1"
        self.env = e
        self.app = APP
        if init:
            r = self.run("cli", "version")
            assert r.returncode == 0, r.stderr

    def set_releases(self, versions):
        rel = [{"tag_name": f"v{v}", "name": f"v{v}", "prerelease": False, "draft": False,
                "assets": [{"name": "appctl.zip",
                            "browser_download_url": f"https://example.invalid/{v}/appctl.zip"}]}
               for v in versions]
        self.releases.write_text(json.dumps(rel))

    def run(self, *args, input=None, extra=None, timeout=50):
        env = dict(self.env)
        if extra:
            env.update(extra)
        kw = {"input": input} if input is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run([sys.executable, str(self.app), *args], cwd=str(self.work),
                              env=env, capture_output=True, text=True, timeout=timeout, **kw)

    def db_file(self):
        d = self.root / "db"
        for p in sorted(d.iterdir()):
            if p.is_file():
                with open(p, "rb") as fh:
                    if fh.read(16) == b"SQLite format 3\x00":
                        return p
        raise AssertionError("no sqlite store")

    def set_option(self, key, value):
        con = sqlite3.connect(str(self.db_file()))
        try:
            with con:
                con.execute("INSERT INTO options (key, value, modified_on) VALUES (?, ?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                            (key, value, "2000-01-01T00:00:00Z"))
        finally:
            con.close()

    def calls(self):
        return [json.loads(l) for l in self.log.read_text().splitlines() if l]

    def write_global(self, data):
        self.global_config.write_text(json.dumps(data))


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


def lines(text):
    return [l for l in text.splitlines() if l.strip()]


# ------------------------------------------------------- system requirements

def test_requirements_met_command_runs(e):
    r = e.run("site", "list", "--format=json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == []
    assert e.calls(), "container runtime was never consulted"


def test_runtime_down_errors_after_retries(e):
    e.log.write_text("")
    r = e.run("site", "list", extra={"FAKE_RUNTIME_DOWN": "1"})
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert r.stdout.strip() == "" or "Success" not in r.stdout
    runtime_calls = [c for c in e.calls() if c[0] == "docker"]
    assert len(runtime_calls) >= 2, "first failing runtime check must be retried"
    if IS_MAC:
        assert "brew" in r.stderr.lower()


@pytest.mark.parametrize("args", [("cli", "version"), ("help",), ("cli", "info")])
def test_exempt_commands_skip_requirement_checks(e, args):
    r = e.run(*args, extra={"FAKE_RUNTIME_DOWN": "1"})
    assert r.returncode == 0, r.stderr


@pytest.mark.skipif(not NOT_SYSTEM_COMPOSE, reason="a system compose binary exists")
def test_compose_missing_errors(tmp_path):
    env = Env(tmp_path, compose_missing=True)
    r = env.run("site", "list")
    assert r.returncode == 1
    assert "Error" in r.stderr


def test_compose_too_old_errors(e):
    r = e.run("site", "list", extra={"FAKE_COMPOSE_VERSION": "0.0.1"})
    assert r.returncode == 1
    assert "Error" in r.stderr


def test_compose_version_compared_semantically(e):
    # 10.0.0 > 9.x under semver even though "10" < "9" as strings.
    r = e.run("site", "list", extra={"FAKE_COMPOSE_VERSION": "10.0.0"})
    assert r.returncode == 0, r.stderr


def test_runtime_bin_env_takes_precedence(e):
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    assert str(e.docker) in r.stdout


def test_runtime_bin_used_env_is_fallback(e):
    env = {k: v for k, v in e.env.items() if k != "APPCTL_RUNTIME_BIN"}
    env["APPCTL_RUNTIME_BIN_USED"] = str(e.docker)
    r = subprocess.run([sys.executable, str(APP), "cli", "info"], cwd=str(e.work), env=env,
                       capture_output=True, text=True, timeout=50, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    assert str(e.docker) in r.stdout


def test_runtime_bin_beats_runtime_bin_used(e):
    other = e.tmp / "other-docker"
    shutil.copy(e.docker, other)
    r = e.run("cli", "info", extra={"APPCTL_RUNTIME_BIN_USED": str(other)})
    assert r.returncode == 0, r.stderr
    assert str(e.docker) in r.stdout
    assert str(other) not in r.stdout


# ------------------------------------------------------------- first run

def test_first_run_creates_store_and_prints_success(tmp_path):
    env = Env(tmp_path, init=False)
    r = env.run("help")
    assert r.returncode == 0, r.stderr
    assert "Success" in r.stdout
    assert env.db_file().exists()
    r2 = env.run("help")
    assert r2.returncode == 0, r2.stderr
    assert "Success" not in r2.stdout


def test_first_run_preserves_json_contract_cmd_dump(tmp_path):
    env = Env(tmp_path, init=False)
    r = env.run("cli", "cmd-dump")
    assert r.returncode == 0, r.stderr
    json.loads(r.stdout)


def test_first_run_preserves_json_contract_info(tmp_path):
    env = Env(tmp_path, init=False)
    r = env.run("cli", "info", "--format=json")
    assert r.returncode == 0, r.stderr
    assert isinstance(json.loads(r.stdout), dict)


# ------------------------------------------------------ version comparison

def test_older_binary_blocks_non_cli_commands(e):
    e.set_option("version", "99.0.0")
    r = e.run("site", "list")
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "update" in r.stderr.lower()


def test_older_binary_warns_for_cli_commands(e):
    e.set_option("version", "99.0.0")
    r = e.run("cli", "version")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "appctl 0.1.0"
    assert "Warning" in r.stderr


def test_same_version_no_warning(e):
    r = e.run("cli", "version")
    assert r.returncode == 0
    assert r.stdout == "appctl 0.1.0\n"
    assert r.stderr == ""


# ----------------------------------------------------------- cli version

def test_cli_version_plain(e):
    r = e.run("cli", "version")
    assert r.returncode == 0
    assert r.stdout == "appctl 0.1.0\n"


# -------------------------------------------------------------- cli info

def _json_values(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k, v
            yield from _json_values(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _json_values(v)


def test_cli_info_list_is_key_value(e):
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    ls = lines(r.stdout)
    assert len(ls) >= 6
    assert all(":" in l or "\t" in l for l in ls), r.stdout
    text = r.stdout
    assert "0.1.0" in text
    assert str(e.root) in text
    assert str(e.global_config) in text


def test_cli_info_json_same_semantics(e):
    r = e.run("cli", "info", "--format=json")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert isinstance(data, dict)
    values = [v for _, v in _json_values(data)]
    flat = json.dumps(data)
    assert "0.1.0" in flat
    assert str(e.root) in values
    assert str(e.docker) in values
    assert str(e.global_config) in values


def test_cli_info_packages_null_when_missing(e):
    r = e.run("cli", "info", "--format=json")
    data = json.loads(r.stdout)
    pk = [v for k, v in _json_values(data) if "package" in str(k).lower()]
    assert pk and all(v is None for v in pk), data


def test_cli_info_packages_present_when_exists(e):
    (e.tmp / "packages").mkdir()
    r = e.run("cli", "info", "--format=json")
    data = json.loads(r.stdout)
    pk = [v for k, v in _json_values(data) if "package" in str(k).lower()]
    assert str(e.tmp / "packages") in pk, data


def test_cli_info_deterministic(e):
    a = e.run("cli", "info", "--format=json")
    b = e.run("cli", "info", "--format=json")
    assert a.stdout == b.stdout


# ------------------------------------------------------- cli check-update

ALL_RELEASES = ["0.0.9", "0.1.0", "0.1.1", "0.2.0", "1.0.0"]


def check_update(e, *args):
    r = e.run("cli", "check-update", *args)
    assert r.returncode == 0, r.stderr
    return r


def test_check_update_all_types_json(e):
    e.set_releases(ALL_RELEASES)
    data = json.loads(check_update(e, "--format=json").stdout)
    got = {(d["version"], d["update_type"]) for d in data}
    assert got == {("0.1.1", "patch"), ("0.2.0", "minor"), ("1.0.0", "major")}
    for d in data:
        assert set(d) == {"version", "update_type", "package_url"}
        assert d["package_url"]


@pytest.mark.parametrize("flags,expected", [
    (("--patch",), "0.1.1"),
    (("--minor",), "0.2.0"),
    (("--major",), "1.0.0"),
    (("--patch", "--major"), "1.0.0"),
    (("--major", "--patch"), "0.1.1"),
    (("--minor", "--major", "--patch"), "0.1.1"),
])
def test_check_update_filters_last_wins(e, flags, expected):
    e.set_releases(ALL_RELEASES)
    data = json.loads(check_update(e, *flags, "--format=json").stdout)
    assert [d["version"] for d in data] == [expected]


def test_check_update_semver_not_lexical(e):
    e.set_releases(["0.10.0", "0.9.0"])
    data = json.loads(check_update(e, "--minor", "--format=json").stdout)
    assert [d["version"] for d in data] == ["0.10.0"]


def test_check_update_csv_default_fields(e):
    e.set_releases(ALL_RELEASES)
    r = check_update(e, "--format=csv", "--major")
    rows = list(csv.reader(io.StringIO(r.stdout)))
    assert rows[0] == ["version", "update_type", "package_url"]
    assert rows[1][:2] == ["1.0.0", "major"]


def test_check_update_count(e):
    e.set_releases(ALL_RELEASES)
    assert check_update(e, "--format=count").stdout.strip() == "3"


def test_check_update_field(e):
    e.set_releases(ALL_RELEASES)
    r = check_update(e, "--field=version", "--minor")
    assert r.stdout.strip() == "0.2.0"


def test_check_update_fields(e):
    e.set_releases(ALL_RELEASES)
    data = json.loads(check_update(e, "--fields=version,update_type", "--format=json",
                                   "--patch").stdout)
    assert data == [{"version": "0.1.1", "update_type": "patch"}]


def test_check_update_yaml(e):
    e.set_releases(ALL_RELEASES)
    r = check_update(e, "--format=yaml", "--major")
    assert "1.0.0" in r.stdout and "major" in r.stdout


def test_check_update_table_has_headers(e):
    e.set_releases(ALL_RELEASES)
    r = check_update(e)
    assert "version" in r.stdout and "update_type" in r.stdout
    assert "1.0.0" in r.stdout and "0.1.1" in r.stdout


def test_check_update_up_to_date_message(e):
    e.set_releases(["0.0.9", "0.1.0"])
    r = check_update(e)
    assert "Success" in r.stdout


def test_check_update_up_to_date_message_names_filter(e):
    e.set_releases(["0.0.9", "0.1.0", "0.2.0"])
    r = check_update(e, "--patch")
    assert "Success" in r.stdout
    assert "patch" in r.stdout.lower()


def test_check_update_json_empty_is_list(e):
    e.set_releases(["0.1.0"])
    r = check_update(e, "--format=json")
    assert json.loads(r.stdout) == []


# ------------------------------------------------------------- cli update

@pytest.mark.skipif(not IS_MAC, reason="macOS-only behaviour")
@pytest.mark.parametrize("flags", [("--yes",), ("--stable", "--yes"), ("--nightly", "--yes")])
def test_update_refused_on_macos(e, flags):
    r = e.run("cli", "update", *flags)
    assert r.returncode == 1
    assert r.stderr.strip() == ("Error: Self-update is not available. "
                                "Please use your system package manager to update.")


@pytest.mark.skipif(IS_MAC, reason="self-update is refused on macOS")
def test_update_validation_failure_preserves_binary(tmp_path):
    # Run a private copy so a broken update can never touch the workspace.
    appdir = tmp_path / "app"
    appdir.mkdir()
    for p in ROOT.glob("*.py"):
        shutil.copy(p, appdir / p.name)
    env = Env(tmp_path)
    env.app = appdir / "appctl.py"
    before = env.app.read_bytes()
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"this is not an archive")
    env.releases.write_text(json.dumps([{
        "tag_name": "v9.0.0", "prerelease": False, "draft": False,
        "assets": [{"name": "appctl.zip", "browser_download_url": bad.as_uri()}]}]))
    r = env.run("cli", "update", "--stable", "--yes")
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert env.app.read_bytes() == before


# --------------------------------------------------------- cli param-dump

def test_param_dump_json_sorted(e):
    r = e.run("cli", "param-dump")
    assert r.returncode == 0, r.stderr
    pairs = json.loads(r.stdout, object_pairs_hook=list)
    names = [k for k, _ in pairs]
    assert names == sorted(names)
    assert {"debug", "quiet", "color"} <= set(names)


def test_param_dump_with_values(e):
    plain = json.loads(e.run("cli", "param-dump").stdout)
    r = e.run("cli", "param-dump", "--with-values")
    assert r.returncode == 0, r.stderr
    withv = json.loads(r.stdout)
    assert set(withv) == set(plain)
    assert withv != plain
    for name in withv:
        assert len(withv[name]) == len(plain[name]) + 1


def test_param_dump_var_export(e):
    r = e.run("cli", "param-dump", "--format=var_export")
    assert r.returncode == 0, r.stderr
    assert "quiet" in r.stdout
    assert r.stdout != e.run("cli", "param-dump").stdout


# ----------------------------------------------------------- cli cmd-dump

def test_cmd_dump_structure_and_sorting(e):
    r = e.run("cli", "cmd-dump")
    assert r.returncode == 0, r.stderr
    tree = json.loads(r.stdout)

    def walk(node, path):
        for key in ("name", "description", "longdesc", "subcommands"):
            assert key in node, (path, node)
        subs = node["subcommands"]
        names = [s["name"] for s in subs]
        assert names == sorted(names), path
        if not subs:
            assert "synopsis" in node, path
        for s in subs:
            yield from walk(s, path + [s["name"]])
        yield path, node

    seen = {" ".join(p): n for p, n in walk(tree, [])}
    for cmd in ("cli version", "cli info", "cli check-update", "cli update",
                "cli param-dump", "cli cmd-dump", "cli has-command", "cli self-uninstall",
                "cli alias", "cli completions", "site create", "help"):
        assert cmd in seen, cmd
    assert "site-name" in seen["site create"]["synopsis"]


# ------------------------------------------------------- cli has-command

@pytest.mark.parametrize("cmd,code", [
    ("cli version", 0), ("site create", 0), ("site", 0), ("cli", 0),
    ("nope", 1), ("site nope", 1), ("cli version extra", 1),
])
def test_has_command(e, cmd, code):
    r = e.run("cli", "has-command", cmd)
    assert r.returncode == code
    assert r.stdout == ""
    assert r.stderr == ""


# --------------------------------------------------------- self-uninstall

def _labelled(e):
    return [c for c in e.calls() if c[0] == "docker"]


def test_self_uninstall_with_yes_removes_root(e):
    (e.root / "marker").write_text("x")
    e.log.write_text("")
    r = e.run("cli", "self-uninstall", "--yes")
    assert r.returncode == 0, r.stderr
    assert not e.root.exists()
    joined = " ".join(" ".join(c) for c in e.calls())
    for kind in ("network", "volume"):
        assert kind in joined, joined


def test_self_uninstall_prompt_no_aborts(e):
    (e.root / "marker").write_text("x")
    r = e.run("cli", "self-uninstall", input="n\n")
    assert (e.root / "marker").exists()
    assert r.returncode != 0 or "Success" not in r.stdout


def test_self_uninstall_runtime_down_aborts(e):
    (e.root / "marker").write_text("x")
    r = e.run("cli", "self-uninstall", "--yes", extra={"FAKE_RUNTIME_DOWN": "1"})
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert (e.root / "marker").exists()


# ---------------------------------------------------------------- aliases

ALIASES = {"@prod": {"ssh": "deploy@prod.example"}, "@dev": {"path": "/srv/dev"}}


def test_alias_default_yaml(e):
    e.write_global(ALIASES)
    r = e.run("cli", "alias")
    assert r.returncode == 0, r.stderr
    assert "@prod" in r.stdout and "deploy@prod.example" in r.stdout
    with pytest.raises(ValueError):
        json.loads(r.stdout)


def test_alias_json(e):
    e.write_global(ALIASES)
    r = e.run("cli", "alias", "--format=json")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert data["@prod"]["ssh"] == "deploy@prod.example"
    assert "@dev" in data


@pytest.mark.parametrize("fmt", [(), ("--format=json",), ("--format=yaml",)])
def test_aliases_same_as_alias(e, fmt):
    e.write_global(ALIASES)
    a = e.run("cli", "alias", *fmt)
    b = e.run("cli", "aliases", *fmt)
    assert a.returncode == b.returncode == 0
    assert a.stdout == b.stdout


# ---------------------------------------------------------- tab completion

def complete(e, line, point=None, shell=None):
    args = ["cli", "completions", f"--line={line}",
            f"--point={len(line) if point is None else point}"]
    if shell:
        args.append(f"--shell={shell}")
    r = e.run(*args)
    assert r.returncode == 0, r.stderr
    return lines(r.stdout)


def test_completion_root_partial(e):
    assert complete(e, "appctl si") == ["site"]


def test_completion_subcommands_sorted(e):
    got = complete(e, "appctl cli ")
    assert got == sorted(got)
    for name in ("version", "info", "check-update", "update", "param-dump", "cmd-dump",
                 "has-command", "self-uninstall", "alias", "aliases", "completions"):
        assert name in got, got


def test_completion_point_in_middle(e):
    line = "appctl si create"
    assert complete(e, line, point=len("appctl si")) == ["site"]


def test_completion_root_includes_aliases_sorted(e):
    e.write_global(ALIASES)
    got = complete(e, "appctl ")
    assert "@prod" in got and "@dev" in got
    assert "site" in got and "cli" in got
    assert got == sorted(got)


def test_completion_flags(e):
    got = complete(e, "appctl site create foo --")
    assert any(g.startswith("--type") for g in got), got
    assert any(g.startswith("--force") for g in got), got
    assert got == sorted(got)


def test_completion_zsh_has_descriptions(e):
    got = complete(e, "appctl si", shell="zsh")
    assert len(got) == 1
    assert got[0].startswith("site")
    assert "Create, delete, and manage sites." in got[0]


def test_completion_bash_has_no_descriptions(e):
    assert complete(e, "appctl si", shell="bash") == ["site"]


def test_completion_does_not_write_log(e):
    log = e.root / "logs" / "appctl.log"
    before = log.read_text() if log.exists() else ""
    complete(e, "appctl cli ")
    after = log.read_text() if log.exists() else ""
    assert after == before
