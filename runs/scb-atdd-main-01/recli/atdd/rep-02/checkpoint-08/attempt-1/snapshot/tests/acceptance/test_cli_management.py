"""Acceptance tests: system requirement checks, first-run setup, startup
version comparison, runtime binary resolution, CLI self-management commands
and tab completion.

Conventions pinned by these tests (public interface):

* ``APPCTL_OS_OVERRIDE`` (``Linux`` / ``Darwin``) overrides the detected host
  OS. conftest pins it to ``Linux``; macOS behaviour sets ``Darwin``.
* The container runtime is checked via ``<runtime> info`` (responsive) and the
  compose tool via ``docker compose version`` / ``docker-compose version``.
  The minimum compose version is above 0.1.0.
* The remote releases API is read from ``APPCTL_RELEASES_URL`` (``file://``
  URLs supported). It returns a JSON list of releases
  ``{"tag_name": "v1.2.3", "assets": [{"browser_download_url": "..."}]}``;
  ``package_url`` is the first asset's ``browser_download_url``.
* A distribution archive is a ``.tar.gz`` containing the program files
  (``appctl.py`` and its modules) at the top level. Updating replaces the
  running program files.
* The persisted tool version is the ``version`` key of the ``options`` table
  in ``<APPCTL_ROOT_DIR>/db/appctl.sqlite``.
* ``cli param-dump --with-values`` adds a ``current`` key per parameter.
* Bash completions print one suggestion per line; zsh completions print
  ``<suggestion>:<description>`` per line.
"""
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tarfile
from pathlib import Path

import pytest

import conftest
from conftest import _run, make_fake_bin, SYS_PATH

SRC = Path(__file__).resolve().parents[2]
UPDATE_REFUSED = ("Error: Self-update is not available. Please use your "
                  "system package manager to update.")


def current_version():
    r = _run("cli", "version")
    assert r.returncode == 0, r.stderr
    # The exact output format is pinned by test_cli_version_plain.
    return r.stdout.strip().split()[-1]


def bump(v, kind):
    major, minor, patch = (int(x) for x in v.split("-")[0].split(".")[:3])
    if kind == "patch":
        return "%d.%d.%d" % (major, minor, patch + 1)
    if kind == "minor":
        return "%d.%d.0" % (major, minor + 1)
    return "%d.0.0" % (major + 1)


def older(v):
    major, minor, patch = (int(x) for x in v.split("-")[0].split(".")[:3])
    if patch:
        return "%d.%d.%d" % (major, minor, patch - 1)
    if minor:
        return "%d.%d.0" % (major, minor - 1)
    return "0.0.1"


class Env:
    def __init__(self, base: Path, init=True):
        self.base = base
        self.root = base / "root"
        self.cfg = base / "global" / "config.yml"
        self.cwd = base / "work"
        self.cwd.mkdir(parents=True)
        self.bin = make_fake_bin(base / "bin")
        self.log = base / "docker.log"
        self.app = None
        self.extra = {}
        if init:
            r = self.run("cli", "version")
            assert r.returncode == 0, r.stderr

    @property
    def db(self):
        return self.root / "db" / "appctl.sqlite"

    def run(self, *args, input=None, timeout=50, **extra):
        env = {
            "APPCTL_ROOT_DIR": str(self.root),
            "APPCTL_CONFIG_PATH": str(self.cfg),
            "PATH": str(self.bin) + os.pathsep + SYS_PATH,
            "FAKE_DOCKER_LOG": str(self.log),
        }
        env.update(self.extra)
        env.update(extra)
        return _run(*args, env_extra=env, cwd=self.cwd, app=self.app,
                    input=input, timeout=timeout)

    def docker_calls(self):
        if not self.log.exists():
            return []
        return self.log.read_text().splitlines()

    def set_option(self, key, value):
        con = sqlite3.connect(str(self.db))
        with con:
            con.execute("INSERT INTO options (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, value))
        con.close()

    def option(self, key):
        con = sqlite3.connect(str(self.db))
        row = con.execute("SELECT value FROM options WHERE key=?",
                          (key,)).fetchone()
        con.close()
        return None if row is None else row[0]

    def copy_app(self):
        """Run from a private copy of the program so it may be replaced."""
        d = self.base / "install"
        d.mkdir()
        for p in SRC.glob("*.py"):
            shutil.copy2(p, d / p.name)
        self.app = d / "appctl.py"
        return d


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def fresh(tmp_path):
    return Env(tmp_path, init=False)


# ---------------------------------------------------------------------------
# System requirement checks
# ---------------------------------------------------------------------------

def test_requirements_ok_runs_command(env):
    r = env.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert any(" info" in c or c.endswith("info") for c in env.docker_calls())


def test_runtime_down_errors_after_retries(env):
    r = env.run("site", "list", FAKE_INFO_FAIL="1")
    assert r.returncode == 1
    assert r.stderr.strip()
    assert "No sites found." not in r.stdout
    infos = [c for c in env.docker_calls() if c.split()[1:2] == ["info"]]
    assert 2 <= len(infos) <= 20


def test_runtime_down_macos_hint(env):
    r = env.run("site", "list", FAKE_INFO_FAIL="1",
                APPCTL_OS_OVERRIDE="Darwin")
    assert r.returncode == 1
    assert "brew" in r.stderr


def test_runtime_down_linux_no_brew_hint(env):
    r = env.run("site", "list", FAKE_INFO_FAIL="1")
    assert r.returncode == 1
    assert "brew" not in r.stderr


def test_runtime_recovers_after_retry(env, tmp_path):
    r = env.run("site", "list", FAKE_INFO_FAIL_TIMES="1",
                FAKE_INFO_COUNTER=str(tmp_path / "counter"))
    assert r.returncode == 0, r.stderr
    assert "No sites found." in r.stdout + r.stderr
    infos = [c for c in env.docker_calls() if c.split()[1:2] == ["info"]]
    assert len(infos) >= 2


def test_runtime_not_installed(env, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    r = env.run("site", "list", PATH=str(empty) + os.pathsep + SYS_PATH)
    assert r.returncode == 1
    assert "Error" in r.stderr


def test_compose_missing(env, tmp_path):
    only = make_fake_bin(tmp_path / "only-docker", names=("docker",))
    r = env.run("site", "list", FAKE_NO_COMPOSE="1",
                PATH=str(only) + os.pathsep + SYS_PATH)
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert "No sites found." not in r.stdout


def test_compose_too_old(env):
    r = env.run("site", "list", FAKE_COMPOSE_VERSION="0.1.0")
    assert r.returncode == 1
    assert "Error" in r.stderr


@pytest.mark.parametrize("cmd", [("cli", "version"), ("help",),
                                 ("config", "set", "a", "b")])
def test_exempt_families_skip_checks(env, cmd):
    r = env.run(*cmd, FAKE_INFO_FAIL="1")
    assert r.returncode == 0, r.stderr
    assert not any(c.split()[1:2] == ["info"] for c in env.docker_calls())


# ---------------------------------------------------------------------------
# First run
# ---------------------------------------------------------------------------

def test_first_run_creates_store_and_prints_success(fresh):
    r = fresh.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert "Success" in r.stdout
    assert fresh.db.is_file()
    assert fresh.option("version") == current_version()


def test_first_run_second_invocation_no_success(fresh):
    fresh.run("site", "list")
    r = fresh.run("site", "list")
    assert r.returncode == 0
    assert "Success" not in r.stdout


def test_first_run_preserves_json_output(fresh):
    r = fresh.run("cli", "info", "--format=json")
    assert r.returncode == 0, r.stderr
    json.loads(r.stdout)
    assert fresh.db.is_file()


def test_first_run_preserves_version_output(fresh):
    r = fresh.run("cli", "version")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == current_version()
    assert re.fullmatch(r"\d+\.\d+\.\d+\S*\n?", r.stdout), r.stdout


# ---------------------------------------------------------------------------
# Version comparison on startup
# ---------------------------------------------------------------------------

def test_older_binary_blocks_non_cli(env):
    env.set_option("version", "999.0.0")
    r = env.run("site", "list")
    assert r.returncode == 1
    assert "update" in r.stderr.lower()
    assert "No sites found." not in r.stdout
    assert env.option("version") == "999.0.0"


def test_older_binary_warns_for_cli(env):
    env.set_option("version", "999.0.0")
    r = env.run("cli", "version")
    assert r.returncode == 0
    assert r.stdout.strip() == current_version()
    assert "Warning" in r.stderr
    assert env.option("version") == "999.0.0"


def test_newer_binary_migrates(env):
    env.set_option("version", older(current_version()))
    r = env.run("site", "list")
    assert r.returncode == 0, r.stderr
    assert env.option("version") == current_version()


# ---------------------------------------------------------------------------
# Runtime binary resolution
# ---------------------------------------------------------------------------

def _custom_runtime(tmp_path, name):
    d = tmp_path / ("rt-" + name)
    make_fake_bin(d, names=(name,))
    return d / name


def test_runtime_bin_env_used(env, tmp_path):
    rt = _custom_runtime(tmp_path, "myruntime")
    empty = tmp_path / "empty"
    empty.mkdir()
    # compose still discoverable via the runtime ("<rt> compose").
    r = env.run("site", "list", APPCTL_RUNTIME_BIN=str(rt),
                PATH=str(empty) + os.pathsep + SYS_PATH)
    assert r.returncode == 0, r.stderr
    assert any(c.startswith("myruntime ") for c in env.docker_calls())


def test_runtime_bin_precedence(env, tmp_path):
    a = _custom_runtime(tmp_path, "rtprimary")
    b = _custom_runtime(tmp_path, "rtused")
    r = env.run("site", "list", APPCTL_RUNTIME_BIN=str(a),
                APPCTL_RUNTIME_BIN_USED=str(b))
    assert r.returncode == 0, r.stderr
    calls = env.docker_calls()
    assert any(c.startswith("rtprimary ") for c in calls)
    assert not any(c.startswith("rtused ") for c in calls)
    info = env.run("cli", "info", APPCTL_RUNTIME_BIN=str(a),
                   APPCTL_RUNTIME_BIN_USED=str(b))
    assert str(a) in info.stdout
    assert str(b) not in info.stdout


def test_runtime_bin_used_fallback(env, tmp_path):
    b = _custom_runtime(tmp_path, "rtused")
    r = env.run("site", "list", APPCTL_RUNTIME_BIN_USED=str(b))
    assert r.returncode == 0, r.stderr
    assert any(c.startswith("rtused ") for c in env.docker_calls())


# ---------------------------------------------------------------------------
# cli version / info
# ---------------------------------------------------------------------------

def test_cli_version_plain(env):
    r = env.run("cli", "version")
    assert r.returncode == 0
    assert re.fullmatch(r"\d+\.\d+\.\d+\S*\n?", r.stdout), r.stdout
    assert r.stderr == ""


def _flatten(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _flatten(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _flatten(v)
    else:
        yield obj


def test_cli_info_list_vertical(env):
    r = env.run("cli", "info")
    assert r.returncode == 0, r.stderr
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    assert len(lines) >= 6
    assert str(env.root) in r.stdout
    assert current_version() in r.stdout
    assert str(env.cfg) in r.stdout


def test_cli_info_json_semantics(env):
    r = env.run("cli", "info", "--format=json")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert isinstance(data, dict)
    values = [str(v) for v in _flatten(data)]
    assert str(env.root) in values
    assert current_version() in values
    assert str(env.cfg) in values
    assert len(data) >= 6


def test_cli_info_packages_dir_null_when_missing(env, tmp_path):
    missing = tmp_path / "no-such-packages"
    r = env.run("cli", "info", "--format=json",
                APPCTL_PACKAGES_DIR=str(missing))
    data = json.loads(r.stdout)
    vals = list(_flatten(data))
    assert None in vals
    assert str(missing) not in [str(v) for v in vals]


def test_cli_info_packages_dir_present(env, tmp_path):
    pk = tmp_path / "packages"
    pk.mkdir()
    r = env.run("cli", "info", "--format=json", APPCTL_PACKAGES_DIR=str(pk))
    assert str(pk) in [str(v) for v in _flatten(json.loads(r.stdout))]


def test_cli_info_deterministic(env):
    a = env.run("cli", "info", "--format=json")
    b = env.run("cli", "info", "--format=json")
    assert a.stdout == b.stdout


# ---------------------------------------------------------------------------
# cli check-update
# ---------------------------------------------------------------------------

def write_releases(tmp_path, versions, url_for=None):
    rel = []
    for v in versions:
        url = url_for(v) if url_for else "https://example.invalid/%s.tar.gz" % v
        rel.append({"tag_name": "v" + v, "name": v,
                    "assets": [{"name": "appctl.tar.gz",
                                "browser_download_url": url}]})
    p = tmp_path / "releases.json"
    p.write_text(json.dumps(rel))
    return p.as_uri()


@pytest.fixture
def releases(env, tmp_path):
    cur = current_version()
    vs = {k: bump(cur, k) for k in ("patch", "minor", "major")}
    url = write_releases(tmp_path, [older(cur), cur, vs["patch"], vs["minor"],
                                    vs["major"]])
    env.extra["APPCTL_RELEASES_URL"] = url
    return vs


def _cu(env, *args):
    r = env.run("cli", "check-update", "--format=json", *args)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_check_update_all_types(env, releases):
    items = _cu(env)
    got = {(i["version"], i["update_type"]) for i in items}
    assert got == {(v, k) for k, v in releases.items()}
    for i in items:
        assert set(i) == {"version", "update_type", "package_url"}
        assert i["package_url"] == ("https://example.invalid/%s.tar.gz"
                                    % i["version"])


@pytest.mark.parametrize("kind", ["patch", "minor", "major"])
def test_check_update_filter(env, releases, kind):
    items = _cu(env, "--" + kind)
    assert [(i["version"], i["update_type"]) for i in items] == \
        [(releases[kind], kind)]


def test_check_update_last_filter_wins(env, releases):
    items = _cu(env, "--major", "--patch")
    assert [i["update_type"] for i in items] == ["patch"]
    items = _cu(env, "--patch", "--major")
    assert [i["update_type"] for i in items] == ["major"]


def test_check_update_semver_not_lexicographic(env, tmp_path):
    cur = current_version()
    major, minor, patch = (int(x) for x in cur.split("-")[0].split(".")[:3])
    p9 = "%d.%d.%d" % (major, minor, patch + 9)
    p10 = "%d.%d.%d" % (major, minor, patch + 10)
    env.extra["APPCTL_RELEASES_URL"] = write_releases(tmp_path, [p10, p9])
    items = _cu(env, "--patch")
    assert [i["version"] for i in items] == [p10]


def test_check_update_count_and_csv(env, releases):
    r = env.run("cli", "check-update", "--format=count")
    assert r.returncode == 0
    assert r.stdout.strip() == "3"
    r = env.run("cli", "check-update", "--format=csv")
    assert r.returncode == 0
    lines = r.stdout.strip().splitlines()
    assert lines[0] == "version,update_type,package_url"
    assert len(lines) == 4


def test_check_update_field(env, releases):
    r = env.run("cli", "check-update", "--patch", "--field=version")
    assert r.returncode == 0
    assert r.stdout.strip() == releases["patch"]


def test_check_update_yaml(env, releases):
    r = env.run("cli", "check-update", "--format=yaml", "--minor")
    assert r.returncode == 0
    assert releases["minor"] in r.stdout
    assert "update_type" in r.stdout


def test_check_update_up_to_date(env, tmp_path):
    cur = current_version()
    env.extra["APPCTL_RELEASES_URL"] = write_releases(tmp_path,
                                                      [older(cur), cur])
    r = env.run("cli", "check-update")
    assert r.returncode == 0
    assert "Success" in r.stdout
    r = env.run("cli", "check-update", "--format=json")
    assert json.loads(r.stdout) == []


def test_check_update_up_to_date_with_filter(env, tmp_path):
    cur = current_version()
    # Only a major update exists; --patch filter finds nothing.
    env.extra["APPCTL_RELEASES_URL"] = write_releases(tmp_path,
                                                      [bump(cur, "major")])
    r = env.run("cli", "check-update", "--patch")
    assert r.returncode == 0
    assert "Success" in r.stdout
    assert "patch" in r.stdout


# ---------------------------------------------------------------------------
# cli update
# ---------------------------------------------------------------------------

def make_dist(path, version):
    buf = {}
    for p in SRC.glob("*.py"):
        text = p.read_text()
        if p.name == "appctl.py":
            text = re.sub(r'^VERSION = "[^"]*"', 'VERSION = "%s"' % version,
                          text, flags=re.M)
            assert ('VERSION = "%s"' % version) in text
        buf[p.name] = text.encode()
    with tarfile.open(str(path), "w:gz") as tf:
        for name, data in sorted(buf.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            info.mtime = 0
            tf.addfile(info, io.BytesIO(data))
    return path


def test_update_refused_on_macos(env):
    r = env.run("cli", "update", "--stable", "--yes",
                APPCTL_OS_OVERRIDE="Darwin")
    assert r.returncode == 1
    assert r.stderr.strip() == UPDATE_REFUSED


def test_update_stable_success(env, tmp_path):
    d = env.copy_app()
    cur = current_version()
    new = bump(cur, "minor")
    dist = make_dist(tmp_path / "dist.tar.gz", new)
    env.extra["APPCTL_RELEASES_URL"] = write_releases(
        tmp_path, [cur, new], url_for=lambda v: dist.as_uri())
    r = env.run("cli", "update", "--stable", "--yes")
    assert r.returncode == 0, r.stderr
    assert "Success: Updated AppCtl to %s." % new in r.stdout
    v = env.run("cli", "version")
    assert v.stdout.strip() == new
    assert (d / "appctl.py").is_file()


def test_update_invalid_archive_preserves_binary(env, tmp_path):
    d = env.copy_app()
    before = (d / "appctl.py").read_bytes()
    cur = current_version()
    new = bump(cur, "patch")
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(b"this is not an archive")
    env.extra["APPCTL_RELEASES_URL"] = write_releases(
        tmp_path, [new], url_for=lambda v: bad.as_uri())
    r = env.run("cli", "update", "--stable", "--yes")
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert (d / "appctl.py").read_bytes() == before
    assert env.run("cli", "version").stdout.strip() == cur


def test_update_prompt_declined(env, tmp_path):
    d = env.copy_app()
    before = (d / "appctl.py").read_bytes()
    cur = current_version()
    new = bump(cur, "patch")
    dist = make_dist(tmp_path / "dist.tar.gz", new)
    env.extra["APPCTL_RELEASES_URL"] = write_releases(
        tmp_path, [new], url_for=lambda v: dist.as_uri())
    r = env.run("cli", "update", "--stable", input="n\n")
    assert "Success: Updated" not in r.stdout
    assert (d / "appctl.py").read_bytes() == before


# ---------------------------------------------------------------------------
# param-dump / cmd-dump / has-command
# ---------------------------------------------------------------------------

def test_param_dump_json_sorted(env):
    r = env.run("cli", "param-dump")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert isinstance(data, dict)
    for k in ("path", "url", "user", "debug", "quiet", "color"):
        assert k in data
    assert list(data) == sorted(data)
    assert all("current" not in v for v in data.values())


def test_param_dump_with_values(env):
    r = env.run("cli", "param-dump", "--with-values")
    data = json.loads(r.stdout)
    assert list(data) == sorted(data)
    assert all("current" in v for v in data.values())


def test_param_dump_var_export(env):
    j = env.run("cli", "param-dump")
    r = env.run("cli", "param-dump", "--format=var_export")
    assert r.returncode == 0
    assert r.stdout.strip()
    assert r.stdout != j.stdout
    for k in ("color", "debug", "path"):
        assert k in r.stdout
    assert r.stdout.index("color") < r.stdout.index("debug") \
        < r.stdout.index("path")


def _walk(node, prefix=""):
    yield prefix, node
    for sub in node.get("subcommands", []):
        p = (prefix + " " + sub["name"]).strip()
        yield from _walk(sub, p)


def test_cmd_dump(env):
    r = env.run("cli", "cmd-dump")
    assert r.returncode == 0, r.stderr
    tree = json.loads(r.stdout)
    paths = {}
    for path, node in _walk(tree):
        for k in ("name", "description", "longdesc", "subcommands"):
            assert k in node, (path, node)
        names = [s["name"] for s in node["subcommands"]]
        assert names == sorted(names), path
        paths[path] = node
    for p in ("cli version", "cli info", "cli check-update", "cli update",
              "cli param-dump", "cli cmd-dump", "cli has-command",
              "cli self-uninstall", "cli alias", "cli completions",
              "site list", "help"):
        assert p in paths, p
    assert "synopsis" in paths["cli info"]
    assert "format" in paths["cli info"]["synopsis"]


@pytest.mark.parametrize("cmd", ["cli version", "site list", "cli",
                                 "cli has-command"])
def test_has_command_exists(env, cmd):
    r = env.run("cli", "has-command", cmd)
    assert r.returncode == 0
    assert r.stdout == "" and r.stderr == ""


@pytest.mark.parametrize("cmd", ["nope", "cli nope", "site list extra"])
def test_has_command_missing(env, cmd):
    r = env.run("cli", "has-command", cmd)
    assert r.returncode == 1
    assert r.stdout == "" and r.stderr == ""


# ---------------------------------------------------------------------------
# self-uninstall
# ---------------------------------------------------------------------------

def test_self_uninstall_yes(env):
    env.copy_app()
    (env.root / "marker").write_text("x")
    assert env.root.is_dir()
    r = env.run("cli", "self-uninstall", "--yes")
    assert r.returncode == 0, r.stderr
    assert not env.root.exists()
    calls = env.docker_calls()

    def any_rm(*keys):
        return any(any(k in c.split() for k in keys) and
                   any(w in c.split() for w in ("rm", "rmi", "prune",
                                                "remove"))
                   for c in calls)
    assert any_rm("network")
    assert any_rm("volume")
    assert any_rm("image", "rmi")
    assert any(c.split()[1:2] == ["rm"] or "container" in c.split()
               for c in calls if "rm" in c.split() or "prune" in c.split())
    assert any("label" in c for c in calls)


def test_self_uninstall_declined(env):
    env.copy_app()
    r = env.run("cli", "self-uninstall", input="n\n")
    assert env.root.is_dir()
    assert env.db.is_file()


def test_self_uninstall_runtime_down(env):
    env.copy_app()
    r = env.run("cli", "self-uninstall", "--yes", FAKE_INFO_FAIL="1")
    assert r.returncode == 1
    assert "Error" in r.stderr
    assert env.root.is_dir()


# ---------------------------------------------------------------------------
# alias / aliases
# ---------------------------------------------------------------------------

ALIASES = {"@prod": {"ssh": "deploy@prod.example.com"},
           "@dev": {"path": "/srv/dev"}}


def test_alias_yaml_default(env):
    r = env.run("cli", "alias", APPCTL_RUNTIME_ALIAS=json.dumps(ALIASES))
    assert r.returncode == 0, r.stderr
    assert "@prod" in r.stdout and "@dev" in r.stdout
    assert "prod.example.com" in r.stdout
    with pytest.raises(ValueError):
        json.loads(r.stdout)


def test_alias_json(env):
    r = env.run("cli", "alias", "--format=json",
                APPCTL_RUNTIME_ALIAS=json.dumps(ALIASES))
    data = json.loads(r.stdout)
    assert data["@prod"]["ssh"] == "deploy@prod.example.com"
    assert data["@dev"]["path"] == "/srv/dev"


@pytest.mark.parametrize("fmt", [[], ["--format=json"]])
def test_aliases_same_as_alias(env, fmt):
    e = {"APPCTL_RUNTIME_ALIAS": json.dumps(ALIASES)}
    a = env.run("cli", "alias", *fmt, **e)
    b = env.run("cli", "aliases", *fmt, **e)
    assert a.returncode == b.returncode == 0
    assert a.stdout == b.stdout


# ---------------------------------------------------------------------------
# Tab completion
# ---------------------------------------------------------------------------

def complete(env, line, point=None, shell=None, **extra):
    args = ["cli", "completions", "--line=%s" % line,
            "--point=%d" % (len(line) if point is None else point)]
    if shell:
        args.append("--shell=%s" % shell)
    r = env.run(*args, **extra)
    assert r.returncode == 0, r.stderr
    return [l.strip() for l in r.stdout.splitlines() if l.strip()]


def test_complete_root_prefix(env):
    assert complete(env, "appctl cl") == ["cli"]


def test_complete_root_all_sorted_with_aliases(env):
    s = complete(env, "appctl ", APPCTL_RUNTIME_ALIAS=json.dumps(ALIASES))
    for w in ("cli", "help", "site", "@prod", "@dev"):
        assert w in s
    assert s == sorted(s)


def test_complete_subcommands(env):
    s = complete(env, "appctl cli ")
    for w in ("version", "info", "update", "check-update", "has-command"):
        assert w in s
    assert s == sorted(s)
    assert complete(env, "appctl cli ver") == ["version"]


def test_complete_flags(env):
    s = complete(env, "appctl cli info --")
    assert any(x.startswith("--format") for x in s)
    s = complete(env, "appctl cli check-update --ma")
    assert s == ["--major"]


def test_complete_uses_point(env):
    line = "appctl cl version"
    assert complete(env, line, point=len("appctl cl")) == ["cli"]


def test_complete_zsh_descriptions(env):
    s = complete(env, "appctl cli ver", shell="zsh")
    assert len(s) == 1
    name, _, desc = s[0].partition(":")
    assert name == "version"
    assert desc.strip()


def test_complete_bash_default_no_descriptions(env):
    assert complete(env, "appctl cli ver", shell="bash") == \
        complete(env, "appctl cli ver")
    assert complete(env, "appctl cli ver") == ["version"]


def test_complete_no_file_logging(env):
    log = env.root / "logs" / "appctl.log"
    before = log.read_text() if log.exists() else ""
    complete(env, "appctl cli ")
    after = log.read_text() if log.exists() else ""
    assert "completions" not in after[len(before):]
