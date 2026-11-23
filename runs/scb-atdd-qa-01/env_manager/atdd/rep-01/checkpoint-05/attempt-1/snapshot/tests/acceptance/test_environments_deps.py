"""Acceptance tests for the `environments` schema, environment plan actions,
module `depends_on`, dependency-aware module ordering and dependency errors."""

import os

import pytest


def mod(**extra):
    cfg = {"version": "1", "schema": "module"}
    cfg.update(extra)
    return cfg


def envs(*entries, **extra):
    cfg = {"version": "1", "schema": "environments", "environments": list(entries)}
    cfg.update(extra)
    return cfg


def py_env(**extra):
    e = {"language": "python", "versions": ["3.11.2"], "manager": {"name": "pyenv"}}
    e.update(extra)
    return e


def file_errors(payload, path):
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    e = matches[0]
    assert e["valid"] is False, payload
    assert isinstance(e.get("errors"), list) and e["errors"], payload
    return e["errors"]


def has_error(errors, *needles):
    return any(all(n in msg for n in needles) for msg in errors)


def names(plan):
    return [m["name"] for m in plan["modules"]]


def module(plan, name):
    ms = [m for m in plan["modules"] if m["name"] == name]
    assert len(ms) == 1, plan
    return ms[0]


def real(p):
    return os.path.realpath(str(p))


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

CORE_MODULE = """\
version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
"""

DEV_MODULE = """\
version: "1"
schema: "module"
depends_on:
  - core

actions:
  - type: link
    source: editorconfig
    destination: ~/.editorconfig
"""

DEV_ENVS = """\
version: "1"
schema: "environments"

environments:
  - language: python
    versions:
      - "3.11.2"
    manager:
      name: pyenv
      plugins:
        - name: pyenv-virtualenv
          virtual_environments:
            - version: "3.11.2"
              name: default
"""


def test_spec_example(rig, tree, home):
    tree.write("core/module.yaml", CORE_MODULE)
    tree.write("dev/module.yaml", DEV_MODULE)
    tree.write("dev/environments.yaml", DEV_ENVS)
    tree.write("dev/editorconfig", "root = true\n")
    r = rig("plan", tree.path, "--os", "macos")
    assert r.code == 0, r.stderr
    plan = r.out_json()
    assert names(plan) == ["core", "dev"]
    assert module(plan, "core")["actions"] == [
        {"type": "install_package", "manager": "brew", "package": "coreutils"}]
    acts = module(plan, "dev")["actions"]
    assert len(acts) == 4, acts
    link = acts[0]
    assert link["type"] == "link" and link["elevated"] is False
    assert real(link["source"]) == real(tree.path / "dev" / "editorconfig")
    assert real(link["destination"]) == real(home / ".editorconfig")
    assert acts[1:] == [
        {"type": "install_runtime", "language": "python", "version": "3.11.2",
         "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "pyenv-virtualenv", "version": "3.11.2", "name": "default"},
    ]


FULL_ENVS = """\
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
  - language: java
    versions:
      - "17"
      - "11"
    manager:
      name: jenv
"""


def test_environment_action_sequence(rig, tree):
    tree.write("toolchains/environments.yaml", FULL_ENVS)
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "toolchains", "actions": [
        {"type": "install_runtime", "language": "python", "version": "3.11.2",
         "manager": "pyenv"},
        {"type": "install_runtime", "language": "python", "version": "3.10.8",
         "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "pyenv-virtualenv", "version": "3.11.2", "name": "default-3.11"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "pyenv-virtualenv", "version": "3.10.8", "name": "legacy"},
        {"type": "install_runtime", "language": "java", "version": "17",
         "manager": "jenv"},
        {"type": "install_runtime", "language": "java", "version": "11",
         "manager": "jenv"},
    ]}]}


def test_validate_accepts_environments(rig, tree):
    tree.write("toolchains/environments.yaml", FULL_ENVS)
    tree.write("core/module.yaml", CORE_MODULE)
    tree.write("dev/module.yaml", DEV_MODULE)
    tree.write("dev/environments.yaml", DEV_ENVS)
    r = rig("validate", tree.path)
    assert r.code == 0, r.stdout
    assert r.out_json() == {"valid": True, "files": [
        {"path": "core/module.yaml", "valid": True},
        {"path": "dev/environments.yaml", "valid": True},
        {"path": "dev/module.yaml", "valid": True},
        {"path": "toolchains/environments.yaml", "valid": True},
    ]}


# --------------------------------------------------------------------------
# Environment action ordering details
# --------------------------------------------------------------------------

def test_multiple_plugins_grouping(rig, tree):
    tree.module("t", envs({
        "language": "python",
        "versions": ["3.12.0", "3.9.1"],
        "manager": {"name": "pyenv", "plugins": [
            {"name": "zeta", "virtual_environments": [
                {"version": "3.9.1", "name": "z2"},
                {"version": "3.12.0", "name": "z1"}]},
            {"name": "alpha"},
            {"name": "mid", "virtual_environments": [
                {"version": "3.12.0", "name": "m"}]},
        ]},
    }))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    summary = [(a["type"], a.get("version"), a.get("plugin"), a.get("name"))
               for a in acts]
    assert summary == [
        ("install_runtime", "3.12.0", None, None),
        ("install_runtime", "3.9.1", None, None),
        ("install_plugin", None, "zeta", None),
        ("install_plugin", None, "alpha", None),
        ("install_plugin", None, "mid", None),
        ("create_virtual_env", "3.9.1", "zeta", "z2"),
        ("create_virtual_env", "3.12.0", "zeta", "z1"),
        ("create_virtual_env", "3.12.0", "mid", "m"),
    ]


def test_plugin_without_virtual_envs(rig, tree):
    tree.module("t", envs({"language": "ruby", "versions": ["3.2.0"],
                           "manager": {"name": "rbenv",
                                       "plugins": [{"name": "ruby-build"}]}}))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json()["modules"][0]["actions"] == [
        {"type": "install_runtime", "language": "ruby", "version": "3.2.0",
         "manager": "rbenv"},
        {"type": "install_plugin", "manager": "rbenv", "plugin": "ruby-build"},
    ]


def test_environment_actions_after_all_other_actions(rig, tree):
    tree.module("m", mod(os={"name": "macos", "package_manager": "brew",
                             "packages": ["zsh", "git"],
                             "applications": ["firefox"]},
                         actions=[{"type": "run", "source": "setup.sh"}]),
                name="module.json")
    tree.write("m/setup.sh", "echo hi\n")
    tree.module("m", {"version": "1", "schema": "preferences", "preferences": [
        {"name": "P", "domain": "com.apple.dock", "key": "k", "value": False,
         "value_type": "bool", "apply_command": "defaults write x"}]},
        name="prefs.json")
    tree.module("m", {"version": "1", "schema": "dock", "os": "macos",
                      "items": ["Safari"]}, name="dock.json")
    tree.module("m", envs(py_env()), name="aaa-environments.json")
    r = rig("plan", tree.path, "--os", "macos")
    assert r.code == 0, r.stderr
    types = [a["type"] for a in module(r.out_json(), "m")["actions"]]
    assert types == ["install_package", "install_package", "install_application",
                     "run", "set_preference", "configure_dock", "install_runtime"]


def test_environments_only_directory_is_module(rig, tree):
    tree.module("a/b", envs(py_env()))
    tree.module("z", mod())
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    plan = r.out_json()
    assert names(plan) == ["a/b", "z"]
    assert module(plan, "a/b")["actions"] == [
        {"type": "install_runtime", "language": "python", "version": "3.11.2",
         "manager": "pyenv"}]


def test_environments_module_selectable_by_module_filter(rig, tree):
    tree.module("tools", envs(py_env()))
    tree.module("other", mod())
    r = rig("plan", tree.path, "--module", "tools")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["tools"]


# --------------------------------------------------------------------------
# Validation of environments schema
# --------------------------------------------------------------------------

def _invalid(rig, tree, cfg, *needles):
    tree.module("e", cfg)
    r = rig("validate", tree.path)
    assert r.code == 1, r.stdout
    payload = r.out_json()
    assert payload["valid"] is False
    errs = file_errors(payload, "e/rig.json")
    assert not has_error(errs, "unrecognized schema"), errs
    assert has_error(errs, *needles), errs
    return errs


def test_environments_required(rig, tree):
    _invalid(rig, tree, {"version": "1", "schema": "environments"}, "environments")


def test_environments_empty_list(rig, tree):
    _invalid(rig, tree, envs(), "environments")


def test_environments_not_list(rig, tree):
    _invalid(rig, tree, {"version": "1", "schema": "environments",
                         "environments": {"language": "python"}}, "environments")


@pytest.mark.parametrize("field", ["language", "versions", "manager"])
def test_environment_required_fields(rig, tree, field):
    e = py_env()
    del e[field]
    _invalid(rig, tree, envs(e), "environments[0]", field)


def test_environment_language_empty(rig, tree):
    _invalid(rig, tree, envs(py_env(language="")), "environments[0].language")


def test_environment_versions_empty(rig, tree):
    _invalid(rig, tree, envs(py_env(versions=[])), "environments[0].versions")


def test_environment_versions_item_empty(rig, tree):
    _invalid(rig, tree, envs(py_env(versions=["3.11.2", ""])),
             "environments[0].versions")


def test_environment_versions_item_not_string(rig, tree):
    _invalid(rig, tree, envs(py_env(versions=[3])), "environments[0].versions")


def test_environment_manager_not_object(rig, tree):
    _invalid(rig, tree, envs(py_env(manager="pyenv")), "environments[0].manager")


def test_environment_manager_name_missing(rig, tree):
    _invalid(rig, tree, envs(py_env(manager={})), "environments[0].manager.name")


def test_environment_manager_name_empty(rig, tree):
    _invalid(rig, tree, envs(py_env(manager={"name": ""})),
             "environments[0].manager.name")


def test_plugin_name_required(rig, tree):
    _invalid(rig, tree, envs(py_env(manager={"name": "pyenv", "plugins": [{}]})),
             "environments[0].manager.plugins[0].name")


def test_virtual_env_name_required(rig, tree):
    _invalid(rig, tree, envs(py_env(manager={"name": "pyenv", "plugins": [
        {"name": "p", "virtual_environments": [{"version": "3.11.2"}]}]})),
        "environments[0].manager.plugins[0].virtual_environments[0].name")


def test_virtual_env_version_not_in_versions_message(rig, tree):
    good = py_env()
    bad = {"language": "python", "versions": ["3.11.2", "3.10.8"],
           "manager": {"name": "pyenv", "plugins": [
               {"name": "other"},
               {"name": "pyenv-virtualenv", "virtual_environments": [
                   {"version": "3.11.2", "name": "ok"},
                   {"version": "3.9.18", "name": "bad"}]}]}}
    errs = _invalid(rig, tree, envs(good, bad), "3.9.18")
    assert ("environments[1].manager.plugins[1].virtual_environments[1].version: "
            "'3.9.18' is not in the environment's versions list") in errs, errs


def test_virtual_env_version_from_other_environment_rejected(rig, tree):
    e1 = py_env(versions=["3.11.2"])
    e2 = {"language": "java", "versions": ["17"], "manager": {"name": "jenv",
          "plugins": [{"name": "p", "virtual_environments": [
              {"version": "3.11.2", "name": "x"}]}]}}
    errs = _invalid(rig, tree, envs(e1, e2), "3.11.2")
    assert ("environments[1].manager.plugins[0].virtual_environments[0].version: "
            "'3.11.2' is not in the environment's versions list") in errs, errs


def test_invalid_environments_blocks_plan(rig, tree):
    tree.module("e", envs(py_env(versions=[])))
    r = rig("plan", tree.path)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json()["error"] == "validation_failed"


# --------------------------------------------------------------------------
# depends_on validation
# --------------------------------------------------------------------------

@pytest.mark.parametrize("schema_cfg", [
    mod(),
    envs(py_env()),
    {"version": "1", "schema": "preferences", "preferences": []},
    {"version": "1", "schema": "dock", "os": "macos", "items": ["Safari"]},
], ids=["module", "environments", "preferences", "dock"])
def test_depends_on_accepted_in_any_schema(rig, tree, schema_cfg):
    cfg = dict(schema_cfg)
    cfg["depends_on"] = ["core"]
    tree.module("x", cfg)
    tree.module("core", mod())
    r = rig("validate", tree.path)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


@pytest.mark.parametrize("value", ["core", [""], ["core", 3], {"a": 1}])
def test_depends_on_invalid(rig, tree, value):
    _invalid(rig, tree, mod(depends_on=value), "depends_on")


def test_depends_on_invalid_in_environments(rig, tree):
    _invalid(rig, tree, envs(py_env(), depends_on=[""]), "depends_on")


# --------------------------------------------------------------------------
# Module ordering
# --------------------------------------------------------------------------

def test_ordering_spec_example(rig, tree):
    tree.module("a", mod(depends_on=["c"]))
    tree.module("b", mod())
    tree.module("c", mod())
    tree.module("d", mod(depends_on=["b"]))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["b", "c", "a", "d"]


def test_dependency_overrides_alphabetical(rig, tree):
    tree.module("alpha", mod(depends_on=["zulu"]))
    tree.module("mike", mod())
    tree.module("zulu", mod(depends_on=["yankee"]))
    tree.module("yankee", mod())
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["mike", "yankee", "zulu", "alpha"]


def test_diamond_ordering(rig, tree):
    tree.module("app", mod(depends_on=["lib1", "lib2"]))
    tree.module("lib1", mod(depends_on=["base"]))
    tree.module("lib2", mod(depends_on=["base"]))
    tree.module("base", mod())
    tree.module("extra", mod())
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["base", "extra", "lib1", "lib2", "app"]


def test_nested_module_dependency(rig, tree):
    tree.module("a", mod(depends_on=["tools/git"]))
    tree.module("tools/git", mod())
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["tools/git", "a"]


def test_depends_on_from_environments_file(rig, tree):
    tree.module("a", envs(py_env(), depends_on=["b"]))
    tree.module("b", mod())
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["b", "a"]


def test_depends_on_from_preferences_and_dock_files(rig, tree):
    tree.module("a", {"version": "1", "schema": "preferences", "preferences": [],
                      "depends_on": ["c"]}, name="prefs.json")
    tree.module("a", mod(), name="module.json")
    tree.module("b", {"version": "1", "schema": "dock", "os": "macos",
                      "items": ["Safari"], "depends_on": ["d"]})
    tree.module("c", mod())
    tree.module("d", mod())
    r = rig("plan", tree.path, "--os", "macos")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["c", "a", "d", "b"]


def test_depends_on_union_across_files_and_duplicates(rig, tree):
    tree.module("a", mod(depends_on=["core", "core"]), name="module.json")
    tree.module("a", envs(py_env(), depends_on=["core", "tools"]),
                name="environments.json")
    tree.module("core", mod())
    tree.module("tools", mod())
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["core", "tools", "a"]


def test_module_filter_with_dependency_included(rig, tree):
    tree.module("a", mod(depends_on=["b"]))
    tree.module("b", mod())
    tree.module("c", mod())
    r = rig("plan", tree.path, "--module", "a", "b")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["b", "a"]


# --------------------------------------------------------------------------
# Missing dependency
# --------------------------------------------------------------------------

def _missing(r, mod_name, missing):
    assert r.code == 1, r.stdout
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "missing_dependency", err
    assert err["module"] == mod_name, err
    assert err["missing"] == missing, err


def test_missing_dependency_nonexistent(rig, tree):
    tree.module("webserver", mod(depends_on=["networking"]))
    tree.module("core", mod())
    _missing(rig("plan", tree.path), "webserver", "networking")


def test_missing_dependency_after_module_filter(rig, tree):
    tree.module("dev", mod(depends_on=["core"]))
    tree.module("core", mod())
    _missing(rig("plan", tree.path, "--module", "dev"), "dev", "core")


def test_missing_dependency_after_os_filter(rig, tree):
    tree.module("dev", mod(os={"name": "macos"}, depends_on=["core"]))
    tree.module("core", mod(os={"name": "linux"}))
    _missing(rig("plan", tree.path, "--os", "macos"), "dev", "core")


def test_excluded_module_dependencies_not_checked(rig, tree):
    tree.module("broken", mod(depends_on=["nowhere"]))
    tree.module("ok", mod())
    r = rig("plan", tree.path, "--module", "ok")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["ok"]


def test_excluded_by_os_dependencies_not_checked(rig, tree):
    tree.module("broken", mod(os={"name": "linux"}, depends_on=["nowhere"]))
    tree.module("ok", mod(os={"name": "macos"}))
    r = rig("plan", tree.path, "--os", "macos")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["ok"]


def test_excluded_cycle_not_checked(rig, tree):
    tree.module("a", mod(depends_on=["b"]))
    tree.module("b", mod(depends_on=["a"]))
    tree.module("ok", mod())
    r = rig("plan", tree.path, "--module", "ok")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["ok"]


def test_validate_does_not_fail_on_dependency_graph(rig, tree):
    tree.module("a", mod(depends_on=["nowhere"]))
    r = rig("validate", tree.path)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


# --------------------------------------------------------------------------
# Circular dependency
# --------------------------------------------------------------------------

DEPS3 = {"a": ["b"], "b": ["c"], "c": ["a"]}


def _check_cycle(r, deps):
    assert r.code == 1, r.stdout
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "circular_dependency", err
    cycle = err["cycle"]
    assert isinstance(cycle, list) and len(cycle) >= 2, err
    assert cycle[0] == cycle[-1], err
    for x, y in zip(cycle, cycle[1:]):
        assert y in deps.get(x, []), (x, y, err)
    return cycle


def test_circular_three(rig, tree):
    for n, d in DEPS3.items():
        tree.module(n, mod(depends_on=d))
    tree.module("z", mod())
    cycle = _check_cycle(rig("plan", tree.path), DEPS3)
    assert set(cycle) == {"a", "b", "c"}


def test_circular_two(rig, tree):
    deps = {"x": ["y"], "y": ["x"], "base": []}
    for n, d in deps.items():
        tree.module(n, mod(depends_on=d))
    _check_cycle(rig("plan", tree.path), deps)


def test_circular_self(rig, tree):
    tree.module("solo", mod(depends_on=["solo"]))
    cycle = _check_cycle(rig("plan", tree.path), {"solo": ["solo"]})
    assert cycle == ["solo", "solo"]


def test_circular_with_acyclic_prefix(rig, tree):
    deps = {"top": ["a"], "a": ["b"], "b": ["a"]}
    for n, d in deps.items():
        tree.module(n, mod(depends_on=d))
    cycle = _check_cycle(rig("plan", tree.path), deps)
    assert set(cycle) == {"a", "b"}


# --------------------------------------------------------------------------
# Error precedence
# --------------------------------------------------------------------------

def test_file_not_found_before_missing_dependency(rig, tree):
    tree.module("a", mod(depends_on=["ghost"],
                         actions=[{"type": "run", "source": "missing.sh"}]))
    r = rig("plan", tree.path)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_file_not_found_before_circular(rig, tree):
    tree.module("a", mod(depends_on=["b"]))
    tree.module("b", mod(depends_on=["a"],
                         actions=[{"type": "run", "source": "missing.sh"}]))
    r = rig("plan", tree.path)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def _conflicting(tree):
    tree.write("a/f", "x")
    tree.write("b/f", "y")
    tree.module("a", mod(actions=[{"type": "link", "source": "f",
                                   "destination": "~/.f"}]))
    tree.module("b", mod(actions=[{"type": "link", "source": "f",
                                   "destination": "~/.f"}]))


def test_missing_dependency_before_conflict(rig, tree):
    _conflicting(tree)
    tree.module("c", mod(depends_on=["ghost"]))
    _missing(rig("plan", tree.path), "c", "ghost")


def test_circular_before_conflict(rig, tree):
    _conflicting(tree)
    deps = {"c": ["d"], "d": ["c"]}
    for n, d in deps.items():
        tree.module(n, mod(depends_on=d))
    _check_cycle(rig("plan", tree.path), deps)


def test_conflict_still_reported_with_valid_deps(rig, tree):
    _conflicting(tree)
    tree.module("c", mod(depends_on=["a"]))
    r = rig("plan", tree.path)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"
