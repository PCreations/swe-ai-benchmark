import json

from helpers import errors_text, module, run, stdout_json, write


def file_entry(payload, path):
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    return matches[0]


def test_validate_single_valid_yaml(tmp_path):
    write(tmp_path, "git/config.yaml", 'version: "1"\nschema: "module"\n')
    p = run("validate", tmp_path)
    assert p.returncode == 0, p.stderr
    assert stdout_json(p) == {
        "valid": True,
        "files": [{"path": "git/config.yaml", "valid": True}],
    }


def test_validate_files_sorted_and_nested_paths(tmp_path):
    write(tmp_path, "zsh/rig.yml", 'version: "1"\nschema: module\n')
    write(tmp_path, "a/b/c.json", module())
    write(tmp_path, "git/config.yaml", 'version: "1"\nschema: module\n')
    p = run("validate", tmp_path)
    assert p.returncode == 0, p.stderr
    out = stdout_json(p)
    assert out["valid"] is True
    assert [f["path"] for f in out["files"]] == [
        "a/b/c.json",
        "git/config.yaml",
        "zsh/rig.yml",
    ]
    for f in out["files"]:
        assert f["valid"] is True
        assert "errors" not in f
    assert "errors" not in out


def test_validate_ignores_unversioned_and_other_extensions_and_git(tmp_path):
    write(tmp_path, "git/config.yaml", module())
    write(tmp_path, "git/other.yaml", "name: not a rig config\n")
    write(tmp_path, "git/data.json", {"foo": 1})
    write(tmp_path, "git/notes.txt", "version: 1\n")
    write(tmp_path, ".git/config.yaml", "version: [broken\n")
    write(tmp_path, "sub/.git/x.json", '{"version": 5}')
    p = run("validate", tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert stdout_json(p) == {
        "valid": True,
        "files": [{"path": "git/config.yaml", "valid": True}],
    }


def test_validate_parse_error_reported(tmp_path):
    write(tmp_path, "git/config.yaml", module())
    write(tmp_path, "bad/broken.json", '{"version": "1", ')
    p = run("validate", tmp_path)
    assert p.returncode == 1
    out = stdout_json(p)
    assert out["valid"] is False
    bad = file_entry(out, "bad/broken.json")
    assert bad["valid"] is False
    assert bad["errors"]
    assert any("parse error:" in e for e in bad["errors"])
    good = file_entry(out, "git/config.yaml")
    assert good == {"path": "git/config.yaml", "valid": True}


def test_validate_yaml_parse_error(tmp_path):
    write(tmp_path, "m/x.yaml", 'version: "1"\nschema: [unclosed\n')
    p = run("validate", tmp_path)
    assert p.returncode == 1
    entry = file_entry(stdout_json(p), "m/x.yaml")
    assert entry["valid"] is False
    assert any("parse error:" in e for e in entry["errors"])


def test_validate_version_not_string(tmp_path):
    write(tmp_path, "m/x.json", {"version": 1, "schema": "module"})
    p = run("validate", tmp_path)
    assert p.returncode == 1
    entry = file_entry(stdout_json(p), "m/x.json")
    assert entry["valid"] is False
    assert "version: must be a string" in errors_text(entry)


def test_validate_unsupported_version(tmp_path):
    write(tmp_path, "m/x.json", {"version": "2", "schema": "module"})
    p = run("validate", tmp_path)
    assert p.returncode == 1
    entry = file_entry(stdout_json(p), "m/x.json")
    assert "unsupported version '2'" in errors_text(entry)


def test_validate_version_and_schema_errors_in_order(tmp_path):
    write(tmp_path, "m/x.json", {"version": "9"})
    p = run("validate", tmp_path)
    assert p.returncode == 1
    entry = file_entry(stdout_json(p), "m/x.json")
    errs = entry["errors"]
    assert len(errs) >= 2
    vi = next(i for i, e in enumerate(errs) if "unsupported version '9'" in e)
    si = next(i for i, e in enumerate(errs) if "schema" in e)
    assert vi < si


def test_validate_unknown_schema(tmp_path):
    write(tmp_path, "m/x.json", {"version": "1", "schema": "bogus"})
    p = run("validate", tmp_path)
    assert p.returncode == 1
    entry = file_entry(stdout_json(p), "m/x.json")
    assert entry["valid"] is False
    assert "schema" in errors_text(entry)


def test_validate_missing_schema(tmp_path):
    write(tmp_path, "m/x.json", {"version": "1"})
    p = run("validate", tmp_path)
    assert p.returncode == 1
    entry = file_entry(stdout_json(p), "m/x.json")
    assert entry["valid"] is False
    assert "schema" in errors_text(entry)


def _assert_invalid(tmp_path, cfg, needle=None):
    write(tmp_path, "m/x.json", cfg)
    p = run("validate", tmp_path)
    assert p.returncode == 1, p.stdout
    out = stdout_json(p)
    assert out["valid"] is False
    entry = file_entry(out, "m/x.json")
    assert entry["valid"] is False
    assert isinstance(entry["errors"], list) and entry["errors"]
    if needle:
        assert needle in errors_text(entry)


def _assert_valid(tmp_path, cfg):
    write(tmp_path, "m/x.json", cfg)
    p = run("validate", tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert stdout_json(p) == {
        "valid": True,
        "files": [{"path": "m/x.json", "valid": True}],
    }


def test_os_not_object(tmp_path):
    _assert_invalid(tmp_path, module(os="macos"), "os")


def test_os_name_missing(tmp_path):
    _assert_invalid(tmp_path, module(os={}), "os.name")


def test_os_name_bad_value(tmp_path):
    _assert_invalid(tmp_path, module(os={"name": "windows"}), "os.name")


def test_os_name_only_is_valid(tmp_path):
    _assert_valid(tmp_path, module(os={"name": "linux"}))


def test_package_manager_required_with_packages(tmp_path):
    _assert_invalid(
        tmp_path, module(os={"name": "macos", "packages": ["git"]}), "os.package_manager"
    )


def test_package_manager_required_with_applications(tmp_path):
    _assert_invalid(
        tmp_path,
        module(os={"name": "macos", "applications": ["firefox"]}),
        "os.package_manager",
    )


def test_package_manager_bad_value(tmp_path):
    _assert_invalid(
        tmp_path,
        module(os={"name": "linux", "package_manager": "pacman", "packages": ["x"]}),
        "os.package_manager",
    )


def test_packages_not_list(tmp_path):
    _assert_invalid(
        tmp_path,
        module(os={"name": "linux", "package_manager": "apt", "packages": "git"}),
        "os.packages",
    )


def test_packages_empty_string_item(tmp_path):
    _assert_invalid(
        tmp_path,
        module(os={"name": "linux", "package_manager": "apt", "packages": ["git", ""]}),
        "os.packages",
    )


def test_packages_non_string_item(tmp_path):
    _assert_invalid(
        tmp_path,
        module(os={"name": "linux", "package_manager": "apt", "packages": [3]}),
        "os.packages",
    )


def test_applications_bad_item(tmp_path):
    _assert_invalid(
        tmp_path,
        module(os={"name": "macos", "package_manager": "brew", "applications": [""]}),
        "os.applications",
    )


def test_full_valid_module(tmp_path):
    _assert_valid(
        tmp_path,
        module(
            os={
                "name": "macos",
                "package_manager": "brew",
                "packages": ["coreutils"],
                "applications": ["firefox"],
            },
            actions=[
                {"type": "link", "source": "a", "destination": "~/a"},
                {"type": "copy", "source": "b", "destination": "/etc/b", "hidden": True},
                {"type": "run", "source": "c.sh", "elevated": True},
                {"type": "copy", "source": "*", "destination": "~/dir/"},
            ],
        ),
    )


def test_actions_not_list(tmp_path):
    _assert_invalid(tmp_path, module(actions={"type": "run"}), "actions")


def test_action_item_not_object(tmp_path):
    _assert_invalid(tmp_path, module(actions=["run"]), "actions")


def test_action_type_missing(tmp_path):
    _assert_invalid(tmp_path, module(actions=[{"source": "x", "destination": "~/x"}]), "actions[0].type")


def test_action_type_unknown(tmp_path):
    _assert_invalid(
        tmp_path,
        module(actions=[{"type": "move", "source": "x", "destination": "~/x"}]),
        "actions[0].type",
    )


def test_action_source_missing(tmp_path):
    _assert_invalid(tmp_path, module(actions=[{"type": "run"}]), "actions[0].source")


def test_action_source_empty(tmp_path):
    _assert_invalid(
        tmp_path,
        module(actions=[{"type": "run", "source": ""}]),
        "actions[0].source",
    )


def test_action_source_absolute_invalid(tmp_path):
    _assert_invalid(
        tmp_path,
        module(actions=[{"type": "link", "source": "/etc/hosts", "destination": "~/h"}]),
        "actions[0].source",
    )


def test_action_index_in_error(tmp_path):
    _assert_invalid(
        tmp_path,
        module(
            actions=[
                {"type": "run", "source": "ok.sh"},
                {"type": "run", "source": 5},
            ]
        ),
        "actions[1].source",
    )


def test_link_requires_destination(tmp_path):
    _assert_invalid(
        tmp_path,
        module(actions=[{"type": "link", "source": "x"}]),
        "actions[0].destination",
    )


def test_copy_requires_destination(tmp_path):
    _assert_invalid(
        tmp_path,
        module(actions=[{"type": "copy", "source": "x"}]),
        "actions[0].destination",
    )


def test_destination_relative_invalid(tmp_path):
    _assert_invalid(
        tmp_path,
        module(actions=[{"type": "link", "source": "x", "destination": "home/x"}]),
        "actions[0].destination",
    )


def test_wildcard_destination_needs_trailing_slash(tmp_path):
    _assert_invalid(
        tmp_path,
        module(actions=[{"type": "copy", "source": "*", "destination": "~/dir"}]),
        "actions[0].destination",
    )


def test_run_without_destination_valid(tmp_path):
    _assert_valid(tmp_path, module(actions=[{"type": "run", "source": "x.sh"}]))


def test_hidden_not_bool(tmp_path):
    _assert_invalid(
        tmp_path,
        module(actions=[{"type": "link", "source": "x", "destination": "~/x", "hidden": "yes"}]),
        "actions[0].hidden",
    )


def test_elevated_not_bool(tmp_path):
    _assert_invalid(
        tmp_path,
        module(actions=[{"type": "run", "source": "x", "elevated": 1}]),
        "actions[0].elevated",
    )


def test_duplicate_module_schema(tmp_path):
    write(tmp_path, "git/a.yaml", module())
    write(tmp_path, "git/b.json", module())
    write(tmp_path, "zsh/c.json", module())
    p = run("validate", tmp_path)
    assert p.returncode == 1
    out = stdout_json(p)
    assert out["valid"] is False
    assert [f["path"] for f in out["files"]] == ["git/a.yaml", "git/b.json", "zsh/c.json"]
    assert "duplicate 'module' schema in 'git'" in json.dumps(out)
    assert file_entry(out, "zsh/c.json") == {"path": "zsh/c.json", "valid": True}


def test_duplicate_module_schema_nested_name(tmp_path):
    write(tmp_path, "dev/tools/a.json", module())
    write(tmp_path, "dev/tools/b.json", module())
    p = run("validate", tmp_path)
    assert p.returncode == 1
    assert "duplicate 'module' schema in 'dev/tools'" in p.stdout


def test_validate_empty_dir(tmp_path):
    p = run("validate", tmp_path)
    out = stdout_json(p)
    assert out["files"] == []
