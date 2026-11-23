"""QA round 3: the generated installer must execute the pyenv runtime, plugin and
virtual-env steps against the plugin directory pyenv itself reports (`pyenv root`),
not a hard-coded ~/.pyenv guess. Strict stubs exit 88 on anything unexpected."""
import os
import subprocess

from conftest import write
from test_qa_round1_build import _abs, _build, mod

# pyenv stub: `pyenv root` reports $FAKE_PYENV_ROOT (PYENV_ROOT is unset);
# `virtualenv` requires the pyenv-virtualenv plugin to be present under that root.
PYENV_STUB = r'''#!/bin/sh
echo "pyenv $*" >> "$RIG_LOG"
case "$1" in
  root)
    echo "$FAKE_PYENV_ROOT"
    exit 0 ;;
  install)
    [ $# -eq 2 ] || exit 88
    exit 0 ;;
  virtualenv)
    [ $# -eq 3 ] || exit 88
    [ -d "$FAKE_PYENV_ROOT/plugins/pyenv-virtualenv" ] || exit 88
    exit 0 ;;
  *) exit 88 ;;
esac
'''

# git stub: only accepts cloning into the plugin dir under pyenv's reported root.
GIT_STUB = r'''#!/bin/sh
echo "git $*" >> "$RIG_LOG"
[ "$1" = clone ] || exit 88
[ $# -eq 3 ] || exit 88
[ "$3" = "$FAKE_PYENV_ROOT/plugins/pyenv-virtualenv" ] || exit 88
mkdir -p "$3" || exit 88
exit 0
'''


def test_install_script_uses_pyenv_reported_root_for_plugin(rig, cfgdir, tmp_path, home):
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
    fake_root = (tmp_path / "pyenv-root").resolve()
    env = dict(os.environ)
    env.pop("PYENV_ROOT", None)
    env["HOME"] = str(home)
    env["FAKE_PYENV_ROOT"] = str(fake_root)
    env["RIG_LOG"] = str(log)
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    proc = subprocess.run(["./" + inst.name], capture_output=True, text=True, timeout=30,
                          env=env, cwd=str(pkg), stdin=subprocess.DEVNULL)
    calls = log.read_text().splitlines() if log.exists() else []
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr, calls)
    assert "pyenv install 3.11.2" in calls, calls
    assert (fake_root / "plugins" / "pyenv-virtualenv").is_dir(), calls
    assert not (home / ".pyenv" / "plugins" / "pyenv-virtualenv").exists(), calls
    assert "pyenv virtualenv 3.11.2 default-3.11" in calls, calls
