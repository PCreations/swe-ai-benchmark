"""Acceptance tests: `build` command generating standalone installer packages."""

import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from conftest import RIG, ROOT, write

MOD = 'version: "1"\nschema: "module"\n'
MAN = 'version: "1"\nschema: "manifest"\n'
PREFS = 'version: "1"\nschema: "preferences"\n'
ENVS = 'version: "1"\nschema: "environments"\n'
DOCK = 'version: "1"\nschema: "dock"\n'

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def run_rig(home, cwd, *args):
    env = dict(os.environ)
    env["HOME"] = str(home)
    proc = subprocess.run(
        [sys.executable, str(RIG), *[str(a) for a in args]],
        capture_output=True, text=True, timeout=30, env=env,
        cwd=str(cwd), stdin=subprocess.DEVNULL,
    )
    return proc


def build_ok(home, cwd, *args):
    p = run_rig(home, cwd, "build", *args)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def build_err(home, cwd, *args):
    p = run_rig(home, cwd, "build", *args)
    assert p.returncode == 1, (p.stdout, p.stderr)
    return json.loads(p.stderr)


def abspath(cwd, p):
    p = Path(p)
    return (p if p.is_absolute() else Path(cwd) / p).resolve()


def installer_of(pkg):
    pkg = Path(pkg)
    exes = [c for c in pkg.iterdir()
            if c.is_file() and os.access(c, os.X_OK)]
    assert len(exes) == 1, sorted(c.name for c in pkg.iterdir())
    return exes[0]


def package_files(pkg):
    """Set of relative paths of non-installer files in the package."""
    pkg = Path(pkg)
    inst = installer_of(pkg)
    out = set()
    for dirpath, _dirs, files in os.walk(pkg):
        for f in files:
            full = Path(dirpath) / f
            if full == inst:
                continue
            out.add(full.relative_to(pkg).as_posix())
    return out


def dry_run(pkg, home, cwd=None, via_abs=True):
    inst = installer_of(pkg)
    env = dict(os.environ)
    env["HOME"] = str(home)
    argv = [str(inst) if via_abs else "./" + inst.name, "--dry-run"]
    proc = subprocess.run(
        argv, capture_output=True, text=True, timeout=30, env=env,
        cwd=str(cwd or pkg), stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stderr
    return [line for line in proc.stdout.splitlines() if line.strip()]


def run_installer(pkg, home, cwd):
    inst = installer_of(pkg)
    env = dict(os.environ)
    env["HOME"] = str(home)
    proc = subprocess.run(
        [str(inst)], capture_output=True, text=True, timeout=30, env=env,
        cwd=str(cwd), stdin=subprocess.DEVNULL,
    )
    return proc


def plan_names(home, tree, *args):
    p = run_rig(home, ROOT, "plan", tree, *args)
    assert p.returncode == 0, p.stderr
    return [m["name"] for m in json.loads(p.stdout)["modules"]]


def snapshot(d):
    d = Path(d)
    out = {}
    for dirpath, _dirs, files in os.walk(d):
        for f in files:
            full = Path(dirpath) / f
            out[full.relative_to(d).as_posix()] = full.read_bytes()
    return out


def extract(archive, dest):
    archive = str(archive)
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as t:
            t.extractall(dest)
    elif zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest)
    else:
        raise AssertionError(f"unrecognized archive format: {archive}")


def spec_tree(tree):
    write(tree, "core/module.yaml", MOD + """os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
""")
    write(tree, "core/preferences.yaml", PREFS + """preferences:
  - name: "Disable dock auto-rearranging"
    domain: com.apple.dock
    key: mru-spaces
    value: false
    value_type: bool
    check_command: "defaults read com.apple.dock mru-spaces"
    expected_state: "0"
    apply_command: "defaults write com.apple.dock mru-spaces -bool false"
""")
    write(tree, "dev/module.yaml", MOD + """depends_on:
  - core
actions:
  - type: link
    source: editorconfig
    destination: ~/.editorconfig
""")
    write(tree, "dev/editorconfig", "root = true\n")
    write(tree, "dev/environments.yaml", ENVS + """environments:
  - language: python
    versions:
      - "3.11.2"
    manager:
      name: pyenv
      plugins:
        - name: pyenv-virtualenv
          virtual_environments:
            - version: "3.11.2"
              name: default-3.11
""")
    write(tree, "manifest.yaml", MAN + """profiles:
  work:
    modules: [core, dev]
""")


# --------------------------------------------------------------------------
# spec example
# --------------------------------------------------------------------------

def test_spec_example_build_release(home, tree, tmp_path):
    spec_tree(tree)
    out = tmp_path / "build"
    res = build_ok(home, tmp_path, tree, "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", out, "--release")
    pkgs = res["packages"]
    assert len(pkgs) == 1
    p = pkgs[0]
    assert p["profile"] == "work"
    assert p["os"] == "macos"
    assert p["modules"] == ["core", "dev"]
    assert set(p) == {"profile", "os", "directory", "modules", "archive"}
    pkg = abspath(tmp_path, p["directory"])
    assert pkg.is_dir()
    assert out.resolve() in pkg.parents
    archive = abspath(tmp_path, p["archive"])
    assert archive.is_file()
    assert out.resolve() in archive.parents

    installer_of(pkg)
    assert package_files(pkg) == {"dev/editorconfig"}
    assert not (pkg / "core").exists()
    assert (pkg / "dev" / "editorconfig").read_text() == "root = true\n"

    assert dry_run(pkg, home) == [
        "[rig] install_package brew coreutils",
        "[rig] set_preference Disable dock auto-rearranging",
        f"[rig] link dev/editorconfig {home}/.editorconfig",
        "[rig] install_runtime pyenv python 3.11.2",
        "[rig] install_plugin pyenv pyenv-virtualenv",
        "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
    ]
    # dry-run must not touch the filesystem
    assert not (home / ".editorconfig").exists()
    assert not os.path.lexists(home / ".editorconfig")


def test_release_archive_reproduces_package(home, tree, tmp_path):
    spec_tree(tree)
    out = tmp_path / "build"
    res = build_ok(home, tmp_path, tree, "--os", "macos", "--profile", "work",
                   "--output", out, "--release")
    p = res["packages"][0]
    pkg = abspath(tmp_path, p["directory"])
    archive = abspath(tmp_path, p["archive"])
    ex = tmp_path / "extracted"
    ex.mkdir()
    extract(archive, ex)
    want = snapshot(pkg)
    got = snapshot(ex)
    if got != want:
        # archive may wrap contents in a top-level directory
        entries = list(ex.iterdir())
        assert len(entries) == 1 and entries[0].is_dir(), sorted(got)
        got = snapshot(entries[0])
        ex = entries[0]
    assert got == want
    # extracted installer is still executable and works
    assert dry_run(ex, home)[2] == f"[rig] link dev/editorconfig {home}/.editorconfig"


def test_no_release_no_archive_field(home, tree, tmp_path):
    spec_tree(tree)
    out = tmp_path / "build"
    res = build_ok(home, tmp_path, tree, "--os", "macos", "--profile", "work",
                   "--output", out)
    p = res["packages"][0]
    assert "archive" not in p
    assert set(p) == {"profile", "os", "directory", "modules"}
    pkg = abspath(tmp_path, p["directory"])
    # only the package directory is produced under output
    assert [c.resolve() for c in out.iterdir()] == [pkg]


# --------------------------------------------------------------------------
# profile selection
# --------------------------------------------------------------------------

def leaf_tree(tree):
    for n in ("core", "dev-tools", "work-apps", "media", "gaming"):
        write(tree, f"{n}/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + """profiles:
  minimal:
    modules: [core]
  work:
    extends: minimal
    modules: [dev-tools, work-apps]
  personal:
    extends: minimal
    modules: [media, dev-tools]
  gamer:
    extends: personal
    modules: [gaming]
""")


def test_all_leaf_profiles_sorted(home, tree, tmp_path):
    leaf_tree(tree)
    out = tmp_path / "out"
    res = build_ok(home, tmp_path, tree, "--os", "macos", "--output", out)
    pkgs = res["packages"]
    assert [p["profile"] for p in pkgs] == ["gamer", "work"]
    for p in pkgs:
        assert p["os"] == "macos"
        assert p["modules"] == plan_names(home, tree, "--os", "macos",
                                          "--profile", p["profile"])
        pkg = abspath(tmp_path, p["directory"])
        assert pkg.is_dir()
        assert out.resolve() in pkg.parents
        installer_of(pkg)
        assert package_files(pkg) == set()
        assert dry_run(pkg, home) == []
    assert pkgs[0]["directory"] != pkgs[1]["directory"]


def test_modules_in_plan_order_not_alphabetical(home, tree, tmp_path):
    write(tree, "zsh/module.yaml", MOD)
    write(tree, "apps/module.yaml", MOD + "depends_on:\n  - zsh\n")
    write(tree, "base/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + "profiles:\n  p:\n    modules: [zsh, base, apps]\n")
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--profile", "p",
                   "--output", tmp_path / "o")
    mods = res["packages"][0]["modules"]
    assert mods == plan_names(home, tree, "--os", "linux", "--profile", "p")
    assert mods.index("zsh") < mods.index("apps")


def test_no_manifest_default_profile(home, tree, tmp_path):
    write(tree, "b/module.yaml", MOD + "actions:\n  - type: copy\n    source: f\n"
          "    destination: ~/f\n")
    write(tree, "b/f", "F")
    write(tree, "a/module.yaml", MOD)
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    assert len(res["packages"]) == 1
    p = res["packages"][0]
    assert p["profile"] == "default"
    assert p["os"] == "linux"
    assert p["modules"] == ["a", "b"]
    pkg = abspath(tmp_path, p["directory"])
    assert package_files(pkg) == {"b/f"}
    assert dry_run(pkg, home) == [f"[rig] copy b/f {home}/f"]


def test_explicit_profile_builds_only_that(home, tree, tmp_path):
    leaf_tree(tree)
    res = build_ok(home, tmp_path, tree, "--os", "macos", "--profile", "minimal",
                   "--output", tmp_path / "o")
    assert [p["profile"] for p in res["packages"]] == ["minimal"]
    assert res["packages"][0]["modules"] == ["core"]


def test_default_output_location_reported(home, tree, tmp_path):
    spec_tree(tree)
    work = tmp_path / "cwd"
    work.mkdir()
    res = build_ok(home, work, tree, "--os", "macos", "--profile", "work")
    p = res["packages"][0]
    pkg = abspath(work, p["directory"])
    assert pkg.is_dir()
    assert package_files(pkg) == {"dev/editorconfig"}


# --------------------------------------------------------------------------
# package contents
# --------------------------------------------------------------------------

def test_only_referenced_files_copied(home, tree, tmp_path):
    write(tree, "m/module.yaml", MOD + """actions:
  - type: link
    source: a
    destination: ~/a
  - type: run
    source: scripts/setup.sh
  - type: copy
    source: settings.json
    destination: ~/settings.json
""")
    write(tree, "m/a", "A")
    write(tree, "m/unused", "U")
    write(tree, "m/scripts/setup.sh", "true\n")
    write(tree, "m/scripts/other.sh", "true\n")
    write(tree, "m/settings.json", '{"theme": "dark"}\n')
    write(tree, "m/preferences.yaml", PREFS + "preferences: []\n")
    write(tree, "apps/vim/module.yaml", MOD + """actions:
  - type: copy
    source: vimrc
    destination: ~/.vimrc
""")
    write(tree, "apps/vim/vimrc", "set nu\n")
    write(tree, "empty/module.yaml", MOD + "os:\n  name: linux\n  package_manager: apt\n"
          "  packages: [git]\n")
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    p = res["packages"][0]
    pkg = abspath(tmp_path, p["directory"])
    assert package_files(pkg) == {"m/a", "m/scripts/setup.sh", "m/settings.json",
                                  "apps/vim/vimrc"}
    assert not (pkg / "empty").exists()
    assert (pkg / "m" / "settings.json").read_text() == '{"theme": "dark"}\n'
    assert (pkg / "apps" / "vim" / "vimrc").read_text() == "set nu\n"
    lines = dry_run(pkg, home)
    names = p["modules"]
    expected = {
        "apps/vim": [f"[rig] copy apps/vim/vimrc {home}/.vimrc"],
        "empty": ["[rig] install_package apt git"],
        "m": [f"[rig] link m/a {home}/a", "[rig] run m/scripts/setup.sh",
              f"[rig] copy m/settings.json {home}/settings.json"],
    }
    assert sorted(names) == ["apps/vim", "empty", "m"]
    assert lines == [l for n in names for l in expected[n]]


def test_wildcard_source_excludes_config_files(home, tree, tmp_path):
    write(tree, "sh/module.yaml", MOD + """actions:
  - type: link
    source: "*"
    destination: ~/sh/
""")
    write(tree, "sh/zshrc", "z")
    write(tree, "sh/bashrc", "b")
    write(tree, "sh/environments.yaml", ENVS + """environments:
  - language: ruby
    versions: ["3.2.0"]
    manager:
      name: rbenv
""")
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    pkg = abspath(tmp_path, res["packages"][0]["directory"])
    assert package_files(pkg) == {"sh/bashrc", "sh/zshrc"}
    assert dry_run(pkg, home) == [
        f"[rig] link sh/bashrc {home}/sh/bashrc",
        f"[rig] link sh/zshrc {home}/sh/zshrc",
        "[rig] install_runtime rbenv ruby 3.2.0",
    ]


def test_os_filter_excludes_modules_and_files(home, tree, tmp_path):
    write(tree, "mac/module.yaml", MOD + """os:
  name: macos
  package_manager: brew
  applications: [slack]
actions:
  - type: copy
    source: macfile
    destination: ~/macfile
""")
    write(tree, "mac/macfile", "m")
    write(tree, "lin/module.yaml", MOD + """os:
  name: linux
  package_manager: apt
actions:
  - type: copy
    source: linfile
    destination: ~/linfile
""")
    write(tree, "lin/linfile", "l")
    write(tree, "dock/dock.yaml", DOCK + "os: macos\nitems:\n  - Safari\n  - Mail\n  - Notes\n")
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    p = res["packages"][0]
    assert p["modules"] == ["lin"]
    pkg = abspath(tmp_path, p["directory"])
    assert package_files(pkg) == {"lin/linfile"}

    res = build_ok(home, tmp_path, tree, "--os", "macos", "--output", tmp_path / "m")
    p = res["packages"][0]
    assert p["os"] == "macos"
    assert p["modules"] == ["dock", "mac"]
    pkg = abspath(tmp_path, p["directory"])
    assert package_files(pkg) == {"mac/macfile"}
    assert dry_run(pkg, home) == [
        "[rig] configure_dock 3 items",
        "[rig] install_application brew slack",
        f"[rig] copy mac/macfile {home}/macfile",
    ]


def test_os_version_filters_preferences(home, tree, tmp_path):
    write(tree, "p/preferences.yaml", PREFS + """preferences:
  - name: Old one
    domain: d
    key: k1
    value: 1
    value_type: int
    max_version: mojave
    apply_command: "true"
  - name: New one
    domain: d
    key: k2
    value: 1
    value_type: int
    min_version: big_sur
    apply_command: "true"
  - name: Disabled
    domain: d
    key: k3
    value: 1
    value_type: int
    enabled: false
    apply_command: "true"
""")
    res = build_ok(home, tmp_path, tree, "--os", "macos", "--os-version", "sonoma",
                   "--output", tmp_path / "o")
    pkg = abspath(tmp_path, res["packages"][0]["directory"])
    assert dry_run(pkg, home) == ["[rig] set_preference New one"]


# --------------------------------------------------------------------------
# installer execution
# --------------------------------------------------------------------------

def exec_tree(tree):
    write(tree, "m/module.yaml", MOD + """actions:
  - type: link
    source: linked.txt
    destination: ~/deep/dir/linked.txt
  - type: copy
    source: conf/copied.txt
    destination: ~/other/place/copied.txt
  - type: run
    source: setup.sh
""")
    write(tree, "m/linked.txt", "LINKED\n")
    write(tree, "m/conf/copied.txt", "COPIED\n")
    write(tree, "m/setup.sh", 'echo ran > "$HOME/ran.txt"\n')


def check_exec_effects(pkg, home):
    link = home / "deep" / "dir" / "linked.txt"
    assert link.is_symlink()
    assert link.resolve() == (pkg / "m" / "linked.txt").resolve()
    assert link.read_text() == "LINKED\n"
    copied = home / "other" / "place" / "copied.txt"
    assert copied.is_file() and not copied.is_symlink()
    assert copied.read_text() == "COPIED\n"
    assert (home / "ran.txt").read_text().strip() == "ran"


def test_installer_executes_from_other_cwd(home, tree, tmp_path):
    exec_tree(tree)
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    pkg = abspath(tmp_path, res["packages"][0]["directory"])
    # build itself must not run anything
    assert not (home / "ran.txt").exists()
    assert not os.path.lexists(home / "deep")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    proc = run_installer(pkg, home, elsewhere)
    assert proc.returncode == 0, proc.stderr
    check_exec_effects(pkg, home)
    assert not (elsewhere / "ran.txt").exists()


def test_installer_executes_from_package_dir(home, tree, tmp_path):
    exec_tree(tree)
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    pkg = abspath(tmp_path, res["packages"][0]["directory"])
    inst = installer_of(pkg)
    env = dict(os.environ)
    env["HOME"] = str(home)
    proc = subprocess.run(["./" + inst.name], capture_output=True, text=True, timeout=30,
                          env=env, cwd=str(pkg), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr
    check_exec_effects(pkg, home)


def test_dry_run_from_other_cwd_and_relative(home, tree, tmp_path):
    exec_tree(tree)
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    pkg = abspath(tmp_path, res["packages"][0]["directory"])
    expected = [
        f"[rig] link m/linked.txt {home}/deep/dir/linked.txt",
        f"[rig] copy m/conf/copied.txt {home}/other/place/copied.txt",
        "[rig] run m/setup.sh",
    ]
    assert dry_run(pkg, home, cwd=tmp_path) == expected
    assert dry_run(pkg, home, via_abs=False) == expected
    assert not (home / "ran.txt").exists()
    assert not os.path.lexists(home / "deep")
    assert not os.path.lexists(home / "other")


def test_installer_set_preference_check_skips_or_applies(home, tree, tmp_path):
    marker_a = home / "applied_a"
    marker_b = home / "applied_b"
    write(tree, "p/preferences.yaml", PREFS + f"""preferences:
  - name: Already set
    domain: d
    key: a
    value: 1
    value_type: int
    check_command: "echo 1"
    expected_state: "1"
    apply_command: "touch {marker_a}"
  - name: Needs set
    domain: d
    key: b
    value: 1
    value_type: int
    check_command: "echo 0"
    expected_state: "1"
    apply_command: "touch {marker_b}"
""")
    res = build_ok(home, tmp_path, tree, "--os", "macos", "--output", tmp_path / "o")
    pkg = abspath(tmp_path, res["packages"][0]["directory"])
    assert not marker_b.exists()
    proc = run_installer(pkg, home, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert not marker_a.exists()
    assert marker_b.exists()


def test_build_does_not_check_external_tools(home, tree, tmp_path):
    write(tree, "m/module.yaml", MOD + """os:
  name: linux
  package_manager: yum
  packages: [definitely-not-a-real-package-xyz]
""")
    write(tree, "m/environments.yaml", ENVS + """environments:
  - language: nodelang
    versions: ["1.0"]
    manager:
      name: nonexistent-manager-xyz
      plugins:
        - name: nonexistent-plugin-xyz
          virtual_environments:
            - version: "1.0"
              name: env1
""")
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    pkg = abspath(tmp_path, res["packages"][0]["directory"])
    assert dry_run(pkg, home) == [
        "[rig] install_package yum definitely-not-a-real-package-xyz",
        "[rig] install_runtime nonexistent-manager-xyz nodelang 1.0",
        "[rig] install_plugin nonexistent-manager-xyz nonexistent-plugin-xyz",
        "[rig] create_virtual_env nonexistent-manager-xyz nonexistent-plugin-xyz env1",
    ]


# --------------------------------------------------------------------------
# overwrite behaviour
# --------------------------------------------------------------------------

def test_rebuild_overwrites_and_keeps_other_profiles(home, tree, tmp_path):
    for n in ("a", "b"):
        write(tree, f"{n}/module.yaml", MOD + f"""actions:
  - type: copy
    source: f
    destination: ~/{n}
""")
        write(tree, f"{n}/f", f"{n}-v1\n")
    write(tree, "manifest.yaml", MAN + "profiles:\n  pa:\n    modules: [a]\n"
          "  pb:\n    modules: [b]\n")
    out = tmp_path / "o"
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--output", out, "--release")
    assert [p["profile"] for p in res["packages"]] == ["pa", "pb"]
    pa = abspath(tmp_path, res["packages"][0]["directory"])
    pb = abspath(tmp_path, res["packages"][1]["directory"])
    pb_archive = abspath(tmp_path, res["packages"][1]["archive"])
    pb_snapshot = snapshot(pb)
    pb_archive_bytes = pb_archive.read_bytes()

    write(tree, "a/f", "a-v2\n")
    res2 = build_ok(home, tmp_path, tree, "--os", "linux", "--profile", "pa",
                    "--output", out, "--release")
    assert [p["profile"] for p in res2["packages"]] == ["pa"]
    pa2 = abspath(tmp_path, res2["packages"][0]["directory"])
    assert (pa2 / "a" / "f").read_text() == "a-v2\n"
    archive2 = abspath(tmp_path, res2["packages"][0]["archive"])
    ex = tmp_path / "ex"
    ex.mkdir()
    extract(archive2, ex)
    found = [Path(dp) / f for dp, _d, fs in os.walk(ex) for f in fs if f == "f"]
    assert [p.read_text() for p in found] == ["a-v2\n"]
    # other profile untouched
    assert snapshot(pb) == pb_snapshot
    assert pb_archive.read_bytes() == pb_archive_bytes


def test_rebuild_other_os_left_untouched(home, tree, tmp_path):
    write(tree, "m/module.yaml", MOD + "actions:\n  - type: copy\n    source: f\n"
          "    destination: ~/f\n")
    write(tree, "m/f", "x\n")
    out = tmp_path / "o"
    r1 = build_ok(home, tmp_path, tree, "--os", "linux", "--output", out)
    lin = abspath(tmp_path, r1["packages"][0]["directory"])
    snap = snapshot(lin)
    r2 = build_ok(home, tmp_path, tree, "--os", "macos", "--output", out)
    mac = abspath(tmp_path, r2["packages"][0]["directory"])
    assert mac != lin
    assert snapshot(lin) == snap
    assert mac.is_dir()


# --------------------------------------------------------------------------
# errors
# --------------------------------------------------------------------------

def test_missing_os_flag(home, tree, tmp_path):
    spec_tree(tree)
    out = tmp_path / "o"
    err = build_err(home, tmp_path, tree, "--profile", "work", "--output", out)
    assert err == {"error": "missing_flag", "details": "--os is required for build"}
    assert not out.exists()


def test_unknown_profile(home, tree, tmp_path):
    spec_tree(tree)
    out = tmp_path / "o"
    err = build_err(home, tmp_path, tree, "--os", "macos", "--profile", "nope",
                    "--output", out)
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'nope'"
    assert not out.exists() or not any(out.iterdir())


def test_no_manifest_with_profile(home, tree, tmp_path):
    write(tree, "a/module.yaml", MOD)
    out = tmp_path / "o"
    err = build_err(home, tmp_path, tree, "--os", "macos", "--profile", "work",
                    "--output", out)
    assert err["error"] == "no_manifest"
    assert not out.exists() or not any(out.iterdir())


def test_invalid_leaf_profile_alphabetically_first(home, tree, tmp_path):
    write(tree, "core/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + """profiles:
  base:
    modules: [core]
  zeta:
    extends: base
    modules: [missing-z]
  beta:
    extends: base
    modules: [missing-b]
  alpha:
    extends: base
    modules: [core]
""")
    out = tmp_path / "o"
    err = build_err(home, tmp_path, tree, "--os", "linux", "--output", out)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "beta"
    assert err["missing_modules"] == ["missing-b"]
    assert not out.exists() or not any(out.iterdir())


def test_circular_inheritance(home, tree, tmp_path):
    write(tree, "core/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + """profiles:
  a:
    extends: b
    modules: [core]
  b:
    extends: a
    modules: [core]
""")
    out = tmp_path / "o"
    err = build_err(home, tmp_path, tree, "--os", "linux", "--profile", "a",
                    "--output", out)
    assert err["error"] == "circular_inheritance"
    assert not out.exists() or not any(out.iterdir())


def test_profile_error_does_not_overwrite_existing(home, tree, tmp_path):
    spec_tree(tree)
    out = tmp_path / "o"
    r = build_ok(home, tmp_path, tree, "--os", "macos", "--profile", "work",
                 "--output", out, "--release")
    pkg = abspath(tmp_path, r["packages"][0]["directory"])
    before = snapshot(out)
    write(tree, "manifest.yaml", MAN + "profiles:\n  work:\n    modules: [core, dev, gone]\n")
    err = build_err(home, tmp_path, tree, "--os", "macos", "--profile", "work",
                    "--output", out, "--release")
    assert err["error"] == "invalid_profile"
    assert snapshot(out) == before
    assert pkg.is_dir()


def test_validation_failed(home, tree, tmp_path):
    write(tree, "m/module.yaml", 'version: "2"\nschema: "module"\n')
    err = build_err(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    assert err["error"] == "validation_failed"


def test_file_not_found(home, tree, tmp_path):
    write(tree, "m/module.yaml", MOD + "actions:\n  - type: run\n    source: missing.sh\n")
    err = build_err(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    assert err["error"] == "file_not_found"


def test_conflict(home, tree, tmp_path):
    for n in ("a", "b"):
        write(tree, f"{n}/module.yaml", MOD + "actions:\n  - type: link\n    source: f\n"
              "    destination: ~/same\n")
        write(tree, f"{n}/f", n)
    err = build_err(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    assert err["error"] == "conflict"
    assert err["conflicts"][0]["destination"] == f"{home}/same"


def test_missing_dependency(home, tree, tmp_path):
    write(tree, "a/module.yaml", MOD + "depends_on:\n  - ghost\n")
    err = build_err(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    assert err["error"] == "missing_dependency"


def test_circular_dependency(home, tree, tmp_path):
    write(tree, "a/module.yaml", MOD + "depends_on:\n  - b\n")
    write(tree, "b/module.yaml", MOD + "depends_on:\n  - a\n")
    err = build_err(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    assert err["error"] == "circular_dependency"


def test_file_not_found_before_conflict(home, tree, tmp_path):
    for n in ("a", "b"):
        write(tree, f"{n}/module.yaml", MOD + "actions:\n  - type: link\n    source: f\n"
              "    destination: ~/same\n")
        write(tree, f"{n}/f", n)
    write(tree, "c/module.yaml", MOD + "actions:\n  - type: run\n    source: nope.sh\n")
    err = build_err(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    assert err["error"] == "file_not_found"
