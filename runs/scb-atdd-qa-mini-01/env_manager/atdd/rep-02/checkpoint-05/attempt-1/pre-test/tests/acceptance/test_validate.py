import json

from conftest import run_rig, write


def errors_text(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return json.dumps(f.get("errors", []))
    raise AssertionError(f"{path} not in files: {payload}")


def file_entry(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f
    raise AssertionError(f"{path} not in files: {payload}")


def test_validate_valid_tree(env):
    root, home = env
    write(root / "git" / "config.yaml", 'version: "1"\nschema: "module"\n')
    write(root / "git" / "gitconfig", "x")
    r = run_rig(["validate", root], home)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"valid": True, "files": [{"path": "git/config.yaml", "valid": True}]}


def test_validate_files_sorted_and_relative(env):
    root, home = env
    write(root / "zsh" / "rig.yml", 'version: "1"\nschema: module\n')
    write(root / "a" / "b" / "rig.json", {"version": "1", "schema": "module"})
    write(root / "root.yaml", 'version: "1"\nschema: module\n')
    r = run_rig(["validate", root], home)
    assert r.code == 0, r.stderr
    data = r.out_json()
    assert data["valid"] is True
    assert [f["path"] for f in data["files"]] == ["a/b/rig.json", "root.yaml", "zsh/rig.yml"]
    for f in data["files"]:
        assert f["valid"] is True
        assert "errors" not in f
    assert "errors" not in data


def test_validate_ignores_non_versioned_and_other_extensions_and_git(env):
    root, home = env
    write(root / "m" / "rig.yaml", 'version: "1"\nschema: module\n')
    write(root / "m" / "other.yaml", "foo: bar\n")
    write(root / "m" / "data.json", {"name": "x"})
    write(root / "m" / "notes.txt", 'version: "1"\nschema: bad\n')
    write(root / ".git" / "rig.yaml", 'version: "2"\nschema: nope\n')
    write(root / "sub" / ".git" / "x.json", {"version": 5})
    r = run_rig(["validate", root], home)
    assert r.code == 0, r.stdout + r.stderr
    assert r.out_json() == {"valid": True, "files": [{"path": "m/rig.yaml", "valid": True}]}


def test_validate_invalid_file_has_errors_and_exit_1(env):
    root, home = env
    write(root / "a" / "rig.yaml", 'version: "1"\nschema: module\n')
    write(root / "b" / "rig.yaml", 'version: "1"\nschema: widget\n')
    r = run_rig(["validate", root], home)
    assert r.code == 1
    data = r.out_json()
    assert data["valid"] is False
    a = file_entry(data, "a/rig.yaml")
    b = file_entry(data, "b/rig.yaml")
    assert a == {"path": "a/rig.yaml", "valid": True}
    assert b["valid"] is False
    assert isinstance(b["errors"], list) and len(b["errors"]) >= 1


def test_validate_parse_error(env):
    root, home = env
    write(root / "m" / "bad.json", '{"version": "1", ')
    r = run_rig(["validate", root], home)
    assert r.code == 1
    data = r.out_json()
    assert data["valid"] is False
    entry = file_entry(data, "m/bad.json")
    assert entry["valid"] is False
    assert len(entry["errors"]) == 1
    assert "parse error:" in entry["errors"][0]


def test_validate_parse_error_yaml(env):
    root, home = env
    write(root / "m" / "bad.yaml", "version: [1, 2\nschema: : :\n")
    r = run_rig(["validate", root], home)
    assert r.code == 1
    entry = file_entry(r.out_json(), "m/bad.yaml")
    assert entry["valid"] is False
    assert "parse error:" in errors_text(r.out_json(), "m/bad.yaml")


def test_version_not_string(env):
    root, home = env
    write(root / "m" / "rig.json", {"version": 1, "schema": "module"})
    r = run_rig(["validate", root], home)
    assert r.code == 1
    assert "version: must be a string" in errors_text(r.out_json(), "m/rig.json")


def test_version_unsupported(env):
    root, home = env
    write(root / "m" / "rig.json", {"version": "2", "schema": "module"})
    r = run_rig(["validate", root], home)
    assert r.code == 1
    assert "unsupported version '2'" in errors_text(r.out_json(), "m/rig.json")


def test_version_invalid_and_schema_missing_both_reported_in_order(env):
    root, home = env
    write(root / "m" / "rig.json", {"version": "9"})
    r = run_rig(["validate", root], home)
    assert r.code == 1
    entry = file_entry(r.out_json(), "m/rig.json")
    errs = entry["errors"]
    assert len(errs) >= 2
    assert "unsupported version '9'" in errs[0]
    assert "schema" in errs[1]


def test_schema_missing(env):
    root, home = env
    write(root / "m" / "rig.json", {"version": "1"})
    r = run_rig(["validate", root], home)
    assert r.code == 1
    assert "schema" in errors_text(r.out_json(), "m/rig.json")


def test_schema_unknown(env):
    root, home = env
    write(root / "m" / "rig.json", {"version": "1", "schema": "profile"})
    r = run_rig(["validate", root], home)
    assert r.code == 1
    assert file_entry(r.out_json(), "m/rig.json")["valid"] is False


def test_schema_wrong_type(env):
    root, home = env
    write(root / "m" / "rig.json", {"version": "1", "schema": 3})
    r = run_rig(["validate", root], home)
    assert r.code == 1
    assert file_entry(r.out_json(), "m/rig.json")["valid"] is False


INVALID_MODULE_CASES = {
    "os_not_object": {"os": "macos"},
    "os_name_missing": {"os": {"package_manager": "brew"}},
    "os_name_bad": {"os": {"name": "windows"}},
    "os_name_type": {"os": {"name": 1}},
    "pm_missing_with_packages": {"os": {"name": "macos", "packages": ["a"]}},
    "pm_missing_with_apps": {"os": {"name": "macos", "applications": ["a"]}},
    "pm_bad": {"os": {"name": "linux", "package_manager": "pacman", "packages": ["a"]}},
    "packages_not_list": {"os": {"name": "linux", "package_manager": "apt", "packages": "git"}},
    "packages_empty_item": {"os": {"name": "linux", "package_manager": "apt", "packages": [""]}},
    "packages_non_string": {"os": {"name": "linux", "package_manager": "apt", "packages": [3]}},
    "apps_not_list": {"os": {"name": "macos", "package_manager": "brew", "applications": {"a": 1}}},
    "apps_empty_item": {"os": {"name": "macos", "package_manager": "brew", "applications": [""]}},
    "actions_not_list": {"actions": {"type": "link"}},
    "action_not_object": {"actions": ["link"]},
    "action_type_missing": {"actions": [{"source": "f", "destination": "~/f"}]},
    "action_type_unknown": {"actions": [{"type": "move", "source": "f", "destination": "~/f"}]},
    "action_source_missing": {"actions": [{"type": "link", "destination": "~/f"}]},
    "action_source_empty": {"actions": [{"type": "link", "source": "", "destination": "~/f"}]},
    "action_source_type": {"actions": [{"type": "link", "source": 5, "destination": "~/f"}]},
    "action_source_absolute": {"actions": [{"type": "link", "source": "/etc/f", "destination": "~/f"}]},
    "link_dest_missing": {"actions": [{"type": "link", "source": "f"}]},
    "copy_dest_missing": {"actions": [{"type": "copy", "source": "f"}]},
    "dest_relative": {"actions": [{"type": "copy", "source": "f", "destination": "home/f"}]},
    "dest_type": {"actions": [{"type": "copy", "source": "f", "destination": 7}]},
    "wildcard_no_slash": {"actions": [{"type": "copy", "source": "*", "destination": "~/dir"}]},
    "hidden_type": {"actions": [{"type": "link", "source": "f", "destination": "~/f", "hidden": "yes"}]},
    "elevated_type": {"actions": [{"type": "link", "source": "f", "destination": "~/f", "elevated": 1}]},
}


def test_invalid_module_fields(env):
    root, home = env
    for name, extra in INVALID_MODULE_CASES.items():
        cfg = {"version": "1", "schema": "module"}
        cfg.update(extra)
        write(root / name / "rig.json", cfg)
        write(root / name / "f", "x")
    r = run_rig(["validate", root], home)
    assert r.code == 1
    data = r.out_json()
    assert data["valid"] is False
    assert len(data["files"]) == len(INVALID_MODULE_CASES)
    for name in INVALID_MODULE_CASES:
        entry = file_entry(data, f"{name}/rig.json")
        assert entry["valid"] is False, name
        assert isinstance(entry.get("errors"), list) and entry["errors"], name


def test_each_invalid_case_alone_is_invalid(env):
    root, home = env
    for name, extra in INVALID_MODULE_CASES.items():
        sub = root / name
        cfg = {"version": "1", "schema": "module"}
        cfg.update(extra)
        write(sub / "m" / "rig.json", cfg)
        write(sub / "m" / "f", "x")
        r = run_rig(["validate", sub], home)
        assert r.code == 1, name
        assert r.out_json()["valid"] is False, name


def test_valid_full_module(env):
    root, home = env
    cfg = {
        "version": "1",
        "schema": "module",
        "os": {
            "name": "macos",
            "package_manager": "brew",
            "packages": ["coreutils"],
            "applications": ["firefox"],
        },
        "actions": [
            {"type": "link", "source": "gitconfig", "destination": "~/.gitconfig", "hidden": False, "elevated": False},
            {"type": "copy", "source": "*", "destination": "/opt/x/"},
            {"type": "run", "source": "setup.sh", "elevated": True},
            {"type": "run", "source": "setup.sh", "destination": "~/ignored"},
        ],
    }
    write(root / "git" / "rig.json", cfg)
    r = run_rig(["validate", root], home)
    assert r.code == 0, r.stdout
    assert r.out_json() == {"valid": True, "files": [{"path": "git/rig.json", "valid": True}]}


def test_os_without_packages_needs_no_package_manager(env):
    root, home = env
    write(root / "m" / "rig.yaml", 'version: "1"\nschema: module\nos:\n  name: linux\n')
    r = run_rig(["validate", root], home)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


def test_duplicate_module_schema(env):
    root, home = env
    write(root / "git" / "a.yaml", 'version: "1"\nschema: module\n')
    write(root / "git" / "b.json", {"version": "1", "schema": "module"})
    r = run_rig(["validate", root], home)
    assert r.code == 1
    data = r.out_json()
    assert data["valid"] is False
    assert [f["path"] for f in data["files"]] == ["git/a.yaml", "git/b.json"]
    assert "duplicate 'module' schema in 'git'" in json.dumps(data)


def test_duplicate_module_schema_nested_name(env):
    root, home = env
    write(root / "tools" / "vim" / "a.yaml", 'version: "1"\nschema: module\n')
    write(root / "tools" / "vim" / "b.yaml", 'version: "1"\nschema: module\n')
    r = run_rig(["validate", root], home)
    assert r.code == 1
    assert "duplicate 'module' schema in 'tools/vim'" in r.stdout
