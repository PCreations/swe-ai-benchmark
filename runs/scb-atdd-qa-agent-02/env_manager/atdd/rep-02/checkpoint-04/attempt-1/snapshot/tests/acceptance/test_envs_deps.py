"""Acceptance tests: environments schema, depends_on, dependency-aware ordering."""
import json

import pytest

from helpers import FAKE_HOME, errors_text, file_entry, run_rig


def plan(tree, *extra):
    return run_rig("plan", tree.root, *extra)


def ok_plan(tree, *extra):
    r = plan(tree, *extra)
    assert r.code == 0, r.stderr
    return r.out_json()


def names(p):
    return [m["name"] for m in p["modules"]]


def actions_of(p, name):
    for m in p["modules"]:
        if m["name"] == name:
            return m["actions"]
    raise AssertionError(f"{name} not in {p}")


def env_cfg(envs, **over):
    data = {"version": "1", "schema": "environments", "environments": envs}
    data.update(over)
    return data


def py_env(versions=("3.11.2",), plugins=None):
    mgr = {"name": "pyenv"}
    if plugins is not None:
        mgr["plugins"] = plugins
    return {"language": "python", "versions": list(versions), "manager": mgr}


def validate(tree):
    r = run_rig("validate", tree.root)
    return r, r.out_json()


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

SPEC_ENVS = '''version: "1"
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
'''


def test_spec_environments_sequence(tree):
    tree.write("dev/environments.yaml", SPEC_ENVS)
    p = ok_plan(tree)
    assert p == {"modules": [{"name": "dev", "actions": [
        {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
        {"type": "install_runtime", "language": "python", "version": "3.10.8", "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "pyenv-virtualenv", "version": "3.11.2", "name": "default-3.11"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "pyenv-virtualenv", "version": "3.10.8", "name": "legacy"},
        {"type": "install_runtime", "language": "java", "version": "17", "manager": "jenv"},
        {"type": "install_runtime", "language": "java", "version": "11", "manager": "jenv"},
    ]}]}


def test_spec_environments_validates(tree):
    tree.write("dev/environments.yaml", SPEC_ENVS)
    r, out = validate(tree)
    assert r.code == 0
    assert out == {"valid": True, "files": [{"path": "dev/environments.yaml", "valid": True}]}


def test_spec_full_example(tree):
    tree.write("core/module.yaml", '''version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
''')
    tree.write("dev/module.yaml", '''version: "1"
schema: "module"
depends_on:
  - core

actions:
  - type: link
    source: editorconfig
    destination: ~/.editorconfig
''')
    tree.write("dev/editorconfig", "root = true\n")
    tree.write("dev/environments.yaml", '''version: "1"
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
''')
    p = ok_plan(tree, "--os", "macos")
    assert p == {"modules": [
        {"name": "core", "actions": [
            {"type": "install_package", "manager": "brew", "package": "coreutils"}]},
        {"name": "dev", "actions": [
            {"type": "link", "source": tree.abs("dev/editorconfig"),
             "destination": f"{FAKE_HOME}/.editorconfig", "elevated": False},
            {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
            {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
            {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
             "plugin": "pyenv-virtualenv", "version": "3.11.2", "name": "default"},
        ]},
    ]}


# ---------------------------------------------------------------------------
# Environment actions
# ---------------------------------------------------------------------------

def test_environment_without_plugins(tree):
    tree.write("e/env.json", env_cfg([
        {"language": "ruby", "versions": ["3.2.0"], "manager": {"name": "rbenv"}}]))
    assert actions_of(ok_plan(tree), "e") == [
        {"type": "install_runtime", "language": "ruby", "version": "3.2.0", "manager": "rbenv"}]


def test_plugin_without_virtual_envs(tree):
    tree.write("e/env.json", env_cfg([py_env(["3.12.0"], [{"name": "pyenv-update"}])]))
    assert actions_of(ok_plan(tree), "e") == [
        {"type": "install_runtime", "language": "python", "version": "3.12.0", "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-update"},
    ]


def test_versions_keep_config_order_not_sorted(tree):
    tree.write("e/env.json", env_cfg([py_env(["3.9.1", "3.12.0", "3.10.4"])]))
    acts = actions_of(ok_plan(tree), "e")
    assert [a["version"] for a in acts] == ["3.9.1", "3.12.0", "3.10.4"]


def test_all_plugins_before_virtual_envs_grouped_by_plugin(tree):
    plugins = [
        {"name": "zeta", "virtual_environments": [
            {"version": "2", "name": "z2"}, {"version": "1", "name": "z1"}]},
        {"name": "alpha", "virtual_environments": [{"version": "1", "name": "a1"}]},
        {"name": "mid"},
    ]
    tree.write("e/env.json", env_cfg([
        {"language": "x", "versions": ["1", "2"], "manager": {"name": "xm", "plugins": plugins}}]))
    acts = actions_of(ok_plan(tree), "e")
    summary = [(a["type"], a.get("plugin"), a.get("name") or a.get("version")) for a in acts]
    assert summary == [
        ("install_runtime", None, "1"),
        ("install_runtime", None, "2"),
        ("install_plugin", "zeta", None),
        ("install_plugin", "alpha", None),
        ("install_plugin", "mid", None),
        ("create_virtual_env", "zeta", "z2"),
        ("create_virtual_env", "zeta", "z1"),
        ("create_virtual_env", "alpha", "a1"),
    ]
    assert acts[5] == {"type": "create_virtual_env", "language": "x", "manager": "xm",
                       "plugin": "zeta", "version": "2", "name": "z2"}
    assert acts[2] == {"type": "install_plugin", "manager": "xm", "plugin": "zeta"}


def test_environments_blocks_in_config_order(tree):
    tree.write("e/env.json", env_cfg([
        {"language": "ruby", "versions": ["3"], "manager": {"name": "rbenv", "plugins": [
            {"name": "ruby-build"}]}},
        py_env(["3.11.2"]),
    ]))
    acts = actions_of(ok_plan(tree), "e")
    assert [(a["type"], a.get("language"), a["manager"]) for a in acts] == [
        ("install_runtime", "ruby", "rbenv"),
        ("install_plugin", None, "rbenv"),
        ("install_runtime", "python", "pyenv"),
    ]


def test_environment_actions_come_last(tree):
    tree.write("m/f", "x")
    tree.mod("m/module.json",
             os={"name": "macos", "package_manager": "brew",
                 "packages": ["zz", "aa"], "applications": ["App"]},
             actions=[{"type": "copy", "source": "f", "destination": "~/f"}])
    tree.write("m/prefs.json", {"version": "1", "schema": "preferences", "preferences": [{
        "name": "P", "domain": "d", "key": "k", "value": 1, "value_type": "int",
        "apply_command": "defaults write d k -int 1"}]})
    tree.write("m/dock.json", {"version": "1", "schema": "dock", "os": "macos", "items": ["Safari"]})
    tree.write("m/env.json", env_cfg([py_env(["3.11.2"])]))
    acts = actions_of(ok_plan(tree), "m")
    assert [a["type"] for a in acts] == [
        "install_package", "install_package", "install_application", "copy",
        "set_preference", "configure_dock", "install_runtime"]


def test_environments_only_dir_is_module_with_nested_name(tree):
    tree.mod("a/module.json")
    tree.write("tools/lang/env.yaml", env_cfg([py_env()]))
    p = ok_plan(tree)
    assert names(p) == ["a", "tools/lang"]
    assert actions_of(p, "a") == []


def test_environments_only_module_kept_with_os_filter(tree):
    tree.write("e/env.json", env_cfg([py_env()]))
    for osn in ("macos", "linux"):
        assert names(ok_plan(tree, "--os", osn)) == ["e"]


def test_environments_module_excluded_by_module_os(tree):
    tree.mod("e/module.json", os={"name": "linux"})
    tree.write("e/env.json", env_cfg([py_env()]))
    assert ok_plan(tree, "--os", "macos") == {"modules": []}


def test_module_filter_selects_environments_module(tree):
    tree.write("e/env.json", env_cfg([py_env()]))
    tree.mod("other/module.json")
    assert names(ok_plan(tree, "--module", "e")) == ["e"]


# ---------------------------------------------------------------------------
# Environments validation
# ---------------------------------------------------------------------------

def test_environments_schema_recognized(tree):
    tree.write("e/env.json", env_cfg([py_env()]))
    r, out = validate(tree)
    assert r.code == 0
    assert file_entry(out, "e/env.json")["valid"] is True


@pytest.mark.parametrize("envs", [None, [], "python", {"language": "python"}])
def test_environments_field_invalid(tree, envs):
    data = env_cfg(envs)
    if envs is None:
        del data["environments"]
    tree.write("e/env.json", data)
    r, out = validate(tree)
    assert r.code == 1
    entry = file_entry(out, "e/env.json")
    assert entry["valid"] is False
    assert "environments" in errors_text(entry)


@pytest.mark.parametrize("field", ["language", "versions", "manager"])
def test_environment_required_fields(tree, field):
    env = py_env()
    del env[field]
    tree.write("e/env.json", env_cfg([env]))
    r, out = validate(tree)
    assert r.code == 1
    entry = file_entry(out, "e/env.json")
    assert entry["valid"] is False
    assert field in errors_text(entry)


@pytest.mark.parametrize("env", [
    {"language": "", "versions": ["1"], "manager": {"name": "m"}},
    {"language": 3, "versions": ["1"], "manager": {"name": "m"}},
    {"language": "x", "versions": [], "manager": {"name": "m"}},
    {"language": "x", "versions": "1", "manager": {"name": "m"}},
    {"language": "x", "versions": [""], "manager": {"name": "m"}},
    {"language": "x", "versions": [1], "manager": {"name": "m"}},
    {"language": "x", "versions": ["1"], "manager": "pyenv"},
    {"language": "x", "versions": ["1"], "manager": {}},
    {"language": "x", "versions": ["1"], "manager": {"name": ""}},
    {"language": "x", "versions": ["1"], "manager": {"name": "m", "plugins": [{}]}},
    {"language": "x", "versions": ["1"], "manager": {"name": "m", "plugins": [{"name": ""}]}},
    {"language": "x", "versions": ["1"], "manager": {"name": "m", "plugins": [
        {"name": "p", "virtual_environments": [{"version": "1"}]}]}},
    {"language": "x", "versions": ["1"], "manager": {"name": "m", "plugins": [
        {"name": "p", "virtual_environments": [{"version": "1", "name": ""}]}]}},
    {"language": "x", "versions": ["1"], "manager": {"name": "m", "plugins": [
        {"name": "p", "virtual_environments": [{"name": "v"}]}]}},
])
def test_environment_invalid_values(tree, env):
    tree.write("e/env.json", env_cfg([env]))
    r, out = validate(tree)
    assert r.code == 1
    assert file_entry(out, "e/env.json")["valid"] is False


def test_virtual_env_version_not_in_versions_message(tree):
    tree.write("e/env.json", env_cfg([
        {"language": "ruby", "versions": ["3"], "manager": {"name": "rbenv"}},
        py_env(["3.11.2", "3.10.8"], [
            {"name": "other"},
            {"name": "pyenv-virtualenv", "virtual_environments": [
                {"version": "3.11.2", "name": "ok"},
                {"version": "3.9.18", "name": "bad"}]}]),
    ]))
    r, out = validate(tree)
    assert r.code == 1
    entry = file_entry(out, "e/env.json")
    assert entry["valid"] is False
    assert ("environments[1].manager.plugins[1].virtual_environments[1].version: "
            "'3.9.18' is not in the environment's versions list") in errors_text(entry)


def test_virtual_env_version_from_other_environment_invalid(tree):
    tree.write("e/env.json", env_cfg([
        {"language": "java", "versions": ["17"], "manager": {"name": "jenv"}},
        py_env(["3.11.2"], [{"name": "p", "virtual_environments": [
            {"version": "17", "name": "v"}]}]),
    ]))
    r, out = validate(tree)
    assert r.code == 1
    assert "is not in the environment's versions list" in errors_text(file_entry(out, "e/env.json"))


def test_invalid_environments_fail_plan(tree):
    tree.write("e/env.json", env_cfg([]))
    r = plan(tree)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"
    assert r.stdout.strip() == ""


# ---------------------------------------------------------------------------
# depends_on validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("deps", ["core", [""], [1], {"a": 1}, [["a"]]])
def test_depends_on_invalid(tree, deps):
    tree.mod("core/module.json")
    tree.mod("a/module.json", depends_on=deps)
    r, out = validate(tree)
    assert r.code == 1
    entry = file_entry(out, "a/module.json")
    assert entry["valid"] is False
    assert "depends_on" in errors_text(entry)


@pytest.mark.parametrize("schema_data", [
    {"schema": "module"},
    {"schema": "preferences", "preferences": []},
    {"schema": "dock", "os": "macos", "items": ["Safari"]},
    {"schema": "environments", "environments": [
        {"language": "x", "versions": ["1"], "manager": {"name": "m"}}]},
])
def test_depends_on_valid_in_every_schema(tree, schema_data):
    tree.mod("core/module.json")
    data = {"version": "1", "depends_on": ["core"]}
    data.update(schema_data)
    tree.write("a/cfg.json", data)
    r, out = validate(tree)
    assert r.code == 0, out
    assert file_entry(out, "a/cfg.json")["valid"] is True


def test_depends_on_empty_list_ok(tree):
    tree.mod("a/module.json", depends_on=[])
    assert names(ok_plan(tree)) == ["a"]


def test_invalid_depends_on_fails_plan(tree):
    tree.mod("a/module.json", depends_on="core")
    tree.mod("core/module.json")
    r = plan(tree)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


# ---------------------------------------------------------------------------
# Module ordering
# ---------------------------------------------------------------------------

def test_spec_ordering_example(tree):
    tree.mod("a/module.json", depends_on=["c"])
    tree.mod("b/module.json")
    tree.mod("c/module.json")
    tree.mod("d/module.json", depends_on=["b"])
    assert names(ok_plan(tree)) == ["b", "c", "a", "d"]


def test_no_deps_alphabetical(tree):
    for n in ["zeta", "alpha", "mid"]:
        tree.mod(f"{n}/module.json")
    assert names(ok_plan(tree)) == ["alpha", "mid", "zeta"]


def test_dependency_moves_module_earlier(tree):
    tree.mod("a/module.json", depends_on=["z"])
    tree.mod("z/module.json")
    tree.mod("m/module.json")
    assert names(ok_plan(tree)) == ["m", "z", "a"]


def test_chain_and_diamond(tree):
    tree.mod("app/module.json", depends_on=["web", "db"])
    tree.mod("web/module.json", depends_on=["net"])
    tree.mod("db/module.json", depends_on=["net"])
    tree.mod("net/module.json", depends_on=["zcore"])
    tree.mod("zcore/module.json")
    tree.mod("aaa/module.json")
    assert names(ok_plan(tree)) == ["aaa", "zcore", "net", "db", "web", "app"]


def test_nested_module_dependency(tree):
    tree.mod("a/module.json", depends_on=["tools/base"])
    tree.mod("tools/base/module.json")
    assert names(ok_plan(tree)) == ["tools/base", "a"]


def test_depends_on_in_non_module_schemas(tree):
    tree.write("a/prefs.json", {"version": "1", "schema": "preferences",
                                "depends_on": ["y"], "preferences": []})
    tree.write("b/env.json", env_cfg([py_env()], depends_on=["z"]))
    tree.mod("y/module.json")
    tree.mod("z/module.json")
    assert names(ok_plan(tree)) == ["y", "a", "z", "b"]


def test_depends_on_in_dock_schema(tree):
    tree.write("a/dock.json", {"version": "1", "schema": "dock", "os": "macos",
                               "items": ["Safari"], "depends_on": ["b"]})
    tree.mod("b/module.json")
    assert names(ok_plan(tree, "--os", "macos")) == ["b", "a"]


def test_depends_on_union_across_configs(tree):
    tree.mod("dev/module.json", depends_on=["core"])
    tree.write("dev/env.json", env_cfg([py_env()], depends_on=["core", "tools"]))
    tree.mod("core/module.json")
    tree.mod("tools/module.json")
    tree.mod("aaa/module.json")
    p = ok_plan(tree)
    assert names(p) == ["aaa", "core", "tools", "dev"]


def test_duplicate_deps_in_one_list(tree):
    tree.mod("a/module.json", depends_on=["b", "b", "b"])
    tree.mod("b/module.json")
    p = ok_plan(tree)
    assert names(p) == ["b", "a"]
    assert len(p["modules"]) == 2


def test_ordering_deterministic(tree):
    tree.mod("a/module.json", depends_on=["c", "b"])
    tree.mod("b/module.json", depends_on=["d"])
    tree.mod("c/module.json", depends_on=["d"])
    tree.mod("d/module.json")
    r1, r2 = plan(tree), plan(tree)
    assert r1.code == 0
    assert r1.stdout == r2.stdout
    assert names(r1.out_json()) == ["d", "b", "c", "a"]


# ---------------------------------------------------------------------------
# Missing dependency
# ---------------------------------------------------------------------------

def test_missing_dependency(tree):
    tree.mod("webserver/module.json", depends_on=["networking"])
    r = plan(tree)
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "webserver",
                            "missing": "networking"}
    assert r.stdout.strip() == ""


def test_missing_dependency_from_environments_config(tree):
    tree.write("dev/env.json", env_cfg([py_env()], depends_on=["ghost"]))
    r = plan(tree)
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev", "missing": "ghost"}


def test_dependency_on_root_config_dir_is_missing(tree):
    tree.write("root.json", {"version": "1", "schema": "module"})
    tree.mod("a/module.json", depends_on=["root"])
    r = plan(tree)
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "a", "missing": "root"}


def test_missing_dependency_after_os_filter(tree):
    tree.mod("core/module.json", os={"name": "linux"})
    tree.mod("dev/module.json", depends_on=["core"])
    r = plan(tree, "--os", "macos")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev", "missing": "core"}
    assert names(ok_plan(tree, "--os", "linux")) == ["core", "dev"]


def test_missing_dependency_after_module_filter(tree):
    tree.mod("core/module.json")
    tree.mod("dev/module.json", depends_on=["core"])
    r = plan(tree, "--module", "dev")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev", "missing": "core"}
    assert names(ok_plan(tree, "--module", "dev", "core")) == ["core", "dev"]


def test_excluded_module_deps_not_evaluated(tree):
    tree.mod("dev/module.json", os={"name": "linux"}, depends_on=["ghost"])
    tree.mod("core/module.json")
    assert names(ok_plan(tree, "--os", "macos")) == ["core"]
    assert names(ok_plan(tree, "--module", "core")) == ["core"]


def test_excluded_cycle_not_evaluated(tree):
    tree.mod("a/module.json", depends_on=["b"])
    tree.mod("b/module.json", depends_on=["a"])
    tree.mod("c/module.json")
    assert names(ok_plan(tree, "--module", "c")) == ["c"]


def test_missing_dependency_via_dock_excluded_on_linux(tree):
    tree.write("ui/dock.json", {"version": "1", "schema": "dock", "os": "macos",
                                "items": ["Safari"]})
    tree.mod("dev/module.json", depends_on=["ui"])
    r = plan(tree, "--os", "linux")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev", "missing": "ui"}


# ---------------------------------------------------------------------------
# Circular dependency
# ---------------------------------------------------------------------------

def _assert_valid_cycle(cycle, deps):
    assert isinstance(cycle, list) and len(cycle) >= 2
    assert cycle[0] == cycle[-1]
    for x, y in zip(cycle, cycle[1:]):
        assert y in deps.get(x, ()), (cycle, x, y)


def test_three_cycle(tree):
    deps = {"a": ["b"], "b": ["c"], "c": ["a"]}
    for n, d in deps.items():
        tree.mod(f"{n}/module.json", depends_on=d)
    r = plan(tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "circular_dependency"
    assert set(err) == {"error", "cycle"}
    _assert_valid_cycle(err["cycle"], deps)
    assert sorted(err["cycle"][:-1]) == ["a", "b", "c"]
    assert r.stdout.strip() == ""


def test_two_cycle_with_unrelated_modules(tree):
    deps = {"x": ["y"], "y": ["x"], "a": [], "z": ["a"], "w": ["x"]}
    for n, d in deps.items():
        tree.mod(f"{n}/module.json", depends_on=d)
    r = plan(tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "circular_dependency"
    _assert_valid_cycle(err["cycle"], deps)
    assert set(err["cycle"]) == {"x", "y"}


def test_self_cycle(tree):
    tree.mod("a/module.json", depends_on=["a"])
    r = plan(tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "circular_dependency"
    _assert_valid_cycle(err["cycle"], {"a": ["a"]})


def test_cycle_via_union_of_configs(tree):
    tree.mod("a/module.json")
    tree.write("a/env.json", env_cfg([py_env()], depends_on=["b"]))
    tree.mod("b/module.json", depends_on=["a"])
    r = plan(tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "circular_dependency"
    _assert_valid_cycle(err["cycle"], {"a": ["b"], "b": ["a"]})


# ---------------------------------------------------------------------------
# Error precedence
# ---------------------------------------------------------------------------

def test_file_not_found_before_missing_dependency(tree):
    tree.mod("a/module.json", depends_on=["ghost"],
             actions=[{"type": "copy", "source": "nope", "destination": "~/n"}])
    r = plan(tree)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_file_not_found_before_cycle(tree):
    tree.mod("a/module.json", depends_on=["b"])
    tree.mod("b/module.json", depends_on=["a"],
             actions=[{"type": "link", "source": "nope", "destination": "~/n"}])
    r = plan(tree)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_validation_failed_before_dependency_errors(tree):
    tree.mod("a/module.json", depends_on=["ghost"])
    tree.write("b/env.json", env_cfg([]))
    r = plan(tree)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


def test_missing_dependency_before_conflict(tree):
    tree.write("a/f", "x")
    tree.write("b/f", "x")
    tree.mod("a/module.json", depends_on=["ghost"],
             actions=[{"type": "copy", "source": "f", "destination": "~/same"}])
    tree.mod("b/module.json", actions=[{"type": "copy", "source": "f", "destination": "~/same"}])
    r = plan(tree)
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "a", "missing": "ghost"}


def test_cycle_before_conflict(tree):
    tree.write("a/f", "x")
    tree.write("b/f", "x")
    tree.mod("a/module.json", depends_on=["b"],
             actions=[{"type": "copy", "source": "f", "destination": "~/same"}])
    tree.mod("b/module.json", depends_on=["a"],
             actions=[{"type": "copy", "source": "f", "destination": "~/same"}])
    r = plan(tree)
    assert r.code == 1
    assert r.err_json()["error"] == "circular_dependency"


def test_conflict_still_reported_with_valid_deps(tree):
    tree.write("a/f", "x")
    tree.write("b/f", "x")
    tree.mod("a/module.json", depends_on=["b"],
             actions=[{"type": "copy", "source": "f", "destination": "~/same"}])
    tree.mod("b/module.json", actions=[{"type": "copy", "source": "f", "destination": "~/same"}])
    r = plan(tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert [s["module"] for s in err["conflicts"][0]["sources"]] == ["a", "b"]
