"""Checkpoint: `build` command generating standalone bash installer packages."""
import json
import os
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from conftest import run_rig, write

RUN_TIMEOUT = 30


# ---------------------------------------------------------------- helpers


def module(root, name, cfg=None, files=None, cfg_name="module.json"):
    d = root / name
    full = {"version": "1", "schema": "module"}
    full.update(cfg or {})
    write(d / cfg_name, full)
    for fname, content in (files or {}).items():
        write(d / fname, content)
    return d


def manifest(root, profiles):
    write(root / "manifest.json", {"version": "1", "schema": "manifest", "profiles": profiles})


def prefs(root, name, entries):
    write(root / name / "preferences.json",
          {"version": "1", "schema": "preferences", "preferences": entries})


def build(root, home, *args, cwd=None):
    return run_rig(["build", root] + [str(a) for a in args], home, cwd=cwd)


def build_ok(root, home, *args, cwd=None):
    r = build(root, home, *args, cwd=cwd)
    assert r.code == 0, r.stderr
    return r.out_json()


def build_err(root, home, *args, cwd=None):
    r = build(root, home, *args, cwd=cwd)
    assert r.code == 1, r.stdout
    return r.err_json()


def pkg_dir(entry, cwd=None):
    p = Path(entry["directory"])
    if not p.is_absolute():
        p = Path(cwd) / p
    return p.resolve()


def installer(pkg):
    exes = [p for p in Path(pkg).iterdir() if p.is_file() and os.access(p, os.X_OK)]
    assert len(exes) == 1, [p.name for p in Path(pkg).iterdir()]
    return exes[0]


def source_files(pkg):
    """Relative paths of all files located in subdirectories of the package."""
    pkg = Path(pkg)
    out = set()
    for p in pkg.rglob("*"):
        if p.is_file() and p.parent != pkg:
            out.add(p.relative_to(pkg).as_posix())
    return out


def all_files(base):
    base = Path(base)
    return {p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file()}


def run_installer(inst, home, *args, cwd=None):
    env = dict(os.environ)
    env["HOME"] = str(home)
    return subprocess.run(
        [str(inst)] + list(args),
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
        env=env,
        cwd=str(cwd) if cwd else str(Path(inst).parent),
        stdin=subprocess.DEVNULL,
    )


def dry_run_lines(inst, home, cwd=None):
    p = run_installer(inst, home, "--dry-run", cwd=cwd)
    assert p.returncode == 0, p.stderr
    return [ln.rstrip() for ln in p.stdout.splitlines() if ln.startswith("[rig]")]


def extract(archive, dest):
    archive = str(archive)
    dest.mkdir(parents=True, exist_ok=True)
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tf:
            tf.extractall(dest, filter="data")
    elif zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)
    else:
        shutil.unpack_archive(archive, str(dest))


def extracted_matches(dest, pkg):
    expected = all_files(pkg)
    got = all_files(dest)
    if got == expected:
        base = dest
    else:
        subdirs = [p for p in dest.iterdir() if p.is_dir()]
        assert len(subdirs) == 1 and all_files(subdirs[0]) == expected, (got, expected)
        base = subdirs[0]
    for rel in expected:
        assert (base / rel).read_bytes() == (Path(pkg) / rel).read_bytes(), rel


SPEC_PREFS_YAML = """version: "1"
schema: "preferences"
preferences:
  - name: Disable dock auto-rearranging
    domain: com.apple.dock
    key: mru-spaces
    value: false
    value_type: bool
    apply_command: defaults write com.apple.dock mru-spaces -bool false
    min_version: mojave
  - name: Old only
    domain: com.apple.dock
    key: old
    value: true
    value_type: bool
    apply_command: defaults write com.apple.dock old -bool true
    max_version: mojave
"""


def spec_example(root):
    module(root, "core", {"os": {"name": "macos", "package_manager": "brew",
                                 "packages": ["coreutils"]}})
    write(root / "core" / "preferences.yaml", SPEC_PREFS_YAML)
    module(root, "dev", {
        "depends_on": ["core"],
        "actions": [{"type": "link", "source": "editorconfig", "destination": "~/.editorconfig"}],
    }, files={"editorconfig": "root = true\n", "unused.txt": "nope"})
    write(root / "dev" / "environments.json", {
        "version": "1", "schema": "environments",
        "environments": [{
            "language": "python", "versions": ["3.11.2"],
            "manager": {"name": "pyenv", "plugins": [{
                "name": "pyenv-virtualenv",
                "virtual_environments": [{"version": "3.11.2", "name": "default-3.11"}],
            }]},
        }],
    })
    manifest(root, {"work": {"modules": ["core", "dev"]}})


SPEC_DRY_RUN = [
    "[rig] install_package brew coreutils",
    "[rig] set_preference Disable dock auto-rearranging",
    "[rig] link dev/editorconfig {home}/.editorconfig",
    "[rig] install_runtime pyenv python 3.11.2",
    "[rig] install_plugin pyenv pyenv-virtualenv",
    "[rig] create_virtual_env pyenv pyenv-virtualenv default-3.11",
]


# ---------------------------------------------------------------- spec example


def test_spec_example_release(env, tmp_path):
    root, home = env
    spec_example(root)
    out = tmp_path / "build"
    data = build_ok(root, home, "--os", "macos", "--os-version", "catalina",
                    "--profile", "work", "--output", out, "--release")
    assert list(data.keys()) == ["packages"]
    assert len(data["packages"]) == 1
    entry = data["packages"][0]
    assert entry["profile"] == "work"
    assert entry["os"] == "macos"
    assert entry["modules"] == ["core", "dev"]
    pkg = pkg_dir(entry)
    assert pkg.is_dir()
    assert out.resolve() in pkg.parents
    installer(pkg)
    assert source_files(pkg) == {"dev/editorconfig"}
    assert not (pkg / "core").exists()
    assert (pkg / "dev" / "editorconfig").read_text() == "root = true\n"
    archive = Path(entry["archive"]).resolve()
    assert archive.is_file()
    assert out.resolve() in archive.parents


def test_spec_example_dry_run(env, tmp_path):
    root, home = env
    spec_example(root)
    data = build_ok(root, home, "--os", "macos", "--os-version", "catalina",
                    "--profile", "work", "--output", tmp_path / "build")
    pkg = pkg_dir(data["packages"][0])
    assert "archive" not in data["packages"][0]
    lines = dry_run_lines(installer(pkg), home)
    assert lines == [l.format(home=home) for l in SPEC_DRY_RUN]


def test_dry_run_from_other_cwd_via_absolute_path(env, tmp_path):
    root, home = env
    spec_example(root)
    data = build_ok(root, home, "--os", "macos", "--os-version", "catalina",
                    "--profile", "work", "--output", tmp_path / "build")
    pkg = pkg_dir(data["packages"][0])
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    lines = dry_run_lines(installer(pkg).resolve(), home, cwd=elsewhere)
    assert lines == [l.format(home=home) for l in SPEC_DRY_RUN]


def test_release_archive_reproduces_package(env, tmp_path):
    root, home = env
    spec_example(root)
    data = build_ok(root, home, "--os", "macos", "--profile", "work",
                    "--output", tmp_path / "build", "--release")
    entry = data["packages"][0]
    dest = tmp_path / "extracted"
    extract(Path(entry["archive"]), dest)
    extracted_matches(dest, pkg_dir(entry))


def test_relative_output_dir(env, tmp_path):
    root, home = env
    spec_example(root)
    cwd = tmp_path / "work"
    cwd.mkdir()
    data = build_ok(root, home, "--os", "macos", "--profile", "work",
                    "--output", "build", "--release", cwd=cwd)
    entry = data["packages"][0]
    pkg = pkg_dir(entry, cwd)
    assert pkg.is_dir()
    assert (cwd / "build").resolve() in pkg.parents
    arch = Path(entry["archive"])
    if not arch.is_absolute():
        arch = cwd / arch
    assert arch.resolve().is_file()
    assert (cwd / "build").resolve() in arch.resolve().parents


def test_default_output_location_reported(env, tmp_path):
    root, home = env
    spec_example(root)
    cwd = tmp_path / "work"
    cwd.mkdir()
    data = build_ok(root, home, "--os", "macos", "--profile", "work", cwd=cwd)
    pkg = pkg_dir(data["packages"][0], cwd)
    assert pkg.is_dir()
    installer(pkg)
    assert source_files(pkg) == {"dev/editorconfig"}


# ---------------------------------------------------------------- profile selection


def test_no_manifest_builds_default_package(env, tmp_path):
    root, home = env
    module(root, "zsh", {"actions": [{"type": "link", "source": "zshrc", "destination": "~/.zshrc"}]},
           files={"zshrc": "z"})
    module(root, "git", {"actions": [{"type": "copy", "source": "gitconfig", "destination": "~/.gitconfig"}]},
           files={"gitconfig": "g"})
    data = build_ok(root, home, "--os", "linux", "--output", tmp_path / "out")
    assert len(data["packages"]) == 1
    entry = data["packages"][0]
    assert entry["profile"] == "default"
    assert entry["os"] == "linux"
    assert entry["modules"] == ["git", "zsh"]
    pkg = pkg_dir(entry)
    assert source_files(pkg) == {"git/gitconfig", "zsh/zshrc"}
    assert dry_run_lines(installer(pkg), home) == [
        "[rig] copy git/gitconfig %s/.gitconfig" % home,
        "[rig] link zsh/zshrc %s/.zshrc" % home,
    ]


def test_leaf_profiles_built_sorted(env, tmp_path):
    root, home = env
    for m in ["core", "dev-tools", "work-apps", "media", "gaming"]:
        module(root, m, {"actions": [{"type": "copy", "source": "f", "destination": "/opt/rig-test/%s" % m}]},
               files={"f": m})
    manifest(root, {
        "minimal": {"modules": ["core"]},
        "work": {"extends": "minimal", "modules": ["dev-tools", "work-apps"]},
        "personal": {"extends": "minimal", "modules": ["dev-tools", "media", "gaming"]},
        "full": {"extends": "work", "modules": ["media", "gaming"]},
    })
    data = build_ok(root, home, "--os", "macos", "--output", tmp_path / "out")
    assert [p["profile"] for p in data["packages"]] == ["full", "personal"]
    dirs = [pkg_dir(p) for p in data["packages"]]
    assert dirs[0] != dirs[1]
    for entry in data["packages"]:
        assert entry["os"] == "macos"
        r = run_rig(["plan", root, "--os", "macos", "--profile", entry["profile"]], home)
        assert r.code == 0, r.stderr
        assert entry["modules"] == [m["name"] for m in r.out_json()["modules"]]
        pkg = pkg_dir(entry)
        assert source_files(pkg) == {"%s/f" % m for m in entry["modules"]}
        assert dry_run_lines(installer(pkg), home) == [
            "[rig] copy %s/f /opt/rig-test/%s" % (m, m) for m in entry["modules"]
        ]
    assert set(data["packages"][1]["modules"]) == {"core", "dev-tools", "media", "gaming"}


def test_modules_in_plan_order_not_alphabetical(env, tmp_path):
    root, home = env
    module(root, "zeta", {})
    module(root, "alpha", {"depends_on": ["zeta"]})
    module(root, "beta", {})
    manifest(root, {"p": {"modules": ["beta", "alpha"]}})
    data = build_ok(root, home, "--os", "linux", "--profile", "p", "--output", tmp_path / "out")
    r = run_rig(["plan", root, "--os", "linux", "--profile", "p"], home)
    expected = [m["name"] for m in r.out_json()["modules"]]
    assert data["packages"][0]["modules"] == expected
    assert expected != sorted(expected)


def test_os_filter_excludes_modules_and_files(env, tmp_path):
    root, home = env
    module(root, "mac", {"os": {"name": "macos", "package_manager": "brew", "packages": ["git"]},
                         "actions": [{"type": "link", "source": "a", "destination": "~/a"}]},
           files={"a": "a"})
    module(root, "lin", {"os": {"name": "linux", "package_manager": "apt", "packages": ["curl"]},
                         "actions": [{"type": "link", "source": "b", "destination": "~/b"}]},
           files={"b": "b"})
    write(root / "lin" / "dock.json", {"version": "1", "schema": "dock", "os": "macos",
                                        "items": ["/Applications/A.app"]})
    data = build_ok(root, home, "--os", "linux", "--output", tmp_path / "out")
    entry = data["packages"][0]
    assert entry["modules"] == ["lin"]
    pkg = pkg_dir(entry)
    assert source_files(pkg) == {"lin/b"}
    assert dry_run_lines(installer(pkg), home) == [
        "[rig] install_package apt curl",
        "[rig] link lin/b %s/b" % home,
    ]


# ---------------------------------------------------------------- package contents


def test_only_referenced_files_copied(env, tmp_path):
    root, home = env
    module(root, "tools", {
        "actions": [
            {"type": "copy", "source": "settings.json", "destination": "~/settings.json"},
            {"type": "link", "source": "conf/app.yml", "destination": "~/.app.yml"},
            {"type": "run", "source": "setup.sh"},
        ],
    }, files={
        "settings.json": '{"theme": "dark"}',
        "conf/app.yml": "a: 1\n",
        "setup.sh": "true\n",
        "unused.txt": "x",
        "other/unused2": "y",
    })
    prefs(root, "tools", [{"name": "P", "domain": "d", "key": "k", "value": 1,
                           "value_type": "int", "apply_command": "true"}])
    module(root, "empty", {"os": {"name": "linux", "package_manager": "apt", "packages": ["jq"]}},
           files={"stray": "s"})
    data = build_ok(root, home, "--os", "linux", "--output", tmp_path / "out")
    entry = data["packages"][0]
    assert entry["modules"] == ["empty", "tools"]
    pkg = pkg_dir(entry)
    assert source_files(pkg) == {"tools/settings.json", "tools/conf/app.yml", "tools/setup.sh"}
    assert not (pkg / "empty").exists()
    assert not (pkg / "tools" / "module.json").exists()
    assert not (pkg / "tools" / "preferences.json").exists()
    assert (pkg / "tools" / "settings.json").read_text() == '{"theme": "dark"}'
    assert dry_run_lines(installer(pkg), home) == [
        "[rig] install_package apt jq",
        "[rig] copy tools/settings.json %s/settings.json" % home,
        "[rig] link tools/conf/app.yml %s/.app.yml" % home,
        "[rig] run tools/setup.sh",
        "[rig] set_preference P",
    ]


def test_wildcard_and_nested_module(env, tmp_path):
    root, home = env
    module(root, "tools/vim", {"actions": [{"type": "link", "source": "*", "destination": "~/", "hidden": True}]},
           files={"vimrc": "v", "gvimrc": "g", "sub/skip": "s"})
    data = build_ok(root, home, "--os", "macos", "--output", tmp_path / "out")
    entry = data["packages"][0]
    assert entry["modules"] == ["tools/vim"]
    pkg = pkg_dir(entry)
    assert source_files(pkg) == {"tools/vim/gvimrc", "tools/vim/vimrc"}
    assert dry_run_lines(installer(pkg), home) == [
        "[rig] link tools/vim/gvimrc %s/.gvimrc" % home,
        "[rig] link tools/vim/vimrc %s/.vimrc" % home,
    ]


def test_dry_run_all_action_types(env, tmp_path):
    root, home = env
    module(root, "sys", {
        "os": {"name": "macos", "package_manager": "brew",
               "packages": ["zsh", "git"], "applications": ["firefox"]},
        "actions": [
            {"type": "link", "source": "a", "destination": "/opt/rig-a"},
            {"type": "copy", "source": "b", "destination": "/opt/rig-b", "elevated": True},
            {"type": "run", "source": "s.sh", "elevated": True},
        ],
    }, files={"a": "a", "b": "b", "s.sh": "true\n"})
    prefs(root, "sys", [{"name": "Show hidden files", "domain": "com.apple.finder",
                         "key": "AppleShowAllFiles", "value": True, "value_type": "bool",
                         "apply_command": "defaults write com.apple.finder AppleShowAllFiles -bool true",
                         "check_command": "defaults read com.apple.finder AppleShowAllFiles",
                         "expected_state": "1"}])
    write(root / "sys" / "dock.json", {"version": "1", "schema": "dock", "os": "macos",
                                        "items": ["/Applications/A.app", "/Applications/B.app",
                                                  "/Applications/C.app"]})
    write(root / "sys" / "environments.json", {
        "version": "1", "schema": "environments",
        "environments": [
            {"language": "nodejs", "versions": ["20.1.0"],
             "manager": {"name": "asdf", "plugins": [
                 {"name": "asdf-venv", "virtual_environments": [{"version": "20.1.0", "name": "web"}]}]}},
            {"language": "java", "versions": ["17"], "manager": {"name": "jenv"}},
        ],
    })
    data = build_ok(root, home, "--os", "macos", "--output", tmp_path / "out")
    pkg = pkg_dir(data["packages"][0])
    assert dry_run_lines(installer(pkg), home) == [
        "[rig] install_package brew git",
        "[rig] install_package brew zsh",
        "[rig] install_application brew firefox",
        "[rig] link sys/a /opt/rig-a",
        "[rig] copy sys/b /opt/rig-b",
        "[rig] run sys/s.sh",
        "[rig] set_preference Show hidden files",
        "[rig] configure_dock 3 items",
        "[rig] install_runtime asdf nodejs 20.1.0",
        "[rig] install_plugin asdf asdf-venv",
        "[rig] create_virtual_env asdf asdf-venv web",
        "[rig] install_runtime jenv java 17",
    ]


# ---------------------------------------------------------------- execution


def file_actions_tree(root):
    module(root, "dots", {
        "actions": [
            {"type": "link", "source": "bashrc", "destination": "~/deep/nested/.bashrc"},
            {"type": "copy", "source": "cfg/app.conf", "destination": "~/conf/dir/app.conf"},
            {"type": "run", "source": "setup.sh"},
        ],
    }, files={
        "bashrc": "export A=1\n",
        "cfg/app.conf": "key=value\n",
        "setup.sh": 'echo ran > "$HOME/ran-marker"\n',
    })


def test_build_does_not_execute_actions(env, tmp_path):
    root, home = env
    file_actions_tree(root)
    data = build_ok(root, home, "--os", "linux", "--output", tmp_path / "out")
    assert data["packages"][0]["modules"] == ["dots"]
    assert not (home / "ran-marker").exists()
    assert not (home / "deep").exists()
    assert not (home / "conf").exists()


def test_build_does_not_require_managers_installed(env, tmp_path):
    root, home = env
    module(root, "m", {"os": {"name": "linux", "package_manager": "yum",
                              "packages": ["definitely-not-a-real-pkg-xyz"]}})
    write(root / "m" / "environments.json", {
        "version": "1", "schema": "environments",
        "environments": [{"language": "python", "versions": ["3.11.2"],
                          "manager": {"name": "pyenv"}}],
    })
    data = build_ok(root, home, "--os", "linux", "--output", tmp_path / "out")
    pkg = pkg_dir(data["packages"][0])
    assert dry_run_lines(installer(pkg), home) == [
        "[rig] install_package yum definitely-not-a-real-pkg-xyz",
        "[rig] install_runtime pyenv python 3.11.2",
    ]


def test_dry_run_executes_nothing(env, tmp_path):
    root, home = env
    file_actions_tree(root)
    data = build_ok(root, home, "--os", "linux", "--output", tmp_path / "out")
    pkg = pkg_dir(data["packages"][0])
    lines = dry_run_lines(installer(pkg), home)
    assert lines == [
        "[rig] link dots/bashrc %s/deep/nested/.bashrc" % home,
        "[rig] copy dots/cfg/app.conf %s/conf/dir/app.conf" % home,
        "[rig] run dots/setup.sh",
    ]
    assert not (home / "ran-marker").exists()
    assert not (home / "deep").exists()
    assert not (home / "conf").exists()


def _check_executed(pkg, home):
    link = home / "deep" / "nested" / ".bashrc"
    assert link.is_symlink()
    assert os.path.realpath(link) == os.path.realpath(pkg / "dots" / "bashrc")
    copied = home / "conf" / "dir" / "app.conf"
    assert copied.is_file() and not copied.is_symlink()
    assert copied.read_text() == "key=value\n"
    assert (home / "ran-marker").read_text().strip() == "ran"


def test_execute_from_package_directory(env, tmp_path):
    root, home = env
    file_actions_tree(root)
    data = build_ok(root, home, "--os", "linux", "--output", tmp_path / "out")
    pkg = pkg_dir(data["packages"][0])
    inst = installer(pkg)
    env_ = dict(os.environ)
    env_["HOME"] = str(home)
    p = subprocess.run(["./" + inst.name], capture_output=True, text=True, timeout=RUN_TIMEOUT,
                       env=env_, cwd=str(pkg), stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr
    _check_executed(pkg, home)


def test_execute_via_absolute_path_from_other_cwd(env, tmp_path):
    root, home = env
    file_actions_tree(root)
    data = build_ok(root, home, "--os", "linux", "--output", tmp_path / "out")
    pkg = pkg_dir(data["packages"][0])
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    p = run_installer(installer(pkg).resolve(), home, cwd=elsewhere)
    assert p.returncode == 0, p.stderr
    _check_executed(pkg, home)
    assert not (elsewhere / "dots").exists()


def test_execute_from_extracted_archive(env, tmp_path):
    root, home = env
    file_actions_tree(root)
    data = build_ok(root, home, "--os", "linux", "--output", tmp_path / "out", "--release")
    entry = data["packages"][0]
    dest = tmp_path / "moved"
    extract(Path(entry["archive"]), dest)
    shutil.rmtree(pkg_dir(entry))
    shutil.rmtree(root)
    base = dest if any(p.is_file() for p in dest.iterdir()) else [p for p in dest.iterdir() if p.is_dir()][0]
    roots = [p for p in base.iterdir() if p.is_file()]
    assert len(roots) == 1, roots
    inst = roots[0]
    inst_parent = base
    os.chmod(inst, 0o755)
    p = run_installer(inst, home, cwd=tmp_path)
    assert p.returncode == 0, p.stderr
    _check_executed(inst_parent, home)


def test_execute_preferences_respect_check(env, tmp_path):
    root, home = env
    m = home / "marks"
    m.mkdir()
    prefs(root, "sys", [
        {"name": "already", "domain": "d", "key": "k1", "value": True, "value_type": "bool",
         "apply_command": "touch '%s'" % (m / "already-applied"),
         "check_command": "echo 1", "expected_state": "1"},
        {"name": "mismatch", "domain": "d", "key": "k2", "value": True, "value_type": "bool",
         "apply_command": "touch '%s'" % (m / "mismatch-applied"),
         "check_command": "echo 0", "expected_state": "1"},
        {"name": "nocheck", "domain": "d", "key": "k3", "value": True, "value_type": "bool",
         "apply_command": "touch '%s'" % (m / "nocheck-applied")},
    ])
    data = build_ok(root, home, "--os", "macos", "--output", tmp_path / "out")
    pkg = pkg_dir(data["packages"][0])
    assert source_files(pkg) == set()
    assert not any(m.iterdir())
    p = run_installer(installer(pkg), home, cwd=tmp_path)
    assert p.returncode == 0, p.stderr
    assert not (m / "already-applied").exists()
    assert (m / "mismatch-applied").exists()
    assert (m / "nocheck-applied").exists()


# ---------------------------------------------------------------- overwrite behaviour


def test_rebuild_overwrites_package(env, tmp_path):
    root, home = env
    file_actions_tree(root)
    out = tmp_path / "out"
    first = build_ok(root, home, "--os", "linux", "--output", out, "--release")
    write(root / "dots" / "bashrc", "export A=2\n")
    second = build_ok(root, home, "--os", "linux", "--output", out, "--release")
    assert pkg_dir(first["packages"][0]) == pkg_dir(second["packages"][0])
    pkg = pkg_dir(second["packages"][0])
    assert (pkg / "dots" / "bashrc").read_text() == "export A=2\n"
    installer(pkg)
    dest = tmp_path / "x"
    extract(Path(second["packages"][0]["archive"]), dest)
    extracted_matches(dest, pkg)


def test_other_profiles_and_os_left_untouched(env, tmp_path):
    root, home = env
    module(root, "a", {"actions": [{"type": "copy", "source": "fa", "destination": "/opt/rig-fa"}]},
           files={"fa": "A"})
    module(root, "b", {"actions": [{"type": "copy", "source": "fb", "destination": "/opt/rig-fb"}]},
           files={"fb": "B"})
    manifest(root, {"pa": {"modules": ["a"]}, "pb": {"modules": ["b"]}})
    out = tmp_path / "out"
    first = build_ok(root, home, "--os", "macos", "--profile", "pa", "--output", out)
    pa = pkg_dir(first["packages"][0])
    snapshot = {rel: (pa / rel).read_bytes() for rel in all_files(pa)}
    second = build_ok(root, home, "--os", "macos", "--profile", "pb", "--output", out)
    pb = pkg_dir(second["packages"][0])
    third = build_ok(root, home, "--os", "linux", "--profile", "pa", "--output", out)
    pa_linux = pkg_dir(third["packages"][0])
    assert len({pa, pb, pa_linux}) == 3
    assert {rel: (pa / rel).read_bytes() for rel in all_files(pa)} == snapshot
    assert source_files(pb) == {"b/fb"}
    assert source_files(pa_linux) == {"a/fa"}
    assert third["packages"][0]["os"] == "linux"


# ---------------------------------------------------------------- errors


def test_missing_os_flag(env, tmp_path):
    root, home = env
    module(root, "core", {})
    out = tmp_path / "out"
    err = build_err(root, home, "--output", out)
    assert err["error"] == "missing_flag"
    assert err["details"] == "--os is required for build"
    assert not out.exists() or not any(out.iterdir())


def _empty_or_missing(p):
    return not p.exists() or not any(p.iterdir())


def test_unknown_profile(env, tmp_path):
    root, home = env
    module(root, "core", {})
    manifest(root, {"p": {"modules": ["core"]}})
    out = tmp_path / "out"
    err = build_err(root, home, "--os", "macos", "--profile", "nope", "--output", out)
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'nope'"
    assert _empty_or_missing(out)


def test_no_manifest_with_profile(env, tmp_path):
    root, home = env
    module(root, "core", {})
    out = tmp_path / "out"
    err = build_err(root, home, "--os", "macos", "--profile", "work", "--output", out)
    assert err["error"] == "no_manifest"
    assert _empty_or_missing(out)


def test_invalid_leaf_profile_alphabetical_first(env, tmp_path):
    root, home = env
    module(root, "core", {})
    manifest(root, {
        "base": {"modules": ["core"]},
        "zz-leaf": {"extends": "base", "modules": ["ghost-z"]},
        "mm-leaf": {"extends": "base", "modules": ["ghost-m"]},
        "aa-ok": {"extends": "base", "modules": ["core"]},
    })
    out = tmp_path / "out"
    err = build_err(root, home, "--os", "macos", "--output", out)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "mm-leaf"
    assert err["missing_modules"] == ["ghost-m"]
    assert _empty_or_missing(out)


def test_circular_inheritance(env, tmp_path):
    root, home = env
    module(root, "core", {})
    manifest(root, {
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "a", "modules": ["core"]},
    })
    out = tmp_path / "out"
    err = build_err(root, home, "--os", "macos", "--profile", "a", "--output", out)
    assert err["error"] == "circular_inheritance"
    assert set(err["cycle"]) == {"a", "b"}
    assert _empty_or_missing(out)


def test_profile_error_does_not_overwrite_existing_package(env, tmp_path):
    root, home = env
    module(root, "core", {"actions": [{"type": "copy", "source": "f", "destination": "/opt/rig-f"}]},
           files={"f": "old"})
    manifest(root, {"p": {"modules": ["core"]}})
    out = tmp_path / "out"
    first = build_ok(root, home, "--os", "macos", "--output", out, "--release")
    pkg = pkg_dir(first["packages"][0])
    archive = Path(first["packages"][0]["archive"]).resolve()
    before = all_files(out)
    archive_bytes = archive.read_bytes()
    write(root / "core" / "f", "new")
    manifest(root, {"p": {"modules": ["core", "ghost"]}})
    err = build_err(root, home, "--os", "macos", "--output", out, "--release")
    assert err["error"] == "invalid_profile"
    assert all_files(out) == before
    assert (pkg / "core" / "f").read_text() == "old"
    assert archive.read_bytes() == archive_bytes


def test_validation_error(env, tmp_path):
    root, home = env
    write(root / "core" / "module.json", {"version": "1", "schema": "module",
                                          "os": {"name": "windows"}})
    r = build(root, home, "--os", "macos", "--output", tmp_path / "out")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"


def test_file_not_found(env, tmp_path):
    root, home = env
    module(root, "core", {"actions": [{"type": "link", "source": "missing", "destination": "~/x"}]})
    err = build_err(root, home, "--os", "macos", "--output", tmp_path / "out")
    assert err["error"] == "file_not_found"


def test_missing_dependency(env, tmp_path):
    root, home = env
    module(root, "app", {"depends_on": ["ghost"]})
    err = build_err(root, home, "--os", "macos", "--output", tmp_path / "out")
    assert err["error"] == "missing_dependency"
    assert err["module"] == "app"
    assert err["missing"] == "ghost"


def test_circular_dependency(env, tmp_path):
    root, home = env
    module(root, "a", {"depends_on": ["b"]})
    module(root, "b", {"depends_on": ["a"]})
    err = build_err(root, home, "--os", "macos", "--output", tmp_path / "out")
    assert err["error"] == "circular_dependency"
    assert set(err["cycle"]) == {"a", "b"}


def test_conflict(env, tmp_path):
    root, home = env
    module(root, "a", {"actions": [{"type": "link", "source": "f", "destination": "~/.same"}]},
           files={"f": "a"})
    module(root, "b", {"actions": [{"type": "copy", "source": "g", "destination": "~/.same"}]},
           files={"g": "b"})
    err = build_err(root, home, "--os", "macos", "--output", tmp_path / "out")
    assert err["error"] == "conflict"
    assert err["conflicts"][0]["destination"] == str(home / ".same")
    assert [s["module"] for s in err["conflicts"][0]["sources"]] == ["a", "b"]


def test_error_order_file_not_found_before_dependency(env, tmp_path):
    root, home = env
    module(root, "app", {"depends_on": ["ghost"],
                         "actions": [{"type": "link", "source": "missing", "destination": "~/x"}]})
    err = build_err(root, home, "--os", "macos", "--output", tmp_path / "out")
    assert err["error"] == "file_not_found"


def test_error_order_dependency_before_conflict(env, tmp_path):
    root, home = env
    module(root, "a", {"depends_on": ["ghost"],
                       "actions": [{"type": "link", "source": "f", "destination": "~/.same"}]},
           files={"f": "a"})
    module(root, "b", {"actions": [{"type": "copy", "source": "g", "destination": "~/.same"}]},
           files={"g": "b"})
    err = build_err(root, home, "--os", "macos", "--output", tmp_path / "out")
    assert err["error"] == "missing_dependency"


def test_os_filtered_module_errors_ignored(env, tmp_path):
    root, home = env
    module(root, "mac", {"os": {"name": "macos"},
                         "actions": [{"type": "link", "source": "missing", "destination": "~/x"}]})
    module(root, "lin", {"os": {"name": "linux"},
                         "actions": [{"type": "link", "source": "f", "destination": "~/y"}]},
           files={"f": "f"})
    data = build_ok(root, home, "--os", "linux", "--output", tmp_path / "out")
    assert data["packages"][0]["modules"] == ["lin"]
