from conftest import write

GOOD_GIT = """\
version: "1"
schema: "module"
os:
  name: macos
  package_manager: brew
  packages:
    - git
actions:
  - type: link
    source: gitconfig
    destination: ~/.gitconfig
"""


def file_entry(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f
    raise AssertionError(f"{path} not in {payload}")


def errors_of(payload, path):
    entry = file_entry(payload, path)
    assert entry["valid"] is False
    assert isinstance(entry["errors"], list) and entry["errors"]
    return entry["errors"]


def has_err(errors, *subs):
    return any(all(s in e for s in subs) for e in errors)


def test_validate_valid_tree(rig, cfg):
    write(cfg, "git/config.yaml", GOOD_GIT)
    write(cfg, "git/gitconfig", "[user]\n")
    r = rig("validate", cfg)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "git/config.yaml", "valid": True}],
    }


def test_validate_files_sorted_and_relative(rig, cfg):
    write(cfg, "zsh/config.yml", 'version: "1"\nschema: "module"\n')
    write(cfg, "a/b/config.json", '{"version": "1", "schema": "module"}')
    write(cfg, "git/config.yaml", 'version: "1"\nschema: "module"\n')
    r = rig("validate", cfg)
    assert r.code == 0, r.stderr
    paths = [f["path"] for f in r.out_json()["files"]]
    assert paths == ["a/b/config.json", "git/config.yaml", "zsh/config.yml"]


def test_validate_ignores_unversioned_and_other_ext(rig, cfg):
    write(cfg, "git/config.yaml", 'version: "1"\nschema: "module"\n')
    write(cfg, "git/other.yaml", "foo: bar\n")
    write(cfg, "git/data.json", '{"name": "x"}')
    write(cfg, "git/notes.txt", 'version: "1"\nschema: bogus\n')
    r = rig("validate", cfg)
    assert r.code == 0
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "git/config.yaml", "valid": True}],
    }


def test_validate_skips_dot_git(rig, cfg):
    write(cfg, "git/config.yaml", 'version: "1"\nschema: "module"\n')
    write(cfg, ".git/config.yaml", 'version: 5\nschema: nope\n')
    write(cfg, "sub/.git/x.json", "{not json")
    r = rig("validate", cfg)
    assert r.code == 0
    assert [f["path"] for f in r.out_json()["files"]] == ["git/config.yaml"]


def test_valid_entries_have_no_errors_key(rig, cfg):
    write(cfg, "a/config.yaml", 'version: "1"\nschema: "module"\n')
    write(cfg, "b/config.yaml", 'version: "2"\nschema: "module"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    a = file_entry(p, "a/config.yaml")
    assert a == {"path": "a/config.yaml", "valid": True}
    b = file_entry(p, "b/config.yaml")
    assert set(b) == {"path", "valid", "errors"}


def test_parse_error_yaml(rig, cfg):
    write(cfg, "x/bad.yaml", "version: \"1\"\nschema: [unclosed\n")
    r = rig("validate", cfg)
    assert r.code == 1
    errs = errors_of(r.out_json(), "x/bad.yaml")
    assert any(e.startswith("parse error:") for e in errs)


def test_parse_error_json(rig, cfg):
    write(cfg, "x/bad.json", '{"version": "1", ')
    r = rig("validate", cfg)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    errs = errors_of(p, "x/bad.json")
    assert any(e.startswith("parse error:") for e in errs)


def test_version_not_string(rig, cfg):
    write(cfg, "m/config.yaml", 'version: 1\nschema: "module"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    errs = errors_of(r.out_json(), "m/config.yaml")
    assert "version: must be a string" in errs


def test_unsupported_version(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "2"\nschema: "module"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    errs = errors_of(r.out_json(), "m/config.yaml")
    assert has_err(errs, "unsupported version '2'")


def test_version_invalid_and_schema_missing_both_in_order(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "9"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    errs = errors_of(r.out_json(), "m/config.yaml")
    assert len(errs) >= 2
    vi = next(i for i, e in enumerate(errs) if "unsupported version '9'" in e)
    si = next(i for i, e in enumerate(errs) if "schema" in e)
    assert vi < si


def test_unknown_schema(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "1"\nschema: "widget"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    errs = errors_of(r.out_json(), "m/config.yaml")
    assert has_err(errs, "schema")


def test_schema_wrong_type(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "1"\nschema: 3\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "schema")


def test_os_not_object(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "1"\nschema: "module"\nos: macos\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "os")


def test_os_name_required(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nos:\n  package_manager: brew\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "os.name")


def test_os_name_bad_value(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nos:\n  name: windows\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "os.name")


def test_os_name_only_is_valid(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nos:\n  name: linux\n')
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout


def test_package_manager_required_with_packages(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nos:\n  name: linux\n  packages: [curl]\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "os.package_manager")


def test_package_manager_required_with_applications(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nos:\n  name: linux\n  applications: [x]\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "os.package_manager")


def test_package_manager_bad_value(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nos:\n  name: linux\n  package_manager: pacman\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "os.package_manager")


def test_package_managers_accepted(rig, cfg):
    for i, pm in enumerate(["brew", "apt", "yum"]):
        write(cfg, f"m{i}/config.yaml",
              f'version: "1"\nschema: "module"\nos:\n  name: linux\n'
              f'  package_manager: {pm}\n  packages: [curl]\n  applications: [app]\n')
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout


def test_packages_not_list(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nos:\n  name: linux\n'
          '  package_manager: apt\n  packages: curl\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "os.packages")


def test_packages_empty_string_item(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nos:\n  name: linux\n'
          '  package_manager: apt\n  packages: ["curl", ""]\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "os.packages")


def test_applications_non_string_item(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nos:\n  name: linux\n'
          '  package_manager: apt\n  applications: [5]\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "os.applications")


def test_actions_not_list(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "1"\nschema: "module"\nactions: foo\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions")


def test_action_item_not_object(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "1"\nschema: "module"\nactions:\n  - foo\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions[0]")


def test_action_type_missing(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n  - source: a\n    destination: ~/a\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions[0].type")


def test_action_type_unknown(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n'
          '  - type: run\n    source: a\n'
          '  - type: move\n    source: a\n    destination: ~/a\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions[1].type")


def test_action_source_missing(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n  - type: link\n    destination: ~/a\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions[0].source")


def test_action_source_empty(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n'
          '  - type: copy\n    source: ""\n    destination: ~/a\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions[0].source")


def test_action_source_absolute_invalid(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n'
          '  - type: link\n    source: /etc/hosts\n    destination: ~/hosts\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions[0].source")


def test_destination_required_for_link_and_copy(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n'
          '  - type: link\n    source: a\n'
          '  - type: copy\n    source: b\n')
    r = rig("validate", cfg)
    assert r.code == 1
    errs = errors_of(r.out_json(), "m/config.yaml")
    assert has_err(errs, "actions[0].destination")
    assert has_err(errs, "actions[1].destination")


def test_destination_optional_for_run(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n  - type: run\n    source: setup.sh\n')
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout


def test_destination_relative_invalid(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n'
          '  - type: link\n    source: a\n    destination: home/a\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions[0].destination")


def test_destination_relative_invalid_for_run_when_present(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n'
          '  - type: run\n    source: a\n    destination: rel/a\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions[0].destination")


def test_wildcard_destination_needs_trailing_slash(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n'
          '  - type: copy\n    source: "*"\n    destination: ~/dir\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions[0].destination")


def test_wildcard_destination_with_slash_valid(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n'
          '  - type: copy\n    source: "*"\n    destination: /opt/dir/\n')
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout


def test_hidden_not_bool(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n'
          '  - type: link\n    source: a\n    destination: ~/a\n    hidden: "yes"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions[0].hidden")


def test_elevated_not_bool(rig, cfg):
    write(cfg, "m/config.yaml",
          'version: "1"\nschema: "module"\nactions:\n'
          '  - type: link\n    source: a\n    destination: ~/a\n    elevated: 1\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert has_err(errors_of(r.out_json(), "m/config.yaml"), "actions[0].elevated")


def test_duplicate_module_schema(rig, cfg):
    write(cfg, "git/a.yaml", 'version: "1"\nschema: "module"\n')
    write(cfg, "git/b.json", '{"version": "1", "schema": "module"}')
    write(cfg, "zsh/config.yaml", 'version: "1"\nschema: "module"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    all_errs = [e for f in p["files"] for e in f.get("errors", [])]
    assert "duplicate 'module' schema in 'git'" in all_errs
    assert file_entry(p, "zsh/config.yaml") == {"path": "zsh/config.yaml", "valid": True}


def test_duplicate_module_schema_nested_name(rig, cfg):
    write(cfg, "tools/vim/a.yaml", 'version: "1"\nschema: "module"\n')
    write(cfg, "tools/vim/b.yml", 'version: "1"\nschema: "module"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    all_errs = [e for f in r.out_json()["files"] for e in f.get("errors", [])]
    assert "duplicate 'module' schema in 'tools/vim'" in all_errs


def test_json_config_valid(rig, cfg):
    write(cfg, "m/config.json",
          '{"version": "1", "schema": "module", "os": {"name": "linux", '
          '"package_manager": "apt", "packages": ["curl"]}, '
          '"actions": [{"type": "run", "source": "s.sh", "elevated": true}]}')
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "m/config.json", "valid": True}],
    }
