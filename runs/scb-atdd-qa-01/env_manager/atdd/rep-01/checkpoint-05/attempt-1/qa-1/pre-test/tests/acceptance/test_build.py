"""Acceptance tests for the `build` command: standalone installer packages."""

import json
import os
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RIG = ROOT / "rig.py"


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

class Res:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def out_json(self):
        return json.loads(self.stdout)

    def err_json(self):
        return json.loads(self.stderr)


@pytest.fixture
def work(tmp_path):
    w = tmp_path / "work"
    w.mkdir()
    return w


@pytest.fixture
def build(home, work):
    """Run `python rig.py build ...` with HOME=home and cwd=work."""
    def run(*args, cwd=None):
        env = dict(os.environ)
        env["HOME"] = str(home)
        proc = subprocess.run(
            [sys.executable, str(RIG), "build", *[str(a) for a in args]],
            capture_output=True, text=True, timeout=30, env=env,
            cwd=str(cwd or work))
        return Res(proc)
    return run


def pkg_dir(entry, work):
    d = Path(entry["directory"])
    if not d.is_absolute():
        d = work / d
    return d


def archive_path(entry, work):
    a = Path(entry["archive"])
    if not a.is_absolute():
        a = work / a
    return a


def installer(pkg):
    exes = [p for p in pkg.iterdir()
            if p.is_file() and os.access(str(p), os.X_OK)]
    assert len(exes) == 1, list(pkg.iterdir())
    return exes[0]


def run_installer(path, home, *args, cwd=None):
    env = dict(os.environ)
    env["HOME"] = str(home)
    proc = subprocess.run([str(path), *args], capture_output=True, text=True,
                          timeout=30, env=env, cwd=str(cwd or path.parent),
                          stdin=subprocess.DEVNULL)
    return Res(proc)


def dry_lines(path, home, cwd=None):
    r = run_installer(path, home, "--dry-run", cwd=cwd)
    assert r.code == 0, (r.stdout, r.stderr)
    return [l for l in r.stdout.splitlines() if l.strip()]


def rel_files(d):
    """Set of relative file paths (excluding the installer) of a package."""
    out = {}
    for p in sorted(d.rglob("*")):
        if p.is_file():
            out[p.relative_to(d).as_posix()] = p.read_bytes()
    return out


def non_installer_files(pkg):
    inst = installer(pkg).name
    return sorted(k for k in rel_files(pkg) if k != inst)


def real(p):
    return os.path.realpath(str(p))


def mod(**extra):
    cfg = {"version": "1", "schema": "module"}
    cfg.update(extra)
    return cfg


def manifest(profiles):
    return {"version": "1", "schema": "manifest", "profiles": profiles}


# --------------------------------------------------------------------------
# Spec example
# --------------------------------------------------------------------------

CORE_MODULE = """\
version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
"""

CORE_PREFS = """\
version: "1"
schema: "preferences"

preferences:
  - name: "Disable dock auto-rearranging"
    domain: com.apple.dock
    key: mru-spaces
    value: false
    value_type: bool
    apply_command: "defaults write com.apple.dock mru-spaces -bool false"
    min_version: mojave
  - name: "Too new"
    domain: com.apple.dock
    key: other
    value: true
    value_type: bool
    apply_command: "defaults write com.apple.dock other -bool true"
    min_version: sonoma
"""

DEV_MODULE = """\
version: "1"
schema: "module"
depends_on:
  - core

actions:
  - type: link
    source: editorconfig
    destination: ~/.editorconfig
"""

DEV_ENVS = """\
version: "1"
schema: "environments"

environments:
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
"""

WORK_MANIFEST = """\
version: "1"
schema: "manifest"
profiles:
  work:
    modules:
      - core
      - dev
"""


def spec_tree(tree):
    tree.write("manifest.yaml", WORK_MANIFEST)
    tree.write("core/module.yaml", CORE_MODULE)
    tree.write("core/preferences.yaml", CORE_PREFS)
    tree.write("dev/module.yaml", DEV_MODULE)
    tree.write("dev/environments.yaml", DEV_ENVS)
    tree.write("dev/editorconfig", "root = true\n")


def spec_dry_lines(home):
    return [
        "[rig] install_package brew coreutils",
        "[rig] set_preference Disable dock auto-rearranging",
        "[rig] link dev/editorconfig %s" % (home / ".editorconfig"),
        "[rig] install_runtime pyenv python 3.11.2",
        "[rig] install_plugin pyenv pyenv-virtualenv",
        "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
    ]


def test_spec_example_stdout_and_layout(build, tree, work, home):
    spec_tree(tree)
    r = build(tree.path, "--os", "macos", "--os-version", "catalina",
              "--profile", "work", "--output", work / "build", "--release")
    assert r.code == 0, r.stderr
    out = r.out_json()
    assert list(out) == ["packages"]
    assert len(out["packages"]) == 1
    e = out["packages"][0]
    assert set(e) == {"profile", "os", "directory", "modules", "archive"}
    assert e["profile"] == "work"
    assert e["os"] == "macos"
    assert e["modules"] == ["core", "dev"]
    pkg = pkg_dir(e, work)
    assert pkg.is_dir()
    assert real(pkg).startswith(real(work / "build") + os.sep)
    arc = archive_path(e, work)
    assert arc.is_file()
    assert real(arc).startswith(real(work / "build") + os.sep)
    installer(pkg)
    assert non_installer_files(pkg) == ["dev/editorconfig"]
    assert (pkg / "dev" / "editorconfig").read_text() == "root = true\n"
    assert not (pkg / "core").exists()


def test_spec_example_dry_run(build, tree, work, home):
    spec_tree(tree)
    r = build(tree.path, "--os", "macos", "--os-version", "catalina",
              "--profile", "work", "--output", work / "build")
    assert r.code == 0, r.stderr
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    assert dry_lines(installer(pkg), home) == spec_dry_lines(home)
    # Nothing executed
    assert not os.path.lexists(str(home / ".editorconfig"))


def test_dry_run_via_absolute_path_from_other_cwd(build, tree, work, home, tmp_path):
    spec_tree(tree)
    r = build(tree.path, "--os", "macos", "--os-version", "catalina",
              "--profile", "work", "--output", work / "build")
    assert r.code == 0, r.stderr
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    other = tmp_path / "elsewhere"
    other.mkdir()
    inst = Path(os.path.abspath(str(installer(pkg))))
    assert dry_lines(inst, home, cwd=other) == spec_dry_lines(home)


def test_dry_run_from_package_dir_relative_invocation(build, tree, work, home):
    spec_tree(tree)
    r = build(tree.path, "--os", "macos", "--os-version", "catalina",
              "--profile", "work", "--output", work / "build")
    assert r.code == 0, r.stderr
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    inst = installer(pkg)
    env = dict(os.environ)
    env["HOME"] = str(home)
    proc = subprocess.run(["./" + inst.name, "--dry-run"], capture_output=True,
                          text=True, timeout=30, env=env, cwd=str(pkg),
                          stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr
    assert [l for l in proc.stdout.splitlines() if l.strip()] == spec_dry_lines(home)


def _extracted_matches(archive, pkg, dest):
    dest.mkdir()
    if tarfile.is_tarfile(str(archive)):
        with tarfile.open(str(archive)) as tf:
            tf.extractall(str(dest))
    elif zipfile.is_zipfile(str(archive)):
        with zipfile.ZipFile(str(archive)) as zf:
            zf.extractall(str(dest))
    else:
        pytest.fail("archive is neither tar nor zip: %s" % archive)
    want = rel_files(pkg)
    candidates = [dest] + [p for p in dest.rglob("*") if p.is_dir()]
    return any(rel_files(c) == want for c in candidates)


def test_release_archive_reproduces_package(build, tree, work, home, tmp_path):
    spec_tree(tree)
    r = build(tree.path, "--os", "macos", "--profile", "work",
              "--output", work / "build", "--release")
    assert r.code == 0, r.stderr
    e = r.out_json()["packages"][0]
    assert _extracted_matches(archive_path(e, work), pkg_dir(e, work),
                              tmp_path / "extract")


def test_no_archive_field_without_release(build, tree, work):
    spec_tree(tree)
    r = build(tree.path, "--os", "macos", "--profile", "work",
              "--output", work / "build")
    assert r.code == 0, r.stderr
    e = r.out_json()["packages"][0]
    assert "archive" not in e
    assert set(e) == {"profile", "os", "directory", "modules"}


# --------------------------------------------------------------------------
# Flags / profile selection
# --------------------------------------------------------------------------

def test_missing_os_flag(build, tree, work):
    spec_tree(tree)
    r = build(tree.path, "--profile", "work", "--output", work / "build")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_flag",
                            "details": "--os is required for build"}
    assert not (work / "build").exists() or not any((work / "build").iterdir())


def test_no_manifest_default_profile(build, tree, work, home):
    tree.module("shell", mod(actions=[
        {"type": "copy", "source": "zshrc", "destination": "~/.zshrc"}]))
    tree.write("shell/zshrc", "export A=1\n")
    tree.module("alpha", mod())
    r = build(tree.path, "--os", "linux", "--output", work / "out")
    assert r.code == 0, r.stderr
    pkgs = r.out_json()["packages"]
    assert len(pkgs) == 1
    e = pkgs[0]
    assert e["profile"] == "default"
    assert e["os"] == "linux"
    assert e["modules"] == ["alpha", "shell"]
    pkg = pkg_dir(e, work)
    assert non_installer_files(pkg) == ["shell/zshrc"]
    assert dry_lines(installer(pkg), home) == [
        "[rig] copy shell/zshrc %s" % (home / ".zshrc")]


SPEC_MANIFEST = """\
version: "1"
schema: "manifest"

profiles:
  minimal:
    modules:
      - core
  work:
    extends: minimal
    modules:
      - dev-tools
      - work-apps
  personal:
    extends: minimal
    modules:
      - media
      - dev-tools
  full:
    extends: work
    modules:
      - media
"""


def leaf_tree(tree):
    tree.write("manifest.yaml", SPEC_MANIFEST)
    for m in ["core", "dev-tools", "work-apps", "media"]:
        tree.module(m, mod())


def test_all_leaf_profiles_built_sorted(build, tree, work):
    leaf_tree(tree)
    r = build(tree.path, "--os", "macos", "--output", work / "b")
    assert r.code == 0, r.stderr
    pkgs = r.out_json()["packages"]
    assert [p["profile"] for p in pkgs] == ["full", "personal"]
    assert pkgs[0]["modules"] == ["core", "dev-tools", "work-apps", "media"]
    assert pkgs[1]["modules"] == ["core", "media", "dev-tools"]
    dirs = [pkg_dir(p, work) for p in pkgs]
    assert dirs[0] != dirs[1]
    for d in dirs:
        assert d.is_dir()
        installer(d)
    assert all(p["os"] == "macos" for p in pkgs)


def test_all_leaf_profiles_with_release(build, tree, work, tmp_path):
    leaf_tree(tree)
    r = build(tree.path, "--os", "macos", "--output", work / "b", "--release")
    assert r.code == 0, r.stderr
    pkgs = r.out_json()["packages"]
    assert len(pkgs) == 2
    arcs = [archive_path(p, work) for p in pkgs]
    assert arcs[0] != arcs[1]
    for i, p in enumerate(pkgs):
        assert _extracted_matches(arcs[i], pkg_dir(p, work), tmp_path / ("x%d" % i))


def test_modules_in_plan_order_not_alphabetical(build, tree, work, home):
    tree.write("manifest.json", manifest({"p": {"modules": ["zeta", "alpha"]}}))
    tree.module("zeta", mod(actions=[
        {"type": "link", "source": "z", "destination": "~/z"}]))
    tree.write("zeta/z", "z\n")
    tree.module("alpha", mod(actions=[
        {"type": "link", "source": "a", "destination": "~/a"}]))
    tree.write("alpha/a", "a\n")
    r = build(tree.path, "--os", "linux", "--profile", "p", "--output", work / "o")
    assert r.code == 0, r.stderr
    e = r.out_json()["packages"][0]
    assert e["modules"] == ["zeta", "alpha"]
    assert dry_lines(installer(pkg_dir(e, work)), home) == [
        "[rig] link zeta/z %s" % (home / "z"),
        "[rig] link alpha/a %s" % (home / "a"),
    ]


def test_unknown_profile_creates_nothing(build, tree, work):
    spec_tree(tree)
    r = build(tree.path, "--os", "macos", "--profile", "nope",
              "--output", work / "o", "--release")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'nope'"
    assert not (work / "o").exists() or not any((work / "o").iterdir())


def test_no_manifest_with_profile_flag(build, tree, work):
    tree.module("core", mod())
    r = build(tree.path, "--os", "macos", "--profile", "work",
              "--output", work / "o")
    assert r.code == 1
    assert r.err_json()["error"] == "no_manifest"
    assert not (work / "o").exists() or not any((work / "o").iterdir())


def test_invalid_leaf_profiles_first_alphabetical(build, tree, work):
    tree.write("manifest.json", manifest({
        "base": {"modules": ["core"]},
        "zed": {"extends": "base", "modules": ["ghost"]},
        "beta": {"extends": "base", "modules": ["phantom"]},
    }))
    tree.module("core", mod())
    r = build(tree.path, "--os", "macos", "--output", work / "o")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "beta"
    assert err["missing_modules"] == ["phantom"]
    assert not (work / "o").exists() or not any((work / "o").iterdir())


def test_circular_inheritance(build, tree, work):
    tree.write("manifest.json", manifest({
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "a", "modules": ["core"]},
    }))
    tree.module("core", mod())
    r = build(tree.path, "--os", "macos", "--profile", "a", "--output", work / "o")
    assert r.code == 1
    assert r.err_json()["error"] == "circular_inheritance"
    assert not (work / "o").exists() or not any((work / "o").iterdir())


def test_profile_error_does_not_touch_existing_package(build, tree, work):
    spec_tree(tree)
    r = build(tree.path, "--os", "macos", "--profile", "work", "--output", work / "o")
    assert r.code == 0, r.stderr
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    before = rel_files(pkg)
    r2 = build(tree.path, "--os", "macos", "--profile", "ghost", "--output", work / "o")
    assert r2.code == 1
    assert rel_files(pkg) == before


def test_default_output_location_reported(build, tree, work, home):
    spec_tree(tree)
    r = build(tree.path, "--os", "macos", "--os-version", "catalina",
              "--profile", "work", "--release")
    assert r.code == 0, r.stderr
    e = r.out_json()["packages"][0]
    pkg = pkg_dir(e, work)
    assert pkg.is_dir()
    assert archive_path(e, work).is_file()
    assert non_installer_files(pkg) == ["dev/editorconfig"]
    assert dry_lines(installer(pkg), home) == spec_dry_lines(home)


# --------------------------------------------------------------------------
# Packaged files
# --------------------------------------------------------------------------

def test_only_referenced_files_copied(build, tree, work, home):
    tree.module("dev", mod(actions=[
        {"type": "link", "source": "used", "destination": "~/.used"},
        {"type": "copy", "source": "sub/conf.json", "destination": "/etc/app/conf.json",
         "elevated": True},
        {"type": "run", "source": "setup.sh"},
    ]))
    tree.write("dev/used", "u\n")
    tree.write("dev/unused", "x\n")
    tree.write("dev/sub/conf.json", '{"a": 1}\n')
    tree.write("dev/settings.yaml", "foo: bar\n")
    tree.write("dev/setup.sh", "#!/bin/sh\necho hi\n")
    tree.write("dev/environments.yaml", DEV_ENVS)
    tree.module("empty", mod(os={"name": "linux", "package_manager": "apt",
                                 "packages": ["git"]}))
    tree.write("empty/notes.txt", "n\n")
    r = build(tree.path, "--os", "linux", "--output", work / "o")
    assert r.code == 0, r.stderr
    e = r.out_json()["packages"][0]
    assert e["modules"] == ["dev", "empty"]
    pkg = pkg_dir(e, work)
    assert non_installer_files(pkg) == ["dev/setup.sh", "dev/sub/conf.json", "dev/used"]
    assert (pkg / "dev" / "sub" / "conf.json").read_text() == '{"a": 1}\n'
    assert not (pkg / "empty").exists()
    assert dry_lines(installer(pkg), home) == [
        "[rig] link dev/used %s" % (home / ".used"),
        "[rig] copy dev/sub/conf.json /etc/app/conf.json",
        "[rig] run dev/setup.sh",
        "[rig] install_runtime pyenv python 3.11.2",
        "[rig] install_plugin pyenv pyenv-virtualenv",
        "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
        "[rig] install_package apt git",
    ]


def test_referenced_non_config_yaml_is_packaged(build, tree, work, home):
    tree.module("app", mod(actions=[
        {"type": "copy", "source": "settings.yaml",
         "destination": "~/.config/app/settings.yaml"}]))
    tree.write("app/settings.yaml", "theme: dark\n")
    r = build(tree.path, "--os", "linux", "--output", work / "o")
    assert r.code == 0, r.stderr
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    assert non_installer_files(pkg) == ["app/settings.yaml"]
    assert (pkg / "app" / "settings.yaml").read_text() == "theme: dark\n"


def test_wildcard_sources_packaged(build, tree, work, home):
    tree.module("dots", mod(actions=[
        {"type": "link", "source": "*", "destination": "~/", "hidden": True}]))
    tree.write("dots/bashrc", "b\n")
    tree.write("dots/vimrc", "v\n")
    r = build(tree.path, "--os", "linux", "--output", work / "o")
    assert r.code == 0, r.stderr
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    assert non_installer_files(pkg) == ["dots/bashrc", "dots/vimrc"]
    assert dry_lines(installer(pkg), home) == [
        "[rig] link dots/bashrc %s" % (home / ".bashrc"),
        "[rig] link dots/vimrc %s" % (home / ".vimrc"),
    ]


def test_nested_module_path_preserved(build, tree, work, home):
    tree.module("apps/shell", mod(actions=[
        {"type": "copy", "source": "rc", "destination": "~/.rc"}]))
    tree.write("apps/shell/rc", "r\n")
    r = build(tree.path, "--os", "linux", "--output", work / "o")
    assert r.code == 0, r.stderr
    e = r.out_json()["packages"][0]
    assert e["modules"] == ["apps/shell"]
    pkg = pkg_dir(e, work)
    assert non_installer_files(pkg) == ["apps/shell/rc"]
    assert dry_lines(installer(pkg), home) == [
        "[rig] copy apps/shell/rc %s" % (home / ".rc")]


def test_os_filter_and_all_line_formats(build, tree, work, home):
    tree.module("mac", mod(os={"name": "macos", "package_manager": "brew",
                               "packages": ["wget"], "applications": ["firefox"]}))
    tree.write("mac/dock.yaml", 'version: "1"\nschema: "dock"\nos: macos\n'
               'items:\n  - Safari\n  - Mail\n  - Notes\n')
    tree.module("lin", mod(os={"name": "linux", "package_manager": "apt",
                               "packages": ["curl"]}))
    r = build(tree.path, "--os", "macos", "--output", work / "o")
    assert r.code == 0, r.stderr
    e = r.out_json()["packages"][0]
    assert e["modules"] == ["mac"]
    assert dry_lines(installer(pkg_dir(e, work)), home) == [
        "[rig] install_package brew wget",
        "[rig] install_application brew firefox",
        "[rig] configure_dock 3 items",
    ]


def test_os_version_filters_preferences(build, tree, work, home):
    tree.write("core/preferences.yaml", CORE_PREFS)
    r = build(tree.path, "--os", "macos", "--os-version", "sonoma",
              "--output", work / "o")
    assert r.code == 0, r.stderr
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    assert dry_lines(installer(pkg), home) == [
        "[rig] set_preference Disable dock auto-rearranging",
        "[rig] set_preference Too new",
    ]
    r = build(tree.path, "--os", "macos", "--os-version", "mojave",
              "--output", work / "o")
    assert r.code == 0, r.stderr
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    assert dry_lines(installer(pkg), home) == [
        "[rig] set_preference Disable dock auto-rearranging"]


# --------------------------------------------------------------------------
# Overwrite behaviour
# --------------------------------------------------------------------------

def test_rebuild_overwrites_package(build, tree, work, home):
    tree.module("m", mod(actions=[
        {"type": "copy", "source": "a", "destination": "~/a"},
        {"type": "copy", "source": "b", "destination": "~/b"}]))
    tree.write("m/a", "one\n")
    tree.write("m/b", "b\n")
    r = build(tree.path, "--os", "linux", "--output", work / "o")
    assert r.code == 0, r.stderr
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    assert non_installer_files(pkg) == ["m/a", "m/b"]
    tree.module("m", mod(actions=[
        {"type": "copy", "source": "a", "destination": "~/a"}]))
    tree.write("m/a", "two\n")
    r = build(tree.path, "--os", "linux", "--output", work / "o")
    assert r.code == 0, r.stderr
    pkg2 = pkg_dir(r.out_json()["packages"][0], work)
    assert real(pkg2) == real(pkg)
    assert non_installer_files(pkg2) == ["m/a"]
    assert (pkg2 / "m" / "a").read_text() == "two\n"
    assert dry_lines(installer(pkg2), home) == ["[rig] copy m/a %s" % (home / "a")]


def test_other_profiles_and_os_targets_untouched(build, tree, work):
    tree.write("manifest.json", manifest({
        "one": {"modules": ["core"]}, "two": {"modules": ["core"]}}))
    tree.module("core", mod(actions=[
        {"type": "copy", "source": "f", "destination": "~/f"}]))
    tree.write("core/f", "f\n")
    out = work / "o"
    r1 = build(tree.path, "--os", "macos", "--profile", "one", "--output", out)
    assert r1.code == 0, r1.stderr
    p1 = pkg_dir(r1.out_json()["packages"][0], work)
    r2 = build(tree.path, "--os", "linux", "--profile", "one", "--output", out)
    assert r2.code == 0, r2.stderr
    p2 = pkg_dir(r2.out_json()["packages"][0], work)
    r3 = build(tree.path, "--os", "macos", "--profile", "two", "--output", out)
    assert r3.code == 0, r3.stderr
    p3 = pkg_dir(r3.out_json()["packages"][0], work)
    assert len({real(p1), real(p2), real(p3)}) == 3
    for p in (p1, p2, p3):
        assert p.is_dir()
        assert non_installer_files(p) == ["core/f"]


# --------------------------------------------------------------------------
# Planning errors
# --------------------------------------------------------------------------

def test_validation_error(build, tree, work):
    tree.module("bad", {"version": "1", "schema": "module",
                        "actions": [{"type": "explode", "source": "x"}]})
    r = build(tree.path, "--os", "macos", "--output", work / "o")
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


def test_file_not_found(build, tree, work):
    tree.module("m", mod(actions=[
        {"type": "link", "source": "missing", "destination": "~/x"}]))
    r = build(tree.path, "--os", "macos", "--output", work / "o")
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_conflict(build, tree, work):
    tree.module("a", mod(actions=[{"type": "link", "source": "f", "destination": "~/f"}]))
    tree.module("b", mod(actions=[{"type": "copy", "source": "f", "destination": "~/f"}]))
    tree.write("a/f", "a\n")
    tree.write("b/f", "b\n")
    r = build(tree.path, "--os", "macos", "--output", work / "o")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert len(err["conflicts"]) == 1


def test_missing_dependency(build, tree, work):
    tree.module("a", mod(depends_on=["ghost"]))
    r = build(tree.path, "--os", "macos", "--output", work / "o")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "a",
                            "missing": "ghost"}


def test_circular_dependency(build, tree, work):
    tree.module("a", mod(depends_on=["b"]))
    tree.module("b", mod(depends_on=["a"]))
    r = build(tree.path, "--os", "macos", "--output", work / "o")
    assert r.code == 1
    assert r.err_json() == {"error": "circular_dependency", "cycle": ["a", "b", "a"]}


def test_error_order_file_not_found_first(build, tree, work):
    tree.module("a", mod(depends_on=["ghost"], actions=[
        {"type": "link", "source": "missing", "destination": "~/x"}]))
    tree.module("b", mod(actions=[{"type": "link", "source": "f", "destination": "~/f"}]))
    tree.module("c", mod(actions=[{"type": "link", "source": "f", "destination": "~/f"}]))
    tree.write("b/f", "b\n")
    tree.write("c/f", "c\n")
    r = build(tree.path, "--os", "macos", "--output", work / "o")
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_error_order_dependency_before_conflict(build, tree, work):
    tree.module("a", mod(depends_on=["ghost"]))
    tree.module("b", mod(actions=[{"type": "link", "source": "f", "destination": "~/f"}]))
    tree.module("c", mod(actions=[{"type": "link", "source": "f", "destination": "~/f"}]))
    tree.write("b/f", "b\n")
    tree.write("c/f", "c\n")
    r = build(tree.path, "--os", "macos", "--output", work / "o")
    assert r.code == 1
    assert r.err_json()["error"] == "missing_dependency"


# --------------------------------------------------------------------------
# Normal execution of the generated installer
# --------------------------------------------------------------------------

def file_actions_tree(tree):
    tree.module("dots", mod(actions=[
        {"type": "link", "source": "gitconfig", "destination": "~/deep/a/.gitconfig"},
        {"type": "copy", "source": "conf/app.toml",
         "destination": "~/.config/app/app.toml"},
        {"type": "run", "source": "setup.sh"},
    ]))
    tree.write("dots/gitconfig", "[user]\n")
    tree.write("dots/conf/app.toml", "x = 1\n")
    tree.write("dots/setup.sh", '#!/bin/sh\necho ran > "$HOME/ran.txt"\n')


def test_build_does_not_execute_actions(build, tree, work, home):
    file_actions_tree(tree)
    r = build(tree.path, "--os", "linux", "--output", work / "o")
    assert r.code == 0, r.stderr
    assert not (home / "ran.txt").exists()
    assert not os.path.lexists(str(home / "deep"))
    assert not (home / ".config").exists()
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    dry_lines(installer(pkg), home)
    assert not (home / "ran.txt").exists()
    assert not os.path.lexists(str(home / "deep"))
    assert not (home / ".config").exists()


def test_installer_executes_file_actions(build, tree, work, home, tmp_path):
    file_actions_tree(tree)
    r = build(tree.path, "--os", "linux", "--output", work / "o")
    assert r.code == 0, r.stderr
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    other = tmp_path / "caller"
    other.mkdir()
    inst = Path(os.path.abspath(str(installer(pkg))))
    res = run_installer(inst, home, cwd=other)
    assert res.code == 0, (res.stdout, res.stderr)
    link = home / "deep" / "a" / ".gitconfig"
    assert link.is_symlink()
    assert real(link) == real(pkg / "dots" / "gitconfig")
    copied = home / ".config" / "app" / "app.toml"
    assert copied.is_file() and not copied.is_symlink()
    assert copied.read_text() == "x = 1\n"
    assert (home / "ran.txt").read_text().strip() == "ran"


def test_installer_set_preference_check_and_apply(build, tree, work, home):
    tree.write("p/preferences.yaml", """\
version: "1"
schema: "preferences"
preferences:
  - name: "Already set"
    domain: d
    key: k1
    value: true
    value_type: bool
    check_command: "echo 1"
    expected_state: "1"
    apply_command: "touch \\"$HOME/should_not_exist\\""
  - name: "Needs apply"
    domain: d
    key: k2
    value: true
    value_type: bool
    check_command: "echo 0"
    expected_state: "1"
    apply_command: "touch \\"$HOME/applied_check\\""
  - name: "No check"
    domain: d
    key: k3
    value: true
    value_type: bool
    apply_command: "touch \\"$HOME/applied_plain\\""
""")
    r = build(tree.path, "--os", "macos", "--output", work / "o")
    assert r.code == 0, r.stderr
    pkg = pkg_dir(r.out_json()["packages"][0], work)
    inst = installer(pkg)
    assert dry_lines(inst, home) == [
        "[rig] set_preference Already set",
        "[rig] set_preference Needs apply",
        "[rig] set_preference No check",
    ]
    assert not (home / "applied_plain").exists()
    res = run_installer(inst, home)
    assert res.code == 0, (res.stdout, res.stderr)
    assert not (home / "should_not_exist").exists()
    assert (home / "applied_check").exists()
    assert (home / "applied_plain").exists()
