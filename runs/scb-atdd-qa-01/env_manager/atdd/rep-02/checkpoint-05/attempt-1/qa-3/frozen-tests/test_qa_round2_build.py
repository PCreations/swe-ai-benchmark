"""QA round 2: generated installer must run pyenv runtime/plugin/virtualenv steps
with plain, canonical pyenv/git command spellings (strict stubs exit 88 otherwise)."""
import os
import subprocess

import pytest

from conftest import write
from test_qa_round1_build import _abs, _build, mod

STRICT_PYENV_STUB = r'''#!/bin/sh
echo "pyenv $*" >> "$RIG_LOG"
case "$1" in
  install)
    [ $# -eq 2 ] || exit 88
    case "$2" in -*) exit 88 ;; esac
    exit 0 ;;
  virtualenv)
    [ $# -eq 3 ] || exit 88
    exit 0 ;;
  root)
    echo "${PYENV_ROOT:-$HOME/.pyenv}"
    exit 0 ;;
  *) exit 88 ;;
esac
'''

STRICT_GIT_STUB = r'''#!/bin/sh
echo "git $*" >> "$RIG_LOG"
[ "$1" = clone ] || exit 88
[ $# -eq 3 ] || exit 88
mkdir -p "$3" || exit 88
exit 0
'''


@pytest.mark.parametrize("set_root", [True, False], ids=["PYENV_ROOT", "default-root"])
def test_install_script_runs_pyenv_steps_with_plain_commands(rig, cfgdir, tmp_path, home, set_root):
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
    for name, body in (("pyenv", STRICT_PYENV_STUB), ("git", STRICT_GIT_STUB)):
        (bindir / name).write_text(body)
        os.chmod(bindir / name, 0o755)
    log = tmp_path / "calls.log"
    pyenv_root = home / ".pyenv"
    env = dict(os.environ)
    env.pop("PYENV_ROOT", None)
    env["HOME"] = str(home)
    if set_root:
        env["PYENV_ROOT"] = str(pyenv_root)
    env["RIG_LOG"] = str(log)
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    proc = subprocess.run(["./" + inst.name], capture_output=True, text=True, timeout=30,
                          env=env, cwd=str(pkg), stdin=subprocess.DEVNULL)
    calls = log.read_text().splitlines() if log.exists() else []
    assert proc.returncode == 0, (proc.stdout, proc.stderr, calls)
    assert "pyenv install 3.11.2" in calls, calls
    assert (pyenv_root / "plugins" / "pyenv-virtualenv").is_dir(), calls
    assert "pyenv virtualenv 3.11.2 default-3.11" in calls, calls
    order = [c for c in calls if c.startswith(("pyenv install", "git clone", "pyenv virtualenv"))]
    assert [c.split()[1] for c in order] == ["install", "clone", "virtualenv"], calls
