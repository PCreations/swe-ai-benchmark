import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RIG = ROOT / "rig.py"


# ---------------------------------------------------------------- helpers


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
def rig(home, work):
    """Run rig with HOME=home and cwd=work (a scratch dir)."""

    def _run(*args, cwd=None):
        env = dict(os.environ)
        env["HOME"] = str(home)
        proc = subprocess.run(
            [sys.executable, str(RIG), *[str(a) for a in args]],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
            cwd=str(cwd or work),
            stdin=subprocess.DEVNULL,
        )
        return Res(proc)

    return _run


def module_cfg(depends_on=None, **extra):
    d = {"version": "1", "schema": "module"}
    if depends_on is not None:
        d["depends_on"] = depends_on
    d.update(extra)
    return d


def manifest(profiles):
    return {"version": "1", "schema": "manifest", "profiles": profiles}


def ok(r):
    assert r.code == 0, r.stdout + r.stderr
    return r.out_json()


def pkg_dir(entry, cwd):
    d = Path(entry["directory"])
    if not d.is_absolute():
        d = Path(cwd) / d
    return d


def installer(pkg):
    """The single executable regular file in the package root."""
    cands = [
        p for p in sorted(pkg.iterdir()) if p.is_file() and os.access(str(p), os.X_OK)
    ]
    assert len(cands) == 1, cands
    return cands[0]


def module_files(pkg):
    """All files inside package subdirectories, relative, with '/' separators."""
    out = set()
    for p in pkg.rglob("*"):
        rel = p.relative_to(pkg)
        if len(rel.parts) > 1 and (p.is_file() or p.is_symlink()):
            out.add("/".join(rel.parts))
    return out


def subdirs(pkg):
    return sorted(p.name for p in pkg.iterdir() if p.is_dir())


def run_installer(path, *args, cwd, home):
    env = dict(os.environ)
    env["HOME"] = str(home)
    proc = subprocess.run(
        [str(path), *args],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
    )
    return Res(proc)


def dry_lines(res):
    assert res.code == 0, res.stdout + res.stderr
    return [l for l in res.stdout.splitlines() if l.strip()]


def snapshot(d):
    d = Path(d)
    out = {}
    for p in sorted(d.rglob("*")):
        rel = "/".join(p.relative_to(d).parts)
        if p.is_symlink():
            out[rel] = ("link", os.readlink(str(p)))
        elif p.is_file():
            out[rel] = ("file", p.read_bytes())
        else:
            out[rel] = ("dir", None)
    return out


def file_snapshot(d):
    return {k: v for k, v in snapshot(d).items() if v[0] != "dir"}


def build_one(rig, tree, work, *extra):
    out = ok(rig("build", tree.base, *extra, "--output", work / "out"))
    assert len(out["packages"]) == 1, out
    entry = out["packages"][0]
    return entry, pkg_dir(entry, work)


SPEC_CORE = (
    'version: "1"\nschema: "module"\n\nos:\n  name: macos\n  package_manager: brew\n'
    "  packages:\n    - coreutils\n"
)
SPEC_CORE_PREFS = """\
version: "1"
schema: "preferences"

preferences:
  - name: "Disable dock auto-rearranging"
    domain: com.apple.dock
    key: mru-spaces
    value: false
    value_type: bool
    apply_command: "defaults write com.apple.dock mru-spaces -bool false"
    min_version: mojave
  - name: "Too new"
    domain: com.apple.dock
    key: other
    value: false
    value_type: bool
    apply_command: "defaults write com.apple.dock other -bool false"
    min_version: sonoma
"""
SPEC_DEV = (
    'version: "1"\nschema: "module"\ndepends_on:\n  - core\n\nactions:\n'
    "  - type: link\n    source: editorconfig\n    destination: ~/.editorconfig\n"
)
SPEC_DEV_ENVS = (
    'version: "1"\nschema: "environments"\n\nenvironments:\n  - language: python\n'
    '    versions:\n      - "3.11.2"\n    manager:\n      name: pyenv\n      plugins:\n'
    "        - name: pyenv-virtualenv\n          virtual_environments:\n"
    '            - version: "3.11.2"\n              name: default-3.11\n'
)


def spec_example_tree(tree):
    tree("manifest.yaml", manifest({"work": {"modules": ["core", "dev"]}}))
    tree("core/module.yaml", SPEC_CORE)
    tree("core/preferences.yaml", SPEC_CORE_PREFS)
    tree("dev/module.yaml", SPEC_DEV)
    tree("dev/editorconfig", "root = true\n")
    tree("dev/environments.yaml", SPEC_DEV_ENVS)


SPEC_MANIFEST = manifest(
    {
        "minimal": {"modules": ["core"]},
        "work": {"extends": "minimal", "modules": ["dev-tools", "work-apps"]},
        "personal": {"extends": "minimal", "modules": ["dev-tools", "media", "gaming"]},
        "full": {"extends": "work", "modules": ["media", "gaming"]},
    }
)


def spec_profiles_tree(tree):
    tree("manifest.yaml", SPEC_MANIFEST)
    for m in ("core", "dev-tools", "work-apps", "media", "gaming"):
        tree("%s/module.yaml" % m, module_cfg())


def find_extracted_root(extract_dir, expected):
    """Find a directory inside extract_dir whose file snapshot equals expected."""
    cands = [Path(extract_dir)] + [p for p in Path(extract_dir).rglob("*") if p.is_dir()]
    for c in cands:
        if file_snapshot(c) == expected:
            return c
    return None


def extract_archive(archive, dest):
    archive = str(archive)
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                path = z.extract(info, dest)
                mode = (info.external_attr >> 16) & 0o777
                if mode and not info.is_dir():
                    os.chmod(path, mode)
        return
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as t:
            t.extractall(dest)
        return
    raise AssertionError("archive %s is neither zip nor tar" % archive)


# ---------------------------------------------------------------- spec example


def test_build_spec_example(tree, rig, work, home):
    spec_example_tree(tree)
    r = rig(
        "build", tree.base, "--os", "macos", "--os-version", "catalina",
        "--profile", "work", "--output", "./build", "--release",
    )
    out = ok(r)
    assert list(out) == ["packages"]
    assert len(out["packages"]) == 1
    e = out["packages"][0]
    assert e["profile"] == "work"
    assert e["os"] == "macos"
    assert e["modules"] == ["core", "dev"]
    assert "archive" in e
    pkg = pkg_dir(e, work)
    assert pkg.is_dir()
    assert os.path.realpath(str(pkg)).startswith(os.path.realpath(str(work / "build")) + os.sep)
    arch = Path(e["archive"])
    if not arch.is_absolute():
        arch = work / arch
    assert arch.is_file()
    assert os.path.realpath(str(arch)).startswith(os.path.realpath(str(work / "build")) + os.sep)

    inst = installer(pkg)
    assert module_files(pkg) == {"dev/editorconfig"}
    assert subdirs(pkg) == ["dev"]
    assert (pkg / "dev" / "editorconfig").read_text() == "root = true\n"

    lines = dry_lines(run_installer(inst, "--dry-run", cwd=work, home=home))
    assert lines == [
        "[rig] install_package brew coreutils",
        "[rig] set_preference Disable dock auto-rearranging",
        "[rig] link dev/editorconfig %s" % (home / ".editorconfig"),
        "[rig] install_runtime pyenv python 3.11.2",
        "[rig] install_plugin pyenv pyenv-virtualenv",
        "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
    ]
    # dry-run does not execute anything
    assert not os.path.lexists(str(home / ".editorconfig"))


def test_build_does_not_require_package_manager_on_build_machine(tree, rig, work):
    tree(
        "sys/module.yaml",
        module_cfg(os={"name": "linux", "package_manager": "apt", "packages": ["zz-nonexistent-pkg"]}),
    )
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    assert entry["os"] == "linux"
    assert entry["modules"] == ["sys"]
    installer(pkg)


# ---------------------------------------------------------------- stdout / profiles


def test_build_no_manifest_default_profile(tree, rig, work):
    tree("b/module.yaml", module_cfg())
    tree("a/module.yaml", module_cfg())
    out = ok(rig("build", tree.base, "--os", "linux", "--output", work / "out"))
    assert len(out["packages"]) == 1
    e = out["packages"][0]
    assert e["profile"] == "default"
    assert e["os"] == "linux"
    assert e["modules"] == ["a", "b"]
    assert "archive" not in e
    pkg = pkg_dir(e, work)
    assert pkg.is_dir()
    assert os.path.realpath(str(pkg)).startswith(os.path.realpath(str(work / "out")) + os.sep)
    installer(pkg)
    assert module_files(pkg) == set()


def test_build_all_leaf_profiles_sorted(tree, rig, work):
    spec_profiles_tree(tree)
    out = ok(rig("build", tree.base, "--os", "macos", "--output", work / "out"))
    profs = [p["profile"] for p in out["packages"]]
    assert profs == ["full", "personal"]
    full, personal = out["packages"]
    assert sorted(full["modules"]) == ["core", "dev-tools", "gaming", "media", "work-apps"]
    assert sorted(personal["modules"]) == ["core", "dev-tools", "gaming", "media"]
    dirs = set()
    for e in out["packages"]:
        assert e["os"] == "macos"
        d = pkg_dir(e, work)
        assert d.is_dir()
        installer(d)
        dirs.add(os.path.realpath(str(d)))
    assert len(dirs) == 2


def test_build_leaf_profiles_sorted_spec_style(tree, rig, work):
    tree(
        "manifest.yaml",
        manifest(
            {
                "zeta": {"modules": ["core"]},
                "alpha": {"modules": ["core"]},
                "mid": {"extends": "alpha", "modules": ["x"]},
            }
        ),
    )
    tree("core/module.yaml", module_cfg())
    tree("x/module.yaml", module_cfg())
    out = ok(rig("build", tree.base, "--os", "linux", "--output", work / "out"))
    assert [p["profile"] for p in out["packages"]] == ["mid", "zeta"]


def test_build_modules_in_plan_order(tree, rig, work):
    tree("manifest.yaml", manifest({"p": {"modules": ["zeta", "app", "lib"]}}))
    tree("zeta/module.yaml", module_cfg())
    tree("app/module.yaml", module_cfg(depends_on=["lib"]))
    tree("lib/module.yaml", module_cfg())
    tree("unused/module.yaml", module_cfg())
    plan = ok(rig("plan", tree.base, "--os", "linux", "--profile", "p"))
    expected = [m["name"] for m in plan["modules"]]
    entry, _ = build_one(rig, tree, work, "--os", "linux", "--profile", "p")
    assert entry["modules"] == expected
    assert entry["modules"].index("lib") < entry["modules"].index("app")
    assert "unused" not in entry["modules"]


def test_build_profile_auto_includes_dependency(tree, rig, work):
    tree("manifest.yaml", manifest({"dev": {"modules": ["py"]}}))
    tree("py/module.yaml", module_cfg(depends_on=["core"]))
    tree("core/module.yaml", module_cfg())
    entry, _ = build_one(rig, tree, work, "--os", "linux", "--profile", "dev")
    assert entry["modules"] == ["core", "py"]


def test_build_os_filter_excludes_modules(tree, rig, work):
    tree("mac/module.yaml", module_cfg(os={"name": "macos"},
         actions=[{"type": "link", "source": "m.txt", "destination": "~/m.txt"}]))
    tree("mac/m.txt", "m")
    tree("lin/module.yaml", module_cfg(os={"name": "linux"},
         actions=[{"type": "link", "source": "l.txt", "destination": "~/l.txt"}]))
    tree("lin/l.txt", "l")
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    assert entry["modules"] == ["lin"]
    assert module_files(pkg) == {"lin/l.txt"}


def test_build_default_output_location_reported(tree, rig, work):
    tree("dev/module.yaml", module_cfg(actions=[{"type": "copy", "source": "f.txt", "destination": "~/f.txt"}]))
    tree("dev/f.txt", "hello")
    out = ok(rig("build", tree.base, "--os", "linux"))
    assert len(out["packages"]) == 1
    e = out["packages"][0]
    assert e["profile"] == "default"
    pkg = pkg_dir(e, work)
    assert pkg.is_dir()
    installer(pkg)
    assert (pkg / "dev" / "f.txt").read_text() == "hello"


# ---------------------------------------------------------------- package contents


def test_build_copies_only_referenced_files(tree, rig, work):
    tree(
        "tools/module.yaml",
        module_cfg(
            actions=[
                {"type": "link", "source": "a.conf", "destination": "~/.a"},
                {"type": "copy", "source": "data.json", "destination": "~/data.json"},
                {"type": "copy", "source": "list.yml", "destination": "~/list.yml"},
                {"type": "run", "source": "setup.sh"},
            ]
        ),
    )
    tree("tools/a.conf", "a")
    tree("tools/data.json", '{"k": 1}')
    tree("tools/list.yml", "- x\n")
    tree("tools/setup.sh", "true\n")
    tree("tools/unused.txt", "nope")
    tree("tools/sub/deep.txt", "nope")
    tree("empty/module.yaml", module_cfg())
    tree("empty/stray.txt", "nope")
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    assert entry["modules"] == ["empty", "tools"]
    assert module_files(pkg) == {
        "tools/a.conf",
        "tools/data.json",
        "tools/list.yml",
        "tools/setup.sh",
    }
    assert subdirs(pkg) == ["tools"]
    assert (pkg / "tools" / "data.json").read_text() == '{"k": 1}'


def test_build_nested_module_paths_preserved(tree, rig, work, home):
    tree("a/b/module.yaml", module_cfg(actions=[{"type": "link", "source": "rc", "destination": "~/.rc"}]))
    tree("a/b/rc", "x")
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    assert entry["modules"] == ["a/b"]
    assert module_files(pkg) == {"a/b/rc"}
    lines = dry_lines(run_installer(installer(pkg), "--dry-run", cwd=work, home=home))
    assert lines == ["[rig] link a/b/rc %s" % (home / ".rc")]


def test_build_wildcard_and_hidden(tree, rig, work, home):
    tree(
        "dots/module.yaml",
        module_cfg(
            actions=[
                {"type": "copy", "source": "*", "destination": "~/conf/"},
            ]
        ),
    )
    tree("dots/b.txt", "b")
    tree("dots/a.png", "a")
    tree("hid/module.yaml", module_cfg(
        actions=[{"type": "link", "source": "zshrc", "destination": "~/zshrc", "hidden": True}]))
    tree("hid/zshrc", "z")
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    assert module_files(pkg) == {"dots/a.png", "dots/b.txt", "hid/zshrc"}
    lines = dry_lines(run_installer(installer(pkg), "--dry-run", cwd=work, home=home))
    assert lines == [
        "[rig] copy dots/a.png %s" % (home / "conf" / "a.png"),
        "[rig] copy dots/b.txt %s" % (home / "conf" / "b.txt"),
        "[rig] link hid/zshrc %s" % (home / ".zshrc"),
    ]


def test_build_profile_excluded_module_files_not_copied(tree, rig, work):
    tree("manifest.yaml", manifest({"p": {"modules": ["in"]}}))
    tree("in/module.yaml", module_cfg(actions=[{"type": "link", "source": "i", "destination": "~/i"}]))
    tree("in/i", "i")
    tree("out/module.yaml", module_cfg(actions=[{"type": "link", "source": "o", "destination": "~/o"}]))
    tree("out/o", "o")
    entry, pkg = build_one(rig, tree, work, "--os", "linux", "--profile", "p")
    assert entry["modules"] == ["in"]
    assert module_files(pkg) == {"in/i"}


# ---------------------------------------------------------------- dry-run format


def test_dry_run_all_action_formats(tree, rig, work, home):
    tree(
        "sys/module.yaml",
        module_cfg(
            os={
                "name": "macos",
                "package_manager": "brew",
                "packages": ["zsh", "coreutils"],
                "applications": ["slack"],
            },
            actions=[
                {"type": "link", "source": "gitconfig", "destination": "~/.gitconfig"},
                {"type": "copy", "source": "hosts", "destination": "/etc/hosts.rig", "elevated": True},
                {"type": "run", "source": "setup.sh", "elevated": True},
            ],
        ),
    )
    tree("sys/gitconfig", "[user]\n")
    tree("sys/hosts", "127.0.0.1 x\n")
    tree("sys/setup.sh", "touch \"$HOME/ran\"\n")
    tree(
        "sys/prefs.json",
        {
            "version": "1",
            "schema": "preferences",
            "preferences": [
                {
                    "name": "Show all extensions",
                    "domain": "NSGlobalDomain",
                    "key": "AppleShowAllExtensions",
                    "value": True,
                    "value_type": "bool",
                    "apply_command": "touch \"$HOME/pref-applied\"",
                }
            ],
        },
    )
    tree("sys/dock.json", {"version": "1", "schema": "dock", "os": "macos", "items": ["Safari", "Mail", "Notes"]})
    tree(
        "sys/env.json",
        {
            "version": "1",
            "schema": "environments",
            "environments": [
                {"language": "java", "versions": ["17"], "manager": {"name": "jenv"}},
            ],
        },
    )
    entry, pkg = build_one(rig, tree, work, "--os", "macos")
    assert module_files(pkg) == {"sys/gitconfig", "sys/hosts", "sys/setup.sh"}
    res = run_installer(installer(pkg), "--dry-run", cwd=work, home=home)
    assert dry_lines(res) == [
        "[rig] install_package brew coreutils",
        "[rig] install_package brew zsh",
        "[rig] install_application brew slack",
        "[rig] link sys/gitconfig %s" % (home / ".gitconfig"),
        "[rig] copy sys/hosts /etc/hosts.rig",
        "[rig] run sys/setup.sh",
        "[rig] set_preference Show all extensions",
        "[rig] configure_dock 3 items",
        "[rig] install_runtime jenv java 17",
    ]
    # nothing executed
    assert not os.path.lexists(str(home / ".gitconfig"))
    assert not (home / "ran").exists()
    assert not (home / "pref-applied").exists()


def test_dry_run_plan_order_across_modules(tree, rig, work, home):
    tree("b/module.yaml", module_cfg(os={"name": "linux", "package_manager": "apt", "packages": ["curl"]}))
    tree("a/module.yaml", module_cfg(depends_on=["b"], os={"name": "linux", "package_manager": "apt",
                                                         "applications": ["vlc"]}))
    tree("c/module.yaml", module_cfg(actions=[{"type": "run", "source": "go.sh"}]))
    tree("c/go.sh", "true\n")
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    assert entry["modules"] == ["b", "a", "c"]
    lines = dry_lines(run_installer(installer(pkg), "--dry-run", cwd=work, home=home))
    assert lines == [
        "[rig] install_package apt curl",
        "[rig] install_application apt vlc",
        "[rig] run c/go.sh",
    ]


def test_dry_run_environment_actions(tree, rig, work, home):
    tree(
        "dev/environments.yaml",
        """\
version: "1"
schema: "environments"
environments:
  - language: python
    versions:
      - "3.11.2"
      - "3.10.8"
    manager:
      name: pyenv
      plugins:
        - name: pyenv-virtualenv
          virtual_environments:
            - version: "3.11.2"
              name: default-3.11
            - version: "3.10.8"
              name: legacy
""",
    )
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    assert module_files(pkg) == set()
    plan = ok(rig("plan", tree.base, "--os", "linux"))
    acts = plan["modules"][0]["actions"]
    expected = []
    for a in acts:
        if a["type"] == "install_runtime":
            expected.append("[rig] install_runtime %s %s %s" % (a["manager"], a["language"], a["version"]))
        elif a["type"] == "install_plugin":
            expected.append("[rig] install_plugin %s %s" % (a["manager"], a["plugin"]))
        elif a["type"] == "create_virtual_env":
            expected.append("[rig] create_virtual_env %s %s %s" % (a["manager"], a["plugin"], a["name"]))
    lines = dry_lines(run_installer(installer(pkg), "--dry-run", cwd=work, home=home))
    assert lines == expected
    assert len(lines) == 5


def test_dry_run_os_version_filters_preferences(tree, rig, work, home):
    tree("core/module.yaml", SPEC_CORE)
    tree("core/preferences.yaml", SPEC_CORE_PREFS)
    entry, pkg = build_one(rig, tree, work, "--os", "macos", "--os-version", "sonoma")
    lines = dry_lines(run_installer(installer(pkg), "--dry-run", cwd=work, home=home))
    assert lines == [
        "[rig] install_package brew coreutils",
        "[rig] set_preference Disable dock auto-rearranging",
        "[rig] set_preference Too new",
    ]
    entry, pkg = build_one(rig, tree, work, "--os", "macos", "--os-version", "catalina")
    lines = dry_lines(run_installer(installer(pkg), "--dry-run", cwd=work, home=home))
    assert lines == [
        "[rig] install_package brew coreutils",
        "[rig] set_preference Disable dock auto-rearranging",
    ]


def test_dry_run_empty_plan_prints_nothing(tree, rig, work, home):
    tree("a/module.yaml", module_cfg())
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    res = run_installer(installer(pkg), "--dry-run", cwd=work, home=home)
    assert dry_lines(res) == []


# ---------------------------------------------------------------- normal execution


def exec_tree(tree):
    tree(
        "files/module.yaml",
        module_cfg(
            actions=[
                {"type": "link", "source": "rc", "destination": "~/deep/dir/.rc"},
                {"type": "copy", "source": "conf.txt", "destination": "~/cfg/sub/conf.txt"},
                {"type": "run", "source": "plain.sh"},
                {"type": "run", "source": "exec.sh"},
            ]
        ),
    )
    tree("files/rc", "rc-content\n")
    tree("files/conf.txt", "conf-content\n")
    tree("files/plain.sh", 'echo plain > "$HOME/plain-ran"\n')
    p = tree("files/exec.sh", '#!/bin/sh\necho exec > "$HOME/exec-ran"\n')
    os.chmod(str(p), 0o755)


def check_exec_effects(home, pkg):
    link = home / "deep" / "dir" / ".rc"
    assert link.is_symlink()
    assert os.path.realpath(str(link)) == os.path.realpath(str(pkg / "files" / "rc"))
    assert link.read_text() == "rc-content\n"
    c = home / "cfg" / "sub" / "conf.txt"
    assert c.is_file() and not c.is_symlink()
    assert c.read_text() == "conf-content\n"
    assert (home / "plain-ran").read_text().strip() == "plain"
    assert (home / "exec-ran").read_text().strip() == "exec"


def test_build_does_not_execute_actions(tree, rig, work, home):
    exec_tree(tree)
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    assert not os.path.lexists(str(home / "deep"))
    assert not (home / "cfg").exists()
    assert not (home / "plain-ran").exists()
    assert not (home / "exec-ran").exists()


def test_installer_executes_from_package_dir(tree, rig, work, home):
    exec_tree(tree)
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    inst = installer(pkg)
    res = run_installer("./" + inst.name, cwd=pkg, home=home)
    assert res.code == 0, res.stdout + res.stderr
    check_exec_effects(home, pkg)


def test_installer_executes_via_absolute_path_other_cwd(tree, rig, work, home, tmp_path):
    exec_tree(tree)
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    inst = installer(pkg).resolve()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    res = run_installer(inst, cwd=elsewhere, home=home)
    assert res.code == 0, res.stdout + res.stderr
    check_exec_effects(home, pkg)
    assert list(elsewhere.iterdir()) == []


def test_installer_dry_run_via_absolute_path_other_cwd(tree, rig, work, home, tmp_path):
    exec_tree(tree)
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    lines = dry_lines(run_installer(installer(pkg).resolve(), "--dry-run", cwd=elsewhere, home=home))
    assert lines == [
        "[rig] link files/rc %s" % (home / "deep" / "dir" / ".rc"),
        "[rig] copy files/conf.txt %s" % (home / "cfg" / "sub" / "conf.txt"),
        "[rig] run files/plain.sh",
        "[rig] run files/exec.sh",
    ]
    assert not os.path.lexists(str(home / "deep"))
    assert not (home / "plain-ran").exists()


def test_installer_works_after_moving_package(tree, rig, work, home, tmp_path):
    exec_tree(tree)
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    name = installer(pkg).name
    moved = tmp_path / "moved" / "pkg"
    moved.parent.mkdir()
    shutil.copytree(str(pkg), str(moved), symlinks=True)
    shutil.rmtree(str(pkg))
    shutil.rmtree(str(tree.base))
    res = run_installer(moved / name, cwd=tmp_path, home=home)
    assert res.code == 0, res.stdout + res.stderr
    check_exec_effects(home, moved)


def test_installer_set_preference_check_state(tree, rig, work, home):
    def p(name, **extra):
        d = {
            "name": name,
            "domain": "com.example",
            "key": name,
            "value": True,
            "value_type": "bool",
            "apply_command": 'echo applied > "$HOME/applied-%s"' % name,
        }
        d.update(extra)
        return d

    tree(
        "prefs/prefs.json",
        {
            "version": "1",
            "schema": "preferences",
            "preferences": [
                p("already", check_command='cat "$HOME/state-already"', expected_state="1"),
                p("differs", check_command='cat "$HOME/state-differs"', expected_state="1"),
                p("nocheck"),
                p("checkonly", check_command='cat "$HOME/state-already"'),
            ],
        },
    )
    (home / "state-already").write_text("1\n")
    (home / "state-differs").write_text("0\n")
    entry, pkg = build_one(rig, tree, work, "--os", "macos")
    res = run_installer(installer(pkg), cwd=pkg, home=home)
    assert res.code == 0, res.stdout + res.stderr
    assert not (home / "applied-already").exists()
    assert (home / "applied-differs").exists()
    assert (home / "applied-nocheck").exists()
    assert (home / "applied-checkonly").exists()


# ---------------------------------------------------------------- release


def test_release_archive_reproduces_package(tree, rig, work, home, tmp_path):
    exec_tree(tree)
    out = ok(rig("build", tree.base, "--os", "linux", "--output", work / "out", "--release"))
    e = out["packages"][0]
    pkg = pkg_dir(e, work)
    arch = Path(e["archive"])
    if not arch.is_absolute():
        arch = work / arch
    assert arch.is_file()
    expected = file_snapshot(pkg)
    dest = tmp_path / "extracted"
    dest.mkdir()
    extract_archive(arch, str(dest))
    root = find_extracted_root(dest, expected)
    assert root is not None, (sorted(file_snapshot(dest)), sorted(expected))
    inst_name = installer(pkg).name
    assert os.access(str(root / inst_name), os.X_OK)
    lines = dry_lines(run_installer(root / inst_name, "--dry-run", cwd=tmp_path, home=home))
    assert len(lines) == 4


def test_release_archive_per_package(tree, rig, work):
    spec_profiles_tree(tree)
    out = ok(rig("build", tree.base, "--os", "macos", "--output", work / "out", "--release"))
    archives = set()
    for e in out["packages"]:
        a = Path(e["archive"])
        if not a.is_absolute():
            a = work / a
        assert a.is_file()
        archives.add(os.path.realpath(str(a)))
    assert len(archives) == 2


def test_no_archive_without_release(tree, rig, work):
    tree("a/module.yaml", module_cfg())
    out = ok(rig("build", tree.base, "--os", "linux", "--output", work / "out"))
    for e in out["packages"]:
        assert "archive" not in e
        assert set(e) == {"profile", "os", "directory", "modules"}


# ---------------------------------------------------------------- overwrite


def test_rebuild_overwrites_package(tree, rig, work, home):
    tree("m/module.yaml", module_cfg(actions=[{"type": "copy", "source": "f.txt", "destination": "~/f.txt"}]))
    tree("m/f.txt", "v1")
    e1, pkg1 = build_one(rig, tree, work, "--os", "linux", "--release")
    assert (pkg1 / "m" / "f.txt").read_text() == "v1"
    tree("m/module.yaml", module_cfg(actions=[{"type": "copy", "source": "g.txt", "destination": "~/g.txt"}]))
    tree("m/g.txt", "v2")
    tree("m/f.txt", "v1-changed")
    e2, pkg2 = build_one(rig, tree, work, "--os", "linux", "--release")
    assert os.path.realpath(str(pkg1)) == os.path.realpath(str(pkg2))
    assert (pkg2 / "m" / "g.txt").read_text() == "v2"
    lines = dry_lines(run_installer(installer(pkg2), "--dry-run", cwd=work, home=home))
    assert lines == ["[rig] copy m/g.txt %s" % (home / "g.txt")]


def test_build_leaves_other_profiles_and_os_untouched(tree, rig, work):
    tree("manifest.yaml", manifest({"a": {"modules": ["m"]}, "b": {"modules": ["m"]}}))
    tree("m/module.yaml", module_cfg(actions=[{"type": "copy", "source": "f.txt", "destination": "~/f.txt"}]))
    tree("m/f.txt", "orig")
    out_dir = work / "out"
    ea, pa = build_one(rig, tree, work, "--os", "linux", "--profile", "a", "--release")
    snap_a = snapshot(pa)
    arch_a = Path(ea["archive"])
    if not arch_a.is_absolute():
        arch_a = work / arch_a
    arch_a_bytes = arch_a.read_bytes()
    tree("m/f.txt", "changed")
    eb, pb = build_one(rig, tree, work, "--os", "linux", "--profile", "b", "--release")
    assert os.path.realpath(str(pa)) != os.path.realpath(str(pb))
    assert snapshot(pa) == snap_a
    assert arch_a.read_bytes() == arch_a_bytes
    em, pm = build_one(rig, tree, work, "--os", "macos", "--profile", "a")
    assert os.path.realpath(str(pa)) != os.path.realpath(str(pm))
    assert snapshot(pa) == snap_a
    assert (pm / "m" / "f.txt").read_text() == "changed"
    assert (pb / "m" / "f.txt").read_text() == "changed"


def test_build_leaves_unrelated_files_in_output(tree, rig, work):
    tree("a/module.yaml", module_cfg())
    out_dir = work / "out"
    out_dir.mkdir()
    (out_dir / "keep.txt").write_text("keep")
    ok(rig("build", tree.base, "--os", "linux", "--output", out_dir))
    assert (out_dir / "keep.txt").read_text() == "keep"


# ---------------------------------------------------------------- errors


def assert_fails_without_artifacts(r, out_dir, before):
    assert r.code == 1, r.stdout + r.stderr
    assert snapshot(out_dir) == before


def prepared_out(work):
    out_dir = work / "out"
    out_dir.mkdir()
    (out_dir / "keep.txt").write_text("keep")
    return out_dir, snapshot(out_dir)


def test_build_missing_os_flag(tree, rig, work):
    tree("a/module.yaml", module_cfg())
    out_dir, before = prepared_out(work)
    r = rig("build", tree.base, "--output", out_dir)
    assert_fails_without_artifacts(r, out_dir, before)
    assert r.err_json() == {"error": "missing_flag", "details": "--os is required for build"}


def test_build_unknown_profile(tree, rig, work):
    spec_profiles_tree(tree)
    out_dir, before = prepared_out(work)
    r = rig("build", tree.base, "--os", "macos", "--profile", "gamer", "--output", out_dir)
    assert_fails_without_artifacts(r, out_dir, before)
    err = r.err_json()
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'gamer'"


def test_build_no_manifest_with_profile(tree, rig, work):
    tree("a/module.yaml", module_cfg())
    out_dir, before = prepared_out(work)
    r = rig("build", tree.base, "--os", "linux", "--profile", "work", "--output", out_dir)
    assert_fails_without_artifacts(r, out_dir, before)
    assert r.err_json()["error"] == "no_manifest"


def test_build_invalid_profile_selected(tree, rig, work):
    tree("manifest.yaml", manifest({"p": {"modules": ["core", "ghost"]}}))
    tree("core/module.yaml", module_cfg())
    out_dir, before = prepared_out(work)
    r = rig("build", tree.base, "--os", "linux", "--profile", "p", "--output", out_dir)
    assert_fails_without_artifacts(r, out_dir, before)
    err = r.err_json()
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "p"
    assert err["missing_modules"] == ["ghost"]


def test_build_leaf_invalid_first_alphabetical_no_artifacts(tree, rig, work):
    tree(
        "manifest.yaml",
        manifest(
            {
                "aaa": {"modules": ["core"]},
                "zed": {"modules": ["core", "nope"]},
                "mid": {"modules": ["core", "missing"]},
            }
        ),
    )
    tree("core/module.yaml", module_cfg())
    out_dir, before = prepared_out(work)
    r = rig("build", tree.base, "--os", "linux", "--output", out_dir, "--release")
    assert_fails_without_artifacts(r, out_dir, before)
    err = r.err_json()
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "mid"
    assert err["missing_modules"] == ["missing"]


def test_build_circular_inheritance(tree, rig, work):
    tree(
        "manifest.yaml",
        manifest({"x": {"extends": "y", "modules": ["core"]}, "y": {"extends": "x", "modules": ["core"]}}),
    )
    tree("core/module.yaml", module_cfg())
    out_dir, before = prepared_out(work)
    r = rig("build", tree.base, "--os", "linux", "--profile", "x", "--output", out_dir)
    assert_fails_without_artifacts(r, out_dir, before)
    err = r.err_json()
    assert err["error"] == "circular_inheritance"
    assert err["cycle"][0] == err["cycle"][-1]


def test_build_profile_error_does_not_overwrite_existing_package(tree, rig, work):
    tree("manifest.yaml", manifest({"p": {"modules": ["m"]}}))
    tree("m/module.yaml", module_cfg(actions=[{"type": "copy", "source": "f.txt", "destination": "~/f.txt"}]))
    tree("m/f.txt", "orig")
    e, pkg = build_one(rig, tree, work, "--os", "linux", "--profile", "p", "--release")
    before = snapshot(work / "out")
    tree("manifest.yaml", manifest({"p": {"modules": ["m", "ghost"]}}))
    tree("m/f.txt", "changed")
    r = rig("build", tree.base, "--os", "linux", "--profile", "p", "--output", work / "out", "--release")
    assert r.code == 1
    assert r.err_json()["error"] == "invalid_profile"
    assert snapshot(work / "out") == before


def test_build_validation_failed(tree, rig, work):
    tree("a/module.yaml", 'version: "2"\nschema: "module"\n')
    r = rig("build", tree.base, "--os", "linux", "--output", work / "out")
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


def test_build_file_not_found(tree, rig, work):
    tree("a/module.yaml", module_cfg(actions=[{"type": "link", "source": "nope", "destination": "~/x"}]))
    r = rig("build", tree.base, "--os", "linux", "--output", work / "out")
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_build_missing_dependency(tree, rig, work):
    tree("web/module.yaml", module_cfg(depends_on=["net"]))
    r = rig("build", tree.base, "--os", "linux", "--output", work / "out")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "web", "missing": "net"}


def test_build_circular_dependency(tree, rig, work):
    tree("a/module.yaml", module_cfg(depends_on=["b"]))
    tree("b/module.yaml", module_cfg(depends_on=["a"]))
    r = rig("build", tree.base, "--os", "linux", "--output", work / "out")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "circular_dependency"
    assert set(err["cycle"]) == {"a", "b"}
    assert err["cycle"][0] == err["cycle"][-1]


def test_build_conflict(tree, rig, work):
    link = [{"type": "link", "source": "f", "destination": "~/.same"}]
    tree("a/module.yaml", module_cfg(actions=link))
    tree("a/f", "")
    tree("b/module.yaml", module_cfg(actions=link))
    tree("b/f", "")
    r = rig("build", tree.base, "--os", "linux", "--output", work / "out")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert [s["module"] for s in err["conflicts"][0]["sources"]] == ["a", "b"]


def test_build_error_order_file_not_found_first(tree, rig, work):
    link = [{"type": "link", "source": "f", "destination": "~/.same"}]
    tree("a/module.yaml", module_cfg(depends_on=["ghost"], actions=link))
    tree("a/f", "")
    tree("b/module.yaml", module_cfg(actions=link + [{"type": "copy", "source": "nope", "destination": "~/n"}]))
    tree("b/f", "")
    r = rig("build", tree.base, "--os", "linux", "--output", work / "out")
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_build_error_order_dependency_before_conflict(tree, rig, work):
    link = [{"type": "link", "source": "f", "destination": "~/.same"}]
    tree("a/module.yaml", module_cfg(depends_on=["ghost"], actions=link))
    tree("a/f", "")
    tree("b/module.yaml", module_cfg(actions=link))
    tree("b/f", "")
    r = rig("build", tree.base, "--os", "linux", "--output", work / "out")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "a", "missing": "ghost"}


def test_build_conflict_avoided_by_os_filter(tree, rig, work):
    link = [{"type": "link", "source": "f", "destination": "~/.same"}]
    tree("a/module.yaml", module_cfg(os={"name": "linux"}, actions=link))
    tree("a/f", "a")
    tree("b/module.yaml", module_cfg(os={"name": "macos"}, actions=link))
    tree("b/f", "b")
    entry, pkg = build_one(rig, tree, work, "--os", "linux")
    assert entry["modules"] == ["a"]
    assert module_files(pkg) == {"a/f"}
