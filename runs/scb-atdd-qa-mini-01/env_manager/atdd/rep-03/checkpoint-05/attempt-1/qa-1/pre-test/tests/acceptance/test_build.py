"""Acceptance tests: `rig build` standalone installer packages."""
import json
import os
import shutil
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path

from conftest import ROOT

MOD = 'version: "1"\nschema: "module"\n'
MAN = 'version: "1"\nschema: "manifest"\n'
ENV_HDR = 'version: "1"\nschema: "environments"\n'
PREFS_HDR = 'version: "1"\nschema: "preferences"\npreferences:\n'
DOCK_HDR = 'version: "1"\nschema: "dock"\nos: macos\n'


def deps(*mods):
    return "depends_on:\n" + "".join(f"  - {m}\n" for m in mods)


def pkg_dir(entry):
    p = Path(entry["directory"])
    if not p.is_absolute():
        p = ROOT / p
    return p


def archive_path(entry):
    p = Path(entry["archive"])
    if not p.is_absolute():
        p = ROOT / p
    return p


def installer(pkg):
    execs = [
        p for p in pkg.iterdir()
        if p.is_file() and os.stat(p).st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    ]
    assert len(execs) == 1, f"expected exactly one executable in {pkg}: {execs}"
    return execs[0]


def all_files(pkg):
    """Relative paths of all regular files in the package, minus the installer."""
    inst = installer(pkg)
    out = set()
    for p in pkg.rglob("*"):
        if p.is_file() and p != inst:
            out.add(p.relative_to(pkg).as_posix())
    return out


def run_installer(pkg, *args, cwd=None, home=None):
    env = dict(os.environ)
    if home is not None:
        env["HOME"] = str(home)
    proc = subprocess.run(
        [str(installer(pkg)), *args],
        capture_output=True, text=True, timeout=30,
        cwd=str(cwd) if cwd else str(pkg), env=env,
    )
    return proc


def dry_lines(pkg, cwd=None):
    proc = run_installer(pkg, "--dry-run", cwd=cwd)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return [l for l in proc.stdout.splitlines() if l.strip()]


def write_example(tree):
    tree("core/module.yaml", MOD + """\
os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
""")
    tree("core/preferences.yaml", PREFS_HDR + """\
  - name: "Disable dock auto-rearranging"
    domain: com.apple.dock
    key: mru-spaces
    value: false
    value_type: bool
    apply_command: "defaults write com.apple.dock mru-spaces -bool false"
  - name: "Only on sonoma"
    domain: com.apple.dock
    key: x
    value: true
    value_type: bool
    apply_command: "defaults write com.apple.dock x -bool true"
    min_version: sonoma
""")
    tree("dev/module.yaml", MOD + deps("core") + """\
actions:
  - type: link
    source: editorconfig
    destination: ~/.editorconfig
""")
    tree("dev/editorconfig", "root = true\n")
    tree("dev/unused.txt", "not referenced\n")
    tree("dev/environments.yaml", ENV_HDR + """\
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
""")
    tree("manifest.yaml", MAN + """\
profiles:
  work:
    modules: [core, dev]
""")


# ---------------------------------------------------------------------------
# Spec example
# ---------------------------------------------------------------------------

def test_spec_example_build_release_and_dry_run(rig, tree, home, tmp_path):
    write_example(tree)
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "macos", "--os-version", "catalina",
            "--profile", "work", "--output", out, "--release")
    assert r.code == 0, (r.stdout, r.stderr)
    data = r.out_json()
    assert list(data) == ["packages"]
    assert len(data["packages"]) == 1
    e = data["packages"][0]
    assert e["profile"] == "work"
    assert e["os"] == "macos"
    assert e["modules"] == ["core", "dev"]
    assert set(e) == {"profile", "os", "directory", "modules", "archive"}
    pkg = pkg_dir(e)
    assert pkg.is_dir()
    assert os.path.realpath(pkg).startswith(os.path.realpath(out))
    assert archive_path(e).is_file()
    assert os.path.realpath(archive_path(e)).startswith(os.path.realpath(out))
    assert all_files(pkg) == {"dev/editorconfig"}
    assert not (pkg / "core").exists()
    assert (pkg / "dev" / "editorconfig").read_text() == "root = true\n"
    dest = os.path.normpath(str(home) + "/.editorconfig")
    assert dry_lines(pkg) == [
        "[rig] install_package brew coreutils",
        "[rig] set_preference Disable dock auto-rearranging",
        f"[rig] link dev/editorconfig {dest}",
        "[rig] install_runtime pyenv python 3.11.2",
        "[rig] install_plugin pyenv pyenv-virtualenv",
        "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
    ]
    # dry-run does nothing
    assert not os.path.lexists(dest)


def test_no_release_no_archive_field(rig, tree, tmp_path):
    write_example(tree)
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "macos", "--profile", "work", "--output", out)
    assert r.code == 0, (r.stdout, r.stderr)
    e = r.out_json()["packages"][0]
    assert "archive" not in e
    assert set(e) == {"profile", "os", "directory", "modules"}


def _extract(archive, dest):
    dest.mkdir()
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tf:
            tf.extractall(dest)
    elif zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)
    else:
        shutil.unpack_archive(str(archive), str(dest))


def test_release_archive_reproduces_package(rig, tree, tmp_path):
    write_example(tree)
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "macos", "--profile", "work", "--output", out, "--release")
    assert r.code == 0, (r.stdout, r.stderr)
    e = r.out_json()["packages"][0]
    pkg = pkg_dir(e)
    ex = tmp_path / "extracted"
    _extract(archive_path(e), ex)
    inst_name = installer(pkg).name
    # locate the extracted package root (archive may or may not include a top dir)
    cands = [p.parent for p in ex.rglob(inst_name) if p.is_file()]
    assert cands, list(ex.rglob("*"))
    root = cands[0]
    assert (root / "dev" / "editorconfig").read_text() == "root = true\n"
    expected = {p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.is_file()}
    got = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    assert got == expected


# ---------------------------------------------------------------------------
# Profile selection
# ---------------------------------------------------------------------------

def test_all_leaf_profiles_sorted(rig, tree, tmp_path):
    for n in ("core", "dev", "media", "work-apps"):
        tree(f"{n}/module.yaml", MOD)
    tree("manifest.yaml", MAN + """\
profiles:
  minimal:
    modules: [core]
  work:
    extends: minimal
    modules: [work-apps, dev]
  personal:
    extends: minimal
    modules: [media, dev]
""")
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "linux", "--output", out)
    assert r.code == 0, (r.stdout, r.stderr)
    pk = r.out_json()["packages"]
    assert [p["profile"] for p in pk] == ["personal", "work"]
    assert pk[0]["modules"] == ["core", "media", "dev"]
    assert pk[1]["modules"] == ["core", "work-apps", "dev"]
    assert all(p["os"] == "linux" for p in pk)
    dirs = {os.path.realpath(pkg_dir(p)) for p in pk}
    assert len(dirs) == 2
    for p in pk:
        assert pkg_dir(p).is_dir()
        installer(pkg_dir(p))


def test_no_manifest_default_profile(rig, tree, tmp_path):
    tree("b/module.yaml", MOD + "actions:\n  - type: copy\n    source: f\n    destination: /tmp/never-rig-b\n")
    tree("b/f", "B\n")
    tree("a/module.yaml", MOD + deps("b"))
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "linux", "--output", out)
    assert r.code == 0, (r.stdout, r.stderr)
    pk = r.out_json()["packages"]
    assert len(pk) == 1
    assert pk[0]["profile"] == "default"
    assert pk[0]["os"] == "linux"
    assert pk[0]["modules"] == ["b", "a"]
    pkg = pkg_dir(pk[0])
    assert all_files(pkg) == {"b/f"}
    assert dry_lines(pkg) == ["[rig] copy b/f /tmp/never-rig-b"]


def test_os_filter_applies(rig, tree, tmp_path):
    tree("mac/module.yaml", MOD + "os:\n  name: macos\n  package_manager: brew\n  packages: [wget]\n")
    tree("lin/module.yaml", MOD + "os:\n  name: linux\n  package_manager: apt\n  packages: [curl, bash]\n  applications: [vlc]\n")
    tree("lin/dock.yaml", DOCK_HDR + "items: [a]\n")
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "linux", "--output", out)
    assert r.code == 0, (r.stdout, r.stderr)
    e = r.out_json()["packages"][0]
    assert e["modules"] == ["lin"]
    assert dry_lines(pkg_dir(e)) == [
        "[rig] install_package apt bash",
        "[rig] install_package apt curl",
        "[rig] install_application apt vlc",
    ]


# ---------------------------------------------------------------------------
# Package contents / dry-run formats
# ---------------------------------------------------------------------------

def test_contents_and_all_dry_run_formats(rig, tree, home, tmp_path):
    tree("shell/module.yaml", MOD + """\
os:
  name: macos
  package_manager: brew
  applications: [iterm2]
actions:
  - type: link
    source: zshrc
    destination: ~/zshrc
    hidden: true
  - type: copy
    source: data.json
    destination: ~/conf/data.json
  - type: run
    source: setup.sh
  - type: copy
    source: "*"
    destination: ~/all/
""")
    tree("shell/zshrc", "export X=1\n")
    tree("shell/data.json", '{"plain": true}\n')
    tree("shell/setup.sh", "echo hi\n")
    tree("shell/dock.yaml", DOCK_HDR + "items: [Safari, Mail, Notes]\n")
    tree("lang/ruby/env.yaml", ENV_HDR + """\
environments:
  - language: ruby
    versions: ["3.2.0"]
    manager: {name: rbenv}
""")
    tree("lang/ruby/module.yaml", MOD + "actions:\n  - type: link\n    source: gemrc\n    destination: ~/.gemrc\n")
    tree("lang/ruby/gemrc", "gem: --no-doc\n")
    tree("empty/module.yaml", MOD)
    tree("empty/stuff.txt", "unreferenced\n")
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "macos", "--output", out)
    assert r.code == 0, (r.stdout, r.stderr)
    e = r.out_json()["packages"][0]
    assert e["modules"] == ["empty", "lang/ruby", "shell"]
    pkg = pkg_dir(e)
    assert all_files(pkg) == {
        "lang/ruby/gemrc", "shell/zshrc", "shell/data.json", "shell/setup.sh",
    }
    assert not (pkg / "empty").exists()
    assert not (pkg / "shell" / "module.yaml").exists()
    assert not (pkg / "shell" / "dock.yaml").exists()
    h = os.path.normpath(str(home))
    assert dry_lines(pkg) == [
        f"[rig] link lang/ruby/gemrc {h}/.gemrc",
        "[rig] install_runtime rbenv ruby 3.2.0",
        "[rig] install_application brew iterm2",
        f"[rig] link shell/zshrc {h}/.zshrc",
        f"[rig] copy shell/data.json {h}/conf/data.json",
        "[rig] run shell/setup.sh",
        f"[rig] copy shell/setup.sh {h}/all/setup.sh",
        f"[rig] copy shell/zshrc {h}/all/zshrc",
        "[rig] configure_dock 3 items",
    ]


def test_dry_run_from_other_cwd_and_absolute_path(rig, tree, home, tmp_path):
    write_example(tree)
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "macos", "--profile", "work", "--output", out)
    assert r.code == 0, (r.stdout, r.stderr)
    pkg = pkg_dir(r.out_json()["packages"][0])
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert dry_lines(pkg, cwd=elsewhere) == dry_lines(pkg)


def test_build_does_not_execute_and_dry_run_does_not_execute(rig, tree, home, tmp_path):
    marker = tmp_path / "marker"
    tree("m/module.yaml", MOD + """\
actions:
  - type: run
    source: go.sh
  - type: copy
    source: f
    destination: ~/copied
""")
    tree("m/go.sh", f"#!/bin/bash\ntouch '{marker}'\n")
    tree("m/f", "F\n")
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "linux", "--output", out)
    assert r.code == 0, (r.stdout, r.stderr)
    assert not marker.exists()
    assert not (home / "copied").exists()
    pkg = pkg_dir(r.out_json()["packages"][0])
    assert dry_lines(pkg) == ["[rig] run m/go.sh", f"[rig] copy m/f {os.path.normpath(str(home))}/copied"]
    assert not marker.exists()
    assert not (home / "copied").exists()


# ---------------------------------------------------------------------------
# Normal execution (file actions only)
# ---------------------------------------------------------------------------

def test_normal_execution_link_copy_run(rig, tree, home, tmp_path):
    marker = tmp_path / "marker.txt"
    tree("m/module.yaml", MOD + """\
actions:
  - type: link
    source: linked.txt
    destination: ~/deep/a/linked.txt
  - type: copy
    source: copied.txt
    destination: ~/deep/b/copied.txt
  - type: run
    source: script.sh
""")
    tree("m/linked.txt", "LINKED\n")
    tree("m/copied.txt", "COPIED\n")
    # non-executable text script: must still be run (directly or via a shell)
    tree("m/script.sh", f"echo ran > '{marker}'\n")
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "linux", "--output", out)
    assert r.code == 0, (r.stdout, r.stderr)
    pkg = pkg_dir(r.out_json()["packages"][0])
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    proc = run_installer(pkg, cwd=elsewhere, home=home)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    link = home / "deep" / "a" / "linked.txt"
    assert link.is_symlink()
    assert os.path.realpath(link) == os.path.realpath(pkg / "m" / "linked.txt")
    assert link.read_text() == "LINKED\n"
    cp = home / "deep" / "b" / "copied.txt"
    assert cp.is_file() and not cp.is_symlink()
    assert cp.read_text() == "COPIED\n"
    assert marker.read_text().strip() == "ran"


# ---------------------------------------------------------------------------
# Overwrite behavior
# ---------------------------------------------------------------------------

def _two_profile_tree(tree):
    tree("a/module.yaml", MOD + "actions:\n  - type: copy\n    source: fa\n    destination: /tmp/never-rig-a\n")
    tree("a/fa", "A1\n")
    tree("b/module.yaml", MOD + "actions:\n  - type: copy\n    source: fb\n    destination: /tmp/never-rig-b\n")
    tree("b/fb", "B1\n")
    tree("manifest.yaml", MAN + "profiles:\n  pa:\n    modules: [a]\n  pb:\n    modules: [b]\n")


def test_rebuild_overwrites_and_leaves_others(rig, tree, tmp_path):
    _two_profile_tree(tree)
    out = tmp_path / "build"
    r1 = rig("build", tree.base, "--os", "linux", "--profile", "pa", "--output", out, "--release")
    assert r1.code == 0, r1.stderr
    ea = r1.out_json()["packages"][0]
    r2 = rig("build", tree.base, "--os", "linux", "--profile", "pb", "--output", out)
    assert r2.code == 0, r2.stderr
    eb = r2.out_json()["packages"][0]
    assert os.path.realpath(pkg_dir(ea)) != os.path.realpath(pkg_dir(eb))
    # other profile's package left untouched
    assert (pkg_dir(ea) / "a" / "fa").read_text() == "A1\n"
    assert archive_path(ea).is_file()
    # rebuild pa with changed content overwrites
    (tree.base / "a" / "fa").write_text("A2\n")
    r3 = rig("build", tree.base, "--os", "linux", "--profile", "pa", "--output", out)
    assert r3.code == 0, r3.stderr
    assert (pkg_dir(r3.out_json()["packages"][0]) / "a" / "fa").read_text() == "A2\n"
    assert (pkg_dir(eb) / "b" / "fb").read_text() == "B1\n"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

def test_missing_os_flag(rig, tree, tmp_path):
    tree("a/module.yaml", MOD)
    out = tmp_path / "build"
    r = rig("build", tree.base, "--output", out)
    assert r.code == 1
    assert r.err_json() == {"error": "missing_flag", "details": "--os is required for build"}
    assert not out.exists() or not any(out.iterdir())


def test_unknown_profile_no_artifacts(rig, tree, tmp_path):
    _two_profile_tree(tree)
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "linux", "--profile", "nope", "--output", out)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'nope'"
    assert not out.exists() or not any(out.iterdir())


def test_no_manifest_with_profile(rig, tree, tmp_path):
    tree("a/module.yaml", MOD)
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "linux", "--profile", "x", "--output", out)
    assert r.code == 1
    assert r.err_json()["error"] == "no_manifest"
    assert not out.exists() or not any(out.iterdir())


def test_invalid_profile_first_alphabetical_and_existing_untouched(rig, tree, tmp_path):
    _two_profile_tree(tree)
    out = tmp_path / "build"
    r0 = rig("build", tree.base, "--os", "linux", "--profile", "pa", "--output", out)
    assert r0.code == 0, r0.stderr
    before = (pkg_dir(r0.out_json()["packages"][0]) / "a" / "fa")
    tree("manifest.yaml", MAN + """\
profiles:
  pa:
    modules: [a]
  zz:
    modules: [b, ghost2]
  mm:
    modules: [ghost1]
""")
    (tree.base / "a" / "fa").write_text("CHANGED\n")
    r = rig("build", tree.base, "--os", "linux", "--output", out)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "mm"
    assert err["missing_modules"] == ["ghost1"]
    assert before.read_text() == "A1\n"


def test_circular_inheritance(rig, tree, tmp_path):
    tree("a/module.yaml", MOD)
    tree("manifest.yaml", MAN + "profiles:\n  x:\n    extends: y\n    modules: [a]\n  y:\n    extends: x\n    modules: [a]\n")
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "linux", "--profile", "x", "--output", out)
    assert r.code == 1
    assert r.err_json()["error"] == "circular_inheritance"
    assert not out.exists() or not any(out.iterdir())


def test_validation_failed(rig, tree, tmp_path):
    tree("a/module.yaml", 'version: "2"\nschema: "module"\n')
    r = rig("build", tree.base, "--os", "linux", "--output", tmp_path / "build")
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


def test_conflict(rig, tree, tmp_path):
    tree("a/module.yaml", MOD + "actions:\n  - type: link\n    source: f\n    destination: /tmp/rig-same\n")
    tree("a/f", "x")
    tree("b/module.yaml", MOD + "actions:\n  - type: copy\n    source: g\n    destination: /tmp/rig-same\n")
    tree("b/g", "y")
    r = rig("build", tree.base, "--os", "linux", "--output", tmp_path / "build")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert err["conflicts"][0]["destination"] == "/tmp/rig-same"


def test_missing_dependency(rig, tree, tmp_path):
    tree("a/module.yaml", MOD + deps("ghost"))
    r = rig("build", tree.base, "--os", "linux", "--output", tmp_path / "build")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "a", "missing": "ghost"}


def test_circular_dependency_before_conflict(rig, tree, tmp_path):
    tree("a/module.yaml", MOD + deps("b") + "actions:\n  - type: link\n    source: f\n    destination: /tmp/rig-same\n")
    tree("a/f", "x")
    tree("b/module.yaml", MOD + deps("a") + "actions:\n  - type: link\n    source: g\n    destination: /tmp/rig-same\n")
    tree("b/g", "y")
    r = rig("build", tree.base, "--os", "linux", "--output", tmp_path / "build")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "circular_dependency"
    assert err["cycle"][0] == err["cycle"][-1]


def test_file_not_found_before_dependency_error(rig, tree, tmp_path):
    tree("a/module.yaml", MOD + deps("ghost") + "actions:\n  - type: link\n    source: missing\n    destination: /tmp/rig-x\n")
    r = rig("build", tree.base, "--os", "linux", "--output", tmp_path / "build")
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_build_does_not_require_external_tools(rig, tree, tmp_path):
    tree("a/module.yaml", MOD + "os:\n  name: linux\n  package_manager: yum\n  packages: [definitely-not-a-real-pkg-xyz]\n")
    tree("a/env.yaml", ENV_HDR + """\
environments:
  - language: nodejs
    versions: ["20.1.0"]
    manager:
      name: asdf
      plugins:
        - name: asdf-venv
          virtual_environments:
            - {version: "20.1.0", name: envx}
""")
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "linux", "--output", out)
    assert r.code == 0, (r.stdout, r.stderr)
    assert dry_lines(pkg_dir(r.out_json()["packages"][0])) == [
        "[rig] install_package yum definitely-not-a-real-pkg-xyz",
        "[rig] install_runtime asdf nodejs 20.1.0",
        "[rig] install_plugin asdf asdf-venv",
        "[rig] create_virtual_env asdf asdf-venv envx",
    ]
