"""QA round 1 acceptance tests for `build` (release archives, pyenv execution)."""
import os
import subprocess
import tarfile
import zipfile
from pathlib import Path

from conftest import ROOT, write


def mod(**kw):
    d = {"version": "1", "schema": "module"}
    d.update(kw)
    return d


def _abs(p):
    p = Path(p)
    return (p if p.is_absolute() else ROOT / p).resolve()


def _build(rig, *args):
    r = rig("build", *args)
    assert r.code == 0, (r.stdout, r.stderr)
    return r.out_json()


def _extract(archive, dest):
    dest.mkdir()
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest)
    else:
        assert tarfile.is_tarfile(archive), archive
        with tarfile.open(archive) as t:
            t.extractall(dest, filter="tar")
    return dest


def _files(base):
    out = {}
    for dirpath, _, files in os.walk(base):
        for f in files:
            p = Path(dirpath) / f
            out[p.relative_to(base).as_posix()] = p.read_bytes()
    return out


def test_release_archives_reproduce_package_and_profiles_do_not_collide(rig, cfgdir, tmp_path):
    # Profile names chosen so that naive "<profile>-release"/"<profile>-package"
    # style naming could collide between profiles.
    write(cfgdir, "manifest.json", {"version": "1", "schema": "manifest", "profiles": {
        "alpha": {"modules": ["alpha"]},
        "alpha-release": {"modules": ["beta"]},
        "alpha-package": {"modules": ["gamma"]},
    }})
    write(cfgdir, "alpha/module.json", mod(actions=[
        {"type": "copy", "source": "alpha.txt", "destination": "/opt/rig/alpha.txt"}]))
    write(cfgdir, "alpha/alpha.txt", "alpha\n")
    write(cfgdir, "beta/module.json", mod(actions=[
        {"type": "copy", "source": "beta.txt", "destination": "/opt/rig/beta.txt"}]))
    write(cfgdir, "beta/beta.txt", "beta\n")
    write(cfgdir, "gamma/module.json", mod(actions=[
        {"type": "copy", "source": "gamma.txt", "destination": "/opt/rig/gamma.txt"}]))
    write(cfgdir, "gamma/gamma.txt", "gamma\n")
    out = tmp_path / "out"
    res = _build(rig, cfgdir, "--os", "linux", "--output", out, "--release")
    pkgs = {p["profile"]: p for p in res["packages"]}
    assert sorted(pkgs) == ["alpha", "alpha-package", "alpha-release"]
    dirs = {name: _abs(p["directory"]) for name, p in pkgs.items()}
    archives = {name: _abs(p["archive"]) for name, p in pkgs.items()}
    assert len(set(dirs.values())) == 3
    assert len(set(archives.values())) == 3
    expected_module = {"alpha": "alpha", "alpha-release": "beta", "alpha-package": "gamma"}
    for name, module in expected_module.items():
        assert (dirs[name] / module / f"{module}.txt").read_text() == f"{module}\n"
        assert archives[name].is_file()
        ex = _extract(archives[name], tmp_path / f"{name}-extracted")
        # extracting the archive must reproduce the package contents
        got, want = _files(ex), _files(dirs[name])
        assert sorted(got) == sorted(want)
        assert got == want
        assert (ex / module / f"{module}.txt").read_text() == f"{module}\n"


PYENV_STUB = r'''#!/bin/sh
echo "pyenv $*" >> "$RIG_LOG"
case "$1" in
  install)
    shift
    if [ "$1" = "-s" ] || [ "$1" = "--skip-existing" ]; then shift; fi
    [ $# -eq 1 ] || exit 88
    exit 0 ;;
  virtualenv)
    [ $# -eq 3 ] || exit 88
    exit 0 ;;
  *) exit 88 ;;
esac
'''

GIT_STUB = r'''#!/bin/sh
echo "git $*" >> "$RIG_LOG"
if [ "$1" = clone ]; then
  for last; do :; done
  mkdir -p "$last" || exit 88
  exit 0
fi
exit 88
'''


def test_install_script_executes_pyenv_runtime_plugin_and_virtualenv(rig, cfgdir, tmp_path, home):
    write(cfgdir, "py/module.json", mod())
    write(cfgdir, "py/environments.json", {
        "version": "1", "schema": "environments",
        "environments": [{
            "language": "python", "versions": ["3.11.2"],
            "manager": {"name": "pyenv", "plugins": [{
                "name": "pyenv-virtualenv",
                "virtual_environments": [{"version": "3.11.2", "name": "default-3.11"}],
            }]},
        }],
    })
    res = _build(rig, cfgdir, "--os", "linux", "--output", tmp_path / "out")
    pkg = _abs(res["packages"][0]["directory"])
    exes = [p for p in pkg.iterdir() if p.is_file() and os.access(p, os.X_OK)]
    assert len(exes) == 1
    inst = exes[0]

    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("pyenv", PYENV_STUB), ("git", GIT_STUB)):
        (bindir / name).write_text(body)
        os.chmod(bindir / name, 0o755)
    log = tmp_path / "calls.log"
    pyenv_root = home / ".pyenv"
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PYENV_ROOT"] = str(pyenv_root)
    env["RIG_LOG"] = str(log)
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    proc = subprocess.run(["./" + inst.name], capture_output=True, text=True, timeout=30,
                          env=env, cwd=str(pkg), stdin=subprocess.DEVNULL)
    calls = log.read_text().splitlines() if log.exists() else []
    assert proc.returncode == 0, (proc.stdout, proc.stderr, calls)
    assert any(c.startswith("pyenv install") and c.endswith(" 3.11.2") for c in calls), calls
    assert (pyenv_root / "plugins" / "pyenv-virtualenv").is_dir(), calls
    assert "pyenv virtualenv 3.11.2 default-3.11" in calls, calls
