"""Acceptance tests reproducing QA round 1 findings for `build`."""
import os
import stat
import subprocess
from pathlib import Path

from helpers import module, write
from test_build import (ENVS, build_ok, extract_archive, files_of, installer_of,
                        pkg_dir)


def _abs(p, cwd):
    p = Path(p)
    return p if p.is_absolute() else Path(cwd) / p


def collision_tree(base):
    write(base, "manifest.yaml", {"version": "1", "schema": "manifest", "profiles": {
        "a-b": {"modules": ["alpha"]},
        "a/b": {"modules": ["beta"]},
    }})
    write(base, "alpha/config.json", module(actions=[
        {"type": "copy", "source": "alpha.txt", "destination": "~/alpha.txt"}]))
    write(base, "alpha/alpha.txt", "alpha")
    write(base, "beta/config.json", module(actions=[
        {"type": "copy", "source": "beta.txt", "destination": "~/beta.txt"}]))
    write(base, "beta/beta.txt", "beta")


# 1. Release archive must contain the package contents at its root.

def test_release_archive_contents_at_root_and_collision_untouched(tmp_path):
    base = tmp_path / "dots"
    collision_tree(base)
    outdir = tmp_path / "out"
    o1 = build_ok(base, "--os", "macos", "--output", outdir, "--release", cwd=tmp_path)
    entries = {e["profile"]: e for e in o1["packages"]}
    assert sorted(entries) == ["a-b", "a/b"]
    ab = entries["a-b"]
    d_ab = pkg_dir(ab, tmp_path)
    arc_ab = _abs(ab["archive"], tmp_path)
    assert arc_ab.is_file()
    before = {f: (d_ab / f).read_bytes() for f in files_of(d_ab)}
    arc_before = arc_ab.read_bytes()

    o2 = build_ok(base, "--os", "macos", "--profile", "a/b", "--output", outdir,
                  "--release", cwd=tmp_path)
    assert [e["profile"] for e in o2["packages"]] == ["a/b"]
    assert {f: (d_ab / f).read_bytes() for f in files_of(d_ab)} == before
    assert arc_ab.read_bytes() == arc_before

    x = tmp_path / "X"
    x.mkdir()
    extract_archive(arc_ab, x)
    assert (x / "alpha" / "alpha.txt").read_text() == "alpha"
    assert files_of(x) == files_of(d_ab)
    installer_of(x)
    assert not any("beta" in f for f in files_of(x))


# 2. pyenv plugin installation must honour PYENV_ROOT and create plugins dir.

def _stub(path, body):
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def test_pyenv_plugin_install_uses_pyenv_root(tmp_path):
    base = tmp_path / "dots"
    write(base, "dev/envs.json", ENVS)
    home = tmp_path / "home"
    home.mkdir()
    out = build_ok(base, "--os", "macos", "--output", tmp_path / "out",
                   cwd=tmp_path, home=home)
    d = pkg_dir(out["packages"][0], tmp_path)
    inst = installer_of(d).resolve()

    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    _stub(bindir / "pyenv", 'echo "pyenv $*" >> "%s"\nexit 0\n' % log)
    # git stub: the last argument is the clone target; fail unless its
    # parent directory already exists, otherwise create the target.
    _stub(bindir / "git", (
        'echo "git $*" >> "%s"\n'
        'for a in "$@"; do last="$a"; done\n'
        'if [ "$1" != "clone" ]; then exit 0; fi\n'
        'parent="$(dirname "$last")"\n'
        'if [ ! -d "$parent" ]; then echo "no parent $parent" >&2; exit 88; fi\n'
        'mkdir -p "$last"\nexit 0\n') % log)

    root = tmp_path / "pyenv-root"
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PYENV_ROOT"] = str(root)
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    p = subprocess.run([str(inst)], capture_output=True, text=True, timeout=30,
                       cwd=str(d), env=env, stdin=subprocess.DEVNULL)
    calls = log.read_text() if log.exists() else ""
    assert p.returncode == 0, p.stdout + p.stderr + calls
    lines = calls.splitlines()
    assert any(l.startswith("pyenv install") and "3.11.2" in l for l in lines), calls
    assert (root / "plugins" / "pyenv-virtualenv").is_dir(), calls
    assert any(l.startswith("pyenv ") and "3.11.2" in l and "default-3.11" in l
               for l in lines), calls
