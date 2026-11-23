"""Acceptance tests: `build` command (standalone installer packages)."""
import os
import shutil
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from conftest import ROOT, write


def mod(**kw):
    d = {"version": "1", "schema": "module"}
    d.update(kw)
    return d


def manifest(profiles):
    return {"version": "1", "schema": "manifest", "profiles": profiles}


def prefs(*entries):
    return {"version": "1", "schema": "preferences", "preferences": list(entries)}


def pref(name, **kw):
    d = {"name": name, "domain": "com.apple.dock", "key": "k", "value": True,
         "value_type": "bool", "apply_command": "true"}
    d.update(kw)
    return d


SPEC_ENVS = {
    "version": "1", "schema": "environments",
    "environments": [{
        "language": "python", "versions": ["3.11.2"],
        "manager": {"name": "pyenv", "plugins": [{
            "name": "pyenv-virtualenv",
            "virtual_environments": [{"version": "3.11.2", "name": "default-3.11"}],
        }]},
    }],
}


def spec_setup(cfgdir):
    write(cfgdir, "manifest.json", manifest({"work": {"modules": ["core", "dev"]}}))
    write(cfgdir, "core/module.json", mod(os={"name": "macos", "package_manager": "brew",
                                               "packages": ["coreutils"]}))
    write(cfgdir, "core/preferences.json", prefs(
        pref("Disable dock auto-rearranging"),
        pref("Old only", max_version="mojave"),
    ))
    write(cfgdir, "dev/module.json", mod(depends_on=["core"], actions=[
        {"type": "link", "source": "editorconfig", "destination": "~/.editorconfig"},
    ]))
    write(cfgdir, "dev/editorconfig", "root = true\n")
    write(cfgdir, "dev/unused.txt", "not referenced\n")
    write(cfgdir, "dev/environments.json", SPEC_ENVS)


def build_ok(rig, *args):
    r = rig("build", *args)
    assert r.code == 0, (r.stdout, r.stderr)
    return r.out_json()


def build_fail(rig, *args):
    r = rig("build", *args)
    assert r.code == 1, (r.stdout, r.stderr)
    return r.err_json()


def pkg_path(entry, key="directory"):
    p = Path(entry[key])
    if not p.is_absolute():
        p = ROOT / p
    return p.resolve()


def installer(pkg):
    """Return the single executable regular file in the package root."""
    exes = [p for p in pkg.iterdir()
            if p.is_file() and os.access(p, os.X_OK)]
    assert len(exes) == 1, list(pkg.iterdir())
    return exes[0]


def rel_files(base):
    out = {}
    for dirpath, _, files in os.walk(base):
        for f in files:
            p = Path(dirpath) / f
            out[p.relative_to(base).as_posix()] = p.read_bytes()
    return out


def payload_files(pkg):
    """Packaged files other than the root-level installer entrypoint."""
    inst = installer(pkg).name
    return {k: v for k, v in rel_files(pkg).items() if k != inst}


def run_installer(path, home, *args, cwd=None):
    env = dict(os.environ)
    env["HOME"] = str(home)
    return subprocess.run([str(path), *args], capture_output=True, text=True,
                          timeout=30, env=env, cwd=str(cwd or path.parent),
                          stdin=subprocess.DEVNULL)


def dry_lines(path, home, cwd=None):
    proc = run_installer(path, home, "--dry-run", cwd=cwd)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return [l for l in proc.stdout.splitlines() if l.strip()]


# --------------------------------------------------------------- spec example


def test_spec_example_stdout_and_layout(rig, cfgdir, tmp_path):
    spec_setup(cfgdir)
    out = tmp_path / "out"
    res = build_ok(rig, cfgdir, "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", out)
    assert list(res) == ["packages"]
    assert len(res["packages"]) == 1
    p = res["packages"][0]
    assert p["profile"] == "work"
    assert p["os"] == "macos"
    assert p["modules"] == ["core", "dev"]
    assert "archive" not in p
    pkg = pkg_path(p)
    assert pkg.is_dir()
    assert out.resolve() in pkg.parents
    installer(pkg)
    assert payload_files(pkg) == {"dev/editorconfig": b"root = true\n"}
    assert not (pkg / "core").exists()


def test_spec_example_dry_run(rig, cfgdir, tmp_path, home):
    spec_setup(cfgdir)
    res = build_ok(rig, cfgdir, "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", tmp_path / "out")
    inst = installer(pkg_path(res["packages"][0]))
    assert dry_lines(inst, home) == [
        "[rig] install_package brew coreutils",
        "[rig] set_preference Disable dock auto-rearranging",
        f"[rig] link dev/editorconfig {home}/.editorconfig",
        "[rig] install_runtime pyenv python 3.11.2",
        "[rig] install_plugin pyenv pyenv-virtualenv",
        "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
    ]
    # nothing executed
    assert list(home.iterdir()) == []


def test_dry_run_without_os_version_includes_all_prefs(rig, cfgdir, tmp_path, home):
    spec_setup(cfgdir)
    res = build_ok(rig, cfgdir, "--os", "macos", "--profile", "work",
                   "--output", tmp_path / "out")
    lines = dry_lines(installer(pkg_path(res["packages"][0])), home)
    assert "[rig] set_preference Old only" in lines
    assert len(lines) == 7


def test_dry_run_from_other_cwd_with_absolute_path(rig, cfgdir, tmp_path, home):
    spec_setup(cfgdir)
    res = build_ok(rig, cfgdir, "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", tmp_path / "out")
    inst = installer(pkg_path(res["packages"][0])).resolve()
    other = tmp_path / "elsewhere"
    other.mkdir()
    lines = dry_lines(inst, home, cwd=other)
    assert f"[rig] link dev/editorconfig {home}/.editorconfig" in lines
    assert list(other.iterdir()) == []


# ------------------------------------------------------------- errors / flags


def test_missing_os_flag(rig, cfgdir, tmp_path):
    write(cfgdir, "core/module.json", mod())
    out = tmp_path / "out"
    err = build_fail(rig, cfgdir, "--output", out)
    assert err == {"error": "missing_flag", "details": "--os is required for build"}
    assert not out.exists() or list(out.iterdir()) == []


def test_unknown_profile_no_artifacts(rig, cfgdir, tmp_path):
    spec_setup(cfgdir)
    out = tmp_path / "out"
    err = build_fail(rig, cfgdir, "--os", "macos", "--profile", "nope", "--output", out)
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'nope'"
    assert not out.exists() or list(out.iterdir()) == []


def test_no_manifest_with_profile(rig, cfgdir, tmp_path):
    write(cfgdir, "core/module.json", mod())
    out = tmp_path / "out"
    err = build_fail(rig, cfgdir, "--os", "linux", "--profile", "work", "--output", out)
    assert err["error"] == "no_manifest"
    assert not out.exists() or list(out.iterdir()) == []


def test_invalid_profile_first_alphabetical_among_leaves(rig, cfgdir, tmp_path):
    write(cfgdir, "manifest.json", manifest({
        "base": {"modules": ["core"]},
        "zed": {"extends": "base", "modules": ["zmissing"]},
        "beta": {"extends": "base", "modules": ["bmissing"]},
        "alpha": {"extends": "base", "modules": ["core"]},
    }))
    write(cfgdir, "core/module.json", mod())
    out = tmp_path / "out"
    err = build_fail(rig, cfgdir, "--os", "linux", "--output", out)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "beta"
    assert err["missing_modules"] == ["bmissing"]
    # no package for the valid profile 'alpha' either
    assert not out.exists() or list(out.iterdir()) == []


def test_circular_inheritance(rig, cfgdir, tmp_path):
    write(cfgdir, "manifest.json", manifest({
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "a", "modules": ["core"]},
    }))
    write(cfgdir, "core/module.json", mod())
    out = tmp_path / "out"
    err = build_fail(rig, cfgdir, "--os", "linux", "--profile", "a", "--output", out)
    assert err["error"] == "circular_inheritance"
    assert not out.exists() or list(out.iterdir()) == []


def test_validation_failed(rig, cfgdir, tmp_path):
    write(cfgdir, "core/module.json", {"version": "2", "schema": "module"})
    err = build_fail(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    assert err["error"] == "validation_failed"


def test_conflict(rig, cfgdir, tmp_path):
    write(cfgdir, "a/module.json", mod(actions=[{"type": "copy", "source": "f", "destination": "/opt/x"}]))
    write(cfgdir, "b/module.json", mod(actions=[{"type": "link", "source": "f", "destination": "/opt/x"}]))
    write(cfgdir, "a/f", "a")
    write(cfgdir, "b/f", "b")
    err = build_fail(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    assert err["error"] == "conflict"
    assert err["conflicts"][0]["destination"] == "/opt/x"


def test_missing_dependency(rig, cfgdir, tmp_path):
    write(cfgdir, "a/module.json", mod(depends_on=["ghost"]))
    err = build_fail(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    assert err == {"error": "missing_dependency", "module": "a", "missing": "ghost"}


def test_circular_dependency(rig, cfgdir, tmp_path):
    write(cfgdir, "a/module.json", mod(depends_on=["b"]))
    write(cfgdir, "b/module.json", mod(depends_on=["a"]))
    err = build_fail(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    assert err["error"] == "circular_dependency"


def test_error_order_file_not_found_first(rig, cfgdir, tmp_path):
    write(cfgdir, "a/module.json", mod(depends_on=["ghost"], actions=[
        {"type": "copy", "source": "missing", "destination": "/opt/x"}]))
    write(cfgdir, "b/module.json", mod(actions=[{"type": "copy", "source": "f", "destination": "/opt/y"}]))
    write(cfgdir, "c/module.json", mod(actions=[{"type": "copy", "source": "f", "destination": "/opt/y"}]))
    write(cfgdir, "b/f", "b")
    write(cfgdir, "c/f", "c")
    err = build_fail(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    assert err["error"] == "file_not_found"


def test_error_order_dependency_before_conflict(rig, cfgdir, tmp_path):
    write(cfgdir, "a/module.json", mod(depends_on=["ghost"]))
    write(cfgdir, "b/module.json", mod(actions=[{"type": "copy", "source": "f", "destination": "/opt/y"}]))
    write(cfgdir, "c/module.json", mod(actions=[{"type": "copy", "source": "f", "destination": "/opt/y"}]))
    write(cfgdir, "b/f", "b")
    write(cfgdir, "c/f", "c")
    err = build_fail(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    assert err["error"] == "missing_dependency"


# ----------------------------------------------------------- profile selection


def test_default_builds_leaf_profiles_sorted(rig, cfgdir, tmp_path):
    write(cfgdir, "manifest.json", manifest({
        "minimal": {"modules": ["core"]},
        "work": {"extends": "minimal", "modules": ["dev", "work-apps"]},
        "personal": {"extends": "minimal", "modules": ["media", "dev"]},
    }))
    for m in ("core", "dev", "work-apps", "media"):
        write(cfgdir, f"{m}/module.json", mod())
    res = build_ok(rig, cfgdir, "--os", "macos", "--output", tmp_path / "out")
    pk = res["packages"]
    assert [p["profile"] for p in pk] == ["personal", "work"]
    assert pk[0]["modules"] == ["core", "media", "dev"]
    assert pk[1]["modules"] == ["core", "dev", "work-apps"]
    assert all(p["os"] == "macos" for p in pk)
    dirs = {pkg_path(p) for p in pk}
    assert len(dirs) == 2
    for d in dirs:
        assert d.is_dir()
        installer(d)


def test_no_manifest_default_profile(rig, cfgdir, tmp_path, home):
    write(cfgdir, "b/module.json", mod(depends_on=["a"], os={"name": "linux"}))
    write(cfgdir, "a/module.json", mod())
    write(cfgdir, "mac/module.json", mod(os={"name": "macos"}))
    res = build_ok(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    assert len(res["packages"]) == 1
    p = res["packages"][0]
    assert p["profile"] == "default"
    assert p["os"] == "linux"
    assert p["modules"] == ["a", "b"]


def test_modules_in_plan_order_with_auto_deps(rig, cfgdir, tmp_path):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": ["zeta", "app"]}}))
    write(cfgdir, "app/module.json", mod(depends_on=["lib"]))
    write(cfgdir, "lib/module.json", mod())
    write(cfgdir, "zeta/module.json", mod())
    res = build_ok(rig, cfgdir, "--os", "linux", "--profile", "p", "--output", tmp_path / "out")
    assert res["packages"][0]["modules"] == ["zeta", "lib", "app"]


# ------------------------------------------------------------ package content


def test_only_referenced_files_copied(rig, cfgdir, tmp_path, home):
    write(cfgdir, "m/module.json", mod(actions=[
        {"type": "copy", "source": "conf/settings.json", "destination": "~/settings.json"},
        {"type": "run", "source": "setup.sh"},
        {"type": "link", "source": "data.yaml", "destination": "~/data.yaml"},
    ]))
    write(cfgdir, "m/conf/settings.json", '{"a": 1}')
    write(cfgdir, "m/setup.sh", "echo hi\n")
    write(cfgdir, "m/data.yaml", "x: 1\n")
    write(cfgdir, "m/extra.txt", "nope")
    write(cfgdir, "empty/module.json", mod())
    write(cfgdir, "empty/notes.txt", "nope")
    res = build_ok(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    pkg = pkg_path(res["packages"][0])
    assert payload_files(pkg) == {
        "m/conf/settings.json": b'{"a": 1}',
        "m/setup.sh": b"echo hi\n",
        "m/data.yaml": b"x: 1\n",
    }
    assert not (pkg / "empty").exists()
    assert dry_lines(installer(pkg), home) == [
        f"[rig] copy m/conf/settings.json {home}/settings.json",
        "[rig] run m/setup.sh",
        f"[rig] link m/data.yaml {home}/data.yaml",
    ]


def test_wildcard_and_nested_module(rig, cfgdir, tmp_path, home):
    write(cfgdir, "tools/git/module.json", mod(actions=[
        {"type": "link", "source": "*", "destination": "~/", "hidden": True},
    ]))
    write(cfgdir, "tools/git/gitconfig", "g")
    write(cfgdir, "tools/git/gitignore", "i")
    res = build_ok(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    p = res["packages"][0]
    assert p["modules"] == ["tools/git"]
    pkg = pkg_path(p)
    assert payload_files(pkg) == {"tools/git/gitconfig": b"g", "tools/git/gitignore": b"i"}
    assert dry_lines(installer(pkg), home) == [
        f"[rig] link tools/git/gitconfig {home}/.gitconfig",
        f"[rig] link tools/git/gitignore {home}/.gitignore",
    ]


def test_os_filter_excludes_modules_and_dock(rig, cfgdir, tmp_path, home):
    write(cfgdir, "mac/module.json", mod(os={"name": "macos"}, actions=[
        {"type": "copy", "source": "f", "destination": "/opt/f"}]))
    write(cfgdir, "mac/f", "f")
    write(cfgdir, "ui/dock.json", {"version": "1", "schema": "dock", "os": "macos",
                                   "items": ["/Applications/A.app", "/Applications/B.app"]})
    write(cfgdir, "lin/module.json", mod(os={"name": "linux", "package_manager": "apt",
                                              "packages": ["git"], "applications": ["vlc"]}))
    res = build_ok(rig, cfgdir, "--os", "linux", "--output", tmp_path / "lin-out")
    assert res["packages"][0]["modules"] == ["lin"]
    pkg = pkg_path(res["packages"][0])
    assert payload_files(pkg) == {}
    assert dry_lines(installer(pkg), home) == [
        "[rig] install_package apt git",
        "[rig] install_application apt vlc",
    ]
    res = build_ok(rig, cfgdir, "--os", "macos", "--output", tmp_path / "mac-out")
    assert res["packages"][0]["modules"] == ["mac", "ui"]
    lines = dry_lines(installer(pkg_path(res["packages"][0])), home)
    assert lines == ["[rig] copy mac/f /opt/f", "[rig] configure_dock 2 items"]


def test_build_does_not_execute_actions(rig, cfgdir, tmp_path, home):
    marker = tmp_path / "marker"
    write(cfgdir, "m/module.json", mod(actions=[{"type": "run", "source": "s.sh"}]))
    write(cfgdir, "m/s.sh", f"#!/bin/sh\ntouch '{marker}'\n")
    write(cfgdir, "m/preferences.json", prefs(pref("P", apply_command=f"touch '{marker}'")))
    build_ok(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    assert not marker.exists()
    assert list(home.iterdir()) == []


# ------------------------------------------------------------ normal execution


def test_normal_execution_link_copy_run_portable(rig, cfgdir, tmp_path, home):
    write(cfgdir, "dev/module.json", mod(actions=[
        {"type": "link", "source": "editorconfig", "destination": "~/.config/ed/editorconfig"},
        {"type": "copy", "source": "gitconfig", "destination": "~/deep/dir/gitconfig"},
        {"type": "run", "source": "setup.sh"},
    ]))
    write(cfgdir, "dev/editorconfig", "root = true\n")
    write(cfgdir, "dev/gitconfig", "[user]\n")
    write(cfgdir, "dev/setup.sh", 'echo ran > "$HOME/ran.txt"\n')
    res = build_ok(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    pkg = pkg_path(res["packages"][0])
    # move the package elsewhere and remove the original sources
    moved = tmp_path / "moved" / "pkg"
    shutil.copytree(pkg, moved, symlinks=True)
    shutil.rmtree(cfgdir)
    other = tmp_path / "cwd"
    other.mkdir()
    inst = installer(moved).resolve()
    proc = run_installer(inst, home, cwd=other)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    link = home / ".config/ed/editorconfig"
    assert link.is_symlink()
    assert os.path.realpath(link) == os.path.realpath(moved / "dev/editorconfig")
    copied = home / "deep/dir/gitconfig"
    assert copied.is_file() and not copied.is_symlink()
    assert copied.read_text() == "[user]\n"
    assert (home / "ran.txt").read_text().strip() == "ran"


def test_normal_execution_set_preference_check(rig, cfgdir, tmp_path, home):
    (home / "state").write_text("on")
    write(cfgdir, "p/preferences.json", prefs(
        pref("Already set", check_command='cat "$HOME/state"', expected_state="on",
             apply_command='touch "$HOME/applied1"'),
        pref("Needs set", check_command='cat "$HOME/state"', expected_state="off",
             apply_command='touch "$HOME/applied2"'),
        pref("No check", apply_command='touch "$HOME/applied3"'),
    ))
    res = build_ok(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    inst = installer(pkg_path(res["packages"][0]))
    assert dry_lines(inst, home) == [
        "[rig] set_preference Already set",
        "[rig] set_preference Needs set",
        "[rig] set_preference No check",
    ]
    assert not (home / "applied2").exists()
    proc = run_installer(inst, home)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert not (home / "applied1").exists()
    assert (home / "applied2").exists()
    assert (home / "applied3").exists()


# ----------------------------------------------------------- overwrite/release


def test_rebuild_overwrites_and_keeps_other_packages(rig, cfgdir, tmp_path):
    write(cfgdir, "manifest.json", manifest({"a": {"modules": ["m"]}, "b": {"modules": ["n"]}}))
    write(cfgdir, "m/module.json", mod(actions=[{"type": "copy", "source": "f", "destination": "/opt/f"}]))
    write(cfgdir, "n/module.json", mod(actions=[{"type": "copy", "source": "g", "destination": "/opt/g"}]))
    write(cfgdir, "m/f", "v1")
    write(cfgdir, "n/g", "g1")
    out = tmp_path / "out"
    res = build_ok(rig, cfgdir, "--os", "linux", "--output", out)
    by = {p["profile"]: pkg_path(p) for p in res["packages"]}
    assert set(by) == {"a", "b"}
    write(cfgdir, "m/f", "v2")
    write(cfgdir, "n/g", "g2")
    res2 = build_ok(rig, cfgdir, "--os", "linux", "--profile", "a", "--output", out)
    assert [p["profile"] for p in res2["packages"]] == ["a"]
    a2 = pkg_path(res2["packages"][0])
    assert (a2 / "m/f").read_text() == "v2"
    assert (by["b"] / "n/g").read_text() == "g1"
    # a linux build is untouched by a later macos build of the same profile
    res3 = build_ok(rig, cfgdir, "--os", "macos", "--profile", "a", "--output", out)
    assert (a2 / "m/f").read_text() == "v2"
    installer(a2)
    assert pkg_path(res3["packages"][0]) != a2


def _extract(archive, dest):
    dest.mkdir()
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest)
            for info in z.infolist():
                mode = (info.external_attr >> 16) & 0o777
                if mode:
                    os.chmod(dest / info.filename, mode)
    else:
        assert tarfile.is_tarfile(archive), archive
        with tarfile.open(archive) as t:
            t.extractall(dest, filter="tar")
    return dest


def test_release_archive(rig, cfgdir, tmp_path, home):
    spec_setup(cfgdir)
    out = tmp_path / "out"
    res = build_ok(rig, cfgdir, "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", out, "--release")
    p = res["packages"][0]
    assert "archive" in p
    archive = pkg_path(p, "archive")
    assert archive.is_file()
    assert out.resolve() in archive.parents
    pkg = pkg_path(p)
    expected = rel_files(pkg)
    ex = _extract(archive, tmp_path / "extracted")
    # the archive may contain the package files at the top or in one folder
    candidates = [ex] + [d for d in ex.rglob("*") if d.is_dir()]
    match = [c for c in candidates if rel_files(c) == expected]
    assert match, (rel_files(ex), expected)
    root = match[0]
    inst = installer(root)
    assert dry_lines(inst, home) == dry_lines(installer(pkg), home)


def test_release_overwrites_archive(rig, cfgdir, tmp_path):
    write(cfgdir, "m/module.json", mod(actions=[{"type": "copy", "source": "f", "destination": "/opt/f"}]))
    write(cfgdir, "m/f", "v1")
    out = tmp_path / "out"
    r1 = build_ok(rig, cfgdir, "--os", "linux", "--output", out, "--release")
    write(cfgdir, "m/f", "v2")
    r2 = build_ok(rig, cfgdir, "--os", "linux", "--output", out, "--release")
    archive = pkg_path(r2["packages"][0], "archive")
    assert archive == pkg_path(r1["packages"][0], "archive")
    ex = _extract(archive, tmp_path / "ex")
    found = [p for p in ex.rglob("f") if p.is_file()]
    assert len(found) == 1 and found[0].read_text() == "v2"
