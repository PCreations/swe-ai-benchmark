import json

from conftest import write

GOOD = 'version: "1"\nschema: "module"\n'


def file_entry(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f
    raise AssertionError(f"{path} not in {payload}")


def errors_of(payload, path):
    e = file_entry(payload, path)
    assert e["valid"] is False
    assert isinstance(e["errors"], list) and e["errors"]
    return e["errors"]


def test_single_valid_module(rig, cfg):
    write(cfg, "git/config.yaml", GOOD)
    r = rig("validate", cfg)
    assert r.code == 0
    assert r.out_json() == {"valid": True, "files": [{"path": "git/config.yaml", "valid": True}]}


def test_files_sorted_and_nested_paths(rig, cfg):
    write(cfg, "zsh/config.yml", GOOD)
    write(cfg, "a/b/config.json", json.dumps({"version": "1", "schema": "module"}))
    write(cfg, "git/config.yaml", GOOD)
    r = rig("validate", cfg)
    assert r.code == 0
    out = r.out_json()
    assert out["valid"] is True
    assert "errors" not in out
    assert [f["path"] for f in out["files"]] == ["a/b/config.json", "git/config.yaml", "zsh/config.yml"]
    for f in out["files"]:
        assert f == {"path": f["path"], "valid": True}


def test_nonversioned_and_other_files_ignored(rig, cfg):
    write(cfg, "git/config.yaml", GOOD)
    write(cfg, "git/other.yaml", "foo: bar\n")
    write(cfg, "git/data.json", '{"a": 1}')
    write(cfg, "git/notes.txt", "version: 2\n")
    write(cfg, ".git/config.yaml", 'version: 99\n')
    write(cfg, "x/.git/bad.yaml", ": : [\n")
    r = rig("validate", cfg)
    assert r.code == 0
    assert r.out_json() == {"valid": True, "files": [{"path": "git/config.yaml", "valid": True}]}


def test_parse_error_reported(rig, cfg):
    write(cfg, "git/config.yaml", GOOD)
    write(cfg, "bad/config.yaml", "version: [unclosed\n  - : :\n")
    r = rig("validate", cfg)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    errs = errors_of(out, "bad/config.yaml")
    assert any(e.startswith("parse error:") for e in errs)
    assert file_entry(out, "git/config.yaml") == {"path": "git/config.yaml", "valid": True}


def test_json_parse_error(rig, cfg):
    write(cfg, "bad/config.json", '{"version": "1", ')
    r = rig("validate", cfg)
    assert r.code == 1
    errs = errors_of(r.out_json(), "bad/config.json")
    assert any(e.startswith("parse error:") for e in errs)


def test_version_not_string(rig, cfg):
    write(cfg, "m/config.yaml", 'version: 1\nschema: "module"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    assert "version: must be a string" in errors_of(r.out_json(), "m/config.yaml")


def test_unsupported_version(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "2"\nschema: "module"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    errs = errors_of(r.out_json(), "m/config.yaml")
    assert any("unsupported version '2'" in e for e in errs)


def test_bad_version_and_missing_schema_both_reported_in_order(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "2"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    errs = errors_of(r.out_json(), "m/config.yaml")
    assert len(errs) >= 2
    assert "unsupported version '2'" in errs[0]
    assert "schema" in errs[1]


def test_unknown_schema(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "1"\nschema: "weird"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    errs = errors_of(r.out_json(), "m/config.yaml")
    assert any("schema" in e for e in errs)


def test_missing_schema(rig, cfg):
    write(cfg, "m/config.yaml", 'version: "1"\n')
    r = rig("validate", cfg)
    assert r.code == 1
    errs = errors_of(r.out_json(), "m/config.yaml")
    assert any("schema" in e for e in errs)


def _invalid(rig, cfg, body, keyword):
    write(cfg, "m/config.yaml", GOOD + body)
    r = rig("validate", cfg)
    assert r.code == 1, r.stdout
    out = r.out_json()
    assert out["valid"] is False
    errs = errors_of(out, "m/config.yaml")
    assert any(keyword in e for e in errs), errs
    return errs


def test_os_not_object(rig, cfg):
    _invalid(rig, cfg, "os: macos\n", "os")


def test_os_name_required(rig, cfg):
    _invalid(rig, cfg, "os:\n  package_manager: brew\n", "os.name")


def test_os_name_bad_value(rig, cfg):
    _invalid(rig, cfg, "os:\n  name: windows\n", "os.name")


def test_package_manager_required_with_packages(rig, cfg):
    _invalid(rig, cfg, "os:\n  name: macos\n  packages: [git]\n", "os.package_manager")


def test_package_manager_required_with_applications(rig, cfg):
    _invalid(rig, cfg, "os:\n  name: macos\n  applications: [firefox]\n", "os.package_manager")


def test_package_manager_bad_value(rig, cfg):
    _invalid(rig, cfg, "os:\n  name: linux\n  package_manager: pacman\n  packages: [git]\n",
             "os.package_manager")


def test_packages_not_list(rig, cfg):
    _invalid(rig, cfg, "os:\n  name: linux\n  package_manager: apt\n  packages: git\n", "os.packages")


def test_packages_empty_item(rig, cfg):
    _invalid(rig, cfg, 'os:\n  name: linux\n  package_manager: apt\n  packages: ["git", ""]\n',
             "os.packages")


def test_applications_non_string_item(rig, cfg):
    _invalid(rig, cfg, "os:\n  name: linux\n  package_manager: apt\n  applications: [1]\n",
             "os.applications")


def test_actions_not_list(rig, cfg):
    _invalid(rig, cfg, "actions: foo\n", "actions")


def test_action_item_not_object(rig, cfg):
    _invalid(rig, cfg, "actions:\n  - foo\n", "actions")


def test_action_type_missing(rig, cfg):
    write(cfg, "m/a", "x")
    _invalid(rig, cfg, "actions:\n  - source: a\n    destination: ~/a\n", "actions[0].type")


def test_action_type_unknown(rig, cfg):
    write(cfg, "m/a", "x")
    _invalid(rig, cfg, "actions:\n  - type: move\n    source: a\n    destination: ~/a\n",
             "actions[0].type")


def test_action_source_missing(rig, cfg):
    _invalid(rig, cfg, "actions:\n  - type: link\n    destination: ~/a\n", "actions[0].source")


def test_action_source_empty(rig, cfg):
    _invalid(rig, cfg, 'actions:\n  - type: link\n    source: ""\n    destination: ~/a\n',
             "actions[0].source")


def test_action_source_absolute_invalid(rig, cfg):
    _invalid(rig, cfg, "actions:\n  - type: link\n    source: /etc/hosts\n    destination: ~/a\n",
             "actions[0].source")


def test_action_destination_required_for_link(rig, cfg):
    write(cfg, "m/a", "x")
    _invalid(rig, cfg, "actions:\n  - type: link\n    source: a\n", "actions[0].destination")


def test_action_destination_required_for_copy(rig, cfg):
    write(cfg, "m/a", "x")
    _invalid(rig, cfg, "actions:\n  - type: copy\n    source: a\n", "actions[0].destination")


def test_action_destination_relative_invalid(rig, cfg):
    write(cfg, "m/a", "x")
    _invalid(rig, cfg, "actions:\n  - type: copy\n    source: a\n    destination: rel/a\n",
             "actions[0].destination")


def test_wildcard_destination_needs_trailing_slash(rig, cfg):
    _invalid(rig, cfg, 'actions:\n  - type: link\n    source: "*"\n    destination: ~/dir\n',
             "actions[0].destination")


def test_hidden_not_bool(rig, cfg):
    write(cfg, "m/a", "x")
    _invalid(rig, cfg, 'actions:\n  - type: link\n    source: a\n    destination: ~/a\n    hidden: "yes"\n',
             "actions[0].hidden")


def test_elevated_not_bool(rig, cfg):
    write(cfg, "m/a", "x")
    _invalid(rig, cfg, 'actions:\n  - type: run\n    source: a\n    elevated: 1\n',
             "actions[0].elevated")


def test_error_index_refers_to_action(rig, cfg):
    write(cfg, "m/a", "x")
    errs = _invalid(rig, cfg,
                    "actions:\n  - type: link\n    source: a\n    destination: ~/a\n"
                    "  - type: copy\n    source: a\n", "actions[1].destination")
    assert not any("actions[0]" in e for e in errs)


def test_run_without_destination_valid(rig, cfg):
    write(cfg, "m/setup.sh", "echo hi")
    write(cfg, "m/config.yaml", GOOD + "actions:\n  - type: run\n    source: setup.sh\n")
    r = rig("validate", cfg)
    assert r.code == 0
    assert r.out_json()["valid"] is True


def test_full_valid_module(rig, cfg):
    write(cfg, "git/config.yaml", GOOD +
          "os:\n  name: macos\n  package_manager: brew\n  packages: [coreutils]\n"
          "  applications: [firefox]\n"
          "actions:\n  - type: link\n    source: gitconfig\n    destination: ~/.gitconfig\n"
          "    hidden: false\n    elevated: true\n"
          "  - type: copy\n    source: \"*\"\n    destination: /opt/x/\n")
    write(cfg, "git/gitconfig", "x")
    r = rig("validate", cfg)
    assert r.code == 0
    assert r.out_json() == {"valid": True, "files": [{"path": "git/config.yaml", "valid": True}]}


def test_duplicate_module_schema(rig, cfg):
    write(cfg, "git/a.yaml", GOOD)
    write(cfg, "git/b.yaml", GOOD)
    r = rig("validate", cfg)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    assert sorted(f["path"] for f in out["files"]) == ["git/a.yaml", "git/b.yaml"]
    all_errs = [e for f in out["files"] for e in f.get("errors", [])]
    assert "duplicate 'module' schema in 'git'" in all_errs
    for f in out["files"]:
        if f["valid"] is False:
            assert f["errors"]
        else:
            assert "errors" not in f


def test_duplicate_module_schema_nested_name(rig, cfg):
    write(cfg, "a/b/one.yaml", GOOD)
    write(cfg, "a/b/two.yml", GOOD)
    r = rig("validate", cfg)
    assert r.code == 1
    all_errs = [e for f in r.out_json()["files"] for e in f.get("errors", [])]
    assert "duplicate 'module' schema in 'a/b'" in all_errs


def test_validate_empty_dir(rig, cfg):
    r = rig("validate", cfg)
    assert r.code == 0
    out = r.out_json()
    assert out["files"] == []
