import pytest

from helpers import errors_text, file_entry, run_rig


def validate(tree):
    r = run_rig("validate", tree.root)
    return r, r.out_json()


def test_validate_all_valid(tree):
    tree.mod("git/config.yaml")
    tree.mod("zsh/rig.json")
    r, out = validate(tree)
    assert r.code == 0
    assert out == {
        "valid": True,
        "files": [
            {"path": "git/config.yaml", "valid": True},
            {"path": "zsh/rig.json", "valid": True},
        ],
    }


def test_validate_yaml_text_config(tree):
    tree.write(
        "git/config.yaml",
        'version: "1"\nschema: "module"\nos:\n  name: macos\n'
        "  package_manager: brew\n  packages:\n    - coreutils\n",
    )
    tree.write("git/gitconfig", "x")
    r, out = validate(tree)
    assert r.code == 0
    assert out == {"valid": True, "files": [{"path": "git/config.yaml", "valid": True}]}


def test_validate_yml_extension_and_sorting(tree):
    tree.mod("b/m.yml")
    tree.mod("a/z/m.yaml")
    tree.mod("a/m.json")
    r, out = validate(tree)
    assert r.code == 0
    assert [f["path"] for f in out["files"]] == ["a/m.json", "a/z/m.yaml", "b/m.yml"]


def test_validate_ignores_non_versioned_and_other_extensions(tree):
    tree.mod("git/config.yaml")
    tree.write("git/data.json", {"name": "not a rig file"})
    tree.write("git/notes.txt", "version: '1'\nschema: module\n")
    tree.write("git/extra.yaml", "foo: bar\n")
    r, out = validate(tree)
    assert r.code == 0
    assert out == {"valid": True, "files": [{"path": "git/config.yaml", "valid": True}]}


def test_validate_skips_dot_git(tree):
    tree.mod("git/config.yaml")
    tree.write(".git/config.yaml", "{{{ not valid")
    tree.write("sub/.git/bad.json", "{not json")
    r, out = validate(tree)
    assert r.code == 0
    assert [f["path"] for f in out["files"]] == ["git/config.yaml"]


def test_valid_entries_have_no_errors_key(tree):
    tree.mod("a/config.yaml")
    tree.write("b/config.yaml", {"version": "2", "schema": "module"})
    r, out = validate(tree)
    assert r.code == 1
    assert out["valid"] is False
    a = file_entry(out, "a/config.yaml")
    assert a == {"path": "a/config.yaml", "valid": True}
    b = file_entry(out, "b/config.yaml")
    assert b["valid"] is False
    assert "errors" in b


def test_valid_true_has_no_top_level_errors(tree):
    tree.mod("a/config.yaml")
    r, out = validate(tree)
    assert "errors" not in out
    assert "errors" not in out["files"][0]


def test_parse_error_json(tree):
    tree.write("a/config.json", '{"version": "1", ')
    r, out = validate(tree)
    assert r.code == 1
    assert out["valid"] is False
    e = file_entry(out, "a/config.json")
    assert e["valid"] is False
    assert "parse error:" in errors_text(e)


def test_parse_error_yaml(tree):
    tree.write("a/config.yaml", "version: \"1\"\nschema: [unclosed\n  - : :\n")
    r, out = validate(tree)
    assert r.code == 1
    e = file_entry(out, "a/config.yaml")
    assert e["valid"] is False
    assert "parse error:" in errors_text(e)


def test_parse_error_reported_once(tree):
    tree.write("a/config.json", "{broken")
    r, out = validate(tree)
    e = file_entry(out, "a/config.json")
    assert errors_text(e).count("parse error:") == 1


def test_version_not_string(tree):
    tree.write("a/c.json", {"version": 1, "schema": "module"})
    r, out = validate(tree)
    assert r.code == 1
    e = file_entry(out, "a/c.json")
    assert "version: must be a string" in errors_text(e)


def test_unsupported_version(tree):
    tree.write("a/c.json", {"version": "2", "schema": "module"})
    r, out = validate(tree)
    assert r.code == 1
    assert "unsupported version '2'" in errors_text(file_entry(out, "a/c.json"))


def test_bad_version_and_missing_schema_both_reported_in_order(tree):
    tree.write("a/c.json", {"version": "9"})
    r, out = validate(tree)
    assert r.code == 1
    e = file_entry(out, "a/c.json")
    errs = e["errors"]
    assert isinstance(errs, list) and len(errs) >= 2
    text = errors_text(e)
    assert "unsupported version '9'" in text
    assert "schema" in text
    assert text.index("unsupported version") < text.index("schema")


@pytest.mark.parametrize(
    "schema",
    [None, 5, "unknown"],
    ids=["missing", "non-string", "unknown"],
)
def test_schema_invalid(tree, schema):
    data = {"version": "1"}
    if schema is not None:
        data["schema"] = schema
    tree.write("a/c.json", data)
    r, out = validate(tree)
    assert r.code == 1
    e = file_entry(out, "a/c.json")
    assert e["valid"] is False
    assert "schema" in errors_text(e)


def _invalid(tree, cfg, needle, rel="a/c.json"):
    data = {"version": "1", "schema": "module"}
    data.update(cfg)
    tree.write(rel, data)
    r, out = validate(tree)
    assert r.code == 1, out
    assert out["valid"] is False
    e = file_entry(out, rel)
    assert e["valid"] is False
    assert needle in errors_text(e)
    return e


def _valid(tree, cfg, rel="a/c.json"):
    data = {"version": "1", "schema": "module"}
    data.update(cfg)
    tree.write(rel, data)
    r, out = validate(tree)
    assert r.code == 0, out
    assert out == {"valid": True, "files": [{"path": rel, "valid": True}]}


def test_os_not_object(tree):
    _invalid(tree, {"os": "macos"}, "os")


def test_os_name_missing(tree):
    _invalid(tree, {"os": {"package_manager": "brew"}}, "os.name")


def test_os_name_bad_value(tree):
    _invalid(tree, {"os": {"name": "windows"}}, "os.name")


def test_os_name_not_string(tree):
    _invalid(tree, {"os": {"name": 3}}, "os.name")


def test_os_only_name_is_valid(tree):
    _valid(tree, {"os": {"name": "linux"}})


def test_package_manager_required_with_packages(tree):
    _invalid(tree, {"os": {"name": "linux", "packages": ["git"]}}, "os.package_manager")


def test_package_manager_required_with_applications(tree):
    _invalid(tree, {"os": {"name": "macos", "applications": ["firefox"]}}, "os.package_manager")


def test_package_manager_bad_value(tree):
    _invalid(
        tree,
        {"os": {"name": "linux", "package_manager": "pacman", "packages": ["git"]}},
        "os.package_manager",
    )


@pytest.mark.parametrize("pm", ["brew", "apt", "yum"])
def test_package_manager_valid_values(tree, pm):
    _valid(tree, {"os": {"name": "linux", "package_manager": pm, "packages": ["git"]}})


def test_packages_not_list(tree):
    _invalid(tree, {"os": {"name": "linux", "package_manager": "apt", "packages": "git"}}, "os.packages")


@pytest.mark.parametrize("item", ["", 5, None])
def test_packages_bad_item(tree, item):
    _invalid(
        tree,
        {"os": {"name": "linux", "package_manager": "apt", "packages": ["git", item]}},
        "os.packages",
    )


def test_applications_not_list(tree):
    _invalid(
        tree,
        {"os": {"name": "macos", "package_manager": "brew", "applications": {"a": 1}}},
        "os.applications",
    )


@pytest.mark.parametrize("item", ["", 7])
def test_applications_bad_item(tree, item):
    _invalid(
        tree,
        {"os": {"name": "macos", "package_manager": "brew", "applications": [item]}},
        "os.applications",
    )


def test_actions_not_list(tree):
    _invalid(tree, {"actions": {"type": "link"}}, "actions")


def test_action_item_not_object(tree):
    _invalid(tree, {"actions": ["link"]}, "actions")


def test_action_type_missing(tree):
    tree.write("a/f", "x")
    _invalid(tree, {"actions": [{"source": "f", "destination": "~/f"}]}, "actions[0].type")


def test_action_type_unknown(tree):
    tree.write("a/f", "x")
    _invalid(
        tree,
        {"actions": [{"type": "link", "source": "f", "destination": "~/f"},
                     {"type": "move", "source": "f", "destination": "~/f"}]},
        "actions[1].type",
    )


def test_action_source_missing(tree):
    _invalid(tree, {"actions": [{"type": "run"}]}, "actions[0].source")


def test_action_source_empty(tree):
    _invalid(tree, {"actions": [{"type": "run", "source": ""}]}, "actions[0].source")


def test_action_source_not_string(tree):
    _invalid(tree, {"actions": [{"type": "run", "source": 12}]}, "actions[0].source")


def test_action_source_absolute_invalid(tree):
    _invalid(
        tree,
        {"actions": [{"type": "link", "source": "/etc/hosts", "destination": "~/hosts"}]},
        "actions[0].source",
    )


@pytest.mark.parametrize("atype", ["link", "copy"])
def test_destination_required_for_link_copy(tree, atype):
    tree.write("a/f", "x")
    _invalid(tree, {"actions": [{"type": atype, "source": "f"}]}, "actions[0].destination")


def test_destination_optional_for_run(tree):
    tree.write("a/setup.sh", "echo")
    _valid(tree, {"actions": [{"type": "run", "source": "setup.sh"}]})


def test_destination_relative_invalid(tree):
    tree.write("a/f", "x")
    _invalid(
        tree,
        {"actions": [{"type": "copy", "source": "f", "destination": "home/f"}]},
        "actions[0].destination",
    )


def test_destination_not_string(tree):
    tree.write("a/f", "x")
    _invalid(
        tree,
        {"actions": [{"type": "copy", "source": "f", "destination": 5}]},
        "actions[0].destination",
    )


def test_destination_absolute_and_tilde_valid(tree):
    tree.write("a/f", "x")
    _valid(
        tree,
        {"actions": [
            {"type": "copy", "source": "f", "destination": "/opt/f"},
            {"type": "link", "source": "f", "destination": "~/f"},
        ]},
    )


def test_wildcard_destination_must_end_with_slash(tree):
    _invalid(
        tree,
        {"actions": [{"type": "copy", "source": "*", "destination": "~/config"}]},
        "actions[0].destination",
    )


def test_wildcard_destination_with_slash_valid(tree):
    _valid(tree, {"actions": [{"type": "copy", "source": "*", "destination": "~/config/"}]})


def test_hidden_not_bool(tree):
    tree.write("a/f", "x")
    _invalid(
        tree,
        {"actions": [{"type": "link", "source": "f", "destination": "~/f", "hidden": "yes"}]},
        "actions[0].hidden",
    )


def test_elevated_not_bool(tree):
    tree.write("a/f", "x")
    _invalid(
        tree,
        {"actions": [{"type": "run", "source": "f", "elevated": 1}]},
        "actions[0].elevated",
    )


def test_duplicate_module_schema(tree):
    tree.mod("git/a.yaml")
    tree.mod("git/b.json")
    r, out = validate(tree)
    assert r.code == 1
    assert out["valid"] is False
    text = "\n".join(
        errors_text(f) for f in out["files"] if not f["valid"]
    )
    assert "duplicate 'module' schema in 'git'" in text


def test_duplicate_module_schema_nested_name(tree):
    tree.mod("tools/vim/a.yaml")
    tree.mod("tools/vim/b.yaml")
    r, out = validate(tree)
    assert r.code == 1
    text = "\n".join(errors_text(f) for f in out["files"] if not f["valid"])
    assert "duplicate 'module' schema in 'tools/vim'" in text


def test_multiple_errors_in_detection_order(tree):
    tree.write(
        "a/c.json",
        {
            "version": "1",
            "schema": "module",
            "os": {"name": "bsd"},
            "actions": [{"type": "link", "source": "", "destination": "rel"}],
        },
    )
    r, out = validate(tree)
    assert r.code == 1
    text = errors_text(file_entry(out, "a/c.json"))
    i_os = text.index("os.name")
    i_src = text.index("actions[0].source")
    i_dst = text.index("actions[0].destination")
    assert i_os < i_src < i_dst


def test_empty_dir_validate(tree):
    r, out = validate(tree)
    assert r.code == 0
    assert out["files"] == []
