"""Acceptance tests: `build` command generating standalone installer packages."""
import os
import shutil
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from conftest import ROOT, write

MOD = 'version: "1"\nschema: "module"\n'
MANIFEST = 'version: "1"\nschema: "manifest"\n'
PREFS = 'version: "1"\nschema: "preferences"\n'
DOCK = 'version: "1"\nschema: "dock"\n'
ENVS = 'version: "1"\nschema: "environments"\n'

CORE_PREFS = PREFS + """
preferences:
  - name: "Disable dock auto-rearranging"
    domain: com.apple.dock
    key: mru-spaces
    value: false
    value_type: bool
    check_command: "defaults read com.apple.dock mru-spaces"
    expected_state: "0"
    apply_command: "defaults write com.apple.dock mru-spaces -bool false"
  - name: "Old only"
    domain: com.example
    key: old
    value: 1
    value_type: int
    max_version: mojave
    apply_command: "defaults write com.example old -int 1"
"""

DEV_ENVS = ENVS + """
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


def spec_example(cfg):
    write(cfg, "core/module.yaml",
          MOD + "os:\n  name: macos\n  package_manager: brew\n  packages:\n    - coreutils\n")
    write(cfg, "core/preferences.yaml", CORE_PREFS)
    write(cfg, "core/unused.txt", "not referenced\n")
    write(cfg, "dev/editorconfig", "root = true\n")
    write(cfg, "dev/notes.txt", "unreferenced\n")
    write(cfg, "dev/module.yaml",
          MOD + "depends_on: [core]\nactions:\n"
          "  - type: link\n    source: editorconfig\n    destination: ~/.editorconfig\n")
    write(cfg, "dev/envs.yaml", DEV_ENVS)
    write(cfg, "manifest.yaml", MANIFEST + "profiles:\n  work:\n    modules: [core, dev]\n")


def ok(r):
    assert r.code == 0, (r.stdout, r.stderr)
    return r.out_json()


def err(r, kind):
    assert r.code == 1, (r.stdout, r.stderr)
    e = r.err_json()
    assert e["error"] == kind, e
    return e


def pkg_dir(entry):
    p = Path(entry["directory"])
    if not p.is_absolute():
        p = ROOT / p
    assert p.is_dir(), p
    return p


def installer_of(pkg):
    exes = [p for p in pkg.iterdir()
            if p.is_file() and os.access(p, os.X_OK)]
    assert len(exes) == 1, [p.name for p in pkg.iterdir()]
    return exes[0]


def all_files(base):
    return sorted(str(p.relative_to(base)).replace(os.sep, "/")
                  for p in Path(base).rglob("*") if p.is_file() or p.is_symlink())


def run_installer(path, cwd, *args, env_extra=None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(["bash", "-c", '"$0" "$@"', str(path), *args],
                          capture_output=True, text=True, timeout=30,
                          cwd=str(cwd), env=env)


def build_work(rig, cfg, out, *extra):
    spec_example(cfg)
    r = rig("build", cfg, "--os", "macos", "--os-version", "catalina",
            "--profile", "work", "--output", out, *extra)
    return ok(r)


def expected_dry_run(home):
    return [
        "[rig] install_package brew coreutils",
        "[rig] set_preference Disable dock auto-rearranging",
        f"[rig] link dev/editorconfig {home}/.editorconfig",
        "[rig] install_runtime pyenv python 3.11.2",
        "[rig] install_plugin pyenv pyenv-virtualenv",
        "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
    ]


# ------------------------------------------------------------------ errors


def test_build_missing_os_flag(rig, cfg, tmp_path):
    spec_example(cfg)
    r = rig("build", cfg, "--profile", "work", "--output", tmp_path / "out")
    e = err(r, "missing_flag")
    assert e["details"] == "--os is required for build"
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())


def test_build_unknown_profile(rig, cfg, tmp_path):
    spec_example(cfg)
    out = tmp_path / "out"
    r = rig("build", cfg, "--os", "macos", "--profile", "nope", "--output", out)
    e = err(r, "unknown_profile")
    assert e["details"] == "unknown profile 'nope'"
    assert not out.exists() or not any(out.iterdir())


def test_build_no_manifest_with_profile(rig, cfg, tmp_path):
    write(cfg, "core/module.yaml", MOD)
    out = tmp_path / "out"
    r = rig("build", cfg, "--os", "macos", "--profile", "work", "--output", out)
    err(r, "no_manifest")
    assert not out.exists() or not any(out.iterdir())


def test_build_invalid_leaf_profile_alphabetically_first(rig, cfg, tmp_path):
    write(cfg, "core/module.yaml", MOD)
    write(cfg, "manifest.yaml", MANIFEST + """
profiles:
  base:
    modules: [core]
  zeta:
    extends: base
    modules: [ghost-z]
  alpha:
    extends: base
    modules: [ghost-a]
""")
    out = tmp_path / "out"
    r = rig("build", cfg, "--os", "macos", "--output", out)
    e = err(r, "invalid_profile")
    assert e["profile"] == "alpha"
    assert e["missing_modules"] == ["ghost-a"]
    assert not out.exists() or not any(out.iterdir())


def test_build_circular_inheritance(rig, cfg, tmp_path):
    write(cfg, "core/module.yaml", MOD)
    write(cfg, "manifest.yaml", MANIFEST + """
profiles:
  a:
    extends: b
    modules: [core]
  b:
    extends: a
    modules: [core]
""")
    out = tmp_path / "out"
    r = rig("build", cfg, "--os", "macos", "--profile", "a", "--output", out)
    err(r, "circular_inheritance")
    assert not out.exists() or not any(out.iterdir())


def test_build_validation_failed(rig, cfg, tmp_path):
    write(cfg, "core/module.yaml", MOD + "actions:\n  - type: bogus\n    source: x\n")
    r = rig("build", cfg, "--os", "macos", "--output", tmp_path / "out")
    err(r, "validation_failed")


def test_build_file_not_found(rig, cfg, tmp_path):
    write(cfg, "core/module.yaml",
          MOD + "actions:\n  - type: copy\n    source: missing\n    destination: ~/x\n")
    r = rig("build", cfg, "--os", "macos", "--output", tmp_path / "out")
    err(r, "file_not_found")


def test_build_missing_dependency(rig, cfg, tmp_path):
    write(cfg, "core/module.yaml", MOD + "depends_on: [ghost]\n")
    r = rig("build", cfg, "--os", "macos", "--output", tmp_path / "out")
    e = err(r, "missing_dependency")
    assert e["module"] == "core" and e["missing"] == "ghost"


def test_build_circular_dependency(rig, cfg, tmp_path):
    write(cfg, "a/module.yaml", MOD + "depends_on: [b]\n")
    write(cfg, "b/module.yaml", MOD + "depends_on: [a]\n")
    r = rig("build", cfg, "--os", "macos", "--output", tmp_path / "out")
    err(r, "circular_dependency")


def test_build_conflict(rig, cfg, tmp_path):
    write(cfg, "a/f", "1")
    write(cfg, "b/f", "2")
    for m in ("a", "b"):
        write(cfg, f"{m}/module.yaml",
              MOD + "actions:\n  - type: copy\n    source: f\n    destination: ~/same\n")
    r = rig("build", cfg, "--os", "macos", "--output", tmp_path / "out")
    e = err(r, "conflict")
    assert e["conflicts"][0]["destination"].endswith("/same")


def test_build_file_not_found_before_dependency_error(rig, cfg, tmp_path):
    write(cfg, "core/module.yaml",
          MOD + "depends_on: [ghost]\nactions:\n"
          "  - type: copy\n    source: missing\n    destination: ~/x\n")
    r = rig("build", cfg, "--os", "macos", "--output", tmp_path / "out")
    err(r, "file_not_found")


def test_build_dependency_error_before_conflict(rig, cfg, tmp_path):
    write(cfg, "a/f", "1")
    write(cfg, "b/f", "2")
    write(cfg, "a/module.yaml",
          MOD + "depends_on: [ghost]\nactions:\n"
          "  - type: copy\n    source: f\n    destination: ~/same\n")
    write(cfg, "b/module.yaml",
          MOD + "actions:\n  - type: copy\n    source: f\n    destination: ~/same\n")
    r = rig("build", cfg, "--os", "macos", "--output", tmp_path / "out")
    err(r, "missing_dependency")


# ------------------------------------------------------------- stdout/layout


def test_build_spec_example_stdout(rig, cfg, tmp_path):
    out = tmp_path / "build"
    res = build_work(rig, cfg, out)
    assert list(res.keys()) == ["packages"]
    assert len(res["packages"]) == 1
    p = res["packages"][0]
    assert p["profile"] == "work"
    assert p["os"] == "macos"
    assert p["modules"] == ["core", "dev"]
    assert "archive" not in p
    pkg = pkg_dir(p)
    assert pkg.resolve().is_relative_to(out.resolve())


def test_build_package_contents_only_referenced(rig, cfg, tmp_path):
    res = build_work(rig, cfg, tmp_path / "build")
    pkg = pkg_dir(res["packages"][0])
    inst = installer_of(pkg)
    files = all_files(pkg)
    assert sorted(files) == sorted([inst.name, "dev/editorconfig"])
    assert (pkg / "dev" / "editorconfig").read_text() == "root = true\n"
    assert not (pkg / "core").exists()


def test_build_copies_run_copy_wildcard_and_nested_sources(rig, cfg, tmp_path):
    write(cfg, "shell/bashrc", "B")
    write(cfg, "shell/zshrc", "Z")
    write(cfg, "shell/module.yaml",
          MOD + "actions:\n  - type: link\n    source: '*'\n    destination: ~/\n"
          "    hidden: true\n")
    write(cfg, "tools/sub/setup.sh", "echo hi\n")
    write(cfg, "tools/conf/settings.json", '{"a": 1}\n')
    write(cfg, "tools/ignored.txt", "nope")
    write(cfg, "tools/module.yaml",
          MOD + "actions:\n  - type: run\n    source: sub/setup.sh\n"
          "  - type: copy\n    source: conf/settings.json\n    destination: ~/.settings.json\n")
    write(cfg, "group/inner/thing", "T")
    write(cfg, "group/inner/module.yaml",
          MOD + "actions:\n  - type: copy\n    source: thing\n    destination: ~/thing\n")
    res = ok(rig("build", cfg, "--os", "linux", "--output", tmp_path / "out"))
    assert len(res["packages"]) == 1
    p = res["packages"][0]
    assert p["profile"] == "default"
    assert p["os"] == "linux"
    assert p["modules"] == ["group/inner", "shell", "tools"]
    pkg = pkg_dir(p)
    inst = installer_of(pkg)
    assert sorted(all_files(pkg)) == sorted([
        inst.name, "group/inner/thing", "shell/bashrc", "shell/zshrc",
        "tools/conf/settings.json", "tools/sub/setup.sh"])
    assert (pkg / "tools/conf/settings.json").read_text() == '{"a": 1}\n'
    assert (pkg / "shell/zshrc").read_text() == "Z"


def test_build_no_manifest_default_profile_os_filter(rig, cfg, tmp_path):
    write(cfg, "mac/module.yaml", MOD + "os:\n  name: macos\n")
    write(cfg, "lin/module.yaml", MOD + "os:\n  name: linux\n")
    write(cfg, "any/module.yaml", MOD)
    res = ok(rig("build", cfg, "--os", "linux", "--output", tmp_path / "out"))
    assert [(p["profile"], p["os"], p["modules"]) for p in res["packages"]] == [
        ("default", "linux", ["any", "lin"])]


def test_build_all_leaf_profiles_sorted(rig, cfg, tmp_path):
    for n in ["core", "dev-tools", "work-apps", "media"]:
        write(cfg, f"{n}/module.yaml", MOD)
    write(cfg, "manifest.yaml", MANIFEST + """
profiles:
  minimal:
    modules: [core]
  work:
    extends: minimal
    modules: [dev-tools, work-apps]
  personal:
    extends: minimal
    modules: [media, dev-tools]
""")
    res = ok(rig("build", cfg, "--os", "macos", "--output", tmp_path / "out"))
    pk = res["packages"]
    assert [p["profile"] for p in pk] == ["personal", "work"]
    assert pk[0]["modules"] == ["core", "media", "dev-tools"]
    assert pk[1]["modules"] == ["core", "dev-tools", "work-apps"]
    assert all(p["os"] == "macos" for p in pk)
    dirs = [pkg_dir(p) for p in pk]
    assert dirs[0] != dirs[1]
    for d in dirs:
        installer_of(d)


def test_build_relative_output_dir(rig, cfg, tmp_path):
    spec_example(cfg)
    rel = os.path.relpath(tmp_path / "relbuild", ROOT)
    res = ok(rig("build", cfg, "--os", "macos", "--profile", "work", "--output", rel))
    pkg = pkg_dir(res["packages"][0])
    assert pkg.resolve().is_relative_to((tmp_path / "relbuild").resolve())


# ------------------------------------------------------------------ dry run


def test_dry_run_spec_example_from_package_dir(rig, cfg, home, tmp_path):
    res = build_work(rig, cfg, tmp_path / "build")
    pkg = pkg_dir(res["packages"][0])
    inst = installer_of(pkg)
    proc = run_installer("./" + inst.name, pkg, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == expected_dry_run(home)


def test_dry_run_via_absolute_path_other_cwd(rig, cfg, home, tmp_path):
    res = build_work(rig, cfg, tmp_path / "build")
    pkg = pkg_dir(res["packages"][0])
    inst = installer_of(pkg).resolve()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    proc = run_installer(inst, elsewhere, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == expected_dry_run(home)


def test_dry_run_all_action_formats(rig, cfg, home, tmp_path):
    write(cfg, "a/module.yaml",
          MOD + "os:\n  name: macos\n  package_manager: brew\n"
          "  packages: [zsh, git]\n  applications: [firefox]\n"
          "actions:\n"
          "  - type: run\n    source: setup.sh\n"
          "  - type: copy\n    source: cfg.txt\n    destination: /etc/cfg.txt\n"
          "    elevated: true\n")
    write(cfg, "a/setup.sh", "echo setup\n")
    write(cfg, "a/cfg.txt", "c")
    write(cfg, "b/dock.yaml", DOCK + "os: macos\nitems: [Safari, Mail, Notes]\n")
    write(cfg, "b/envs.yaml", ENVS + """
environments:
  - language: node
    versions: ["20", "18"]
    manager:
      name: asdf
      plugins:
        - name: asdf-venv
          virtual_environments:
            - version: "20"
              name: proj
""")
    res = ok(rig("build", cfg, "--os", "macos", "--output", tmp_path / "out"))
    pkg = pkg_dir(res["packages"][0])
    proc = run_installer(installer_of(pkg), tmp_path, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        "[rig] install_package brew git",
        "[rig] install_package brew zsh",
        "[rig] install_application brew firefox",
        "[rig] run a/setup.sh",
        "[rig] copy a/cfg.txt /etc/cfg.txt",
        "[rig] configure_dock 3 items",
        "[rig] install_runtime asdf node 20",
        "[rig] install_runtime asdf node 18",
        "[rig] install_plugin asdf asdf-venv",
        "[rig] create_virtual_env asdf asdf-venv proj",
    ]


def test_dry_run_does_not_execute(rig, cfg, home, tmp_path):
    marker = tmp_path / "marker"
    target = home / "dst" / "file"
    write(cfg, "m/script.sh", f"touch '{marker}'\n")
    write(cfg, "m/file", "F")
    write(cfg, "m/prefs.yaml", PREFS + f"""
preferences:
  - name: P
    domain: d
    key: k
    value: 1
    value_type: int
    apply_command: "touch '{marker}.pref'"
""")
    write(cfg, "m/module.yaml",
          MOD + "actions:\n  - type: run\n    source: script.sh\n"
          "  - type: copy\n    source: file\n    destination: ~/dst/file\n")
    res = ok(rig("build", cfg, "--os", "linux", "--output", tmp_path / "out"))
    pkg = pkg_dir(res["packages"][0])
    proc = run_installer(installer_of(pkg), pkg, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        "[rig] run m/script.sh",
        f"[rig] copy m/file {target}",
        "[rig] set_preference P",
    ]
    assert not marker.exists()
    assert not Path(str(marker) + ".pref").exists()
    assert not target.exists()


def test_build_itself_does_not_execute_actions(rig, cfg, home, tmp_path):
    marker = tmp_path / "marker"
    write(cfg, "m/script.sh", f"touch '{marker}'\n")
    write(cfg, "m/file", "F")
    write(cfg, "m/module.yaml",
          MOD + "os:\n  name: linux\n  package_manager: apt\n"
          "  packages: [definitely-not-installed-pkg-xyz]\n"
          "actions:\n  - type: run\n    source: script.sh\n"
          "  - type: link\n    source: file\n    destination: ~/linked\n")
    ok(rig("build", cfg, "--os", "linux", "--output", tmp_path / "out"))
    assert not marker.exists()
    assert not (home / "linked").exists() and not (home / "linked").is_symlink()


def test_dry_run_os_version_filters_preferences(rig, cfg, home, tmp_path):
    spec_example(cfg)
    res = ok(rig("build", cfg, "--os", "macos", "--os-version", "mojave",
                 "--profile", "work", "--output", tmp_path / "out"))
    pkg = pkg_dir(res["packages"][0])
    proc = run_installer(installer_of(pkg), pkg, "--dry-run")
    lines = proc.stdout.splitlines()
    assert "[rig] set_preference Old only" in lines
    res2 = ok(rig("build", cfg, "--os", "macos", "--profile", "work",
                  "--output", tmp_path / "out2"))
    pkg2 = pkg_dir(res2["packages"][0])
    lines2 = run_installer(installer_of(pkg2), pkg2, "--dry-run").stdout.splitlines()
    assert "[rig] set_preference Old only" in lines2
    lines3 = run_installer(installer_of(pkg_dir(build_work(rig, cfg, tmp_path / "o3")
                                                ["packages"][0])),
                           tmp_path, "--dry-run").stdout.splitlines()
    assert "[rig] set_preference Old only" not in lines3


# -------------------------------------------------------- normal execution


def exec_fixture(cfg, home, tmp_path):
    marker = tmp_path / "ran.txt"
    write(cfg, "m/linked.txt", "LINKED\n")
    write(cfg, "m/copied.txt", "COPIED\n")
    # non-executable text script that records its working directory
    write(cfg, "m/setup.sh", f"echo ran >> '{marker}'\n")
    write(cfg, "m/prefs.yaml", PREFS + f"""
preferences:
  - name: Already set
    domain: d
    key: k1
    value: 1
    value_type: int
    check_command: "echo on"
    expected_state: "on"
    apply_command: "touch '{tmp_path}/skip-applied'"
  - name: Needs set
    domain: d
    key: k2
    value: 1
    value_type: int
    check_command: "echo off"
    expected_state: "on"
    apply_command: "touch '{tmp_path}/need-applied'"
  - name: No check
    domain: d
    key: k3
    value: 1
    value_type: int
    apply_command: "touch '{tmp_path}/nocheck-applied'"
""")
    write(cfg, "m/module.yaml",
          MOD + "actions:\n"
          "  - type: link\n    source: linked.txt\n    destination: ~/a/b/link.txt\n"
          "  - type: copy\n    source: copied.txt\n    destination: ~/c/d/copy.txt\n"
          "  - type: run\n    source: setup.sh\n")
    return marker


@pytest.mark.parametrize("from_pkg_dir", [True, False])
def test_normal_execution_effects(rig, cfg, home, tmp_path, from_pkg_dir):
    marker = exec_fixture(cfg, home, tmp_path)
    res = ok(rig("build", cfg, "--os", "linux", "--output", tmp_path / "out"))
    pkg = pkg_dir(res["packages"][0])
    inst = installer_of(pkg)
    if from_pkg_dir:
        proc = run_installer("./" + inst.name, pkg)
    else:
        other = tmp_path / "other"
        other.mkdir()
        proc = run_installer(inst.resolve(), other)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)

    link = home / "a" / "b" / "link.txt"
    assert link.is_symlink()
    assert Path(os.path.realpath(link)) == (pkg / "m" / "linked.txt").resolve()
    assert link.read_text() == "LINKED\n"

    copy = home / "c" / "d" / "copy.txt"
    assert copy.is_file() and not copy.is_symlink()
    assert copy.read_text() == "COPIED\n"

    assert marker.read_text() == "ran\n"

    assert not (tmp_path / "skip-applied").exists()
    assert (tmp_path / "need-applied").exists()
    assert (tmp_path / "nocheck-applied").exists()


# ------------------------------------------------------------------ release


def extract(archive, dest):
    dest.mkdir()
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tf:
            if hasattr(tarfile, "tar_filter"):
                tf.extractall(dest, filter="tar")
            else:
                tf.extractall(dest)
    elif zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)
    else:
        shutil.unpack_archive(str(archive), str(dest))


def test_release_creates_archive(rig, cfg, home, tmp_path):
    out = tmp_path / "build"
    res = build_work(rig, cfg, out, "--release")
    p = res["packages"][0]
    assert set(p) == {"profile", "os", "directory", "modules", "archive"}
    archive = Path(p["archive"])
    if not archive.is_absolute():
        archive = ROOT / archive
    assert archive.is_file()
    assert archive.resolve().is_relative_to(out.resolve())
    pkg = pkg_dir(p)
    inst = installer_of(pkg)

    ex = tmp_path / "extracted"
    extract(archive, ex)
    hits = [f for f in ex.rglob("editorconfig") if f.parent.name == "dev"]
    assert len(hits) == 1, all_files(ex)
    root = hits[0].parent.parent
    assert sorted(all_files(root)) == sorted(all_files(pkg))
    assert (root / "dev" / "editorconfig").read_text() == "root = true\n"
    ex_inst = root / inst.name
    assert os.access(ex_inst, os.X_OK)
    proc = run_installer(ex_inst.resolve(), tmp_path, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == expected_dry_run(home)


def test_release_archive_per_package(rig, cfg, tmp_path):
    for n in ["a", "b"]:
        write(cfg, f"{n}/module.yaml", MOD)
    write(cfg, "manifest.yaml", MANIFEST +
          "profiles:\n  one:\n    modules: [a]\n  two:\n    modules: [b]\n")
    res = ok(rig("build", cfg, "--os", "macos", "--output", tmp_path / "out", "--release"))
    pk = res["packages"]
    assert [p["profile"] for p in pk] == ["one", "two"]
    archives = {p["archive"] for p in pk}
    assert len(archives) == 2
    for a in archives:
        ap = Path(a) if Path(a).is_absolute() else ROOT / a
        assert ap.is_file()


# ---------------------------------------------------------------- overwrite


def test_rebuild_overwrites_and_leaves_other_packages(rig, cfg, home, tmp_path):
    for n in ["a", "b"]:
        write(cfg, f"{n}/f", "v1")
        write(cfg, f"{n}/module.yaml",
              MOD + f"actions:\n  - type: copy\n    source: f\n    destination: ~/{n}\n")
    write(cfg, "manifest.yaml", MANIFEST +
          "profiles:\n  one:\n    modules: [a]\n  two:\n    modules: [b]\n")
    out = tmp_path / "out"
    r1 = ok(rig("build", cfg, "--os", "macos", "--output", out, "--release"))
    one_dir = pkg_dir(r1["packages"][0])
    two_dir = pkg_dir(r1["packages"][1])
    two_archive = Path(r1["packages"][1]["archive"])
    if not two_archive.is_absolute():
        two_archive = ROOT / two_archive
    two_bytes = two_archive.read_bytes()

    linux = ok(rig("build", cfg, "--os", "linux", "--profile", "one", "--output", out))
    linux_dir = pkg_dir(linux["packages"][0])
    assert linux_dir != one_dir

    write(cfg, "a/f", "v2")
    write(cfg, "b/f", "v2")
    r2 = ok(rig("build", cfg, "--os", "macos", "--profile", "one", "--output", out,
                "--release"))
    assert pkg_dir(r2["packages"][0]) == one_dir
    assert (one_dir / "a" / "f").read_text() == "v2"
    # other profile package and archive untouched
    assert (two_dir / "b" / "f").read_text() == "v1"
    assert two_archive.read_bytes() == two_bytes
    # other OS package untouched
    assert (linux_dir / "a" / "f").read_text() == "v1"
    installer_of(linux_dir)


def test_failed_profile_build_does_not_touch_existing(rig, cfg, tmp_path):
    out = tmp_path / "build"
    res = build_work(rig, cfg, out)
    pkg = pkg_dir(res["packages"][0])
    before = {f: (pkg / f).read_bytes() for f in all_files(pkg)}
    r = rig("build", cfg, "--os", "macos", "--profile", "ghost", "--output", out)
    err(r, "unknown_profile")
    assert {f: (pkg / f).read_bytes() for f in all_files(pkg)} == before
