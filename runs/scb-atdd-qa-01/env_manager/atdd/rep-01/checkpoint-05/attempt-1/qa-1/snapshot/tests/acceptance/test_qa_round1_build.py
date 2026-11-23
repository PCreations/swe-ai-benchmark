"""QA round 1 regressions for the `build` command."""

import json
import os
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RIG = ROOT / "rig.py"


def _build(home, cwd, *args):
    env = dict(os.environ)
    env["HOME"] = str(home)
    return subprocess.run(
        [sys.executable, str(RIG), "build", *[str(a) for a in args]],
        capture_output=True, text=True, timeout=30, env=env, cwd=str(cwd))


def _abs(p, base):
    p = Path(p)
    return p if p.is_absolute() else base / p


def _installer(pkg):
    exes = [p for p in pkg.iterdir()
            if p.is_file() and os.access(str(p), os.X_OK)]
    assert len(exes) == 1, list(pkg.iterdir())
    return exes[0]


def _extract(archive, dest):
    dest.mkdir(parents=True)
    if tarfile.is_tarfile(str(archive)):
        with tarfile.open(str(archive)) as tf:
            tf.extractall(str(dest))
    else:
        assert zipfile.is_zipfile(str(archive)), archive
        with zipfile.ZipFile(str(archive)) as zf:
            zf.extractall(str(dest))


PROFILES = ["alpha", "alpha-linux", "alpha-macos", "alpha-package",
            "alpha-release"]


def _mod_name(profile):
    return profile.replace("-", "_")


def test_build_profile_name_collisions_do_not_overwrite(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    cfg = tmp_path / "cfg"
    profiles = {}
    for prof in PROFILES:
        m = _mod_name(prof)
        (cfg / m).mkdir(parents=True)
        (cfg / m / "rig.json").write_text(json.dumps({
            "version": "1", "schema": "module",
            "actions": [{"type": "copy", "source": m + ".txt",
                         "destination": "~/%s.txt" % m}]}))
        (cfg / m / (m + ".txt")).write_text(prof + "\n")
        profiles[prof] = {"modules": [m]}
    (cfg / "manifest.json").write_text(json.dumps(
        {"version": "1", "schema": "manifest", "profiles": profiles}))
    out = tmp_path / "out"

    r = _build(home, tmp_path, cfg, "--os", "macos", "--output", out,
               "--release")
    assert r.returncode == 0, r.stderr
    pkgs = json.loads(r.stdout)["packages"]
    assert [p["profile"] for p in pkgs] == sorted(PROFILES)
    dirs = {os.path.realpath(str(_abs(p["directory"], tmp_path))) for p in pkgs}
    arcs = {os.path.realpath(str(_abs(p["archive"], tmp_path))) for p in pkgs}
    assert len(dirs) == len(PROFILES)
    assert len(arcs) == len(PROFILES)
    assert not dirs & arcs

    # Also build the linux target for every profile into the same output
    # directory: it must not clobber any macos artifact.
    r2 = _build(home, tmp_path, cfg, "--os", "linux", "--output", out,
                "--release")
    assert r2.returncode == 0, r2.stderr
    pkgs2 = json.loads(r2.stdout)["packages"]
    dirs2 = {os.path.realpath(str(_abs(p["directory"], tmp_path)))
             for p in pkgs2}
    arcs2 = {os.path.realpath(str(_abs(p["archive"], tmp_path)))
             for p in pkgs2}
    assert not (dirs | arcs) & (dirs2 | arcs2)

    for entry in pkgs + pkgs2:
        prof = entry["profile"]
        m = _mod_name(prof)
        pkg = _abs(entry["directory"], tmp_path)
        files = sorted(p.relative_to(pkg).as_posix()
                       for p in pkg.rglob("*") if p.is_file())
        inst = _installer(pkg).name
        assert files == sorted([inst, "%s/%s.txt" % (m, m)]), (prof, files)
        assert (pkg / m / (m + ".txt")).read_text() == prof + "\n"
        # Extracting the archive must reproduce the package contents.
        dest = tmp_path / "extract" / entry["os"] / (prof + "-release")
        _extract(_abs(entry["archive"], tmp_path), dest)
        assert (dest / m / (m + ".txt")).read_text() == prof + "\n"
        assert (dest / inst).is_file()


FAKE_PYENV = """#!/usr/bin/env bash
echo "pyenv $*" >> "$RIG_TEST_LOG"
case "$1" in
  install) exit 0 ;;
  virtualenv) exit 0 ;;
  *) exit 88 ;;
esac
"""

FAKE_GIT = """#!/usr/bin/env bash
echo "git $*" >> "$RIG_TEST_LOG"
if [ "$1" = "clone" ]; then
  dest="${@: -1}"
  mkdir -p "$dest"
  exit 0
fi
exit 88
"""

ENVS = """\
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


def test_installer_executes_pyenv_runtime_plugin_and_venv(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    cfg = tmp_path / "cfg"
    (cfg / "dev").mkdir(parents=True)
    (cfg / "dev" / "module.yaml").write_text(
        'version: "1"\nschema: "module"\n')
    (cfg / "dev" / "environments.yaml").write_text(ENVS)

    r = _build(home, tmp_path, cfg, "--os", "linux", "--output",
               tmp_path / "out")
    assert r.returncode == 0, r.stderr
    pkg = _abs(json.loads(r.stdout)["packages"][0]["directory"], tmp_path)
    inst = _installer(pkg)

    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("pyenv", FAKE_PYENV), ("git", FAKE_GIT)):
        p = bindir / name
        p.write_text(body)
        p.chmod(0o755)
    log = tmp_path / "log.txt"
    pyenv_root = tmp_path / "pyenv-root"
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PYENV_ROOT"] = str(pyenv_root)
    env["RIG_TEST_LOG"] = str(log)
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")

    dry = subprocess.run([str(inst), "--dry-run"], capture_output=True,
                         text=True, timeout=30, env=env, cwd=str(pkg),
                         stdin=subprocess.DEVNULL)
    assert dry.returncode == 0, dry.stderr
    assert [l for l in dry.stdout.splitlines() if l.strip()] == [
        "[rig] install_runtime pyenv python 3.11.2",
        "[rig] install_plugin pyenv pyenv-virtualenv",
        "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
    ]
    assert not log.exists()

    res = subprocess.run(["./" + inst.name], capture_output=True, text=True,
                         timeout=30, env=env, cwd=str(pkg),
                         stdin=subprocess.DEVNULL)
    assert res.returncode == 0, (res.stdout, res.stderr,
                                 log.read_text() if log.exists() else "")
    calls = log.read_text().splitlines()
    assert any(c.startswith("pyenv install") and c.split()[-1] == "3.11.2"
               for c in calls), calls
    assert (pyenv_root / "plugins" / "pyenv-virtualenv").is_dir(), calls
    assert any(c.split()[:2] == ["pyenv", "virtualenv"]
               and c.split()[-2:] == ["3.11.2", "default-3.11"]
               for c in calls), calls
