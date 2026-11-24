import json

import pytest

from conftest import write

MOD = 'version: "1"\nschema: "module"\n'


def file_entry(payload, path):
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    return matches[0]


def errors_of(payload, path):
    entry = file_entry(payload, path)
    assert entry["valid"] is False
    assert isinstance(entry["errors"], list) and entry["errors"]
    return entry["errors"]


def test_valid_single_module(rig, tree):
    write(tree, "git/config.yaml", MOD)
    r = rig("validate", tree)
    assert r.code == 0
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "git/config.yaml", "valid": True}],
    }


def test_empty_dir_is_valid_with_no_files(rig, tree):
    r = rig("validate", tree)
    assert r.code == 0
    assert r.out_json() == {"valid": True, "files": []}


def test_files_sorted_and_relative_paths(rig, tree):
    write(tree, "zsh/config.yml", MOD)
    write(tree, "apps/editor/vim.json", json.dumps({"version": "1", "schema": "module"}))
    write(tree, "git/config.yaml", MOD)
    r = rig("validate", tree)
    assert r.code == 0
    assert r.out_json() == {
        "valid": True,
        "files": [
            {"path": "apps/editor/vim.json", "valid": True},
            {"path": "git/config.yaml", "valid": True},
            {"path": "zsh/config.yml", "valid": True},
        ],
    }


def test_non_versioned_and_other_files_ignored(rig, tree):
    write(tree, "git/config.yaml", MOD)
    write(tree, "git/other.yaml", "foo: bar\n")
    write(tree, "git/data.json", '{"name": "x"}')
    write(tree, "git/notes.txt", 'version: "1"\nschema: bogus\n')
    write(tree, ".git/config.yaml", 'version: 5\nschema: [\n')
    write(tree, "sub/.git/x.yaml", 'version: 5\n')
    r = rig("validate", tree)
    assert r.code == 0
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "git/config.yaml", "valid": True}],
    }


def test_valid_entries_have_no_errors_key(rig, tree):
    write(tree, "a/config.yaml", MOD)
    write(tree, "b/config.yaml", 'version: 1\nschema: "module"\n')
    r = rig("validate", tree)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    assert file_entry(p, "a/config.yaml") == {"path": "a/config.yaml", "valid": True}
    assert set(file_entry(p, "b/config.yaml").keys()) == {"path", "valid", "errors"}


def test_parse_error_reported(rig, tree):
    write(tree, "git/config.yaml", MOD)
    write(tree, "bad/config.yaml", 'version: "1"\nschema: [unclosed\n')
    write(tree, "bad2/config.json", '{"version": "1", ')
    r = rig("validate", tree)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    assert [f["path"] for f in p["files"]] == [
        "bad/config.yaml",
        "bad2/config.json",
        "git/config.yaml",
    ]
    assert any(e.startswith("parse error:") for e in errors_of(p, "bad/config.yaml"))
    assert any(e.startswith("parse error:") for e in errors_of(p, "bad2/config.json"))
    assert file_entry(p, "git/config.yaml")["valid"] is True


def test_version_not_string(rig, tree):
    write(tree, "git/config.yaml", 'version: 1\nschema: "module"\n')
    r = rig("validate", tree)
    assert r.code == 1
    errs = errors_of(r.out_json(), "git/config.yaml")
    assert any("version: must be a string" in e for e in errs)


def test_unsupported_version(rig, tree):
    write(tree, "git/config.yaml", 'version: "2"\nschema: "module"\n')
    r = rig("validate", tree)
    assert r.code == 1
    errs = errors_of(r.out_json(), "git/config.yaml")
    assert any("unsupported version '2'" in e for e in errs)


def test_version_and_missing_schema_both_reported_in_order(rig, tree):
    write(tree, "git/config.yaml", 'version: "9"\n')
    r = rig("validate", tree)
    assert r.code == 1
    errs = errors_of(r.out_json(), "git/config.yaml")
    assert len(errs) >= 2
    vi = next(i for i, e in enumerate(errs) if "unsupported version '9'" in e)
    si = next(i for i, e in enumerate(errs) if "schema" in e)
    assert vi < si


@pytest.mark.parametrize(
    "body",
    [
        'version: "1"\n',  # schema missing
        'version: "1"\nschema: "profile"\n',  # unknown schema
        'version: "1"\nschema: 3\n',  # schema wrong type
        MOD + "os: linux\n",  # os not object
        MOD + "os:\n  package_manager: apt\n",  # os.name missing
        MOD + "os:\n  name: windows\n",  # os.name bad value
        MOD + "os:\n  name: 5\n",  # os.name wrong type
        MOD + "os:\n  name: linux\n  packages: [git]\n",  # pm required
        MOD + "os:\n  name: linux\n  applications: [firefox]\n",  # pm required
        MOD + "os:\n  name: linux\n  package_manager: pacman\n  packages: [git]\n",
        MOD + "os:\n  name: linux\n  package_manager: apt\n  packages: git\n",
        MOD + "os:\n  name: linux\n  package_manager: apt\n  packages: ['']\n",
        MOD + "os:\n  name: linux\n  package_manager: apt\n  packages: [3]\n",
        MOD + "os:\n  name: linux\n  package_manager: apt\n  applications: firefox\n",
        MOD + "os:\n  name: linux\n  package_manager: apt\n  applications: ['']\n",
        MOD + "actions: foo\n",
        MOD + "actions:\n  - foo\n",
        MOD + "actions:\n  - source: a\n    destination: ~/a\n",  # type missing
        MOD + "actions:\n  - type: move\n    source: a\n    destination: ~/a\n",
        MOD + "actions:\n  - type: link\n    destination: ~/a\n",  # source missing
        MOD + "actions:\n  - type: link\n    source: ''\n    destination: ~/a\n",
        MOD + "actions:\n  - type: link\n    source: 5\n    destination: ~/a\n",
        MOD + "actions:\n  - type: link\n    source: /etc/hosts\n    destination: ~/a\n",
        MOD + "actions:\n  - type: link\n    source: a\n",  # dest missing
        MOD + "actions:\n  - type: copy\n    source: a\n",  # dest missing
        MOD + "actions:\n  - type: copy\n    source: a\n    destination: rel/a\n",
        MOD + "actions:\n  - type: run\n    source: a\n    destination: rel/a\n",
        MOD + "actions:\n  - type: copy\n    source: '*'\n    destination: ~/cfg\n",
        MOD + "actions:\n  - type: link\n    source: a\n    destination: ~/a\n    hidden: 'yes'\n",
        MOD + "actions:\n  - type: link\n    source: a\n    destination: ~/a\n    elevated: 1\n",
    ],
)
def test_invalid_module_configs(rig, tree, body):
    write(tree, "git/config.yaml", body)
    write(tree, "git/a", "x")
    r = rig("validate", tree)
    assert r.code == 1, r.stdout
    p = r.out_json()
    assert p["valid"] is False
    errs = errors_of(p, "git/config.yaml")
    assert all(isinstance(e, str) and e for e in errs)


@pytest.mark.parametrize(
    "body",
    [
        MOD + "os:\n  name: macos\n",
        MOD + "os:\n  name: linux\n  package_manager: yum\n  packages: [git]\n  applications: [vlc]\n",
        MOD + "os:\n  name: macos\n  package_manager: brew\n  packages: []\n",
        MOD + "actions:\n  - type: run\n    source: a\n",
        MOD + "actions:\n  - type: link\n    source: a\n    destination: /etc/a\n    hidden: true\n    elevated: true\n",
        MOD + "actions:\n  - type: copy\n    source: '*'\n    destination: ~/cfg/\n",
        MOD + "actions: []\n",
    ],
)
def test_valid_module_configs(rig, tree, body):
    write(tree, "git/config.yaml", body)
    write(tree, "git/a", "x")
    r = rig("validate", tree)
    assert r.code == 0, r.stdout
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "git/config.yaml", "valid": True}],
    }


def test_duplicate_module_schema(rig, tree):
    write(tree, "git/a.yaml", MOD)
    write(tree, "git/b.yaml", MOD)
    r = rig("validate", tree)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    assert [f["path"] for f in p["files"]] == ["git/a.yaml", "git/b.yaml"]
    all_errs = [e for f in p["files"] for e in f.get("errors", [])]
    assert "duplicate 'module' schema in 'git'" in " ".join(all_errs)


def test_json_config_errors(rig, tree):
    write(tree, "git/config.json", json.dumps({"version": 1, "schema": "module"}))
    r = rig("validate", tree)
    assert r.code == 1
    errs = errors_of(r.out_json(), "git/config.json")
    assert any("version: must be a string" in e for e in errs)
