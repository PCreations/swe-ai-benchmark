"""Acceptance tests: `build` command (standalone installer packages)."""
import json
import os
import stat
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from helpers import RIG, module, write

PREFS = {
    "version": "1", "schema": "preferences",
    "preferences": [
        {"name": "Disable dock auto-rearranging", "domain": "com.apple.dock",
         "key": "mru-spaces", "value": False, "value_type": "bool",
         "apply_command": "defaults write com.apple.dock mru-spaces -bool false",
         "min_version": "mojave"},
        {"name": "Old only pref", "domain": "com.apple.finder", "key": "x",
         "value": 1, "value_type": "int", "apply_command": "true",
         "max_version": "high_sierra"},
    ],
}

ENVS = {
    "version": "1", "schema": "environments",
    "environments": [{
        "language": "python", "versions": ["3.11.2"],
        "manager": {"name": "pyenv", "plugins": [
            {"name": "pyenv-virtualenv",
             "virtual_environments": [{"version": "3.11.2", "name": "default-3.11"}]}]},
    }],
}


def rig(*args, cwd, home):
    env = dict(os.environ)
    env["HOME"] = str(home)
    return subprocess.run(
        [sys.executable, str(RIG), *[str(a) for a in args]],
        capture_output=True, text=True, timeout=30, cwd=str(cwd), env=env,
        stdin=subprocess.DEVNULL,
    )


def build_ok(*args, cwd, home="/home/tester"):
    p = rig("build", *args, cwd=cwd, home=home)
    assert p.returncode == 0, p.stdout + p.stderr
    return json.loads(p.stdout)


def build_err(*args, cwd, home="/home/tester"):
    p = rig("build", *args, cwd=cwd, home=home)
    assert p.returncode == 1, p.stdout + p.stderr
    assert p.stdout.strip() == "", p.stdout
    return json.loads(p.stderr)


def pkg_dir(entry, cwd):
    d = Path(entry["directory"])
    if not d.is_absolute():
        d = Path(cwd) / d
    assert d.is_dir(), d
    return d


def installer_of(d):
    exes = [p for p in Path(d).iterdir()
            if p.is_file() and os.access(str(p), os.X_OK)]
    assert len(exes) == 1, list(Path(d).iterdir())
    return exes[0]


def files_of(d):
    return sorted(str(p.relative_to(d)) for p in Path(d).rglob("*") if p.is_file())


def dry_run(d, cwd=None, absolute=True):
    inst = installer_of(d)
    cmd = [str(inst.resolve()) if absolute else "./" + inst.name, "--dry-run"]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                       cwd=str(cwd or d), stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout + p.stderr
    return [l for l in p.stdout.splitlines() if l.strip()]


def spec_tree(base):
    write(base, "manifest.yaml", {"version": "1", "schema": "manifest",
                                  "profiles": {"work": {"modules": ["core", "dev"]}}})
    write(base, "core/config.json", module(os={"name": "macos", "package_manager": "brew",
                                               "packages": ["coreutils"]}))
    write(base, "core/preferences.yaml", PREFS)
    write(base, "core/notes.txt", "not referenced")
    write(base, "dev/config.json", module(
        depends_on=["core"],
        actions=[{"type": "link", "source": "editorconfig", "destination": "~/.editorconfig"}]))
    write(base, "dev/editorconfig", "root = true\n")
    write(base, "dev/unused.txt", "x")
    write(base, "dev/envs.json", ENVS)


SPEC_LINES = [
    "[rig] install_package brew coreutils",
    "[rig] set_preference Disable dock auto-rearranging",
    "[rig] link dev/editorconfig /home/tester/.editorconfig",
    "[rig] install_runtime pyenv python 3.11.2",
    "[rig] install_plugin pyenv pyenv-virtualenv",
    "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
]


def extract_archive(archive, dest):
    archive = str(archive)
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest)
    elif tarfile.is_tarfile(archive):
        with tarfile.open(archive) as t:
            t.extractall(dest)
    else:
        pytest.fail("archive is neither zip nor tar: %s" % archive)


# ---------------------------------------------------------------------------


def test_missing_os_flag(tmp_path):
    spec_tree(tmp_path / "dots")
    err = build_err(tmp_path / "dots", "--output", tmp_path / "out", cwd=tmp_path)
    assert err["error"] == "missing_flag"
    assert err["details"] == "--os is required for build"
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())


def test_spec_example_package(tmp_path):
    spec_tree(tmp_path / "dots")
    out = build_ok(tmp_path / "dots", "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", tmp_path / "build", cwd=tmp_path)
    assert len(out["packages"]) == 1
    e = out["packages"][0]
    assert e["profile"] == "work"
    assert e["os"] == "macos"
    assert e["modules"] == ["core", "dev"]
    assert "archive" not in e
    d = pkg_dir(e, tmp_path)
    assert (tmp_path / "build").resolve() in d.resolve().parents
    inst = installer_of(d)
    assert sorted(files_of(d)) == sorted([inst.name, "dev/editorconfig"])
    assert not (d / "core").exists()
    assert (d / "dev" / "editorconfig").read_text() == "root = true\n"
    assert dry_run(d) == SPEC_LINES


def test_dry_run_does_not_execute_anything(tmp_path):
    spec_tree(tmp_path / "dots")
    home = tmp_path / "home"
    home.mkdir()
    out = build_ok(tmp_path / "dots", "--os", "macos", "--profile", "work",
                   "--output", tmp_path / "build", cwd=tmp_path, home=home)
    d = pkg_dir(out["packages"][0], tmp_path)
    lines = dry_run(d)
    assert "[rig] link dev/editorconfig %s/.editorconfig" % home in lines
    assert not (home / ".editorconfig").exists()
    assert not os.path.lexists(str(home / ".editorconfig"))


def test_dry_run_independent_of_caller_cwd(tmp_path):
    spec_tree(tmp_path / "dots")
    out = build_ok(tmp_path / "dots", "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", tmp_path / "build", cwd=tmp_path)
    d = pkg_dir(out["packages"][0], tmp_path)
    other = tmp_path / "elsewhere"
    other.mkdir()
    assert dry_run(d, cwd=d, absolute=False) == SPEC_LINES
    assert dry_run(d, cwd=other, absolute=True) == SPEC_LINES


def test_release_archive_reproduces_package(tmp_path):
    spec_tree(tmp_path / "dots")
    out = build_ok(tmp_path / "dots", "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", tmp_path / "build", "--release",
                   cwd=tmp_path)
    e = out["packages"][0]
    d = pkg_dir(e, tmp_path)
    arc = Path(e["archive"])
    if not arc.is_absolute():
        arc = tmp_path / arc
    assert arc.is_file()
    ex = tmp_path / "extracted"
    ex.mkdir()
    extract_archive(arc, ex)
    expected = files_of(d)
    # Archive may contain the package directory itself or its contents.
    candidates = [ex] + [p for p in ex.rglob("*") if p.is_dir()]
    match = [c for c in candidates if files_of(c) == expected]
    assert match, (files_of(ex), expected)
    root = match[0]
    assert (root / "dev" / "editorconfig").read_text() == "root = true\n"
    assert dry_run(root) == SPEC_LINES


def test_relative_output_paths(tmp_path):
    spec_tree(tmp_path / "dots")
    out = build_ok("dots", "--os", "macos", "--os-version", "catalina", "--profile", "work",
                   "--output", "build", "--release", cwd=tmp_path)
    e = out["packages"][0]
    d = pkg_dir(e, tmp_path)
    assert (tmp_path / "build").resolve() in d.resolve().parents
    arc = Path(e["archive"])
    if not arc.is_absolute():
        arc = tmp_path / arc
    assert arc.is_file()
    assert (tmp_path / "build").resolve() in arc.resolve().parents
    assert dry_run(d) == SPEC_LINES


def test_default_output_location(tmp_path):
    spec_tree(tmp_path / "dots")
    out = build_ok(tmp_path / "dots", "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", cwd=tmp_path)
    e = out["packages"][0]
    d = pkg_dir(e, tmp_path)
    assert dry_run(d) == SPEC_LINES


def test_no_manifest_default_profile(tmp_path):
    base = tmp_path / "dots"
    write(base, "a/config.json", module(actions=[
        {"type": "copy", "source": "f.txt", "destination": "/etc/f.txt"}]))
    write(base, "a/f.txt", "hi")
    out = build_ok(base, "--os", "linux", "--output", tmp_path / "out", cwd=tmp_path)
    assert len(out["packages"]) == 1
    e = out["packages"][0]
    assert e["profile"] == "default"
    assert e["os"] == "linux"
    assert e["modules"] == ["a"]
    d = pkg_dir(e, tmp_path)
    assert dry_run(d) == ["[rig] copy a/f.txt /etc/f.txt"]


def leaf_tree(base):
    write(base, "manifest.yaml", {"version": "1", "schema": "manifest", "profiles": {
        "minimal": {"modules": ["core"]},
        "work": {"extends": "minimal", "modules": ["work-apps", "dev-tools"]},
        "personal": {"extends": "minimal", "modules": ["media", "dev-tools"]},
    }})
    for m in ("core", "dev-tools", "work-apps", "media"):
        write(base, "%s/config.json" % m, module(actions=[
            {"type": "copy", "source": "%s.txt" % m, "destination": "/opt/%s.txt" % m}]))
        write(base, "%s/%s.txt" % (m, m), m)


def test_all_leaf_profiles_sorted(tmp_path):
    leaf_tree(tmp_path / "dots")
    out = build_ok(tmp_path / "dots", "--os", "linux", "--output", tmp_path / "out",
                   cwd=tmp_path)
    profs = [e["profile"] for e in out["packages"]]
    assert profs == ["personal", "work"]
    by = {e["profile"]: e for e in out["packages"]}
    assert by["work"]["modules"] == ["core", "work-apps", "dev-tools"]
    assert by["personal"]["modules"] == ["core", "media", "dev-tools"]
    dw = pkg_dir(by["work"], tmp_path)
    dp = pkg_dir(by["personal"], tmp_path)
    assert dw.resolve() != dp.resolve()
    assert dry_run(dw) == [
        "[rig] copy core/core.txt /opt/core.txt",
        "[rig] copy work-apps/work-apps.txt /opt/work-apps.txt",
        "[rig] copy dev-tools/dev-tools.txt /opt/dev-tools.txt",
    ]
    assert not (dw / "media").exists()
    assert sorted(f for f in files_of(dp) if "/" in f) == [
        "core/core.txt", "dev-tools/dev-tools.txt", "media/media.txt"]


def test_modules_follow_plan_order_with_deps(tmp_path):
    base = tmp_path / "dots"
    write(base, "rig.json", {"version": "1", "schema": "manifest",
                             "profiles": {"p": {"modules": ["zeta", "alpha"]}}})
    write(base, "zeta/config.json", module())
    write(base, "alpha/config.json", module(depends_on=["zeta"]))
    write(base, "beta/config.json", module())
    out = build_ok(base, "--os", "linux", "--output", tmp_path / "out", cwd=tmp_path)
    assert [e["profile"] for e in out["packages"]] == ["p"]
    assert out["packages"][0]["modules"] == ["zeta", "alpha"]


def test_os_filtering_excludes_modules_and_files(tmp_path):
    base = tmp_path / "dots"
    write(base, "mac/config.json", module(
        os={"name": "macos", "package_manager": "brew", "applications": ["iterm2"]},
        actions=[{"type": "copy", "source": "m.txt", "destination": "/opt/m.txt"}]))
    write(base, "mac/m.txt", "m")
    write(base, "lin/config.json", module(
        os={"name": "linux", "package_manager": "apt", "packages": ["git", "curl"]},
        actions=[{"type": "copy", "source": "l.txt", "destination": "/opt/l.txt"}]))
    write(base, "lin/l.txt", "l")
    out = build_ok(base, "--os", "linux", "--output", tmp_path / "out", cwd=tmp_path)
    e = out["packages"][0]
    assert e["modules"] == ["lin"]
    d = pkg_dir(e, tmp_path)
    assert not (d / "mac").exists()
    assert dry_run(d) == [
        "[rig] install_package apt curl",
        "[rig] install_package apt git",
        "[rig] copy lin/l.txt /opt/l.txt",
    ]
    out = build_ok(base, "--os", "macos", "--output", tmp_path / "out2", cwd=tmp_path)
    d = pkg_dir(out["packages"][0], tmp_path)
    assert dry_run(d) == [
        "[rig] install_application brew iterm2",
        "[rig] copy mac/m.txt /opt/m.txt",
    ]


def test_dock_and_preference_lines(tmp_path):
    base = tmp_path / "dots"
    write(base, "ui/prefs.json", PREFS)
    write(base, "ui/dock.json", {"version": "1", "schema": "dock", "os": "macos",
                                 "items": ["/Applications/A.app", "/Applications/B.app",
                                           "/Applications/C.app"]})
    out = build_ok(base, "--os", "macos", "--os-version", "sierra",
                   "--output", tmp_path / "out", cwd=tmp_path)
    d = pkg_dir(out["packages"][0], tmp_path)
    assert dry_run(d) == [
        "[rig] set_preference Old only pref",
        "[rig] configure_dock 3 items",
    ]
    out = build_ok(base, "--os", "macos", "--output", tmp_path / "out2", cwd=tmp_path)
    d = pkg_dir(out["packages"][0], tmp_path)
    assert dry_run(d) == [
        "[rig] set_preference Disable dock auto-rearranging",
        "[rig] set_preference Old only pref",
        "[rig] configure_dock 3 items",
    ]


def test_only_referenced_files_copied_including_data_files(tmp_path):
    base = tmp_path / "dots"
    write(base, "m/config.json", module(actions=[
        {"type": "copy", "source": "settings.json", "destination": "~/.config/settings.json"},
        {"type": "link", "source": "sub/theme.yml", "destination": "~/.theme.yml"},
        {"type": "run", "source": "setup.sh"},
    ]))
    write(base, "m/settings.json", {"editor": "vim"})
    write(base, "m/sub/theme.yml", "color: blue\n")
    write(base, "m/setup.sh", "echo hi\n")
    write(base, "m/extra.txt", "unreferenced")
    write(base, "m/prefs.yaml", PREFS)
    out = build_ok(base, "--os", "linux", "--output", tmp_path / "out", cwd=tmp_path)
    d = pkg_dir(out["packages"][0], tmp_path)
    inst = installer_of(d)
    assert files_of(d) == sorted([inst.name, "m/settings.json", "m/setup.sh",
                                  "m/sub/theme.yml"])
    assert json.loads((d / "m" / "settings.json").read_text()) == {"editor": "vim"}
    assert dry_run(d) == [
        "[rig] copy m/settings.json /home/tester/.config/settings.json",
        "[rig] link m/sub/theme.yml /home/tester/.theme.yml",
        "[rig] run m/setup.sh",
        "[rig] set_preference Disable dock auto-rearranging",
        "[rig] set_preference Old only pref",
    ]


def test_wildcard_source_files_packaged(tmp_path):
    base = tmp_path / "dots"
    write(base, "shell/config.json", module(actions=[
        {"type": "link", "source": "*", "destination": "~/", "hidden": True}]))
    write(base, "shell/zshrc", "z")
    write(base, "shell/bashrc", "b")
    out = build_ok(base, "--os", "linux", "--output", tmp_path / "out", cwd=tmp_path)
    d = pkg_dir(out["packages"][0], tmp_path)
    inst = installer_of(d)
    assert files_of(d) == sorted([inst.name, "shell/bashrc", "shell/zshrc"])
    assert dry_run(d) == [
        "[rig] link shell/bashrc /home/tester/.bashrc",
        "[rig] link shell/zshrc /home/tester/.zshrc",
    ]


def test_nested_module_structure_preserved(tmp_path):
    base = tmp_path / "dots"
    write(base, "group/inner/config.json", module(actions=[
        {"type": "copy", "source": "a.conf", "destination": "/opt/a.conf"}]))
    write(base, "group/inner/a.conf", "a")
    out = build_ok(base, "--os", "linux", "--output", tmp_path / "out", cwd=tmp_path)
    e = out["packages"][0]
    assert e["modules"] == ["group/inner"]
    d = pkg_dir(e, tmp_path)
    assert (d / "group" / "inner" / "a.conf").read_text() == "a"
    assert dry_run(d) == ["[rig] copy group/inner/a.conf /opt/a.conf"]


def exec_tree(base):
    write(base, "m/config.json", module(actions=[
        {"type": "link", "source": "linked.txt", "destination": "~/deep/dir/linked.txt"},
        {"type": "copy", "source": "copied.txt", "destination": "~/other/copied.txt"},
        {"type": "run", "source": "script.sh"},
    ]))
    write(base, "m/linked.txt", "LINKED\n")
    write(base, "m/copied.txt", "COPIED\n")
    write(base, "m/script.sh", 'echo ran > "$HOME/ran-marker"\n')


def test_build_does_not_execute_actions(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    exec_tree(tmp_path / "dots")
    build_ok(tmp_path / "dots", "--os", "linux", "--output", tmp_path / "out",
             cwd=tmp_path, home=home)
    # Check action effects only: some platforms' interpreters create cache
    # directories (e.g. ~/Library on macOS) under HOME.
    assert not os.path.lexists(str(home / "deep"))
    assert not os.path.lexists(str(home / "other"))
    assert not os.path.lexists(str(home / "ran-marker"))


def test_normal_execution_link_copy_run(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    exec_tree(tmp_path / "dots")
    out = build_ok(tmp_path / "dots", "--os", "linux", "--output", tmp_path / "out",
                   cwd=tmp_path, home=home)
    d = pkg_dir(out["packages"][0], tmp_path)
    inst = installer_of(d).resolve()
    other = tmp_path / "caller"
    other.mkdir()
    env = dict(os.environ)
    env["HOME"] = str(home)
    p = subprocess.run([str(inst)], capture_output=True, text=True, timeout=30,
                       cwd=str(other), env=env, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout + p.stderr
    link = home / "deep" / "dir" / "linked.txt"
    assert link.is_symlink()
    assert link.read_text() == "LINKED\n"
    assert Path(os.path.realpath(str(link))) == (d / "m" / "linked.txt").resolve()
    copied = home / "other" / "copied.txt"
    assert copied.is_file() and not copied.is_symlink()
    assert copied.read_text() == "COPIED\n"
    assert (home / "ran-marker").read_text().strip() == "ran"
    assert list(other.iterdir()) == []


def test_overwrite_and_other_profiles_untouched(tmp_path):
    base = tmp_path / "dots"
    leaf_tree(base)
    outdir = tmp_path / "out"
    o1 = build_ok(base, "--os", "linux", "--profile", "personal", "--output", outdir,
                  "--release", cwd=tmp_path)
    dp = pkg_dir(o1["packages"][0], tmp_path)
    arc_p = Path(o1["packages"][0]["archive"])
    if not arc_p.is_absolute():
        arc_p = tmp_path / arc_p
    before = {f: (dp / f).read_bytes() for f in files_of(dp)}
    arc_before = arc_p.read_bytes()

    o2 = build_ok(base, "--os", "linux", "--profile", "work", "--output", outdir,
                  cwd=tmp_path)
    dw = pkg_dir(o2["packages"][0], tmp_path)
    assert {f: (dp / f).read_bytes() for f in files_of(dp)} == before
    assert arc_p.read_bytes() == arc_before

    write(base, "work-apps/work-apps.txt", "changed")
    o3 = build_ok(base, "--os", "linux", "--profile", "work", "--output", outdir,
                  cwd=tmp_path)
    dw2 = pkg_dir(o3["packages"][0], tmp_path)
    assert (dw2 / "work-apps" / "work-apps.txt").read_text() == "changed"
    assert {f: (dp / f).read_bytes() for f in files_of(dp)} == before


def test_unknown_profile_no_artifacts(tmp_path):
    leaf_tree(tmp_path / "dots")
    err = build_err(tmp_path / "dots", "--os", "linux", "--profile", "nope",
                    "--output", tmp_path / "out", cwd=tmp_path)
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'nope'"
    out = tmp_path / "out"
    assert not out.exists() or list(out.iterdir()) == []


def test_unknown_profile_does_not_overwrite_existing(tmp_path):
    leaf_tree(tmp_path / "dots")
    outdir = tmp_path / "out"
    o = build_ok(tmp_path / "dots", "--os", "linux", "--profile", "work",
                 "--output", outdir, cwd=tmp_path)
    d = pkg_dir(o["packages"][0], tmp_path)
    before = {f: (d / f).read_bytes() for f in files_of(d)}
    build_err(tmp_path / "dots", "--os", "linux", "--profile", "nope",
              "--output", outdir, cwd=tmp_path)
    assert {f: (d / f).read_bytes() for f in files_of(d)} == before


def test_no_manifest_with_profile(tmp_path):
    write(tmp_path / "dots", "a/config.json", module())
    err = build_err(tmp_path / "dots", "--os", "linux", "--profile", "work",
                    "--output", tmp_path / "out", cwd=tmp_path)
    assert err["error"] == "no_manifest"
    assert not (tmp_path / "out").exists() or list((tmp_path / "out").iterdir()) == []


def test_invalid_leaf_profile_alphabetically_first(tmp_path):
    base = tmp_path / "dots"
    write(base, "manifest.yaml", {"version": "1", "schema": "manifest", "profiles": {
        "zeta": {"modules": ["core", "ghost-z"]},
        "beta": {"modules": ["core", "ghost-b"]},
        "alpha": {"modules": ["core"]},
    }})
    write(base, "core/config.json", module())
    err = build_err(base, "--os", "linux", "--output", tmp_path / "out", cwd=tmp_path)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "beta"
    assert err["missing_modules"] == ["ghost-b"]
    out = tmp_path / "out"
    assert not out.exists() or list(out.iterdir()) == []


def test_circular_inheritance(tmp_path):
    base = tmp_path / "dots"
    write(base, "manifest.yaml", {"version": "1", "schema": "manifest", "profiles": {
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "a", "modules": ["core"]},
    }})
    write(base, "core/config.json", module())
    err = build_err(base, "--os", "linux", "--profile", "a",
                    "--output", tmp_path / "out", cwd=tmp_path)
    assert err["error"] == "circular_inheritance"


def test_validation_failure(tmp_path):
    base = tmp_path / "dots"
    write(base, "a/config.json", {"version": "2", "schema": "module"})
    p = rig("build", base, "--os", "linux", "--output", tmp_path / "out",
            cwd=tmp_path, home="/home/tester")
    assert p.returncode == 1
    assert p.stdout.strip() == ""
    json.loads(p.stderr)
    out = tmp_path / "out"
    assert not out.exists() or list(out.iterdir()) == []


def conflict_tree(base):
    write(base, "a/config.json", module(actions=[
        {"type": "copy", "source": "f", "destination": "/opt/same"}]))
    write(base, "a/f", "a")
    write(base, "b/config.json", module(actions=[
        {"type": "link", "source": "g", "destination": "/opt/same"}]))
    write(base, "b/g", "b")


def test_conflict_error(tmp_path):
    conflict_tree(tmp_path / "dots")
    err = build_err(tmp_path / "dots", "--os", "linux", "--output", tmp_path / "out",
                    cwd=tmp_path)
    assert err["error"] == "conflict"
    assert err["conflicts"][0]["destination"] == "/opt/same"


def test_missing_dependency_before_conflict(tmp_path):
    base = tmp_path / "dots"
    conflict_tree(base)
    write(base, "c/config.json", module(depends_on=["ghost"]))
    err = build_err(base, "--os", "linux", "--output", tmp_path / "out", cwd=tmp_path)
    assert err["error"] == "missing_dependency"
    assert err["module"] == "c"
    assert err["missing"] == "ghost"


def test_circular_dependency(tmp_path):
    base = tmp_path / "dots"
    write(base, "x/config.json", module(depends_on=["y"]))
    write(base, "y/config.json", module(depends_on=["x"]))
    err = build_err(base, "--os", "linux", "--output", tmp_path / "out", cwd=tmp_path)
    assert err["error"] == "circular_dependency"


def test_file_not_found_before_dependency_errors(tmp_path):
    base = tmp_path / "dots"
    conflict_tree(base)
    write(base, "c/config.json", module(depends_on=["ghost"], actions=[
        {"type": "copy", "source": "missing.txt", "destination": "/opt/m"}]))
    err = build_err(base, "--os", "linux", "--output", tmp_path / "out", cwd=tmp_path)
    assert err["error"] == "file_not_found"


def test_build_does_not_require_external_tools(tmp_path):
    base = tmp_path / "dots"
    write(base, "m/config.json", module(
        os={"name": "linux", "package_manager": "yum",
            "packages": ["definitely-not-a-real-pkg-xyz"]}))
    write(base, "m/envs.json", {
        "version": "1", "schema": "environments",
        "environments": [{"language": "ruby", "versions": ["3.2.0"],
                          "manager": {"name": "asdf", "plugins": [
                              {"name": "asdf-venv", "virtual_environments": [
                                  {"version": "3.2.0", "name": "rb"}]}]}}]})
    env = dict(os.environ)
    env["HOME"] = "/home/tester"
    env["PATH"] = "/nonexistent-bin"
    p = subprocess.run([sys.executable, str(RIG), "build", str(base), "--os", "linux",
                        "--output", str(tmp_path / "out")],
                       capture_output=True, text=True, timeout=30, cwd=str(tmp_path),
                       env=env, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout + p.stderr
    d = pkg_dir(json.loads(p.stdout)["packages"][0], tmp_path)
    assert dry_run(d) == [
        "[rig] install_package yum definitely-not-a-real-pkg-xyz",
        "[rig] install_runtime asdf ruby 3.2.0",
        "[rig] install_plugin asdf asdf-venv",
        "[rig] create_virtual_env asdf asdf-venv rb",
    ]
