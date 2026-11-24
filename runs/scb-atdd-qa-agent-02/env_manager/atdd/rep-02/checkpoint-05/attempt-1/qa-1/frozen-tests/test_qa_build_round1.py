"""Acceptance tests reproducing QA round 1 findings for `rig build`."""
import os
import stat
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from helpers import RIG, Result

PYENV_ENVS = {
    "version": "1", "schema": "environments",
    "environments": [
        {"language": "python", "versions": ["3.11.2"],
         "manager": {"name": "pyenv", "plugins": [
             {"name": "pyenv-virtualenv", "virtual_environments": [
                 {"version": "3.11.2", "name": "default-3.11"}]}]}},
    ],
}


@pytest.fixture
def work(tmp_path):
    w = Path(os.path.realpath(tmp_path)) / "work"
    w.mkdir()
    return w


def build(cwd, *args, home):
    env = dict(os.environ)
    env["HOME"] = str(home)
    proc = subprocess.run(
        [sys.executable, str(RIG), "build", *[str(a) for a in args]],
        capture_output=True, text=True, timeout=30, env=env, cwd=str(cwd),
    )
    r = Result(proc)
    assert r.code == 0, r.stderr
    return r.out_json()


def resolve(p, cwd):
    p = Path(p)
    return p if p.is_absolute() else Path(cwd) / p


def installer(pdir):
    exes = [p for p in pdir.iterdir() if p.is_file() and os.access(p, os.X_OK)]
    assert len(exes) == 1, list(pdir.iterdir())
    return exes[0]


def write_stub(bindir, name, body):
    p = bindir / name
    p.write_text("#!/bin/sh\n"
                 'echo "' + name + ' $*" >> "$RIG_TEST_LOG"\n' + body + "exit 0\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def make_stubs(work):
    bindir = work / "bin"
    bindir.mkdir()
    # Generic stand-in: logs its arguments, prints nothing.
    write_stub(bindir, "pyenv", "")
    write_stub(bindir, "pyenv-virtualenv", "")
    # git clone stand-in: creates the target directory (without creating
    # missing parents, like a plain mkdir) and fails if that is impossible.
    write_stub(bindir, "git",
               'if [ "$1" = "clone" ]; then\n'
               '  for a in "$@"; do last="$a"; done\n'
               '  mkdir "$last" || exit 1\n'
               'fi\n')
    return bindir


def run_pyenv_install(tree, work, pyenv_root):
    tree.write("dev/environments.yaml", PYENV_ENVS)
    home = work / "home"
    home.mkdir()
    out = work / "out"
    payload = build(work, tree.root, "--os", "macos", "--output", out, home=home)
    assert len(payload["packages"]) == 1, payload
    pdir = resolve(payload["packages"][0]["directory"], work)
    inst = installer(pdir)
    bindir = make_stubs(work)
    log = work / "log.txt"
    log.write_text("")
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    env["RIG_TEST_LOG"] = str(log)
    env.pop("PYENV_ROOT", None)
    if pyenv_root is not None:
        env["PYENV_ROOT"] = str(pyenv_root)
    proc = subprocess.run(["./" + inst.name], cwd=str(pdir), env=env,
                          capture_output=True, text=True, timeout=30,
                          stdin=subprocess.DEVNULL)
    return proc, log.read_text().splitlines(), home


def check_pyenv_effects(proc, lines, plugin_dir):
    assert proc.returncode == 0, proc.stderr
    assert plugin_dir.is_dir(), (plugin_dir, lines)
    pyenv_lines = [l.split()[1:] for l in lines if l.split()[:1] == ["pyenv"]]
    assert any(a[:1] == ["install"] and "3.11.2" in a for a in pyenv_lines), lines
    venv = [l.split() for l in lines
            if "virtualenv" in l and "3.11.2" in l.split() and "default-3.11" in l.split()]
    assert venv, lines


def test_pyenv_plugin_installed_under_pyenv_root(tree, work):
    root = work / "custom-pyenv-root"
    proc, lines, _ = run_pyenv_install(tree, work, root)
    check_pyenv_effects(proc, lines, root / "plugins" / "pyenv-virtualenv")


def test_pyenv_plugin_installed_under_default_root(tree, work):
    proc, lines, home = run_pyenv_install(tree, work, None)
    check_pyenv_effects(proc, lines, home / ".pyenv" / "plugins" / "pyenv-virtualenv")


# ---------------------------------------------------------------------------
# release archive layout / profile-name collisions
# ---------------------------------------------------------------------------

def extract(archive, dest):
    dest.mkdir()
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tf:
            tf.extractall(dest)  # trusted: produced by the program under test
    elif zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)
    else:
        raise AssertionError(f"unrecognized archive format: {archive}")


def snapshot(p):
    if p.is_file():
        return p.read_bytes()
    return {q.relative_to(p).as_posix(): q.read_bytes()
            for q in sorted(p.rglob("*")) if q.is_file()}


def collision_tree(tree):
    tree.write("alpha/alpha.txt", "alpha")
    tree.mod("alpha/module.yaml", actions=[
        {"type": "copy", "source": "alpha.txt", "destination": "/tmp/rig-alpha.txt"}])
    tree.write("beta/beta.txt", "beta")
    tree.mod("beta/module.yaml", actions=[
        {"type": "copy", "source": "beta.txt", "destination": "/tmp/rig-beta.txt"}])
    tree.write("manifest.json", {"version": "1", "schema": "manifest", "profiles": {
        "a-b": {"modules": ["alpha"]}, "a/b": {"modules": ["beta"]}}})


def test_release_archive_has_contents_at_root(tree, work):
    collision_tree(tree)
    out = work / "out"
    payload = build(work, tree.root, "--os", "macos", "--output", out, "--release",
                    home=work)
    pkgs = {p["profile"]: p for p in payload["packages"]}
    assert set(pkgs) == {"a-b", "a/b"}, payload
    ab = pkgs["a-b"]
    pdir = resolve(ab["directory"], work)
    x = work / "X"
    extract(resolve(ab["archive"], work), x)
    assert (x / "alpha" / "alpha.txt").read_text() == "alpha"
    assert not (x / "beta").exists()
    inst = installer(pdir)
    assert (x / inst.name).is_file()
    assert snapshot(x) == snapshot(pdir)


def test_build_other_profile_leaves_collision_profile_untouched(tree, work):
    collision_tree(tree)
    out = work / "out"
    payload = build(work, tree.root, "--os", "macos", "--output", out, "--release",
                    home=work)
    ab = {p["profile"]: p for p in payload["packages"]}["a-b"]
    pdir = resolve(ab["directory"], work)
    arc = resolve(ab["archive"], work)
    assert pdir.parent.resolve() == out.resolve()
    assert arc.parent.resolve() == out.resolve()
    before_dir, before_arc = snapshot(pdir), snapshot(arc)

    payload2 = build(work, tree.root, "--os", "macos", "--output", out, "--release",
                     "--profile", "a/b", home=work)
    assert [p["profile"] for p in payload2["packages"]] == ["a/b"]
    assert pdir.is_dir() and arc.is_file()
    assert snapshot(pdir) == before_dir
    assert snapshot(arc) == before_arc

    x = work / "X"
    extract(arc, x)
    assert (x / "alpha" / "alpha.txt").read_text() == "alpha"
    assert not (x / "beta").exists()
