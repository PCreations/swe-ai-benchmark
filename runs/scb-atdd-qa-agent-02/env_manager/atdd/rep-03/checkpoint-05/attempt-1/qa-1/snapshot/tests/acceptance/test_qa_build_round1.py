"""Acceptance tests reproducing QA round 1 findings for the `build` checkpoint."""
import os
from pathlib import Path

import pytest

from conftest import ROOT, write
from test_build import (ENVS, MANIFEST, MOD, all_files, extract, installer_of, ok,
                        pkg_dir, run_installer)


def _abs(p):
    p = Path(p)
    return p if p.is_absolute() else ROOT / p


def _collision_fixture(cfg):
    write(cfg, "alpha/alpha.txt", "alpha")
    write(cfg, "alpha/module.yaml",
          MOD + "actions:\n  - type: copy\n    source: alpha.txt\n"
                "    destination: /tmp/alpha.txt\n")
    write(cfg, "beta/beta.txt", "beta")
    write(cfg, "beta/module.yaml",
          MOD + "actions:\n  - type: copy\n    source: beta.txt\n"
                "    destination: /tmp/beta.txt\n")
    write(cfg, "manifest.yaml", MANIFEST +
          "profiles:\n  a-b:\n    modules: [alpha]\n  a/b:\n    modules: [beta]\n")


def test_release_archive_extracts_package_contents_at_root(rig, cfg, tmp_path):
    _collision_fixture(cfg)
    out = tmp_path / "out"
    res = ok(rig("build", cfg, "--os", "macos", "--output", out, "--release"))
    entry = next(p for p in res["packages"] if p["profile"] == "a-b")
    pkg = pkg_dir(entry)
    inst = installer_of(pkg)

    x = tmp_path / "X"
    extract(_abs(entry["archive"]), x)
    assert (x / "alpha" / "alpha.txt").is_file(), all_files(x)
    assert (x / "alpha" / "alpha.txt").read_text() == "alpha"
    assert (x / inst.name).is_file(), all_files(x)
    assert os.access(x / inst.name, os.X_OK)
    assert not (x / "beta" / "beta.txt").exists()
    assert all_files(x) == all_files(pkg)


def test_profile_name_collision_does_not_overwrite_other_profile(rig, cfg, tmp_path):
    _collision_fixture(cfg)
    out = tmp_path / "out"
    r1 = ok(rig("build", cfg, "--os", "macos", "--output", out, "--release"))
    ab = next(p for p in r1["packages"] if p["profile"] == "a-b")
    ab_dir = pkg_dir(ab)
    ab_archive = _abs(ab["archive"])
    ab_files = {f: (ab_dir / f).read_bytes() for f in all_files(ab_dir)}
    ab_bytes = ab_archive.read_bytes()

    r2 = ok(rig("build", cfg, "--os", "macos", "--profile", "a/b", "--output", out,
                "--release"))
    slash = r2["packages"][0]
    assert slash["profile"] == "a/b"
    assert pkg_dir(slash).resolve() != ab_dir.resolve()
    assert _abs(slash["archive"]).resolve() != ab_archive.resolve()

    assert {f: (ab_dir / f).read_bytes() for f in all_files(ab_dir)} == ab_files
    assert ab_archive.read_bytes() == ab_bytes

    x = tmp_path / "X"
    extract(ab_archive, x)
    assert (x / "alpha" / "alpha.txt").read_text() == "alpha"
    assert not (x / "beta" / "beta.txt").exists()


PYENV_ENVS = ENVS + """
environments:
  - language: python
    versions: ["3.11.2"]
    manager:
      name: pyenv
      plugins:
        - name: pyenv-virtualenv
          virtual_environments:
            - version: "3.11.2"
              name: default-3.11
"""


def _fake_tools(bindir, log):
    bindir.mkdir()
    pyenv = bindir / "pyenv"
    # `pyenv root` prints nothing: installer must not rely on it.
    pyenv.write_text(
        "#!/bin/bash\n"
        f"echo \"pyenv $*\" >> '{log}'\n"
        "case \"$1\" in\n"
        "  root) exit 0 ;;\n"
        "  versions) exit 0 ;;\n"
        "esac\n"
        "exit 0\n")
    git = bindir / "git"
    # Strict fake: the destination's parent must already exist.
    git.write_text(
        "#!/bin/bash\n"
        f"echo \"git $*\" >> '{log}'\n"
        "if [ \"$1\" = clone ]; then\n"
        "  dest=\"${@: -1}\"\n"
        "  mkdir \"$dest\" || exit 128\n"
        "  echo plugin > \"$dest/marker\"\n"
        "fi\n"
        "exit 0\n")
    for f in (pyenv, git):
        f.chmod(0o755)


@pytest.mark.parametrize("use_pyenv_root", [True, False])
def test_pyenv_plugin_runtime_and_virtualenv_execute(rig, cfg, home, tmp_path,
                                                     use_pyenv_root):
    write(cfg, "dev/module.yaml", MOD)
    write(cfg, "dev/environments.yaml", PYENV_ENVS)
    res = ok(rig("build", cfg, "--os", "macos", "--output", tmp_path / "out"))
    pkg = pkg_dir(res["packages"][0])
    inst = installer_of(pkg)

    log = tmp_path / "calls.log"
    bindir = tmp_path / "bin"
    _fake_tools(bindir, log)
    env = {"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
           "HOME": str(home)}
    if use_pyenv_root:
        pyroot = tmp_path / "pyroot" / "nested"
        env["PYENV_ROOT"] = str(pyroot)
    else:
        pyroot = home / ".pyenv"
    assert not pyroot.exists()

    old = os.environ.pop("PYENV_ROOT", None)
    try:
        proc = run_installer("./" + inst.name, pkg, env_extra=env)
    finally:
        if old is not None:
            os.environ["PYENV_ROOT"] = old
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr,
                                  log.read_text() if log.exists() else "")

    assert (pyroot / "plugins" / "pyenv-virtualenv" / "marker").is_file()
    calls = log.read_text().splitlines()
    installs = [c for c in calls if c.startswith("pyenv install") and "3.11.2" in c]
    venvs = [c for c in calls if c.startswith("pyenv virtualenv 3.11.2 default-3.11")]
    assert installs, calls
    assert venvs, calls
    assert calls.index(installs[0]) < calls.index(venvs[0])
