import json


def errs(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f.get("errors")
    raise AssertionError(f"{path} not in {payload}")


def has_err(errors, *subs):
    assert isinstance(errors, list) and errors, errors
    return any(all(s in e for s in subs) for e in errors)


GOOD = 'version: "1"\nschema: "module"\n'


def test_validate_all_valid_sorted(rig, tree):
    tree("zsh/config.yaml", GOOD)
    tree("git/config.yaml", GOOD)
    tree("a/b/mod.json", json.dumps({"version": "1", "schema": "module"}))
    tree("vim/settings.yml", GOOD)
    r = rig("validate", tree.base)
    assert r.code == 0, r.stderr
    out = r.out_json()
    assert out == {
        "valid": True,
        "files": [
            {"path": "a/b/mod.json", "valid": True},
            {"path": "git/config.yaml", "valid": True},
            {"path": "vim/settings.yml", "valid": True},
            {"path": "zsh/config.yaml", "valid": True},
        ],
    }


def test_validate_ignores_unversioned_and_other_ext_and_git(rig, tree):
    tree("git/config.yaml", GOOD)
    tree("git/other.yaml", "name: foo\n")
    tree("git/notes.txt", "version: 1\n")
    tree(".git/config.yaml", GOOD)
    tree("sub/.git/x.yaml", "version: 2\n")
    r = rig("validate", tree.base)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"valid": True, "files": [{"path": "git/config.yaml", "valid": True}]}


def test_validate_invalid_has_errors_and_exit_1(rig, tree):
    tree("git/config.yaml", GOOD)
    tree("bad/config.yaml", 'version: "2"\nschema: "module"\n')
    r = rig("validate", tree.base)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    assert [f["path"] for f in out["files"]] == ["bad/config.yaml", "git/config.yaml"]
    good = out["files"][1]
    assert good == {"path": "git/config.yaml", "valid": True}
    bad = out["files"][0]
    assert bad["valid"] is False
    assert has_err(bad["errors"], "unsupported version '2'")


def test_parse_error_reported(rig, tree):
    tree("git/config.yaml", "version: \"1\"\nschema: [unclosed\n")
    tree("x/conf.json", "{not json")
    r = rig("validate", tree.base)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    for p in ("git/config.yaml", "x/conf.json"):
        e = errs(out, p)
        assert len(e) == 1
        assert e[0].startswith("parse error:")


def test_version_not_string(rig, tree):
    tree("git/config.yaml", 'version: 1\nschema: "module"\n')
    r = rig("validate", tree.base)
    assert r.code == 1
    assert has_err(errs(r.out_json(), "git/config.yaml"), "version: must be a string")


def test_version_invalid_and_schema_missing_order(rig, tree):
    tree("git/config.yaml", 'version: "9"\n')
    r = rig("validate", tree.base)
    assert r.code == 1
    e = errs(r.out_json(), "git/config.yaml")
    assert len(e) == 2
    assert "unsupported version '9'" in e[0]
    assert "schema" in e[1]


def test_unknown_schema_invalid(rig, tree):
    tree("git/config.yaml", 'version: "1"\nschema: "bogus"\n')
    r = rig("validate", tree.base)
    assert r.code == 1
    assert has_err(errs(r.out_json(), "git/config.yaml"), "schema")


def test_schema_not_string(rig, tree):
    tree("git/config.yaml", 'version: "1"\nschema: 5\n')
    r = rig("validate", tree.base)
    assert r.code == 1
    assert has_err(errs(r.out_json(), "git/config.yaml"), "schema")


import pytest


@pytest.mark.parametrize(
    "body,sub",
    [
        ("os: macos\n", "os"),
        ("os:\n  package_manager: brew\n", "os.name"),
        ("os:\n  name: windows\n", "os.name"),
        ("os:\n  name: 3\n", "os.name"),
        ("os:\n  name: macos\n  packages: [git]\n", "os.package_manager"),
        ("os:\n  name: macos\n  applications: [firefox]\n", "os.package_manager"),
        ("os:\n  name: macos\n  package_manager: pacman\n", "os.package_manager"),
        ("os:\n  name: macos\n  package_manager: brew\n  packages: git\n", "os.packages"),
        ("os:\n  name: macos\n  package_manager: brew\n  packages: [\"\"]\n", "os.packages"),
        ("os:\n  name: macos\n  package_manager: brew\n  packages: [3]\n", "os.packages"),
        ("os:\n  name: macos\n  package_manager: brew\n  applications: firefox\n", "os.applications"),
        ("os:\n  name: macos\n  package_manager: brew\n  applications: [\"\"]\n", "os.applications"),
        ("actions: foo\n", "actions"),
        ("actions:\n  - foo\n", "actions"),
        ("actions:\n  - source: a\n    destination: ~/a\n", "type"),
        ("actions:\n  - type: move\n    source: a\n    destination: ~/a\n", "type"),
        ("actions:\n  - type: link\n    destination: ~/a\n", "source"),
        ("actions:\n  - type: link\n    source: \"\"\n    destination: ~/a\n", "source"),
        ("actions:\n  - type: link\n    source: 5\n    destination: ~/a\n", "source"),
        ("actions:\n  - type: link\n    source: /etc/a\n    destination: ~/a\n", "source"),
        ("actions:\n  - type: link\n    source: a\n", "destination"),
        ("actions:\n  - type: copy\n    source: a\n", "destination"),
        ("actions:\n  - type: link\n    source: a\n    destination: rel/a\n", "destination"),
        ("actions:\n  - type: copy\n    source: \"*\"\n    destination: ~/dir\n", "destination"),
        ("actions:\n  - type: link\n    source: a\n    destination: ~/a\n    hidden: \"yes\"\n", "hidden"),
        ("actions:\n  - type: link\n    source: a\n    destination: ~/a\n    elevated: 1\n", "elevated"),
    ],
)
def test_field_errors(rig, tree, body, sub):
    tree("git/a", "x")
    tree("git/config.yaml", GOOD + body)
    r = rig("validate", tree.base)
    assert r.code == 1, r.stdout
    out = r.out_json()
    assert out["valid"] is False
    assert has_err(errs(out, "git/config.yaml"), sub)


def test_action_index_in_error(rig, tree):
    tree("git/a", "x")
    tree(
        "git/config.yaml",
        GOOD
        + "actions:\n  - type: link\n    source: a\n    destination: ~/a\n"
        + "  - type: bad\n    source: a\n    destination: ~/a\n",
    )
    r = rig("validate", tree.base)
    assert r.code == 1
    assert has_err(errs(r.out_json(), "git/config.yaml"), "actions[1].type")


def test_valid_full_module(rig, tree):
    tree(
        "git/config.yaml",
        GOOD
        + "os:\n  name: linux\n  package_manager: apt\n  packages: [git]\n  applications: [code]\n"
        + "actions:\n  - type: run\n    source: setup.sh\n"
        + "  - type: copy\n    source: \"*\"\n    destination: /opt/x/\n    hidden: true\n    elevated: true\n",
    )
    r = rig("validate", tree.base)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


def test_os_without_packages_no_manager_ok(rig, tree):
    tree("git/config.yaml", GOOD + "os:\n  name: macos\n")
    r = rig("validate", tree.base)
    assert r.code == 0, r.stdout


def test_duplicate_module_schema(rig, tree):
    tree("tools/git/a.yaml", GOOD)
    tree("tools/git/b.yml", GOOD)
    r = rig("validate", tree.base)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    all_errs = [e for f in out["files"] for e in f.get("errors", [])]
    assert any("duplicate 'module' schema in 'tools/git'" in e for e in all_errs)


def test_validate_empty_dir(rig, tree):
    r = rig("validate", tree.base)
    assert r.code == 0
    assert r.out_json() == {"valid": True, "files": []}
