"""QA round 1 regressions for `rig build`."""
import os
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path

from conftest import ROOT

MOD = 'version: "1"\nschema: "module"\n'
MAN = 'version: "1"\nschema: "manifest"\n'
ENV_HDR = 'version: "1"\nschema: "environments"\n'


def _abs(p):
    p = Path(p)
    return p if p.is_absolute() else ROOT / p


def _installer(pkg):
    execs = [p for p in pkg.iterdir()
             if p.is_file() and os.stat(p).st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)]
    assert len(execs) == 1, execs
    return execs[0]


def _extract(archive, dest):
    dest.mkdir(parents=True)
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tf:
            tf.extractall(dest, filter="data")
    else:
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)


def _files(root):
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def test_build_profile_name_collisions_do_not_overwrite_other_profile_outputs(rig, tree, tmp_path):
    # Profile names chosen to collide with naive "<profile>-<os>" naming schemes.
    for name in ("alpha", "beta"):
        tree(f"{name}/module.yaml", MOD + f"actions:\n  - type: copy\n    source: {name}.txt\n"
             f"    destination: /tmp/never-rig-{name}\n")
        tree(f"{name}/{name}.txt", f"{name.upper()}\n")
    tree("manifest.yaml", MAN + "profiles:\n"
         "  alpha:\n    modules: [alpha]\n"
         "  alpha-linux:\n    modules: [beta]\n"
         "  alpha-release:\n    modules: [beta]\n")
    out = tmp_path / "out"
    r1 = rig("build", tree.base, "--os", "linux", "--profile", "alpha", "--output", out, "--release")
    assert r1.code == 0, r1.stderr
    ea = r1.out_json()["packages"][0]
    pkg_a, arc_a = _abs(ea["directory"]), _abs(ea["archive"])
    expected = _files(pkg_a)
    arc_bytes = arc_a.read_bytes()

    for other in ("alpha-linux", "alpha-release"):
        r = rig("build", tree.base, "--os", "linux", "--profile", other, "--output", out, "--release")
        assert r.code == 0, r.stderr
        eo = r.out_json()["packages"][0]
        for k in ("directory", "archive"):
            assert os.path.realpath(_abs(eo[k])) not in (
                os.path.realpath(pkg_a), os.path.realpath(arc_a)), (k, eo)

    # alpha's package and archive untouched
    assert (pkg_a / "alpha" / "alpha.txt").read_text() == "ALPHA\n"
    assert _files(pkg_a) == expected
    assert arc_a.read_bytes() == arc_bytes

    # extracting the archive reproduces the package contents
    ex = tmp_path / "alpha-release"
    _extract(arc_a, ex)
    assert (ex / "alpha" / "alpha.txt").read_text() == "ALPHA\n"
    assert _files(ex) == expected


def test_install_script_executes_runtime_plugin_and_virtual_env_steps_for_pyenv(rig, tree, home, tmp_path):
    tree("py/module.yaml", MOD)
    tree("py/environments.yaml", ENV_HDR + """\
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
""")
    out = tmp_path / "build"
    r = rig("build", tree.base, "--os", "linux", "--output", out)
    assert r.code == 0, (r.stdout, r.stderr)
    pkg = _abs(r.out_json()["packages"][0]["directory"])

    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    # Minimal stubs: pyenv supports only `install` and `virtualenv`; anything else exits 88.
    (bindir / "pyenv").write_text(f"""#!/bin/sh
echo "pyenv $*" >> '{log}'
root="${{PYENV_ROOT:-$HOME/.pyenv}}"
case "$1" in
  install) exit 0 ;;
  virtualenv)
    [ -d "$root/plugins/pyenv-virtualenv" ] || exit 88
    exit 0 ;;
esac
exit 88
""")
    (bindir / "git").write_text(f"""#!/bin/sh
echo "git $*" >> '{log}'
if [ "$1" = clone ]; then
  for last; do :; done
  mkdir -p "$last" || exit 88
  exit 0
fi
exit 88
""")
    for f in ("pyenv", "git"):
        os.chmod(bindir / f, 0o755)

    env = dict(os.environ)
    env.pop("PYENV_ROOT", None)
    env["HOME"] = str(home)
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    proc = subprocess.run(["./" + _installer(pkg).name], cwd=str(pkg), env=env,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, (proc.stdout, proc.stderr, log.read_text() if log.exists() else "")
    calls = log.read_text().splitlines()
    assert any(c.startswith("pyenv install") and "3.11.2" in c for c in calls), calls
    assert (home / ".pyenv" / "plugins" / "pyenv-virtualenv").is_dir()
    assert "pyenv virtualenv 3.11.2 default-3.11" in calls, calls
    i_inst = next(i for i, c in enumerate(calls) if c.startswith("pyenv install"))
    i_venv = calls.index("pyenv virtualenv 3.11.2 default-3.11")
    assert i_inst < i_venv
