"""QA round 1 regressions for the `build` command."""
import os
import subprocess
from pathlib import Path

import pytest

from conftest import write
from test_build import (RUN_TIMEOUT, build_ok, extract, installer, manifest, module,
                        pkg_dir)


# ------------------------------------------------- profile name collisions

COLLIDING_PROFILES = {
    # Profile names that differ but look alike once "sanitized" for a filename.
    "alpha": "alpha",
    "alpha release": "alpha",
    "alpha_release": "beta",
    "alpha/release": "gamma",
    "alpha-release": "delta",
}


def _collision_tree(root):
    for mod in sorted(set(COLLIDING_PROFILES.values())):
        module(root, mod, {"actions": [
            {"type": "link", "source": "%s.txt" % mod, "destination": "~/%s.txt" % mod}]},
            files={"%s.txt" % mod: "content of %s\n" % mod})
    manifest(root, {name: {"modules": [mod]} for name, mod in COLLIDING_PROFILES.items()})


def _find_pkg_root(dest):
    """Directory inside an extracted archive that holds the installer."""
    if any(p.is_file() for p in dest.iterdir()):
        return dest
    subdirs = [p for p in dest.iterdir() if p.is_dir()]
    assert len(subdirs) == 1, subdirs
    return subdirs[0]


def _module_files(base):
    base = Path(base)
    return {p.relative_to(base).as_posix() for p in base.rglob("*")
            if p.is_file() and p.parent != base}


def test_build_profile_name_collisions_do_not_overwrite(env, tmp_path):
    root, home = env
    _collision_tree(root)
    out = tmp_path / "out"
    data = build_ok(root, home, "--os", "linux", "--output", out, "--release")
    entries = data["packages"]
    assert [e["profile"] for e in entries] == sorted(COLLIDING_PROFILES)

    dirs = [str(pkg_dir(e)) for e in entries]
    archives = [str(Path(e["archive"]).resolve()) for e in entries]
    assert len(set(dirs)) == len(dirs), dirs
    assert len(set(archives)) == len(archives), archives
    assert not set(dirs) & set(archives)

    for i, entry in enumerate(entries):
        mod = COLLIDING_PROFILES[entry["profile"]]
        assert entry["modules"] == [mod]
        pkg = pkg_dir(entry)
        assert _module_files(pkg) == {"%s/%s.txt" % (mod, mod)}, entry
        assert (pkg / mod / ("%s.txt" % mod)).read_text() == "content of %s\n" % mod

        dest = tmp_path / ("extract-%d" % i)
        extract(Path(entry["archive"]), dest)
        base = _find_pkg_root(dest)
        assert _module_files(base) == {"%s/%s.txt" % (mod, mod)}, entry
        assert (base / mod / ("%s.txt" % mod)).read_text() == "content of %s\n" % mod


def test_build_single_profile_does_not_clobber_similarly_named_profile(env, tmp_path):
    root, home = env
    _collision_tree(root)
    out = tmp_path / "out"
    first = build_ok(root, home, "--os", "linux", "--profile", "alpha release",
                     "--output", out, "--release")["packages"][0]
    pkg_a = pkg_dir(first)
    archive_a = Path(first["archive"])
    archive_bytes = archive_a.read_bytes()

    second = build_ok(root, home, "--os", "linux", "--profile", "alpha_release",
                      "--output", out, "--release")["packages"][0]
    assert pkg_dir(second) != pkg_a
    assert Path(second["archive"]).resolve() != archive_a.resolve()
    assert _module_files(pkg_a) == {"alpha/alpha.txt"}
    assert archive_a.read_bytes() == archive_bytes
    assert _module_files(pkg_dir(second)) == {"beta/beta.txt"}


# ------------------------------------------------- pyenv runtime/plugin/venv execution

FAKE_PYENV = r'''#!/usr/bin/env bash
# Minimal pyenv stub: records calls, supports only install/virtualenv/versions.
echo "pyenv $*" >> "$RIG_FAKE_LOG"
case "$1" in
  install) exit 0 ;;
  virtualenv) exit 0 ;;
  versions) exit 0 ;;
  *) echo "pyenv stub: unsupported command '$1'" >&2; exit 1 ;;
esac
'''

FAKE_GIT = r'''#!/usr/bin/env bash
echo "git $*" >> "$RIG_FAKE_LOG"
if [ "$1" = "clone" ]; then
  for last; do :; done
  mkdir -p "$last"
  touch "$last/.cloned"
fi
exit 0
'''


def _pyenv_tree(root):
    module(root, "py")
    write(root / "py" / "environments.json", {
        "version": "1", "schema": "environments",
        "environments": [{
            "language": "python", "versions": ["3.11.2"],
            "manager": {"name": "pyenv", "plugins": [{
                "name": "pyenv-virtualenv",
                "virtual_environments": [{"name": "default-3.11", "version": "3.11.2"}],
            }]},
        }],
    })


@pytest.mark.parametrize("with_pyenv_root", [True, False], ids=["PYENV_ROOT", "default-root"])
def test_install_script_executes_pyenv_runtime_plugin_and_venv(env, tmp_path, with_pyenv_root):
    root, home = env
    _pyenv_tree(root)
    data = build_ok(root, home, "--os", "linux", "--output", tmp_path / "out")
    pkg = pkg_dir(data["packages"][0])
    inst = installer(pkg)

    bindir = tmp_path / "fakebin"
    write(bindir / "pyenv", FAKE_PYENV)
    write(bindir / "git", FAKE_GIT)
    for name in ("pyenv", "git"):
        os.chmod(bindir / name, 0o755)
    log = tmp_path / "calls.log"
    log.write_text("")

    env_ = dict(os.environ)
    env_["HOME"] = str(home)
    env_["PATH"] = str(bindir) + os.pathsep + env_.get("PATH", "")
    env_["RIG_FAKE_LOG"] = str(log)
    env_.pop("PYENV_ROOT", None)
    if with_pyenv_root:
        pyenv_root = tmp_path / "pyenv-root"
        env_["PYENV_ROOT"] = str(pyenv_root)
    else:
        pyenv_root = home / ".pyenv"

    p = subprocess.run(["./" + inst.name], capture_output=True, text=True, timeout=RUN_TIMEOUT,
                       env=env_, cwd=str(pkg), stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr
    calls = log.read_text().splitlines()
    install = [c for c in calls if c.startswith("pyenv install") and "3.11.2" in c]
    venv = [c for c in calls if c.startswith("pyenv virtualenv")]
    assert install, calls
    assert venv and "3.11.2" in venv[0] and "default-3.11" in venv[0], calls
    assert calls.index(install[0]) < calls.index(venv[0])
    assert (pyenv_root / "plugins" / "pyenv-virtualenv").is_dir(), calls
