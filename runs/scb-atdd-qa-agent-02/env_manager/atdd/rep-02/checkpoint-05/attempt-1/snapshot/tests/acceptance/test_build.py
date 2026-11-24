"""Acceptance tests: `rig build` standalone installer package generation."""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from helpers import FAKE_HOME, RIG, Result, run_rig


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def run_build(cwd, *args, home=FAKE_HOME):
    env = dict(os.environ)
    env["HOME"] = home
    proc = subprocess.run(
        [sys.executable, str(RIG), "build", *[str(a) for a in args]],
        capture_output=True, text=True, timeout=30, env=env, cwd=str(cwd),
    )
    return Result(proc)


@pytest.fixture
def work(tmp_path):
    w = Path(os.path.realpath(tmp_path)) / "work"
    w.mkdir()
    return w


@pytest.fixture
def out(work):
    return work / "build"


def ok_build(tree, out, *extra, cwd=None):
    r = run_build(cwd or out.parent, tree.root, "--output", out, *extra)
    assert r.code == 0, r.stderr
    payload = r.out_json()
    assert isinstance(payload.get("packages"), list), payload
    return payload


def pkg_dir(pkg, cwd):
    p = Path(pkg["directory"])
    if not p.is_absolute():
        p = Path(cwd) / p
    return p


def archive_path(pkg, cwd):
    p = Path(pkg["archive"])
    if not p.is_absolute():
        p = Path(cwd) / p
    return p


def installer(pdir):
    exes = [p for p in pdir.iterdir()
            if p.is_file() and os.access(p, os.X_OK)]
    assert len(exes) == 1, f"expected one executable in {pdir}: {list(pdir.iterdir())}"
    return exes[0]


def sub_files(pdir):
    """Files inside subdirectories of the package (the packaged sources)."""
    res = set()
    for p in pdir.rglob("*"):
        if p.is_file() and p.parent != pdir:
            res.add(p.relative_to(pdir).as_posix())
    return res


def subdirs(pdir):
    return sorted(p.name for p in pdir.iterdir() if p.is_dir())


def run_installer(path, *args, cwd=None, home=FAKE_HOME):
    env = dict(os.environ)
    env["HOME"] = home
    proc = subprocess.run(
        [str(path), *args], capture_output=True, text=True, timeout=30,
        env=env, cwd=str(cwd) if cwd else None, stdin=subprocess.DEVNULL,
    )
    return proc


def dry_lines(path, **kw):
    proc = run_installer(path, "--dry-run", **kw)
    assert proc.returncode == 0, proc.stderr
    return [l for l in proc.stdout.splitlines() if l.strip()]


def err(r):
    return json.loads(r.stderr.strip())


def manifest(tree, profiles):
    tree.write("manifest.json", {"version": "1", "schema": "manifest", "profiles": profiles})


def only_pkg(payload):
    assert len(payload["packages"]) == 1, payload
    return payload["packages"][0]


SPEC_PREFS = {
    "version": "1", "schema": "preferences",
    "preferences": [
        {"name": "Disable dock auto-rearranging", "domain": "com.apple.dock",
         "key": "mru-spaces", "value": False, "value_type": "bool",
         "apply_command": "defaults write com.apple.dock mru-spaces -bool false",
         "min_version": "catalina"},
    ],
}

SPEC_ENVS = {
    "version": "1", "schema": "environments",
    "environments": [
        {"language": "python", "versions": ["3.11.2"],
         "manager": {"name": "pyenv", "plugins": [
             {"name": "pyenv-virtualenv", "virtual_environments": [
                 {"version": "3.11.2", "name": "default-3.11"}]}]}},
    ],
}


def spec_tree(tree):
    tree.mod("core/module.yaml", os={"name": "macos", "package_manager": "brew",
                                     "packages": ["coreutils"]})
    tree.write("core/preferences.yaml", SPEC_PREFS)
    tree.mod("dev/module.yaml", depends_on=["core"],
             actions=[{"type": "link", "source": "editorconfig",
                       "destination": "~/.editorconfig"}])
    tree.write("dev/editorconfig", "root = true\n")
    tree.write("dev/environments.yaml", SPEC_ENVS)
    manifest(tree, {"work": {"modules": ["core", "dev"]}})


# ---------------------------------------------------------------------------
# spec example
# ---------------------------------------------------------------------------

def test_spec_example_build(tree, out):
    spec_tree(tree)
    payload = ok_build(tree, out, "--os", "macos", "--os-version", "catalina",
                       "--profile", "work", "--release")
    pkg = only_pkg(payload)
    assert pkg["profile"] == "work"
    assert pkg["os"] == "macos"
    assert pkg["modules"] == ["core", "dev"]
    assert "archive" in pkg
    pdir = pkg_dir(pkg, out.parent)
    assert pdir.is_dir()
    assert out.resolve() in pdir.resolve().parents
    assert archive_path(pkg, out.parent).is_file()
    assert out.resolve() in archive_path(pkg, out.parent).resolve().parents
    installer(pdir)
    assert subdirs(pdir) == ["dev"]
    assert sub_files(pdir) == {"dev/editorconfig"}
    assert (pdir / "dev/editorconfig").read_text() == "root = true\n"


def test_spec_example_dry_run(tree, out):
    spec_tree(tree)
    pkg = only_pkg(ok_build(tree, out, "--os", "macos", "--os-version", "catalina",
                            "--profile", "work"))
    lines = dry_lines(installer(pkg_dir(pkg, out.parent)))
    assert lines == [
        "[rig] install_package brew coreutils",
        "[rig] set_preference Disable dock auto-rearranging",
        f"[rig] link dev/editorconfig {FAKE_HOME}/.editorconfig",
        "[rig] install_runtime pyenv python 3.11.2",
        "[rig] install_plugin pyenv pyenv-virtualenv",
        "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
    ]


def test_os_version_filters_preferences(tree, out):
    spec_tree(tree)
    pkg = only_pkg(ok_build(tree, out, "--os", "macos", "--os-version", "mojave",
                            "--profile", "work"))
    lines = dry_lines(installer(pkg_dir(pkg, out.parent)))
    assert not any("set_preference" in l for l in lines)
    assert lines[0] == "[rig] install_package brew coreutils"


def test_relative_output_paths_resolve_from_cwd(tree, work):
    spec_tree(tree)
    r = run_build(work, tree.root, "--os", "macos", "--profile", "work",
                  "--output", "./build", "--release")
    assert r.code == 0, r.stderr
    pkg = only_pkg(r.out_json())
    pdir = pkg_dir(pkg, work)
    assert pdir.is_dir()
    assert (work / "build").resolve() in pdir.resolve().parents
    assert archive_path(pkg, work).is_file()


def test_no_release_has_no_archive_key(tree, out):
    spec_tree(tree)
    pkg = only_pkg(ok_build(tree, out, "--os", "macos", "--profile", "work"))
    assert "archive" not in pkg
    assert set(pkg) == {"profile", "os", "directory", "modules"}


def test_default_output_location(tree, work):
    spec_tree(tree)
    r = run_build(work, tree.root, "--os", "macos", "--profile", "work")
    assert r.code == 0, r.stderr
    pkg = only_pkg(r.out_json())
    pdir = pkg_dir(pkg, work)
    assert pdir.is_dir()
    installer(pdir)
    assert (pdir / "dev/editorconfig").is_file()


# ---------------------------------------------------------------------------
# profile selection
# ---------------------------------------------------------------------------

def test_no_manifest_builds_default(tree, out):
    tree.mod("b/module.json")
    tree.mod("a/module.json", depends_on=["b"])
    pkg = only_pkg(ok_build(tree, out, "--os", "linux"))
    assert pkg["profile"] == "default"
    assert pkg["os"] == "linux"
    assert pkg["modules"] == ["b", "a"]
    installer(pkg_dir(pkg, out.parent))


def test_leaf_profiles_sorted(tree, out):
    for m in ("core", "media", "devt", "workapps"):
        tree.mod(f"{m}/module.json")
    manifest(tree, {
        "work": {"extends": "base", "modules": ["devt", "workapps"]},
        "base": {"modules": ["core"]},
        "personal": {"extends": "base", "modules": ["media", "devt"]},
    })
    payload = ok_build(tree, out, "--os", "macos")
    assert [p["profile"] for p in payload["packages"]] == ["personal", "work"]
    by = {p["profile"]: p for p in payload["packages"]}
    assert by["work"]["modules"] == ["core", "devt", "workapps"]
    assert by["personal"]["modules"] == ["core", "media", "devt"]
    dirs = {pkg_dir(p, out.parent).resolve() for p in payload["packages"]}
    assert len(dirs) == 2
    for p in payload["packages"]:
        installer(pkg_dir(p, out.parent))


def test_profile_flag_builds_only_that_profile(tree, out):
    for m in ("core", "media"):
        tree.mod(f"{m}/module.json")
    manifest(tree, {"a": {"modules": ["core"]}, "b": {"modules": ["media"]}})
    payload = ok_build(tree, out, "--os", "macos", "--profile", "b")
    pkg = only_pkg(payload)
    assert pkg["profile"] == "b"
    assert pkg["modules"] == ["media"]


def test_profile_flag_may_select_non_leaf(tree, out):
    tree.mod("core/module.json")
    tree.mod("x/module.json")
    manifest(tree, {"base": {"modules": ["core"]},
                    "top": {"extends": "base", "modules": ["x"]}})
    pkg = only_pkg(ok_build(tree, out, "--os", "macos", "--profile", "base"))
    assert pkg["profile"] == "base"
    assert pkg["modules"] == ["core"]


def test_modules_in_plan_order_with_deps(tree, out):
    tree.mod("zeta/module.json")
    tree.mod("alpha/module.json", depends_on=["zeta"])
    tree.mod("mid/module.json")
    manifest(tree, {"p": {"modules": ["alpha", "mid"]}})
    pkg = only_pkg(ok_build(tree, out, "--os", "macos"))
    r = run_rig("plan", tree.root, "--os", "macos", "--profile", "p")
    assert r.code == 0, r.stderr
    plan_order = [m["name"] for m in r.out_json()["modules"]]
    assert pkg["modules"] == plan_order
    assert pkg["modules"].index("zeta") < pkg["modules"].index("alpha")


def test_os_filter_excludes_other_os_modules(tree, out):
    tree.mod("mac/module.json", os={"name": "macos", "package_manager": "brew",
                                    "packages": ["wget"]},
             actions=[{"type": "copy", "source": "f", "destination": "/opt/x/f"}])
    tree.write("mac/f", "mac")
    tree.mod("lin/module.json", os={"name": "linux", "package_manager": "apt",
                                    "packages": ["curl"]},
             actions=[{"type": "copy", "source": "g", "destination": "/opt/x/g"}])
    tree.write("lin/g", "lin")
    pkg = only_pkg(ok_build(tree, out, "--os", "linux"))
    assert pkg["modules"] == ["lin"]
    pdir = pkg_dir(pkg, out.parent)
    assert sub_files(pdir) == {"lin/g"}
    assert dry_lines(installer(pdir)) == [
        "[rig] install_package apt curl",
        "[rig] copy lin/g /opt/x/g",
    ]


# ---------------------------------------------------------------------------
# package contents
# ---------------------------------------------------------------------------

def test_only_referenced_files_copied(tree, out):
    tree.mod("m/module.yaml", actions=[
        {"type": "copy", "source": "used.txt", "destination": "/opt/t/used.txt"},
        {"type": "link", "source": "data.json", "destination": "/opt/t/data.json"},
        {"type": "run", "source": "scripts/setup.sh"},
    ])
    tree.write("m/used.txt", "u")
    tree.write("m/unused.txt", "x")
    tree.write("m/data.json", '{"a": 1}')
    tree.write("m/other.yml", "foo: bar\n")
    tree.write("m/scripts/setup.sh", "echo hi\n")
    tree.mod("empty/module.json", os={"name": "linux", "package_manager": "apt",
                                      "packages": ["git"]})
    pkg = only_pkg(ok_build(tree, out, "--os", "linux"))
    pdir = pkg_dir(pkg, out.parent)
    assert sub_files(pdir) == {"m/used.txt", "m/data.json", "m/scripts/setup.sh"}
    assert subdirs(pdir) == ["m"]
    assert (pdir / "m/data.json").read_text() == '{"a": 1}'
    root_files = [p.name for p in pdir.iterdir() if p.is_file()]
    assert "module.yaml" not in root_files and "manifest.json" not in root_files


def test_wildcard_sources_copied(tree, out):
    tree.mod("dots/module.json", actions=[
        {"type": "link", "source": "*", "destination": "~/", "hidden": True}])
    tree.write("dots/bashrc", "b")
    tree.write("dots/vimrc", "v")
    tree.write("dots/notes.yaml", "x: 1\n")
    pkg = only_pkg(ok_build(tree, out, "--os", "linux"))
    pdir = pkg_dir(pkg, out.parent)
    assert sub_files(pdir) == {"dots/bashrc", "dots/vimrc"}
    assert dry_lines(installer(pdir)) == [
        f"[rig] link dots/bashrc {FAKE_HOME}/.bashrc",
        f"[rig] link dots/vimrc {FAKE_HOME}/.vimrc",
    ]


def test_nested_module_structure_preserved(tree, out):
    tree.mod("tools/vim/module.json", actions=[
        {"type": "copy", "source": "conf/vimrc", "destination": "/opt/v/vimrc"}])
    tree.write("tools/vim/conf/vimrc", "set nu\n")
    pkg = only_pkg(ok_build(tree, out, "--os", "linux"))
    pdir = pkg_dir(pkg, out.parent)
    assert pkg["modules"] == ["tools/vim"]
    assert sub_files(pdir) == {"tools/vim/conf/vimrc"}
    assert dry_lines(installer(pdir)) == ["[rig] copy tools/vim/conf/vimrc /opt/v/vimrc"]


def test_profile_excluded_module_files_not_copied(tree, out):
    tree.mod("a/module.json", actions=[{"type": "copy", "source": "fa",
                                        "destination": "/opt/a"}])
    tree.write("a/fa", "a")
    tree.mod("b/module.json", actions=[{"type": "copy", "source": "fb",
                                        "destination": "/opt/b"}])
    tree.write("b/fb", "b")
    manifest(tree, {"only-a": {"modules": ["a"]}, "only-b": {"modules": ["b"]}})
    payload = ok_build(tree, out, "--os", "linux")
    by = {p["profile"]: p for p in payload["packages"]}
    assert sub_files(pkg_dir(by["only-a"], out.parent)) == {"a/fa"}
    assert sub_files(pkg_dir(by["only-b"], out.parent)) == {"b/fb"}


# ---------------------------------------------------------------------------
# dry-run formats
# ---------------------------------------------------------------------------

def test_dry_run_all_action_formats(tree, out):
    tree.mod("a/module.json",
             os={"name": "macos", "package_manager": "brew",
                 "packages": ["zsh", "git"], "applications": ["firefox"]},
             actions=[
                 {"type": "link", "source": "l.txt", "destination": "/opt/r/l.txt"},
                 {"type": "copy", "source": "c.txt", "destination": "~/c.txt",
                  "elevated": True},
                 {"type": "run", "source": "s.sh"},
             ])
    for f in ("l.txt", "c.txt", "s.sh"):
        tree.write(f"a/{f}", f)
    tree.write("a/prefs.json", {"version": "1", "schema": "preferences", "preferences": [
        {"name": "Show hidden files", "domain": "com.apple.finder", "key": "x",
         "value": True, "value_type": "bool", "apply_command": "true"}]})
    tree.write("a/dock.json", {"version": "1", "schema": "dock", "os": "macos",
                               "items": ["Safari", "Mail", "Notes"]})
    tree.write("a/envs.json", {"version": "1", "schema": "environments", "environments": [
        {"language": "node", "versions": ["18.0.0", "20.1.0"],
         "manager": {"name": "asdf", "plugins": [
             {"name": "asdf-venv", "virtual_environments": [
                 {"version": "20.1.0", "name": "proj"}]}]}}]})
    pkg = only_pkg(ok_build(tree, out, "--os", "macos"))
    assert dry_lines(installer(pkg_dir(pkg, out.parent))) == [
        "[rig] install_package brew git",
        "[rig] install_package brew zsh",
        "[rig] install_application brew firefox",
        "[rig] link a/l.txt /opt/r/l.txt",
        f"[rig] copy a/c.txt {FAKE_HOME}/c.txt",
        "[rig] run a/s.sh",
        "[rig] set_preference Show hidden files",
        "[rig] configure_dock 3 items",
        "[rig] install_runtime asdf node 18.0.0",
        "[rig] install_runtime asdf node 20.1.0",
        "[rig] install_plugin asdf asdf-venv",
        "[rig] create_virtual_env asdf asdf-venv proj",
    ]


def test_dry_run_executes_nothing(tree, out, work):
    marker = work / "marker"
    dest = work / "inst" / "file"
    tree.mod("m/module.json", actions=[
        {"type": "link", "source": "f", "destination": str(dest)},
        {"type": "copy", "source": "f", "destination": str(work / "inst" / "copy")},
        {"type": "run", "source": "s.sh"},
    ])
    tree.write("m/f", "data")
    tree.write("m/s.sh", f"#!/bin/sh\necho ran > '{marker}'\n")
    tree.write("m/prefs.json", {"version": "1", "schema": "preferences", "preferences": [
        {"name": "p", "domain": "d", "key": "k", "value": 1, "value_type": "int",
         "apply_command": f"echo pref > '{work / 'pref_marker'}'"}]})
    pkg = only_pkg(ok_build(tree, out, "--os", "linux"))
    lines = dry_lines(installer(pkg_dir(pkg, out.parent)), cwd=work)
    assert len(lines) == 4
    assert not marker.exists()
    assert not (work / "pref_marker").exists()
    assert not (work / "inst").exists()


def test_dry_run_from_other_cwd_same_output(tree, out, work):
    spec_tree(tree)
    pkg = only_pkg(ok_build(tree, out, "--os", "macos", "--profile", "work"))
    inst = installer(pkg_dir(pkg, out.parent))
    a = dry_lines(inst, cwd=inst.parent)
    b = dry_lines(inst, cwd=work)
    assert a == b


# ---------------------------------------------------------------------------
# normal execution (file actions and preferences only; all paths in tmp)
# ---------------------------------------------------------------------------

def file_action_tree(tree, work):
    tree.mod("m/module.json", actions=[
        {"type": "link", "source": "lnk.txt", "destination": str(work / "t/a/b/lnk.txt")},
        {"type": "copy", "source": "sub/cp.txt", "destination": str(work / "t/c/cp.txt")},
        {"type": "run", "source": "go.sh"},
    ])
    tree.write("m/lnk.txt", "linked\n")
    tree.write("m/sub/cp.txt", "copied\n")
    tree.write("m/go.sh", f"#!/bin/sh\necho ran >> '{work / 'ran.txt'}'\n")


def check_file_effects(pdir, work):
    lnk = work / "t/a/b/lnk.txt"
    assert lnk.is_symlink()
    assert os.path.realpath(lnk) == os.path.realpath(pdir / "m/lnk.txt")
    assert lnk.read_text() == "linked\n"
    cp = work / "t/c/cp.txt"
    assert cp.is_file() and not cp.is_symlink()
    assert cp.read_text() == "copied\n"
    assert (work / "ran.txt").read_text() == "ran\n"


def test_build_does_not_execute(tree, out, work):
    file_action_tree(tree, work)
    ok_build(tree, out, "--os", "linux")
    assert not (work / "ran.txt").exists()
    assert not (work / "t").exists()


def test_execute_from_package_dir(tree, out, work):
    file_action_tree(tree, work)
    pkg = only_pkg(ok_build(tree, out, "--os", "linux"))
    pdir = pkg_dir(pkg, out.parent)
    inst = installer(pdir)
    proc = run_installer("./" + inst.name, cwd=pdir)
    assert proc.returncode == 0, proc.stderr
    check_file_effects(pdir, work)


def test_execute_via_absolute_path_from_elsewhere(tree, out, work):
    file_action_tree(tree, work)
    pkg = only_pkg(ok_build(tree, out, "--os", "linux"))
    pdir = pkg_dir(pkg, out.parent)
    elsewhere = work / "elsewhere"
    elsewhere.mkdir()
    proc = run_installer(installer(pdir).resolve(), cwd=elsewhere)
    assert proc.returncode == 0, proc.stderr
    check_file_effects(pdir, work)
    assert list(elsewhere.iterdir()) == []


def test_execute_after_moving_package(tree, out, work):
    file_action_tree(tree, work)
    pkg = only_pkg(ok_build(tree, out, "--os", "linux"))
    pdir = pkg_dir(pkg, out.parent)
    moved = work / "moved" / "pkg"
    moved.parent.mkdir()
    shutil.move(str(pdir), str(moved))
    proc = run_installer(installer(moved), cwd=work)
    assert proc.returncode == 0, proc.stderr
    check_file_effects(moved, work)


def test_set_preference_check_skips_or_applies(tree, out, work):
    tree.write("m/prefs.json", {"version": "1", "schema": "preferences", "preferences": [
        {"name": "already set", "domain": "d", "key": "k1", "value": 1, "value_type": "int",
         "check_command": "echo 1", "expected_state": "1",
         "apply_command": f"echo applied1 > '{work / 'p1'}'"},
        {"name": "needs change", "domain": "d", "key": "k2", "value": 2, "value_type": "int",
         "check_command": "echo 0", "expected_state": "2",
         "apply_command": f"echo applied2 > '{work / 'p2'}'"},
        {"name": "no check", "domain": "d", "key": "k3", "value": 3, "value_type": "int",
         "apply_command": f"echo applied3 > '{work / 'p3'}'"},
    ]})
    pkg = only_pkg(ok_build(tree, out, "--os", "linux"))
    proc = run_installer(installer(pkg_dir(pkg, out.parent)), cwd=work)
    assert proc.returncode == 0, proc.stderr
    assert not (work / "p1").exists()
    assert (work / "p2").read_text().strip() == "applied2"
    assert (work / "p3").read_text().strip() == "applied3"


def test_build_does_not_require_external_tools(tree, out):
    tree.mod("m/module.json", os={"name": "linux", "package_manager": "yum",
                                  "packages": ["zz-nonexistent-pkg"]})
    tree.write("m/envs.json", {"version": "1", "schema": "environments", "environments": [
        {"language": "ruby", "versions": ["3.2.0"],
         "manager": {"name": "zz-no-such-manager"}}]})
    env_path = os.environ.get("PATH", "")
    pkg = only_pkg(ok_build(tree, out, "--os", "linux"))
    assert dry_lines(installer(pkg_dir(pkg, out.parent))) == [
        "[rig] install_package yum zz-nonexistent-pkg",
        "[rig] install_runtime zz-no-such-manager ruby 3.2.0",
    ]
    assert os.environ.get("PATH", "") == env_path


# ---------------------------------------------------------------------------
# release archives
# ---------------------------------------------------------------------------

def extract(archive, dest):
    dest.mkdir()
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tf:
            tf.extractall(dest)  # trusted: produced by the test itself
    elif zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)
    else:
        raise AssertionError(f"unrecognized archive format: {archive}")


def tree_contents(d):
    return {p.relative_to(d).as_posix(): p.read_bytes()
            for p in d.rglob("*") if p.is_file()}


def test_release_archive_reproduces_package(tree, out, work):
    spec_tree(tree)
    pkg = only_pkg(ok_build(tree, out, "--os", "macos", "--profile", "work", "--release"))
    pdir = pkg_dir(pkg, out.parent)
    arc = archive_path(pkg, out.parent)
    ex = work / "extracted"
    extract(arc, ex)
    expected = tree_contents(pdir)
    got = tree_contents(ex)
    if got != expected:
        tops = list(ex.iterdir())
        assert len(tops) == 1 and tops[0].is_dir(), got.keys()
        got = tree_contents(tops[0])
    assert got == expected


def test_release_one_archive_per_package(tree, out):
    tree.mod("a/module.json")
    tree.mod("b/module.json")
    manifest(tree, {"x": {"modules": ["a"]}, "y": {"modules": ["b"]}})
    payload = ok_build(tree, out, "--os", "linux", "--release")
    archives = {archive_path(p, out.parent).resolve() for p in payload["packages"]}
    assert len(archives) == 2
    assert all(a.is_file() for a in archives)


# ---------------------------------------------------------------------------
# overwrite behaviour
# ---------------------------------------------------------------------------

def test_rebuild_overwrites_package(tree, out):
    spec_tree(tree)
    pkg = only_pkg(ok_build(tree, out, "--os", "macos", "--profile", "work", "--release"))
    tree.write("dev/editorconfig", "root = false\n")
    pkg2 = only_pkg(ok_build(tree, out, "--os", "macos", "--profile", "work", "--release"))
    pdir = pkg_dir(pkg2, out.parent)
    assert (pdir / "dev/editorconfig").read_text() == "root = false\n"
    assert archive_path(pkg2, out.parent).is_file()


def test_other_profiles_untouched(tree, out):
    tree.mod("a/module.json", actions=[{"type": "copy", "source": "fa",
                                        "destination": "/opt/a"}])
    tree.write("a/fa", "a")
    tree.mod("b/module.json")
    manifest(tree, {"pa": {"modules": ["a"]}, "pb": {"modules": ["b"]}})
    pa = only_pkg(ok_build(tree, out, "--os", "linux", "--profile", "pa"))
    pa_dir = pkg_dir(pa, out.parent)
    before = tree_contents(pa_dir)
    pb = only_pkg(ok_build(tree, out, "--os", "linux", "--profile", "pb"))
    assert pkg_dir(pb, out.parent).resolve() != pa_dir.resolve()
    assert tree_contents(pa_dir) == before


def test_other_os_targets_untouched(tree, out):
    tree.mod("a/module.json", actions=[{"type": "copy", "source": "fa",
                                        "destination": "/opt/a"}])
    tree.write("a/fa", "a")
    mac = only_pkg(ok_build(tree, out, "--os", "macos"))
    mac_dir = pkg_dir(mac, out.parent)
    before = tree_contents(mac_dir)
    lin = only_pkg(ok_build(tree, out, "--os", "linux"))
    assert lin["os"] == "linux"
    assert pkg_dir(lin, out.parent).resolve() != mac_dir.resolve()
    assert tree_contents(mac_dir) == before


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------

def assert_no_artifacts(out):
    assert not out.exists() or list(out.iterdir()) == []


def test_missing_os_flag(tree, out):
    tree.mod("a/module.json")
    r = run_build(out.parent, tree.root, "--output", out)
    assert r.code == 1
    assert err(r) == {"error": "missing_flag", "details": "--os is required for build"}
    assert_no_artifacts(out)


def test_no_manifest_with_profile(tree, out):
    tree.mod("a/module.json")
    r = run_build(out.parent, tree.root, "--os", "macos", "--profile", "x", "--output", out)
    assert r.code == 1
    assert err(r)["error"] == "no_manifest"
    assert_no_artifacts(out)


def test_unknown_profile(tree, out):
    tree.mod("a/module.json")
    manifest(tree, {"p": {"modules": ["a"]}})
    r = run_build(out.parent, tree.root, "--os", "macos", "--profile", "nope", "--output", out)
    assert r.code == 1
    assert err(r) == {"error": "unknown_profile", "details": "unknown profile 'nope'"}
    assert_no_artifacts(out)


def test_invalid_profile_first_alphabetical(tree, out):
    tree.mod("a/module.json")
    manifest(tree, {"zed": {"modules": ["missing2"]},
                    "beta": {"modules": ["a", "missing1"]},
                    "ok": {"modules": ["a"]}})
    r = run_build(out.parent, tree.root, "--os", "macos", "--output", out)
    assert r.code == 1
    e = err(r)
    assert e["error"] == "invalid_profile"
    assert e["profile"] == "beta"
    assert e["missing_modules"] == ["missing1"]
    assert_no_artifacts(out)


def test_circular_inheritance(tree, out):
    tree.mod("a/module.json")
    tree.write("manifest.yaml", '''version: "1"
schema: "manifest"
profiles:
  x:
    extends: y
    modules: [a]
  y:
    extends: x
    modules: [a]
''')
    r = run_build(out.parent, tree.root, "--os", "macos", "--profile", "x", "--output", out)
    assert r.code == 1
    assert err(r)["error"] == "circular_inheritance"
    assert_no_artifacts(out)


def test_profile_error_does_not_overwrite_existing(tree, out):
    spec_tree(tree)
    pkg = only_pkg(ok_build(tree, out, "--os", "macos", "--profile", "work"))
    pdir = pkg_dir(pkg, out.parent)
    before = tree_contents(pdir)
    tree.write("dev/editorconfig", "changed\n")
    manifest(tree, {"work": {"modules": ["core", "dev"]}, "bad": {"modules": ["ghost"]}})
    r = run_build(out.parent, tree.root, "--os", "macos", "--output", out)
    assert r.code == 1
    assert err(r)["error"] == "invalid_profile"
    assert tree_contents(pdir) == before


def test_validation_failure(tree, out):
    tree.mod("a/module.json", actions=[{"type": "bogus", "source": "f",
                                        "destination": "/x"}])
    tree.write("a/f", "")
    r = run_build(out.parent, tree.root, "--os", "linux", "--output", out)
    assert r.code == 1
    assert err(r)["error"] == "validation_failed"
    assert_no_artifacts(out)


def test_conflict(tree, out):
    tree.mod("a/module.json", actions=[{"type": "copy", "source": "f", "destination": "/x/y"}])
    tree.mod("b/module.json", actions=[{"type": "link", "source": "f", "destination": "/x/y"}])
    tree.write("a/f", "")
    tree.write("b/f", "")
    r = run_build(out.parent, tree.root, "--os", "linux", "--output", out)
    assert r.code == 1
    e = err(r)
    assert e["error"] == "conflict"
    assert e["conflicts"][0]["destination"] == "/x/y"
    assert_no_artifacts(out)


def test_missing_dependency(tree, out):
    tree.mod("a/module.json", depends_on=["ghost"])
    r = run_build(out.parent, tree.root, "--os", "linux", "--output", out)
    assert r.code == 1
    assert err(r) == {"error": "missing_dependency", "module": "a", "missing": "ghost"}
    assert_no_artifacts(out)


def test_circular_dependency(tree, out):
    tree.mod("a/module.json", depends_on=["b"])
    tree.mod("b/module.json", depends_on=["a"])
    r = run_build(out.parent, tree.root, "--os", "linux", "--output", out)
    assert r.code == 1
    e = err(r)
    assert e["error"] == "circular_dependency"
    assert e["cycle"] == ["a", "b", "a"]
    assert_no_artifacts(out)


def test_error_order_file_not_found_first(tree, out):
    tree.mod("a/module.json", depends_on=["ghost"],
             actions=[{"type": "copy", "source": "missing", "destination": "/x/y"}])
    tree.mod("b/module.json", actions=[{"type": "copy", "source": "f", "destination": "/x/z"}])
    tree.mod("c/module.json", actions=[{"type": "copy", "source": "f", "destination": "/x/z"}])
    tree.write("b/f", "")
    tree.write("c/f", "")
    r = run_build(out.parent, tree.root, "--os", "linux", "--output", out)
    assert r.code == 1
    assert err(r)["error"] == "file_not_found"


def test_error_order_dependency_before_conflict(tree, out):
    tree.mod("a/module.json", depends_on=["ghost"])
    tree.mod("b/module.json", actions=[{"type": "copy", "source": "f", "destination": "/x/z"}])
    tree.mod("c/module.json", actions=[{"type": "copy", "source": "f", "destination": "/x/z"}])
    tree.write("b/f", "")
    tree.write("c/f", "")
    r = run_build(out.parent, tree.root, "--os", "linux", "--output", out)
    assert r.code == 1
    assert err(r)["error"] == "missing_dependency"
