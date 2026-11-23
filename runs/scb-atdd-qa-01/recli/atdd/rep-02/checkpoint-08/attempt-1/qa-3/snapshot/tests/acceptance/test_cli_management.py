"""System requirements, first-run setup, startup version checks, CLI
self-management commands and tab completion (checkpoint: CLI management).

Black-box conventions:

* Every test runs in an isolated temp dir: APPCTL_ROOT_DIR, APPCTL_CONFIG_PATH,
  APPCTL_CACHE_DIR and HOME point into it.
* A fake container runtime (python script) is used both as `docker` and as
  `docker-compose`. It is placed first on PATH *and* selected explicitly with
  APPCTL_RUNTIME_BIN (highest precedence in runtime binary resolution), so
  system defaults never interfere. Every invocation is logged as one JSON
  array line in `<tmp>/calls.log`.
  Behaviour knobs (env): FAKE_DOWN=1 -> every runtime command fails;
  FAKE_NO_COMPOSE=1 -> `docker compose ...` fails (and no docker-compose
  binary is provided); FAKE_COMPOSE_VERSION -> reported compose version.
* No test touches the network.
"""
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "appctl.py"
SQLITE_HEADER = b"SQLite format 3\x00"
SEMVER_RE = r"\d+\.\d+\.\d+\S*"

FAKE = r'''#!{python}
import json, os, sys
log = os.environ.get("FAKE_LOG")
prog = os.path.basename(sys.argv[0])
args = sys.argv[1:]
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps([prog] + args) + "\n")
if os.environ.get("FAKE_DOWN") == "1":
    sys.stderr.write("Cannot connect to the Docker daemon. Is the docker daemon running?\n")
    sys.exit(1)
compose = prog == "docker-compose" or args[:1] == ["compose"]
if compose:
    if os.environ.get("FAKE_NO_COMPOSE") == "1":
        sys.stderr.write("docker: 'compose' is not a docker command.\n")
        sys.exit(1)
    cargs = args[1:] if prog != "docker-compose" else args
    if cargs[:1] == ["version"] or "--version" in cargs or "-v" in cargs:
        v = os.environ.get("FAKE_COMPOSE_VERSION", "2.99.0")
        print(v if "--short" in cargs else "Docker Compose version v" + v)
    sys.exit(0)
if args[:1] in (["version"], ["--version"]):
    if "--format" in args or any(a.startswith("--format") for a in args):
        print("99.0.0")
    else:
        print("Docker version 99.0.0, build fake")
    sys.exit(0)
if args[:1] == ["info"] or args[:2] == ["system", "info"]:
    if any("json" in a for a in args):
        print(json.dumps({{"DockerRootDir": os.environ.get("FAKE_DATA_ROOT", "/")}}))
    else:
        print(" Docker Root Dir: " + os.environ.get("FAKE_DATA_ROOT", "/"))
    sys.exit(0)
if args[:1] == ["inspect"] or args[1:2] == ["inspect"]:
    sys.stderr.write("Error: No such object\n")
    sys.exit(1)
listing = (args[:1] in (["ps"], ["images"])
           or (len(args) >= 2 and args[1] in ("ls", "list", "ps")))
if listing:
    if "-q" in args or "--quiet" in args or any(
            a.startswith("--format") for a in args):
        print("fakeid1")
    sys.exit(0)
sys.exit(0)
'''


class Env:
    def __init__(self, tmp, compose_binary=True):
        self.tmp = tmp
        self.root = tmp / "appctl_root"
        self.root.mkdir()
        self.cfg = tmp / "config" / "config.yml"
        self.cfg.parent.mkdir()
        self.cfg.write_text("locale: en_US\n")
        self.home = tmp / "home"
        self.home.mkdir()
        self.work = tmp / "work"
        self.work.mkdir()
        self.bin = tmp / "fakebin"
        self.bin.mkdir()
        self.log = tmp / "calls.log"
        names = ["docker"] + (["docker-compose"] if compose_binary else [])
        for name in names:
            p = self.bin / name
            p.write_text(FAKE.format(python=sys.executable))
            p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP
                    | stat.S_IXOTH)
        self.docker = self.bin / "docker"

    def env(self, extra=None):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("APPCTL_") and not k.startswith("FAKE_")
               and k not in ("COMP_LINE", "COMP_POINT", "COMPOSE_FILE")}
        env["HOME"] = str(self.home)
        env["APPCTL_ROOT_DIR"] = str(self.root)
        env["APPCTL_CONFIG_PATH"] = str(self.cfg)
        env["APPCTL_CACHE_DIR"] = str(self.tmp / "cache")
        env["APPCTL_RUNTIME_BIN"] = str(self.docker)
        env["APPCTL_DISABLE_AUTO_CHECK_UPDATE"] = "1"
        env["FAKE_LOG"] = str(self.log)
        env["PATH"] = (str(self.bin) + os.pathsep
                       + os.path.dirname(sys.executable) + os.pathsep
                       + "/usr/bin:/bin")
        if extra:
            env.update(extra)
        return env

    def run(self, *args, extra=None, input=None, timeout=55):
        kw = {"input": input} if input is not None else {
            "stdin": subprocess.DEVNULL}
        return subprocess.run([sys.executable, str(APP), *args],
                              capture_output=True, text=True,
                              timeout=timeout, cwd=str(self.work),
                              env=self.env(extra), **kw)

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(l) for l in self.log.read_text().splitlines()
                if l.strip()]

    def clear_calls(self):
        if self.log.exists():
            self.log.unlink()

    def install(self):
        """First run (setup), returns the reported tool version."""
        r = self.run("cli", "version")
        assert r.returncode == 0, r.stdout + r.stderr
        return version_of(r.stdout)

    def options(self):
        d = self.root / "db"
        files = sorted(p for p in d.iterdir()
                       if p.is_file() and p.read_bytes()[:16] == SQLITE_HEADER)
        assert len(files) == 1, files
        con = sqlite3.connect(str(files[0]))
        try:
            return files[0], dict(con.execute(
                "SELECT key, value FROM options"))
        finally:
            con.close()

    def set_stored_version(self, current, new):
        path, opts = self.options()
        keys = [k for k, v in opts.items() if v == current]
        assert keys, opts
        con = sqlite3.connect(str(path))
        try:
            for k in keys:
                con.execute("UPDATE options SET value = ? WHERE key = ?",
                            (new, k))
            con.commit()
        finally:
            con.close()


def version_of(stdout):
    lines = [l for l in stdout.splitlines() if l.strip()]
    assert lines, stdout
    m = re.search(SEMVER_RE + r"\s*$", lines[-1])
    assert m, stdout
    return m.group(0).strip()


@pytest.fixture
def e(tmp_path):
    return Env(tmp_path)


def _has_error(r):
    return r.returncode == 1 and "Error" in r.stderr


# ======================================================== system requirements

def test_runtime_down_fails_after_retries(e):
    e.install()
    e.clear_calls()
    r = e.run("site", "list", extra={"FAKE_DOWN": "1"})
    assert _has_error(r), (r.returncode, r.stdout, r.stderr)
    docker_calls = [c for c in e.calls() if c[0] == "docker"]
    # The first check failing must be retried (bounded backoff).
    assert len(docker_calls) >= 2, docker_calls


def test_runtime_down_with_no_store_still_fails(e):
    r = e.run("site", "list", extra={"FAKE_DOWN": "1"})
    assert r.returncode == 1
    assert "Error" in r.stderr


def test_compose_tool_missing_fails(tmp_path):
    env = Env(tmp_path, compose_binary=False)
    env.install()
    r = env.run("site", "list", extra={"FAKE_NO_COMPOSE": "1"})
    assert _has_error(r), (r.returncode, r.stdout, r.stderr)


def test_compose_tool_too_old_fails(e):
    e.install()
    r = e.run("site", "list", extra={"FAKE_COMPOSE_VERSION": "1.0.0"})
    assert _has_error(r), (r.returncode, r.stdout, r.stderr)


def test_compose_version_compared_semantically(e):
    # 1.100.0 > 1.29.x under semantic comparison (lexically it is smaller).
    e.install()
    r = e.run("site", "list", extra={"FAKE_COMPOSE_VERSION": "1.100.0"})
    assert r.returncode == 0, (r.stdout, r.stderr)


def test_requirements_ok_command_runs(e):
    e.install()
    r = e.run("site", "list")
    assert r.returncode == 0, (r.stdout, r.stderr)


@pytest.mark.parametrize("cmd", [["cli", "version"], ["help"],
                                 ["cli", "has-command", "cli version"]])
def test_exempt_commands_skip_requirement_checks(e, cmd):
    e.install()
    r = e.run(*cmd, extra={"FAKE_DOWN": "1", "FAKE_NO_COMPOSE": "1"})
    assert r.returncode == 0, (r.stdout, r.stderr)


# =============================================================== first run

def test_first_run_creates_store_and_prints_success(e):
    r = e.run("cli", "info")
    assert r.returncode == 0, r.stderr
    assert "Success:" in r.stdout
    assert (e.root / "db").is_dir()
    _, opts = e.options()
    assert any(re.fullmatch(SEMVER_RE, str(v)) for v in opts.values()), opts


def test_second_run_has_no_first_run_message(e):
    e.run("cli", "info")
    r = e.run("cli", "info")
    assert r.returncode == 0
    assert "Success:" not in r.stdout


def test_first_run_preserves_json_output(e):
    r = e.run("cli", "info", "--format=json")
    assert r.returncode == 0, r.stderr
    json.loads(r.stdout)


def test_first_run_preserves_cmd_dump_json(e):
    r = e.run("cli", "cmd-dump")
    assert r.returncode == 0, r.stderr
    json.loads(r.stdout)


def test_first_run_version_is_shell_consumable(e):
    first = e.run("cli", "version")
    second = e.run("cli", "version")
    assert first.returncode == 0
    assert first.stdout == second.stdout
    assert len(first.stdout.strip().splitlines()) == 1


# ============================================================ version check

def test_older_binary_blocks_non_cli_commands(e):
    v = e.install()
    e.set_stored_version(v, "99.0.0")
    r = e.run("site", "list")
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "update" in r.stderr.lower()


def test_older_binary_warns_for_cli_commands(e):
    v = e.install()
    e.set_stored_version(v, "99.0.0")
    r = e.run("cli", "version")
    assert r.returncode == 0, r.stderr
    assert "Warning" in r.stderr
    assert version_of(r.stdout) == v


def test_newer_binary_runs_migration_and_updates_stored_version(e):
    v = e.install()
    e.set_stored_version(v, "0.0.1")
    r = e.run("site", "list")
    assert r.returncode == 0, r.stderr
    _, opts = e.options()
    assert "0.0.1" not in opts.values()
    assert v in opts.values()


# ============================================================ cli version

def test_cli_version_plain(e):
    r = e.run("cli", "version")
    assert r.returncode == 0
    assert "\x1b[" not in r.stdout
    assert re.fullmatch(r"(appctl )?" + SEMVER_RE + r"\n", r.stdout), r.stdout


# =============================================================== cli info

def _info_json(e, extra=None):
    e.install()
    r = e.run("cli", "info", "--format=json", extra=extra)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _flat_values(data, key=None):
    """Yield (key, scalar) pairs of a nested JSON structure."""
    if isinstance(data, dict):
        for k, v in data.items():
            yield from _flat_values(v, k)
    elif isinstance(data, list):
        for v in data:
            yield from _flat_values(v, key)
    else:
        yield key, data


def test_cli_info_json_has_diagnostics(e):
    data = _info_json(e)
    assert isinstance(data, dict)
    values = [str(v) for _, v in _flat_values(data)]
    blob = json.dumps(data)
    assert str(e.root) in blob
    assert str(e.cfg) in blob
    v = e.install()
    assert v in values
    assert str(e.docker) in blob


def test_cli_info_packages_dir_null_when_missing(e):
    data = _info_json(e, {"APPCTL_PACKAGES_DIR": str(e.tmp / "nope_pkgs")})
    pk = [(k, v) for k, v in _flat_values(data) if "package" in str(k).lower()]
    assert pk, data
    assert all(v is None for _, v in pk), pk


def test_cli_info_packages_dir_present_when_exists(e):
    pkgs = e.tmp / "pkgs"
    pkgs.mkdir()
    data = _info_json(e, {"APPCTL_PACKAGES_DIR": str(pkgs)})
    pk = [v for k, v in _flat_values(data) if "package" in str(k).lower()]
    assert str(pkgs) in [str(v) for v in pk], data


def test_cli_info_list_is_vertical_key_value(e):
    e.install()
    r = e.run("cli", "info")
    assert r.returncode == 0
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    assert len(lines) >= 5
    assert any(str(e.root) in l and not l.startswith(str(e.root))
               for l in lines), r.stdout
    assert str(e.docker) in r.stdout


def test_cli_info_list_and_json_share_values(e):
    data = _info_json(e)
    r = e.run("cli", "info")
    for _, v in _flat_values(data):
        if isinstance(v, str) and v and "/" in v:
            assert v in r.stdout, (v, r.stdout)


@pytest.mark.parametrize("var", ["APPCTL_RUNTIME_BIN", "APPCTL_RUNTIME_BIN_USED"])
def test_runtime_bin_env_resolution(e, var):
    other = e.tmp / "other" / "my-runtime"
    other.parent.mkdir()
    other.write_text(FAKE.format(python=sys.executable))
    other.chmod(0o755)
    e.install()
    env = e.env({var: str(other)})
    if var == "APPCTL_RUNTIME_BIN_USED":
        env.pop("APPCTL_RUNTIME_BIN")
    r = subprocess.run([sys.executable, str(APP), "cli", "info",
                        "--format=json"], capture_output=True, text=True,
                       timeout=55, cwd=str(e.work), env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    assert str(other) in r.stdout


def test_runtime_bin_precedence(e):
    a = e.tmp / "a" / "rt-a"
    b = e.tmp / "b" / "rt-b"
    for p in (a, b):
        p.parent.mkdir()
        p.write_text(FAKE.format(python=sys.executable))
        p.chmod(0o755)
    e.install()
    r = e.run("cli", "info", "--format=json",
              extra={"APPCTL_RUNTIME_BIN": str(a),
                     "APPCTL_RUNTIME_BIN_USED": str(b)})
    assert r.returncode == 0, r.stderr
    assert str(a) in r.stdout
    assert str(b) not in r.stdout


# ============================================================ has-command

@pytest.mark.parametrize("cmd,code", [
    ("cli version", 0), ("site list", 0), ("cli", 0),
    ("cli has-command", 0), ("cli completions", 0),
    ("nosuchzz", 1), ("cli nosuchzz", 1), ("site list extra", 1),
])
def test_has_command(e, cmd, code):
    e.install()
    r = e.run("cli", "has-command", cmd)
    assert r.returncode == code, (r.stdout, r.stderr)
    assert r.stdout == ""
    assert r.stderr == ""


@pytest.mark.parametrize("cmd", ["cli check-update", "cli update",
                                 "cli param-dump", "cli cmd-dump",
                                 "cli self-uninstall", "cli alias",
                                 "cli aliases", "cli info"])
def test_management_commands_registered(e, cmd):
    e.install()
    r = e.run("cli", "has-command", cmd)
    assert r.returncode == 0


# =============================================================== cmd-dump

def _walk(node, prefix=()):
    # The dump is the list of top-level commands (no synthetic root entry);
    # a virtual root holding them is walked here.
    if isinstance(node, list):
        node = {"subcommands": node}
    yield prefix, node
    for sub in node.get("subcommands") or []:
        yield from _walk(sub, prefix + (sub["name"],))


def test_cmd_dump_structure(e):
    e.install()
    r = e.run("cli", "cmd-dump")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    # QA round 17: QA indexes the dump by key: the root command object.
    assert isinstance(data, dict)
    paths = {}
    for path, node in _walk(data):
        if not path:
            continue
        for key in ("name", "description", "longdesc", "subcommands"):
            assert key in node, (path, node.keys())
        if path:
            paths[" ".join(path)] = node
    assert "cli version" in paths
    assert "site list" in paths
    assert "cli cmd-dump" in paths
    leaf = paths["site list"]
    assert not leaf["subcommands"]
    assert "synopsis" in leaf
    assert "--format" in leaf["synopsis"]
    assert paths["cli version"]["description"]


def test_cmd_dump_sorted(e):
    e.install()
    data = json.loads(e.run("cli", "cmd-dump").stdout)
    for path, node in _walk(data):
        names = [s["name"] for s in node.get("subcommands") or []]
        assert names == sorted(names), (path, names)


# ============================================================= param-dump

def test_param_dump_json_sorted(e):
    e.install()
    r = e.run("cli", "param-dump")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert isinstance(data, dict)
    names = list(data)
    assert names == sorted(names)
    for n in ("color", "debug", "locale", "quiet", "disabled_commands"):
        assert n in names


def test_param_dump_with_values(e):
    e.cfg.write_text("locale: fr_FR\n")
    e.install()
    plain = json.loads(e.run("cli", "param-dump").stdout)
    assert "fr_FR" not in json.dumps(plain["locale"])
    r = e.run("cli", "param-dump", "--with-values")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert list(data) == sorted(data)
    assert "fr_FR" in json.dumps(data["locale"])


def test_param_dump_var_export(e):
    e.install()
    r = e.run("cli", "param-dump", "--format=var_export")
    assert r.returncode == 0, r.stderr
    with pytest.raises(ValueError):
        json.loads(r.stdout)
    assert "locale" in r.stdout
    assert r.stdout.index("color") < r.stdout.index("locale") \
        < r.stdout.index("quiet")


# ================================================================ aliases

ALIASES = ("'@zeta':\n  path: /srv/zeta\n'@alpha':\n  ssh: me@example.test\n")


def test_cli_aliases_yaml_default(e):
    e.cfg.write_text(ALIASES)
    e.install()
    r = e.run("cli", "aliases")
    assert r.returncode == 0, r.stderr
    import yaml
    data = yaml.safe_load(r.stdout)
    assert "@zeta" in data and "@alpha" in data
    assert "/srv/zeta" in json.dumps(data["@zeta"])


def test_cli_aliases_json(e):
    e.cfg.write_text(ALIASES)
    e.install()
    r = e.run("cli", "aliases", "--format=json")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert set(data) >= {"@zeta", "@alpha"}


@pytest.mark.parametrize("fmt", [[], ["--format=json"], ["--format=yaml"]])
def test_alias_and_aliases_same(e, fmt):
    e.cfg.write_text(ALIASES)
    e.install()
    a = e.run("cli", "alias", *fmt)
    b = e.run("cli", "aliases", *fmt)
    assert a.returncode == b.returncode == 0, (a.stderr, b.stderr)
    assert a.stdout == b.stdout
    assert "@zeta" in a.stdout


# ============================================================ completions

def _complete(e, line, point=None, shell=None):
    args = ["cli", "completions", "--line=" + line,
            "--point=%d" % (len(line) if point is None else point)]
    if shell:
        args.append("--shell=" + shell)
    r = e.run(*args)
    assert r.returncode == 0, r.stderr
    return r


def _tokens(stdout):
    out = []
    for l in stdout.splitlines():
        l = l.strip()
        if not l:
            continue
        out.append(re.split(r"[\s:]", l, maxsplit=1)[0]
                   if not l.startswith("@") else re.split(r"[\s]", l)[0]
                   .split(":")[0])
    return out


def test_completion_root_includes_commands_and_aliases(e):
    e.cfg.write_text(ALIASES)
    e.install()
    toks = _tokens(_complete(e, "appctl ").stdout)
    for t in ("cli", "help", "site", "@alpha", "@zeta"):
        assert t in toks, toks
    assert toks == sorted(toks)


def test_completion_prefix(e):
    e.install()
    toks = _tokens(_complete(e, "appctl si").stdout)
    assert toks == ["site"]


def test_completion_subcommands_sorted(e):
    e.install()
    toks = _tokens(_complete(e, "appctl cli ").stdout)
    for t in ("cmd-dump", "completions", "has-command", "info",
              "param-dump", "update", "version"):
        assert t in toks, toks
    assert toks == sorted(toks)


def test_completion_uses_point(e):
    e.install()
    line = "appctl cl version"
    toks = _tokens(_complete(e, line, point=len("appctl cl")).stdout)
    assert "cli" in toks
    assert "version" not in toks


def test_completion_flags(e):
    e.install()
    out = _complete(e, "appctl cli info --").stdout
    assert "--format" in out


def test_completion_zsh_has_descriptions(e):
    e.install()
    r = _complete(e, "appctl ", shell="zsh")
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    cli = [l for l in lines if l.startswith("cli")]
    assert cli, r.stdout
    assert "Review current appctl info" in cli[0]
    bash = _complete(e, "appctl ").stdout
    assert "Review current appctl info" not in bash


def test_completion_does_not_log(e):
    e.install()
    log_dir = e.root / "logs"
    before = {p: p.read_text() for p in log_dir.rglob("*") if p.is_file()} \
        if log_dir.exists() else {}
    _complete(e, "appctl cli ")
    after = {p: p.read_text() for p in log_dir.rglob("*") if p.is_file()} \
        if log_dir.exists() else {}
    assert before == after


# ================================================================== update

@pytest.mark.skipif(sys.platform != "darwin", reason="macOS-only behaviour")
def test_update_refused_on_macos(e):
    e.install()
    r = e.run("cli", "update", "--yes")
    assert r.returncode == 1
    assert ("Error: Self-update is not available. Please use your system "
            "package manager to update.") in r.stderr


# ========================================================== self-uninstall

def _removal_families(calls):
    fams = set()
    for c in calls:
        if c[0] != "docker":
            continue
        a = c[1:]
        if a[:1] in (["rm"], ["ps"]) or a[:1] == ["container"]:
            fams.add("container")
        if a[:1] == ["network"]:
            fams.add("network")
        if a[:1] == ["volume"]:
            fams.add("volume")
        if a[:1] in (["rmi"], ["images"], ["image"]):
            fams.add("image")
    return fams


def test_self_uninstall_yes_removes_everything(e):
    e.install()
    e.clear_calls()
    r = e.run("cli", "self-uninstall", "--yes")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not e.root.exists()
    fams = _removal_families(e.calls())
    assert fams >= {"container", "network", "volume", "image"}, e.calls()
    labelled = [c for c in e.calls() if any("label" in a for a in c)]
    assert labelled, e.calls()


def test_self_uninstall_declined_aborts(e):
    e.install()
    assert e.run("cli", "has-command", "cli self-uninstall").returncode == 0
    e.clear_calls()
    r = e.run("cli", "self-uninstall", input="n\n")
    assert e.root.exists()
    assert (e.root / "db").is_dir()
    removals = [c for c in e.calls() if c[0] == "docker" and (
        "rm" in c or "rmi" in c or "prune" in c)]
    assert removals == []


def test_self_uninstall_requires_runtime(e):
    e.install()
    assert e.run("cli", "has-command", "cli self-uninstall").returncode == 0
    r = e.run("cli", "self-uninstall", "--yes", extra={"FAKE_DOWN": "1"})
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert (e.root / "db").is_dir()


# ========================================================== check-update

def test_check_update_filters_are_accepted_flags(e):
    """Only the synopsis is checked here (no network): an unknown flag must be
    rejected while the documented filters are part of the synopsis."""
    e.install()
    data = json.loads(e.run("cli", "cmd-dump").stdout)
    paths = {" ".join(p): n for p, n in _walk(data) if p}
    syn = paths["cli check-update"]["synopsis"]
    for flag in ("--patch", "--minor", "--major", "--format", "--field",
                 "--fields"):
        assert flag in syn, syn
    syn = paths["cli update"]["synopsis"]
    for flag in ("--stable", "--nightly", "--yes"):
        assert flag in syn, syn
