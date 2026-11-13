"""Acceptance tests for `rig build` (standalone installer packages)."""

import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from conftest import RIG, write

TIMEOUT = 30


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

class Res:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def out_json(self):
        return json.loads(self.stdout)

    def err_json(self):
        return json.loads(self.stderr)


@pytest.fixture
def work(tmp_path):
    w = tmp_path / "work"
    w.mkdir()
    return w


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


@pytest.fixture
def brig(home, work):
    """Run rig with cwd set to a scratch directory (never the workspace)."""
    def run(*args, cwd=None):
        env = dict(os.environ)
        env["HOME"] = str(home)
        proc = subprocess.run(
            [sys.executable, str(RIG), *[str(a) for a in args]],
            capture_output=True, text=True, timeout=TIMEOUT, env=env,
            cwd=str(cwd or work),
        )
        return Res(proc)
    return run


def jdump(obj):
    return json.dumps(obj)


def module(cfg, name, os_block=None, actions=None, depends_on=None):
    doc = {"version": "1", "schema": "module"}
    if depends_on is not None:
        doc["depends_on"] = depends_on
    if os_block is not None:
        doc["os"] = os_block
    if actions is not None:
        doc["actions"] = actions
    write(cfg, f"{name}/module.yaml", jdump(doc))


def manifest(cfg, profiles):
    write(cfg, "manifest.yaml", jdump(
        {"version": "1", "schema": "manifest", "profiles": profiles}))


def pref(name, **kw):
    entry = {"name": name, "domain": "com.apple.dock", "key": "k",
             "value": True, "value_type": "bool",
             "apply_command": "true"}
    entry.update(kw)
    return entry


def prefs(cfg, name, entries):
    write(cfg, f"{name}/preferences.yaml", jdump(
        {"version": "1", "schema": "preferences", "preferences": entries}))


def resolve(base, p):
    p = Path(p)
    return p if p.is_absolute() else Path(base) / p


def build_ok(brig, *args, cwd=None):
    r = brig("build", *args, cwd=cwd)
    assert r.code == 0, (r.stdout, r.stderr)
    return r.out_json()


def build_err(brig, *args):
    r = brig("build", *args)
    assert r.code == 1, (r.stdout, r.stderr)
    return r.err_json()


def pkg_dir(work, entry):
    d = resolve(work, entry["directory"])
    assert d.is_dir(), d
    return d


def installer(pkg):
    """Return the single executable regular file in the package root."""
    execs = [p for p in pkg.iterdir()
             if p.is_file() and os.access(p, os.X_OK)]
    assert len(execs) == 1, sorted(p.name for p in pkg.iterdir())
    return execs[0]


def all_files(root):
    root = Path(root)
    return sorted(str(p.relative_to(root)).replace(os.sep, "/")
                  for p in root.rglob("*") if p.is_file())


def run_installer(path, *args, cwd, home):
    env = dict(os.environ)
    env["HOME"] = str(home)
    return subprocess.run([str(path), *args], capture_output=True, text=True,
                          timeout=TIMEOUT, cwd=str(cwd), env=env)


def dry_run_lines(path, cwd, home):
    proc = run_installer(path, "--dry-run", cwd=cwd, home=home)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    return [ln.rstrip() for ln in proc.stdout.splitlines()
            if ln.startswith("[rig]")]


def expected_lines(plan, cfg):
    """Derive the expected dry-run lines from a `rig plan` payload."""
    lines = []
    for mod in plan["modules"]:
        for a in mod["actions"]:
            t = a["type"]
            if t == "install_package":
                lines.append(f"[rig] install_package {a['manager']} {a['package']}")
            elif t == "install_application":
                lines.append(
                    f"[rig] install_application {a['manager']} {a['application']}")
            elif t in ("link", "copy"):
                src = os.path.relpath(a["source"], str(cfg)).replace(os.sep, "/")
                lines.append(f"[rig] {t} {src} {a['destination']}")
            elif t == "run":
                src = os.path.relpath(a["source"], str(cfg)).replace(os.sep, "/")
                lines.append(f"[rig] run {src}")
            elif t == "set_preference":
                lines.append(f"[rig] set_preference {a['name']}")
            elif t == "configure_dock":
                lines.append(f"[rig] configure_dock {len(a['items'])} items")
            elif t == "install_runtime":
                lines.append(f"[rig] install_runtime {a['manager']} "
                             f"{a['language']} {a['version']}")
            elif t == "install_plugin":
                lines.append(f"[rig] install_plugin {a['manager']} {a['plugin']}")
            elif t == "create_virtual_env":
                lines.append(f"[rig] create_virtual_env {a['manager']} "
                             f"{a['plugin']} {a['name']}")
            else:
                raise AssertionError(t)
    return lines


def snapshot(root):
    root = Path(root)
    if not root.exists():
        return None
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None)
            for p in root.rglob("*")}


# --------------------------------------------------------------------------
# spec example fixture
# --------------------------------------------------------------------------

SPEC_ENV = """\
version: "1"
schema: "environments"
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


def spec_tree(cfg):
    module(cfg, "core", os_block={"name": "macos", "package_manager": "brew",
                                  "packages": ["coreutils"]})
    prefs(cfg, "core", [
        pref("Disable dock auto-rearranging", key="mru-spaces",
             value=False, apply_command="defaults write com.apple.dock "
             "mru-spaces -bool false"),
        pref("Old only setting", max_version="mojave"),
    ])
    module(cfg, "dev", depends_on=["core"], actions=[
        {"type": "link", "source": "editorconfig",
         "destination": "~/.editorconfig"},
    ])
    write(cfg, "dev/editorconfig", "root = true\n")
    write(cfg, "dev/notes.txt", "not referenced\n")
    write(cfg, "dev/environments.yaml", SPEC_ENV)
    manifest(cfg, {"work": {"modules": ["core", "dev"]}})


def spec_lines(home):
    return [
        "[rig] install_package brew coreutils",
        "[rig] set_preference Disable dock auto-rearranging",
        f"[rig] link dev/editorconfig {home}/.editorconfig",
        "[rig] install_runtime pyenv python 3.11.2",
        "[rig] install_plugin pyenv pyenv-virtualenv",
        "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
    ]


# --------------------------------------------------------------------------
# spec example / stdout shape
# --------------------------------------------------------------------------

def test_spec_example_stdout(brig, cfg, out, work):
    spec_tree(cfg)
    res = build_ok(brig, cfg, "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", out, "--release")
    assert list(res) == ["packages"]
    assert len(res["packages"]) == 1
    entry = res["packages"][0]
    assert set(entry) == {"profile", "os", "directory", "modules", "archive"}
    assert entry["profile"] == "work"
    assert entry["os"] == "macos"
    assert entry["modules"] == ["core", "dev"]
    d = pkg_dir(work, entry)
    assert out.resolve() in d.resolve().parents
    a = resolve(work, entry["archive"])
    assert a.is_file()
    assert out.resolve() in a.resolve().parents


def test_spec_example_package_contents(brig, cfg, out, work):
    spec_tree(cfg)
    res = build_ok(brig, cfg, "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    inst = installer(d)
    files = all_files(d)
    assert files == sorted([inst.name, "dev/editorconfig"])
    assert (d / "dev" / "editorconfig").read_text() == "root = true\n"
    # core contributes no source files -> no directory
    assert not (d / "core").exists()


def test_spec_example_dry_run(brig, cfg, out, work, home):
    spec_tree(cfg)
    res = build_ok(brig, cfg, "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    inst = installer(d)
    assert dry_run_lines(inst, cwd=d, home=home) == spec_lines(home)


def test_no_archive_field_without_release(brig, cfg, out):
    spec_tree(cfg)
    res = build_ok(brig, cfg, "--os", "macos", "--profile", "work",
                   "--output", out)
    entry = res["packages"][0]
    assert "archive" not in entry
    assert set(entry) == {"profile", "os", "directory", "modules"}


def test_os_version_filters_preferences(brig, cfg, out, work, home):
    spec_tree(cfg)
    res = build_ok(brig, cfg, "--os", "macos", "--os-version", "high_sierra",
                   "--profile", "work", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    lines = dry_run_lines(installer(d), cwd=d, home=home)
    assert lines[1:3] == ["[rig] set_preference Disable dock auto-rearranging",
                          "[rig] set_preference Old only setting"]


def test_without_os_version_all_preferences(brig, cfg, out, work, home):
    spec_tree(cfg)
    res = build_ok(brig, cfg, "--os", "macos", "--profile", "work",
                   "--output", out)
    d = pkg_dir(work, res["packages"][0])
    lines = dry_run_lines(installer(d), cwd=d, home=home)
    assert "[rig] set_preference Old only setting" in lines


# --------------------------------------------------------------------------
# profile selection
# --------------------------------------------------------------------------

LEAF_MANIFEST = {
    "minimal": {"modules": ["core"]},
    "work": {"extends": "minimal", "modules": ["dev-tools", "work-apps"]},
    "personal": {"extends": "minimal",
                 "modules": ["media", "dev-tools"]},
    "full": {"extends": "work", "modules": ["media"]},
}


def leaf_tree(cfg):
    manifest(cfg, LEAF_MANIFEST)
    for n in ("core", "dev-tools", "work-apps", "media"):
        module(cfg, n)


def test_all_leaf_profiles_sorted(brig, cfg, out, work):
    leaf_tree(cfg)
    res = build_ok(brig, cfg, "--os", "macos", "--output", out)
    pkgs = res["packages"]
    assert [p["profile"] for p in pkgs] == ["full", "personal"]
    assert [p["os"] for p in pkgs] == ["macos", "macos"]
    assert pkgs[0]["modules"] == ["core", "dev-tools", "work-apps", "media"]
    assert pkgs[1]["modules"] == ["core", "media", "dev-tools"]
    dirs = [pkg_dir(work, p).resolve() for p in pkgs]
    assert dirs[0] != dirs[1]
    for d in dirs:
        installer(d)


def test_release_all_leaf_profiles_distinct_archives(brig, cfg, out, work):
    leaf_tree(cfg)
    res = build_ok(brig, cfg, "--os", "linux", "--output", out, "--release")
    archives = [resolve(work, p["archive"]).resolve() for p in res["packages"]]
    assert len(set(archives)) == 2
    for a in archives:
        assert a.is_file()


def test_single_profile_selected(brig, cfg, out):
    leaf_tree(cfg)
    res = build_ok(brig, cfg, "--os", "macos", "--profile", "minimal",
                   "--output", out)
    assert [(p["profile"], p["modules"]) for p in res["packages"]] == [
        ("minimal", ["core"])]


def test_no_manifest_default_profile(brig, cfg, out, work, home):
    module(cfg, "zeta")
    module(cfg, "alpha", depends_on=["zeta"])
    module(cfg, "mid")
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    assert len(res["packages"]) == 1
    entry = res["packages"][0]
    assert entry["profile"] == "default"
    assert entry["os"] == "linux"
    assert entry["modules"] == ["mid", "zeta", "alpha"]
    d = pkg_dir(work, entry)
    assert dry_run_lines(installer(d), cwd=d, home=home) == []


def test_modules_in_plan_order_with_auto_dependency(brig, cfg, out):
    module(cfg, "base")
    module(cfg, "app", depends_on=["base"])
    module(cfg, "zz")
    manifest(cfg, {"p": {"modules": ["zz", "app"]}})
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    assert res["packages"][0]["modules"] == ["zz", "base", "app"]


def test_os_filter_excludes_modules(brig, cfg, out):
    module(cfg, "mac", os_block={"name": "macos", "package_manager": "brew",
                                 "packages": ["a"]})
    module(cfg, "lin", os_block={"name": "linux", "package_manager": "apt",
                                 "packages": ["b"]})
    module(cfg, "any")
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    assert res["packages"][0]["modules"] == ["any", "lin"]


# --------------------------------------------------------------------------
# dry-run lines for every action type
# --------------------------------------------------------------------------

def full_tree(cfg, home):
    module(cfg, "base", os_block={
        "name": "macos", "package_manager": "brew",
        "packages": ["wget", "git"], "applications": ["firefox"]},
        actions=[
            {"type": "copy", "source": "files/gitconfig",
             "destination": "~/.config/git/config"},
            {"type": "run", "source": "setup.sh"},
            {"type": "link", "source": "*", "destination": "~/bin/"},
        ])
    write(cfg, "base/files/gitconfig", "[user]\n")
    write(cfg, "base/setup.sh", "#!/bin/sh\necho hi\n")
    write(cfg, "base/tool", "tool\n")
    prefs(cfg, "base", [pref("Show hidden files"),
                        pref("Autohide dock")])
    write(cfg, "base/dock.yaml", jdump({
        "version": "1", "schema": "dock", "os": "macos",
        "items": ["/Applications/A.app", "/Applications/B.app",
                  "/Applications/C.app"]}))
    write(cfg, "lang/environments.yaml", jdump({
        "version": "1", "schema": "environments", "depends_on": ["base"],
        "environments": [{
            "language": "ruby", "versions": ["3.2.0", "3.3.0"],
            "manager": {"name": "asdf", "plugins": [
                {"name": "asdf-venv", "virtual_environments": [
                    {"version": "3.3.0", "name": "main"}]}]}}]}))


def test_dry_run_all_action_types(brig, cfg, out, work, home):
    full_tree(cfg, home)
    res = build_ok(brig, cfg, "--os", "macos", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    lines = dry_run_lines(installer(d), cwd=d, home=home)
    assert lines == [
        "[rig] install_package brew git",
        "[rig] install_package brew wget",
        "[rig] install_application brew firefox",
        f"[rig] copy base/files/gitconfig {home}/.config/git/config",
        "[rig] run base/setup.sh",
        f"[rig] link base/setup.sh {home}/bin/setup.sh",
        f"[rig] link base/tool {home}/bin/tool",
        "[rig] set_preference Show hidden files",
        "[rig] set_preference Autohide dock",
        "[rig] configure_dock 3 items",
        "[rig] install_runtime asdf ruby 3.2.0",
        "[rig] install_runtime asdf ruby 3.3.0",
        "[rig] install_plugin asdf asdf-venv",
        "[rig] create_virtual_env asdf asdf-venv main",
    ]


def test_dry_run_matches_plan(brig, cfg, out, work, home):
    full_tree(cfg, home)
    r = brig("plan", cfg, "--os", "macos")
    assert r.code == 0, r.stderr
    expected = expected_lines(r.out_json(), cfg)
    res = build_ok(brig, cfg, "--os", "macos", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    assert dry_run_lines(installer(d), cwd=d, home=home) == expected


def test_dry_run_linux_excludes_dock(brig, cfg, out, work, home):
    module(cfg, "m", actions=[{"type": "copy", "source": "f",
                               "destination": "/etc/f.conf",
                               "elevated": True}])
    write(cfg, "m/f", "x\n")
    write(cfg, "m/dock.yaml", jdump({
        "version": "1", "schema": "dock", "os": "macos", "items": ["/A"]}))
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    assert dry_run_lines(installer(d), cwd=d, home=home) == [
        "[rig] copy m/f /etc/f.conf"]


def test_dry_run_packaged_files_complete(brig, cfg, out, work):
    full_tree(cfg, None)
    res = build_ok(brig, cfg, "--os", "macos", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    inst = installer(d)
    assert all_files(d) == sorted([
        inst.name, "base/files/gitconfig", "base/setup.sh", "base/tool"])
    assert (d / "base/files/gitconfig").read_text() == "[user]\n"


# --------------------------------------------------------------------------
# packaged file selection
# --------------------------------------------------------------------------

def test_only_referenced_files_copied(brig, cfg, out, work):
    module(cfg, "m", actions=[
        {"type": "copy", "source": "data.json", "destination": "/opt/d.json"},
        {"type": "link", "source": "conf/settings.yml",
         "destination": "/opt/s.yml"},
    ])
    write(cfg, "m/data.json", '{"hello": 1}\n')
    write(cfg, "m/conf/settings.yml", "a: 1\n")
    write(cfg, "m/unused.txt", "nope\n")
    write(cfg, "m/conf/other.txt", "nope\n")
    prefs(cfg, "m", [pref("x")])
    module(cfg, "empty")
    write(cfg, "empty/readme.txt", "nope\n")
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    inst = installer(d)
    assert all_files(d) == sorted([inst.name, "m/conf/settings.yml",
                                   "m/data.json"])
    assert (d / "m/data.json").read_text() == '{"hello": 1}\n'
    assert not (d / "empty").exists()


def test_wildcard_excludes_configs(brig, cfg, out, work):
    module(cfg, "dots", actions=[
        {"type": "copy", "source": "*", "destination": "~/", "hidden": True}])
    write(cfg, "dots/bashrc", "b\n")
    write(cfg, "dots/vimrc", "v\n")
    write(cfg, "dots/extra.yaml", "a: 1\n")
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    inst = installer(d)
    assert all_files(d) == sorted([inst.name, "dots/bashrc", "dots/vimrc"])


def test_nested_module_structure_preserved(brig, cfg, out, work, home):
    module(cfg, "apps/editor", actions=[
        {"type": "link", "source": "init.vim",
         "destination": "~/.config/nvim/init.vim"}])
    write(cfg, "apps/editor/init.vim", "set nu\n")
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    entry = res["packages"][0]
    assert entry["modules"] == ["apps/editor"]
    d = pkg_dir(work, entry)
    assert (d / "apps/editor/init.vim").read_text() == "set nu\n"
    assert dry_run_lines(installer(d), cwd=d, home=home) == [
        f"[rig] link apps/editor/init.vim {home}/.config/nvim/init.vim"]


def test_profile_filters_packaged_modules(brig, cfg, out, work):
    for n in ("a", "b"):
        module(cfg, n, actions=[{"type": "copy", "source": "f",
                                 "destination": f"/opt/{n}"}])
        write(cfg, f"{n}/f", n)
    manifest(cfg, {"pa": {"modules": ["a"]}, "pb": {"modules": ["b"]}})
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    assert [p["profile"] for p in res["packages"]] == ["pa", "pb"]
    da, db = (pkg_dir(work, p) for p in res["packages"])
    assert all_files(da) == sorted([installer(da).name, "a/f"])
    assert all_files(db) == sorted([installer(db).name, "b/f"])


# --------------------------------------------------------------------------
# dry-run never executes; build never executes
# --------------------------------------------------------------------------

def side_effect_tree(cfg, marker):
    module(cfg, "s", os_block={"name": "linux", "package_manager": "apt",
                               "packages": ["definitely-not-a-real-pkg-xyz"]},
           actions=[
               {"type": "run", "source": "go.sh"},
               {"type": "link", "source": "f", "destination": "~/linked/f"},
               {"type": "copy", "source": "f", "destination": "~/copied/f"},
           ])
    write(cfg, "s/go.sh", f"#!/bin/sh\necho ran > '{marker}'\n")
    os.chmod(cfg / "s/go.sh", 0o755)
    write(cfg, "s/f", "f\n")
    prefs(cfg, "s", [pref("p", apply_command=f"echo p > '{marker}.pref'")])


def test_build_and_dry_run_do_not_execute(brig, cfg, out, work, home,
                                          tmp_path):
    marker = tmp_path / "marker"
    side_effect_tree(cfg, marker)
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    assert not marker.exists()
    assert not Path(f"{marker}.pref").exists()
    d = pkg_dir(work, res["packages"][0])
    lines = dry_run_lines(installer(d), cwd=d, home=home)
    assert lines == [
        "[rig] install_package apt definitely-not-a-real-pkg-xyz",
        "[rig] run s/go.sh",
        f"[rig] link s/f {home}/linked/f",
        f"[rig] copy s/f {home}/copied/f",
        "[rig] set_preference p",
    ]
    assert not marker.exists()
    assert not Path(f"{marker}.pref").exists()
    assert not (home / "linked").exists()
    assert not (home / "copied").exists()


def test_build_does_not_require_external_tools(brig, cfg, out, work, home):
    env_doc = {"version": "1", "schema": "environments", "environments": [{
        "language": "python", "versions": ["3.12.0"],
        "manager": {"name": "nonexistent-manager-xyz",
                    "plugins": [{"name": "nonexistent-plugin-xyz"}]}}]}
    module(cfg, "m", os_block={"name": "macos", "package_manager": "brew",
                               "packages": ["x"], "applications": ["y"]})
    write(cfg, "m/environments.yaml", jdump(env_doc))
    res = build_ok(brig, cfg, "--os", "macos", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    assert dry_run_lines(installer(d), cwd=d, home=home) == [
        "[rig] install_package brew x",
        "[rig] install_application brew y",
        "[rig] install_runtime nonexistent-manager-xyz python 3.12.0",
        "[rig] install_plugin nonexistent-manager-xyz nonexistent-plugin-xyz",
    ]


# --------------------------------------------------------------------------
# portability
# --------------------------------------------------------------------------

def test_dry_run_from_other_cwd_absolute_path(brig, cfg, out, work, home,
                                              tmp_path):
    spec_tree(cfg)
    res = build_ok(brig, cfg, "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    inst = installer(d).resolve()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert dry_run_lines(inst, cwd=elsewhere, home=home) == spec_lines(home)


def test_dry_run_relative_invocation(brig, cfg, out, work, home):
    spec_tree(cfg)
    res = build_ok(brig, cfg, "--os", "macos", "--os-version", "catalina",
                   "--profile", "work", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    name = installer(d).name
    assert dry_run_lines(f"./{name}", cwd=d, home=home) == spec_lines(home)


def test_package_relocatable(brig, cfg, out, work, home, tmp_path):
    """Moving the package elsewhere still works (no rig, no source tree)."""
    module(cfg, "m", actions=[{"type": "copy", "source": "f",
                               "destination": "~/dest/f"}])
    write(cfg, "m/f", "payload\n")
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    moved = tmp_path / "moved" / "pkg"
    shutil.copytree(d, moved, symlinks=True)
    shutil.rmtree(cfg)
    shutil.rmtree(out)
    inst = installer(moved).resolve()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    proc = run_installer(inst, cwd=elsewhere, home=home)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert (home / "dest/f").read_text() == "payload\n"


# --------------------------------------------------------------------------
# normal execution
# --------------------------------------------------------------------------

def file_tree(cfg, marker):
    module(cfg, "tools", actions=[
        {"type": "link", "source": "a.conf",
         "destination": "~/cfg/nested/a.conf"},
        {"type": "copy", "source": "sub/b.conf",
         "destination": "~/deep/dir/b.conf"},
        {"type": "run", "source": "setup.sh"},
    ])
    write(cfg, "tools/a.conf", "A\n")
    write(cfg, "tools/sub/b.conf", "B\n")
    write(cfg, "tools/setup.sh", f"#!/bin/sh\necho ran > '{marker}'\n")
    os.chmod(cfg / "tools/setup.sh", 0o755)


@pytest.mark.parametrize("mode", ["absolute", "relative"])
def test_execute_link_copy_run(brig, cfg, out, work, home, tmp_path, mode):
    marker = tmp_path / "ran.txt"
    file_tree(cfg, marker)
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    inst = installer(d)
    if mode == "absolute":
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        proc = run_installer(inst.resolve(), cwd=elsewhere, home=home)
    else:
        proc = run_installer(f"./{inst.name}", cwd=d, home=home)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)

    link = home / "cfg/nested/a.conf"
    assert link.is_symlink()
    assert link.resolve() == (d / "tools/a.conf").resolve()
    assert link.read_text() == "A\n"

    copied = home / "deep/dir/b.conf"
    assert copied.is_file() and not copied.is_symlink()
    assert copied.read_text() == "B\n"

    assert marker.read_text().strip() == "ran"


def test_execute_copy_is_independent_of_package(brig, cfg, out, work, home):
    module(cfg, "m", actions=[{"type": "copy", "source": "f",
                               "destination": "~/x/f"}])
    write(cfg, "m/f", "orig\n")
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    proc = run_installer(installer(d), cwd=d, home=home)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    (d / "m/f").write_text("changed\n")
    assert (home / "x/f").read_text() == "orig\n"


def test_execute_set_preference_check_and_apply(brig, cfg, out, work, home,
                                                tmp_path):
    m1, m2, m3 = (tmp_path / f"m{i}" for i in (1, 2, 3))
    prefs(cfg, "p", [
        pref("already ok", check_command="echo on", expected_state="on",
             apply_command=f"touch '{m1}'"),
        pref("needs change", check_command="echo off", expected_state="on",
             apply_command=f"touch '{m2}'"),
        pref("no check", apply_command=f"touch '{m3}'"),
    ])
    res = build_ok(brig, cfg, "--os", "linux", "--output", out)
    d = pkg_dir(work, res["packages"][0])
    proc = run_installer(installer(d), cwd=d, home=home)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert not m1.exists()
    assert m2.exists()
    assert m3.exists()


# --------------------------------------------------------------------------
# --release
# --------------------------------------------------------------------------

def extract(archive, dest):
    archive = str(archive)
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tf:
            tf.extractall(dest)
    elif zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)
    else:
        raise AssertionError(f"unrecognised archive format: {archive}")


def extracted_root(dest, expected_names):
    dest = Path(dest)
    entries = list(dest.iterdir())
    if (len(entries) == 1 and entries[0].is_dir()
            and entries[0].name not in expected_names):
        return entries[0]
    return dest


def test_release_archive_reproduces_package(brig, cfg, out, work, tmp_path):
    full_tree(cfg, None)
    res = build_ok(brig, cfg, "--os", "macos", "--output", out, "--release")
    entry = res["packages"][0]
    d = pkg_dir(work, entry)
    archive = resolve(work, entry["archive"])
    dest = tmp_path / "extracted"
    dest.mkdir()
    extract(archive, dest)
    root = extracted_root(dest, {p.name for p in d.iterdir()})
    assert all_files(root) == all_files(d)
    for rel in all_files(d):
        assert (root / rel).read_bytes() == (d / rel).read_bytes()


def test_release_overwrites_archive(brig, cfg, out, work, tmp_path):
    module(cfg, "m", actions=[{"type": "copy", "source": "f",
                               "destination": "/opt/f"}])
    write(cfg, "m/f", "v1\n")
    build_ok(brig, cfg, "--os", "linux", "--output", out, "--release")
    write(cfg, "m/f", "v2\n")
    res = build_ok(brig, cfg, "--os", "linux", "--output", out, "--release")
    archive = resolve(work, res["packages"][0]["archive"])
    dest = tmp_path / "x"
    dest.mkdir()
    extract(archive, dest)
    found = [p for p in dest.rglob("f") if p.is_file()
             and p.parent.name == "m"]
    assert len(found) == 1
    assert found[0].read_text() == "v2\n"


# --------------------------------------------------------------------------
# output location / overwrite behaviour
# --------------------------------------------------------------------------

def test_default_output_location(brig, cfg, work, home):
    spec_tree(cfg)
    r = brig("build", cfg, "--os", "macos", "--os-version", "catalina",
             "--profile", "work", "--release")
    assert r.code == 0, r.stderr
    entry = r.out_json()["packages"][0]
    d = pkg_dir(work, entry)
    assert (d / "dev/editorconfig").read_text() == "root = true\n"
    assert resolve(work, entry["archive"]).is_file()
    assert len(dry_run_lines(installer(d).resolve(), cwd=work,
                             home=home)) == 6


def test_rebuild_overwrites_package(brig, cfg, out, work, home):
    module(cfg, "m", actions=[{"type": "copy", "source": "f",
                               "destination": "/opt/f"}])
    write(cfg, "m/f", "v1\n")
    first = build_ok(brig, cfg, "--os", "linux", "--output", out)
    write(cfg, "m/f", "v2\n")
    module(cfg, "m", actions=[
        {"type": "copy", "source": "f", "destination": "/opt/f"},
        {"type": "copy", "source": "g", "destination": "/opt/g"}])
    write(cfg, "m/g", "g\n")
    second = build_ok(brig, cfg, "--os", "linux", "--output", out)
    d1 = pkg_dir(work, first["packages"][0]).resolve()
    d2 = pkg_dir(work, second["packages"][0]).resolve()
    assert d1 == d2
    assert (d2 / "m/f").read_text() == "v2\n"
    assert dry_run_lines(installer(d2), cwd=d2, home=home) == [
        "[rig] copy m/f /opt/f", "[rig] copy m/g /opt/g"]


def test_other_profiles_and_os_left_untouched(brig, cfg, out, work, home):
    for n in ("a", "b"):
        module(cfg, n, actions=[{"type": "copy", "source": "f",
                                 "destination": f"/opt/{n}"}])
        write(cfg, f"{n}/f", n)
    manifest(cfg, {"pa": {"modules": ["a"]}, "pb": {"modules": ["b"]}})
    out.mkdir()
    (out / "unrelated.txt").write_text("keep me\n")
    first = build_ok(brig, cfg, "--os", "linux", "--profile", "pa",
                     "--output", out)
    da = pkg_dir(work, first["packages"][0])
    before = snapshot(da)
    build_ok(brig, cfg, "--os", "linux", "--profile", "pb", "--output", out)
    mac = build_ok(brig, cfg, "--os", "macos", "--profile", "pa",
                   "--output", out)
    dmac = pkg_dir(work, mac["packages"][0])
    assert dmac.resolve() != da.resolve()
    assert snapshot(da) == before
    assert (out / "unrelated.txt").read_text() == "keep me\n"
    assert dry_run_lines(installer(da), cwd=da, home=home) == [
        "[rig] copy a/f /opt/a"]


# --------------------------------------------------------------------------
# errors
# --------------------------------------------------------------------------

def test_missing_os_flag(brig, cfg, out):
    spec_tree(cfg)
    r = brig("build", cfg, "--profile", "work", "--output", out)
    assert r.code == 1
    assert r.err_json() == {"error": "missing_flag",
                            "details": "--os is required for build"}
    assert snapshot(out) in (None, {})


def preexisting(out):
    out.mkdir(parents=True, exist_ok=True)
    (out / "sentinel.txt").write_text("s\n")
    return snapshot(out)


def test_unknown_profile(brig, cfg, out):
    spec_tree(cfg)
    before = preexisting(out)
    err = build_err(brig, cfg, "--os", "macos", "--profile", "nope",
                    "--output", out)
    assert err == {"error": "unknown_profile",
                   "details": "unknown profile 'nope'"}
    assert snapshot(out) == before


def test_no_manifest_with_profile(brig, cfg, out):
    module(cfg, "core")
    err = build_err(brig, cfg, "--os", "macos", "--profile", "work",
                    "--output", out)
    assert err["error"] == "no_manifest"
    assert snapshot(out) in (None, {})


def test_invalid_profile_explicit(brig, cfg, out):
    module(cfg, "core")
    manifest(cfg, {"p": {"modules": ["core", "ghost"]}})
    err = build_err(brig, cfg, "--os", "macos", "--profile", "p",
                    "--output", out)
    assert err == {"error": "invalid_profile", "profile": "p",
                   "missing_modules": ["ghost"]}
    assert snapshot(out) in (None, {})


def test_invalid_leaf_profile_alphabetical_first(brig, cfg, out):
    module(cfg, "core")
    manifest(cfg, {
        "zeta": {"modules": ["core", "zmissing"]},
        "beta": {"modules": ["core", "bmissing"]},
        "alpha": {"modules": ["core"]},
    })
    before = preexisting(out)
    err = build_err(brig, cfg, "--os", "linux", "--output", out)
    assert err == {"error": "invalid_profile", "profile": "beta",
                   "missing_modules": ["bmissing"]}
    # failure happens before any package (even the valid 'alpha') is emitted
    assert snapshot(out) == before


def test_circular_inheritance(brig, cfg, out):
    module(cfg, "core")
    manifest(cfg, {"a": {"extends": "b", "modules": ["core"]},
                   "b": {"extends": "a", "modules": ["core"]}})
    err = build_err(brig, cfg, "--os", "linux", "--profile", "a",
                    "--output", out)
    assert err["error"] == "circular_inheritance"
    assert snapshot(out) in (None, {})


def test_validation_failed(brig, cfg, out):
    write(cfg, "m/module.yaml", jdump({"version": "2", "schema": "module"}))
    err = build_err(brig, cfg, "--os", "linux", "--output", out)
    assert err["error"] == "validation_failed"
    assert err["details"]["valid"] is False
    assert snapshot(out) in (None, {})


def test_file_not_found(brig, cfg, out):
    module(cfg, "m", actions=[{"type": "copy", "source": "missing.txt",
                               "destination": "/opt/x"}])
    err = build_err(brig, cfg, "--os", "linux", "--output", out)
    assert err == {"error": "file_not_found",
                   "details": "module 'm': missing source file 'missing.txt'"}


def test_conflict(brig, cfg, out):
    for n in ("a", "b"):
        module(cfg, n, actions=[{"type": "copy", "source": "f",
                                 "destination": "/opt/same"}])
        write(cfg, f"{n}/f", n)
    err = build_err(brig, cfg, "--os", "linux", "--output", out)
    assert err["error"] == "conflict"
    assert [c["destination"] for c in err["conflicts"]] == ["/opt/same"]
    assert snapshot(out) in (None, {})


def test_missing_dependency(brig, cfg, out):
    module(cfg, "m", depends_on=["ghost"])
    err = build_err(brig, cfg, "--os", "linux", "--output", out)
    assert err == {"error": "missing_dependency", "module": "m",
                   "missing": "ghost"}


def test_circular_dependency(brig, cfg, out):
    module(cfg, "a", depends_on=["b"])
    module(cfg, "b", depends_on=["a"])
    err = build_err(brig, cfg, "--os", "linux", "--output", out)
    assert err == {"error": "circular_dependency", "cycle": ["a", "b", "a"]}


def test_error_order_file_not_found_first(brig, cfg, out):
    module(cfg, "a", depends_on=["ghost"], actions=[
        {"type": "copy", "source": "missing", "destination": "/opt/same"}])
    module(cfg, "b", actions=[{"type": "copy", "source": "f",
                               "destination": "/opt/same"}])
    module(cfg, "c", actions=[{"type": "copy", "source": "f",
                               "destination": "/opt/same"}])
    write(cfg, "b/f", "b")
    write(cfg, "c/f", "c")
    err = build_err(brig, cfg, "--os", "linux", "--output", out)
    assert err["error"] == "file_not_found"


def test_error_order_dependency_before_conflict(brig, cfg, out):
    module(cfg, "a", depends_on=["ghost"], actions=[
        {"type": "copy", "source": "f", "destination": "/opt/same"}])
    module(cfg, "b", actions=[{"type": "copy", "source": "f",
                               "destination": "/opt/same"}])
    write(cfg, "a/f", "a")
    write(cfg, "b/f", "b")
    err = build_err(brig, cfg, "--os", "linux", "--output", out)
    assert err == {"error": "missing_dependency", "module": "a",
                   "missing": "ghost"}
