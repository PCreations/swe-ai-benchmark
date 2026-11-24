"""Acceptance tests: environments schema and module dependencies."""

import json

import pytest

from conftest import write

MOD = 'version: "1"\nschema: "module"\n'
ENVS = 'version: "1"\nschema: "environments"\n'

SPEC_ENVS = ENVS + """environments:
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


def plan_ok(r):
    assert r.code == 0, r.stderr
    return r.out_json()


def names(plan):
    return [m["name"] for m in plan["modules"]]


def errors_of(payload, path):
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    entry = matches[0]
    assert entry["valid"] is False, payload
    assert entry["errors"], payload
    return entry["errors"]


def env_errors_of(payload, path):
    errs = errors_of(payload, path)
    assert not any("unrecognized schema" in e for e in errs), errs
    return errs


def rt(lang, ver, mgr):
    return {"type": "install_runtime", "language": lang, "version": ver, "manager": mgr}


def plug(mgr, name):
    return {"type": "install_plugin", "manager": mgr, "plugin": name}


def venv(lang, mgr, plugin, ver, name):
    return {"type": "create_virtual_env", "language": lang, "manager": mgr,
            "plugin": plugin, "version": ver, "name": name}


def deps(*mods):
    if not mods:
        return ""
    return "depends_on:\n" + "".join(f"  - {m}\n" for m in mods)


# --------------------------------------------------------------------------
# environments schema: validation
# --------------------------------------------------------------------------

def test_validate_spec_environments(rig, tree):
    write(tree, "dev/environments.yaml", SPEC_ENVS)
    r = rig("validate", tree)
    assert r.code == 0, r.stdout
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "dev/environments.yaml", "valid": True}],
    }


def test_validate_environments_json(rig, tree):
    write(tree, "dev/envs.json", json.dumps({
        "version": "1", "schema": "environments",
        "environments": [{"language": "ruby", "versions": ["3.2.0"],
                          "manager": {"name": "rbenv"}}],
    }))
    r = rig("validate", tree)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


@pytest.mark.parametrize("body", [
    "",
    "environments: []\n",
    "environments: python\n",
    "environments:\n  - versions: ['1']\n    manager: {name: m}\n",
    "environments:\n  - language: ''\n    versions: ['1']\n    manager: {name: m}\n",
    "environments:\n  - language: 5\n    versions: ['1']\n    manager: {name: m}\n",
    "environments:\n  - language: py\n    manager: {name: m}\n",
    "environments:\n  - language: py\n    versions: []\n    manager: {name: m}\n",
    "environments:\n  - language: py\n    versions: '3.11'\n    manager: {name: m}\n",
    "environments:\n  - language: py\n    versions: ['']\n    manager: {name: m}\n",
    "environments:\n  - language: py\n    versions: ['1']\n",
    "environments:\n  - language: py\n    versions: ['1']\n    manager: pyenv\n",
    "environments:\n  - language: py\n    versions: ['1']\n    manager: {}\n",
    "environments:\n  - language: py\n    versions: ['1']\n    manager: {name: ''}\n",
    "environments:\n  - language: py\n    versions: ['1']\n"
    "    manager:\n      name: m\n      plugins:\n        - virtual_environments: []\n",
    "environments:\n  - language: py\n    versions: ['1']\n"
    "    manager:\n      name: m\n      plugins:\n        - name: ''\n",
    "environments:\n  - language: py\n    versions: ['1']\n"
    "    manager:\n      name: m\n      plugins:\n        - name: p\n"
    "          virtual_environments:\n            - version: '1'\n",
    "environments:\n  - language: py\n    versions: ['1']\n"
    "    manager:\n      name: m\n      plugins:\n        - name: p\n"
    "          virtual_environments:\n            - name: v\n",
    "environments:\n  - language: py\n    versions: ['1']\n"
    "    manager:\n      name: m\n      plugins:\n        - name: p\n"
    "          virtual_environments:\n            - version: '1'\n              name: ''\n",
], ids=[
    "missing_environments", "empty_list", "not_list", "missing_language",
    "empty_language", "nonstring_language", "missing_versions", "empty_versions",
    "versions_not_list", "empty_version_string", "missing_manager",
    "manager_not_object", "manager_missing_name", "manager_empty_name",
    "plugin_missing_name", "plugin_empty_name", "venv_missing_name",
    "venv_missing_version", "venv_empty_name",
])
def test_validate_environments_invalid(rig, tree, body):
    write(tree, "dev/environments.yaml", ENVS + body)
    r = rig("validate", tree)
    assert r.code == 1
    payload = r.out_json()
    assert payload["valid"] is False
    env_errors_of(payload, "dev/environments.yaml")


def test_validate_venv_version_not_in_versions(rig, tree):
    write(tree, "dev/environments.yaml", ENVS + """environments:
  - language: java
    versions: ["17"]
    manager:
      name: jenv
  - language: python
    versions:
      - "3.11.2"
      - "3.10.8"
    manager:
      name: pyenv
      plugins:
        - name: other
        - name: pyenv-virtualenv
          virtual_environments:
            - version: "3.11.2"
              name: ok
            - version: "3.9.18"
              name: bad
""")
    r = rig("validate", tree)
    assert r.code == 1
    errs = errors_of(r.out_json(), "dev/environments.yaml")
    assert ("environments[1].manager.plugins[1].virtual_environments[1].version: "
            "'3.9.18' is not in the environment's versions list") in errs


def test_plan_fails_on_invalid_environments(rig, tree):
    write(tree, "dev/environments.yaml", ENVS + "environments: []\n")
    r = rig("plan", tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
    env_errors_of(err["details"], "dev/environments.yaml")


# --------------------------------------------------------------------------
# depends_on validation
# --------------------------------------------------------------------------

@pytest.mark.parametrize("schema_body", [
    MOD,
    ENVS + "environments:\n  - language: py\n    versions: ['1']\n    manager: {name: m}\n",
    'version: "1"\nschema: "preferences"\npreferences: []\n',
], ids=["module", "environments", "preferences"])
def test_depends_on_valid_in_any_schema(rig, tree, schema_body):
    write(tree, "core/module.yaml", MOD)
    write(tree, "dev/x.yaml", schema_body + "depends_on:\n  - core\n")
    r = rig("validate", tree)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


@pytest.mark.parametrize("value", [
    "core", "[1]", "['']", "{a: b}", "[[core]]",
], ids=["string", "int_item", "empty_item", "object", "nested_list"])
def test_depends_on_invalid(rig, tree, value):
    write(tree, "dev/module.yaml", MOD + f"depends_on: {value}\n")
    r = rig("validate", tree)
    assert r.code == 1
    errors_of(r.out_json(), "dev/module.yaml")


def test_depends_on_invalid_in_environments_file(rig, tree):
    write(tree, "dev/environments.yaml", ENVS
          + "environments:\n  - language: py\n    versions: ['1']\n    manager: {name: m}\n"
          + "depends_on: core\n")
    r = rig("validate", tree)
    assert r.code == 1
    env_errors_of(r.out_json(), "dev/environments.yaml")


# --------------------------------------------------------------------------
# environments: plan actions
# --------------------------------------------------------------------------

def test_spec_environment_action_order(rig, tree):
    write(tree, "dev/environments.yaml", SPEC_ENVS)
    plan = plan_ok(rig("plan", tree))
    assert plan == {"modules": [{"name": "dev", "actions": [
        rt("python", "3.11.2", "pyenv"),
        rt("python", "3.10.8", "pyenv"),
        plug("pyenv", "pyenv-virtualenv"),
        venv("python", "pyenv", "pyenv-virtualenv", "3.11.2", "default-3.11"),
        venv("python", "pyenv", "pyenv-virtualenv", "3.10.8", "legacy"),
        rt("java", "17", "jenv"),
        rt("java", "11", "jenv"),
    ]}]}


def test_environments_only_dir_is_module_nested_name(rig, tree):
    write(tree, "tools/lang/envs.yml", ENVS + """environments:
  - language: ruby
    versions: ["3.2.0"]
    manager:
      name: rbenv
""")
    plan = plan_ok(rig("plan", tree, "--os", "linux"))
    assert plan == {"modules": [{"name": "tools/lang", "actions": [
        rt("ruby", "3.2.0", "rbenv"),
    ]}]}


def test_multiple_plugins_grouping(rig, tree):
    write(tree, "dev/environments.yaml", ENVS + """environments:
  - language: python
    versions: ["3.12.0", "3.11.2"]
    manager:
      name: pyenv
      plugins:
        - name: zeta
          virtual_environments:
            - {version: "3.11.2", name: z2}
            - {version: "3.12.0", name: z1}
        - name: alpha
        - name: mid
          virtual_environments:
            - {version: "3.12.0", name: m1}
""")
    plan = plan_ok(rig("plan", tree))
    assert plan["modules"][0]["actions"] == [
        rt("python", "3.12.0", "pyenv"),
        rt("python", "3.11.2", "pyenv"),
        plug("pyenv", "zeta"),
        plug("pyenv", "alpha"),
        plug("pyenv", "mid"),
        venv("python", "pyenv", "zeta", "3.11.2", "z2"),
        venv("python", "pyenv", "zeta", "3.12.0", "z1"),
        venv("python", "pyenv", "mid", "3.12.0", "m1"),
    ]


def test_environment_actions_after_all_other_actions(rig, tree, home):
    write(tree, "dev/rc", "x")
    write(tree, "dev/module.yaml", MOD + """os:
  name: macos
  package_manager: brew
  packages: [zz, aa]
  applications: [Zed, Alfred]
actions:
  - type: link
    source: rc
    destination: ~/.rc
""")
    write(tree, "dev/environments.yaml", ENVS + """environments:
  - language: node
    versions: ["20"]
    manager:
      name: nodenv
""")
    write(tree, "dev/preferences.yaml", 'version: "1"\nschema: "preferences"\n' + """preferences:
  - name: p
    domain: d
    key: k
    value: 1
    value_type: int
    apply_command: c
""")
    write(tree, "dev/dock.yaml", 'version: "1"\nschema: "dock"\nos: macos\nitems: [Safari]\n')
    plan = plan_ok(rig("plan", tree, "--os", "macos"))
    types = [a["type"] for a in plan["modules"][0]["actions"]]
    assert types == ["install_package", "install_package", "install_application",
                     "install_application", "link", "set_preference",
                     "configure_dock", "install_runtime"]
    assert plan["modules"][0]["actions"][-1] == rt("node", "20", "nodenv")


def test_spec_full_example(rig, tree, home):
    write(tree, "core/module.yaml", MOD + """os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
""")
    write(tree, "dev/editorconfig", "root = true\n")
    write(tree, "dev/module.yaml", MOD + """depends_on:
  - core

actions:
  - type: link
    source: editorconfig
    destination: ~/.editorconfig
""")
    write(tree, "dev/environments.yaml", ENVS + """environments:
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
""")
    v = rig("validate", tree)
    assert v.code == 0, v.stdout
    plan = plan_ok(rig("plan", tree, "--os", "macos"))
    assert plan == {"modules": [
        {"name": "core", "actions": [
            {"type": "install_package", "manager": "brew", "package": "coreutils"}]},
        {"name": "dev", "actions": [
            {"type": "link", "source": f"{tree}/dev/editorconfig",
             "destination": f"{home}/.editorconfig", "elevated": False},
            rt("python", "3.11.2", "pyenv"),
            plug("pyenv", "pyenv-virtualenv"),
            venv("python", "pyenv", "pyenv-virtualenv", "3.11.2", "default"),
        ]},
    ]}


def test_environments_module_dropped_with_os_mismatch(rig, tree):
    write(tree, "dev/module.yaml", MOD + "os:\n  name: macos\n")
    write(tree, "dev/environments.yaml", ENVS
          + "environments:\n  - language: py\n    versions: ['1']\n    manager: {name: m}\n")
    write(tree, "other/environments.yaml", ENVS
          + "environments:\n  - language: go\n    versions: ['1.22']\n    manager: {name: goenv}\n")
    plan = plan_ok(rig("plan", tree, "--os", "linux"))
    assert names(plan) == ["other"]


# --------------------------------------------------------------------------
# module ordering
# --------------------------------------------------------------------------

def test_spec_ordering_example(rig, tree):
    write(tree, "a/module.yaml", MOD + deps("c"))
    write(tree, "b/module.yaml", MOD)
    write(tree, "c/module.yaml", MOD)
    write(tree, "d/module.yaml", MOD + deps("b"))
    plan = plan_ok(rig("plan", tree))
    assert names(plan) == ["b", "c", "a", "d"]


def test_ordering_chain_reverses_alphabet(rig, tree):
    write(tree, "a/module.yaml", MOD + deps("b"))
    write(tree, "b/module.yaml", MOD + deps("c"))
    write(tree, "c/module.yaml", MOD)
    plan = plan_ok(rig("plan", tree))
    assert names(plan) == ["c", "b", "a"]


def test_ordering_diamond_and_ties(rig, tree):
    write(tree, "app/module.yaml", MOD + deps("net", "base"))
    write(tree, "net/module.yaml", MOD + deps("base"))
    write(tree, "base/module.yaml", MOD + deps("zlib"))
    write(tree, "zlib/module.yaml", MOD)
    write(tree, "alpha/module.yaml", MOD)
    plan = plan_ok(rig("plan", tree))
    assert names(plan) == ["alpha", "zlib", "base", "net", "app"]


def test_ordering_nested_module_names(rig, tree):
    write(tree, "apps/editor/module.yaml", MOD + deps("zsh"))
    write(tree, "zsh/module.yaml", MOD)
    write(tree, "git/module.yaml", MOD)
    plan = plan_ok(rig("plan", tree))
    assert names(plan) == ["git", "zsh", "apps/editor"]


def test_depends_on_merged_across_files(rig, tree):
    write(tree, "core/module.yaml", MOD)
    write(tree, "tools/module.yaml", MOD)
    write(tree, "aaa/module.yaml", MOD + deps("core"))
    write(tree, "aaa/environments.yaml", ENVS
          + "environments:\n  - language: py\n    versions: ['1']\n    manager: {name: m}\n"
          + deps("core", "tools", "tools"))
    plan = plan_ok(rig("plan", tree))
    assert names(plan) == ["core", "tools", "aaa"]


def test_depends_on_in_preferences_only_module(rig, tree):
    write(tree, "base/module.yaml", MOD)
    write(tree, "a/preferences.yaml", 'version: "1"\nschema: "preferences"\n'
          + "preferences: []\n" + deps("base"))
    write(tree, "a/module.yaml", MOD)
    plan = plan_ok(rig("plan", tree))
    assert names(plan) == ["base", "a"]


def test_duplicate_dependency_entries_ok(rig, tree):
    write(tree, "a/module.yaml", MOD + deps("b", "b"))
    write(tree, "b/module.yaml", MOD)
    plan = plan_ok(rig("plan", tree))
    assert names(plan) == ["b", "a"]


# --------------------------------------------------------------------------
# missing dependency
# --------------------------------------------------------------------------

def test_missing_dependency_nonexistent(rig, tree):
    write(tree, "webserver/module.yaml", MOD + deps("networking"))
    r = rig("plan", tree)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "missing_dependency"
    assert err["module"] == "webserver"
    assert err["missing"] == "networking"


def test_missing_dependency_validate_still_ok(rig, tree):
    write(tree, "webserver/module.yaml", MOD + deps("networking"))
    r = rig("validate", tree)
    assert r.code == 0
    assert r.out_json()["valid"] is True


def test_missing_dependency_after_module_filter(rig, tree):
    write(tree, "core/module.yaml", MOD)
    write(tree, "dev/module.yaml", MOD + deps("core"))
    r = rig("plan", tree, "--module", "dev")
    assert r.code == 1
    err = r.err_json()
    assert (err["error"], err["module"], err["missing"]) == \
        ("missing_dependency", "dev", "core")


def test_missing_dependency_after_os_filter(rig, tree):
    write(tree, "core/module.yaml", MOD + "os:\n  name: linux\n")
    write(tree, "dev/module.yaml", MOD + deps("core"))
    r = rig("plan", tree, "--os", "macos")
    assert r.code == 1
    err = r.err_json()
    assert (err["error"], err["module"], err["missing"]) == \
        ("missing_dependency", "dev", "core")


def test_module_filter_including_dependency_ok(rig, tree):
    write(tree, "core/module.yaml", MOD)
    write(tree, "dev/module.yaml", MOD + deps("core"))
    write(tree, "zzz/module.yaml", MOD)
    plan = plan_ok(rig("plan", tree, "--module", "dev", "core"))
    assert names(plan) == ["core", "dev"]


def test_excluded_module_dependencies_not_evaluated(rig, tree):
    write(tree, "broken/module.yaml", MOD + deps("nope"))
    write(tree, "linuxonly/module.yaml", MOD + "os:\n  name: linux\n" + deps("nope"))
    write(tree, "ok/module.yaml", MOD)
    plan = plan_ok(rig("plan", tree, "--module", "ok", "linuxonly", "--os", "macos"))
    assert names(plan) == ["ok"]


def test_excluded_cycle_not_evaluated(rig, tree):
    write(tree, "a/module.yaml", MOD + deps("b"))
    write(tree, "b/module.yaml", MOD + deps("a"))
    write(tree, "c/module.yaml", MOD)
    plan = plan_ok(rig("plan", tree, "--module", "c"))
    assert names(plan) == ["c"]


# --------------------------------------------------------------------------
# circular dependency
# --------------------------------------------------------------------------

def _dep_map(tree, spec):
    for mod, ds in spec.items():
        write(tree, f"{mod}/module.yaml", MOD + deps(*ds))
    return spec


def _assert_cycle(r, spec):
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "circular_dependency"
    cycle = err["cycle"]
    assert isinstance(cycle, list) and len(cycle) >= 2
    assert cycle[0] == cycle[-1]
    for x, y in zip(cycle, cycle[1:]):
        assert y in spec[x], (cycle, spec)
    return cycle


def test_cycle_three(rig, tree):
    spec = _dep_map(tree, {"a": ["b"], "b": ["c"], "c": ["a"]})
    cycle = _assert_cycle(rig("plan", tree), spec)
    assert sorted(set(cycle)) == ["a", "b", "c"]


def test_cycle_two_with_extra_modules(rig, tree):
    spec = _dep_map(tree, {"base": [], "x": ["base", "y"], "y": ["x"], "z": ["base"]})
    cycle = _assert_cycle(rig("plan", tree), spec)
    assert sorted(set(cycle)) == ["x", "y"]


def test_self_dependency_cycle(rig, tree):
    spec = _dep_map(tree, {"a": ["a"], "b": []})
    cycle = _assert_cycle(rig("plan", tree), spec)
    assert cycle == ["a", "a"]


def test_cycle_downstream_of_acyclic(rig, tree):
    spec = _dep_map(tree, {"app": ["lib"], "lib": ["m"], "m": ["n"], "n": ["lib"]})
    cycle = _assert_cycle(rig("plan", tree), spec)
    assert sorted(set(cycle)) == ["lib", "m", "n"]


# --------------------------------------------------------------------------
# error precedence
# --------------------------------------------------------------------------

def test_file_not_found_before_missing_dependency(rig, tree):
    write(tree, "a/module.yaml", MOD + deps("ghost")
          + "actions:\n  - type: link\n    source: nofile\n    destination: ~/x\n")
    r = rig("plan", tree)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_file_not_found_before_cycle(rig, tree):
    write(tree, "a/module.yaml", MOD + deps("b"))
    write(tree, "b/module.yaml", MOD + deps("a")
          + "actions:\n  - type: copy\n    source: nofile\n    destination: ~/x\n")
    r = rig("plan", tree)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_missing_dependency_before_conflict(rig, tree):
    write(tree, "a/f", "1")
    write(tree, "b/f", "2")
    link = "actions:\n  - type: link\n    source: f\n    destination: ~/.f\n"
    write(tree, "a/module.yaml", MOD + link)
    write(tree, "b/module.yaml", MOD + deps("ghost") + link)
    r = rig("plan", tree)
    assert r.code == 1
    assert r.err_json()["error"] == "missing_dependency"


def test_cycle_before_conflict(rig, tree):
    write(tree, "a/f", "1")
    write(tree, "b/f", "2")
    link = "actions:\n  - type: link\n    source: f\n    destination: ~/.f\n"
    write(tree, "a/module.yaml", MOD + deps("b") + link)
    write(tree, "b/module.yaml", MOD + deps("a") + link)
    r = rig("plan", tree)
    assert r.code == 1
    assert r.err_json()["error"] == "circular_dependency"


def test_conflict_still_reported_with_valid_deps(rig, tree):
    write(tree, "a/f", "1")
    write(tree, "b/f", "2")
    link = "actions:\n  - type: link\n    source: f\n    destination: ~/.f\n"
    write(tree, "a/module.yaml", MOD + deps("b") + link)
    write(tree, "b/module.yaml", MOD + link)
    r = rig("plan", tree)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"
