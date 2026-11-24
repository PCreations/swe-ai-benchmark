"""QA round 1 regressions for the `build` command."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import write
from test_build import MOD, MAN, ENVS, abspath, build_ok, extract, installer_of, snapshot

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")


# --------------------------------------------------------------------------
# Profile name collisions: building one profile must not clobber the outputs
# of similarly named profiles, and each release archive must reproduce its
# package contents when extracted.
# --------------------------------------------------------------------------

PROFILES = ["alpha", "alpha-release", "alpha-linux", "alpha-package"]


def collision_tree(tree):
    for n in PROFILES:
        write(tree, f"{n}/module.yaml", MOD + f"""actions:
  - type: copy
    source: {n}.txt
    destination: ~/{n}.txt
""")
        write(tree, f"{n}/{n}.txt", f"{n}\n")
    body = "".join(f"  {n}:\n    modules: [{n}]\n" for n in PROFILES)
    write(tree, "manifest.yaml", MAN + "profiles:\n" + body)


def test_build_profile_name_collisions_do_not_overwrite(home, tree, tmp_path):
    collision_tree(tree)
    out = tmp_path / "out"
    results = {}
    for n in PROFILES:
        res = build_ok(home, tmp_path, tree, "--os", "linux", "--profile", n,
                       "--output", out, "--release")
        assert [p["profile"] for p in res["packages"]] == [n]
        results[n] = res["packages"][0]

    dirs = {abspath(tmp_path, p["directory"]) for p in results.values()}
    archives = {abspath(tmp_path, p["archive"]) for p in results.values()}
    assert len(dirs) == len(PROFILES)
    assert len(archives) == len(PROFILES)

    for n, p in results.items():
        pkg = abspath(tmp_path, p["directory"])
        assert (pkg / n / f"{n}.txt").read_text() == f"{n}\n"
        installer_of(pkg)
        want = snapshot(pkg)
        ex = tmp_path / f"{n}-extract"
        ex.mkdir()
        extract(abspath(tmp_path, p["archive"]), ex)
        # extracting the archive reproduces the package contents
        assert (ex / n / f"{n}.txt").read_text() == f"{n}\n"
        assert snapshot(ex) == want


def test_build_all_profiles_release_archives_extract_to_package_contents(home, tree, tmp_path):
    collision_tree(tree)
    out = tmp_path / "out"
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--output", out, "--release")
    assert [p["profile"] for p in res["packages"]] == sorted(PROFILES)
    for p in res["packages"]:
        n = p["profile"]
        pkg = abspath(tmp_path, p["directory"])
        ex = tmp_path / f"{n}-ex"
        ex.mkdir()
        extract(abspath(tmp_path, p["archive"]), ex)
        assert (ex / n / f"{n}.txt").read_text() == f"{n}\n"
        assert snapshot(ex) == snapshot(pkg)


# --------------------------------------------------------------------------
# pyenv plugin + virtualenv execution with stub tools
# --------------------------------------------------------------------------

def make_stubs(bindir, log):
    bindir.mkdir()
    pyenv = bindir / "pyenv"
    # minimal stub: logs every invocation, prints nothing, succeeds
    pyenv.write_text(f'#!/usr/bin/env bash\necho "pyenv $*" >> "{log}"\nexit 0\n')
    pyenv.chmod(0o755)
    git = bindir / "git"
    git.write_text(f'''#!/usr/bin/env bash
echo "git $*" >> "{log}"
if [ "$1" = clone ]; then
  dest="${{@: -1}}"
  mkdir -p "$dest" && echo plugin > "$dest/README"
fi
exit 0
''')
    git.chmod(0o755)


def pyenv_tree(tree):
    write(tree, "py/module.yaml", MOD)
    write(tree, "py/environments.yaml", ENVS + """environments:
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


def run_install(pkg, home, env_extra, drop=()):
    env = dict(os.environ)
    for k in ("PYENV_ROOT",) + tuple(drop):
        env.pop(k, None)
    env["HOME"] = str(home)
    env.update(env_extra)
    return subprocess.run(["./" + installer_of(pkg).name], capture_output=True,
                          text=True, timeout=30, env=env, cwd=str(pkg),
                          stdin=subprocess.DEVNULL)


@pytest.mark.parametrize("use_pyenv_root", [False, True])
def test_install_script_pyenv_plugin_and_virtualenv(home, tree, tmp_path, use_pyenv_root):
    pyenv_tree(tree)
    res = build_ok(home, tmp_path, tree, "--os", "linux", "--output", tmp_path / "o")
    pkg = abspath(tmp_path, res["packages"][0]["directory"])
    log = tmp_path / "calls.log"
    bindir = tmp_path / "bin"
    make_stubs(bindir, log)
    extra = {"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}"}
    if use_pyenv_root:
        root = tmp_path / "pyroot"
        extra["PYENV_ROOT"] = str(root)
    else:
        root = home / ".pyenv"
    proc = run_install(pkg, home, extra)
    assert proc.returncode == 0, proc.stderr
    assert (root / "plugins" / "pyenv-virtualenv").is_dir(), (proc.stderr, log.read_text())
    calls = log.read_text().splitlines()
    assert any(c.startswith("pyenv install") and "3.11.2" in c for c in calls), calls
    assert any(c.startswith("pyenv virtualenv") and "3.11.2" in c and "default-3.11" in c
               for c in calls), calls
