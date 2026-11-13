import json

import pytest

from conftest import write


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def jdump(doc):
    return json.dumps(doc)


def module_doc(os_name=None, pm=None, packages=None, actions=None,
               depends_on=None):
    doc = {"version": "1", "schema": "module"}
    if depends_on is not None:
        doc["depends_on"] = depends_on
    if os_name is not None:
        osobj = {"name": os_name}
        if pm is not None:
            osobj["package_manager"] = pm
        if packages is not None:
            osobj["packages"] = packages
        doc["os"] = osobj
    if actions is not None:
        doc["actions"] = actions
    return doc


def mod(cfg, name, **kw):
    write(cfg, f"{name}/module.yaml", jdump(module_doc(**kw)))


def env_doc(environments, depends_on=None):
    doc = {"version": "1", "schema": "environments",
           "environments": environments}
    if depends_on is not None:
        doc["depends_on"] = depends_on
    return doc


def write_env(cfg, rel, environments, depends_on=None):
    write(cfg, rel, jdump(env_doc(environments, depends_on)))


def py_env(versions=("3.11.2",), plugins=None):
    manager = {"name": "pyenv"}
    if plugins is not None:
        manager["plugins"] = plugins
    return {"language": "python", "versions": list(versions),
            "manager": manager}


def names(plan):
    return [m["name"] for m in plan["modules"]]


def mod_actions(plan, name):
    for m in plan["modules"]:
        if m["name"] == name:
            return m["actions"]
    raise AssertionError(f"module {name} not in {plan}")


def file_entry(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f
    raise AssertionError(f"{path} not in {payload}")


def assert_invalid(rig, cfg, path):
    r = rig("validate", cfg)
    assert r.code == 1, r.stdout
    p = r.out_json()
    assert p["valid"] is False
    entry = file_entry(p, path)
    assert entry["valid"] is False, entry
    assert isinstance(entry["errors"], list) and entry["errors"]
    pl = rig("plan", cfg)
    assert pl.code == 1
    assert pl.err_json()["error"] == "validation_failed"
    return entry["errors"]


def assert_valid(rig, cfg):
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout
    p = r.out_json()
    assert p["valid"] is True, p
    return p


def plan_ok(rig, *args):
    r = rig("plan", *args)
    assert r.code == 0, r.stderr
    return r.out_json()


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

SPEC_CORE = """\
version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
"""

SPEC_DEV = """\
version: "1"
schema: "module"
depends_on:
  - core

actions:
  - type: link
    source: editorconfig
    destination: ~/.editorconfig
"""

SPEC_DEV_ENV = """\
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

MULTI_ENV = """\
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


def test_spec_example(rig, cfg, home):
    write(cfg, "core/module.yaml", SPEC_CORE)
    write(cfg, "dev/module.yaml", SPEC_DEV)
    write(cfg, "dev/environments.yaml", SPEC_DEV_ENV)
    write(cfg, "dev/editorconfig", "root = true\n")
    plan = plan_ok(rig, cfg, "--os", "macos")
    assert plan == {"modules": [
        {"name": "core", "actions": [
            {"type": "install_package", "manager": "brew",
             "package": "coreutils"},
        ]},
        {"name": "dev", "actions": [
            {"type": "link", "source": str(cfg / "dev" / "editorconfig"),
             "destination": f"{home}/.editorconfig", "elevated": False},
            {"type": "install_runtime", "language": "python",
             "version": "3.11.2", "manager": "pyenv"},
            {"type": "install_plugin", "manager": "pyenv",
             "plugin": "pyenv-virtualenv"},
            {"type": "create_virtual_env", "language": "python",
             "manager": "pyenv", "plugin": "pyenv-virtualenv",
             "version": "3.11.2", "name": "default"},
        ]},
    ]}


def test_spec_example_validates(rig, cfg):
    write(cfg, "core/module.yaml", SPEC_CORE)
    write(cfg, "dev/module.yaml", SPEC_DEV)
    write(cfg, "dev/environments.yaml", SPEC_DEV_ENV)
    write(cfg, "dev/editorconfig", "root = true\n")
    p = assert_valid(rig, cfg)
    assert p == {"valid": True, "files": [
        {"path": "core/module.yaml", "valid": True},
        {"path": "dev/environments.yaml", "valid": True},
        {"path": "dev/module.yaml", "valid": True},
    ]}


def test_multi_environment_ordering(rig, cfg):
    write(cfg, "langs/environments.yaml", MULTI_ENV)
    assert_valid(rig, cfg)
    plan = plan_ok(rig, cfg)
    assert plan == {"modules": [{"name": "langs", "actions": [
        {"type": "install_runtime", "language": "python",
         "version": "3.11.2", "manager": "pyenv"},
        {"type": "install_runtime", "language": "python",
         "version": "3.10.8", "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv",
         "plugin": "pyenv-virtualenv"},
        {"type": "create_virtual_env", "language": "python",
         "manager": "pyenv", "plugin": "pyenv-virtualenv",
         "version": "3.11.2", "name": "default-3.11"},
        {"type": "create_virtual_env", "language": "python",
         "manager": "pyenv", "plugin": "pyenv-virtualenv",
         "version": "3.10.8", "name": "legacy"},
        {"type": "install_runtime", "language": "java", "version": "17",
         "manager": "jenv"},
        {"type": "install_runtime", "language": "java", "version": "11",
         "manager": "jenv"},
    ]}]}


# --------------------------------------------------------------------------
# Environment actions
# --------------------------------------------------------------------------

def test_versions_keep_declared_order_not_sorted(rig, cfg):
    write_env(cfg, "py/environments.yaml",
              [py_env(versions=["3.9.1", "3.12.0", "3.10.4"])])
    acts = mod_actions(plan_ok(rig, cfg), "py")
    assert [a["version"] for a in acts] == ["3.9.1", "3.12.0", "3.10.4"]
    assert all(a["type"] == "install_runtime" for a in acts)


def test_multiple_plugins_grouping(rig, cfg):
    plugins = [
        {"name": "zz-plugin", "virtual_environments": [
            {"version": "3.10.8", "name": "zeta"},
            {"version": "3.11.2", "name": "alpha"},
        ]},
        {"name": "aa-plugin"},
        {"name": "mm-plugin", "virtual_environments": [
            {"version": "3.11.2", "name": "mid"},
        ]},
    ]
    write_env(cfg, "py/environments.yaml",
              [py_env(versions=["3.11.2", "3.10.8"], plugins=plugins)])
    assert_valid(rig, cfg)
    acts = mod_actions(plan_ok(rig, cfg), "py")
    assert acts == [
        {"type": "install_runtime", "language": "python",
         "version": "3.11.2", "manager": "pyenv"},
        {"type": "install_runtime", "language": "python",
         "version": "3.10.8", "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "zz-plugin"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "aa-plugin"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "mm-plugin"},
        {"type": "create_virtual_env", "language": "python",
         "manager": "pyenv", "plugin": "zz-plugin", "version": "3.10.8",
         "name": "zeta"},
        {"type": "create_virtual_env", "language": "python",
         "manager": "pyenv", "plugin": "zz-plugin", "version": "3.11.2",
         "name": "alpha"},
        {"type": "create_virtual_env", "language": "python",
         "manager": "pyenv", "plugin": "mm-plugin", "version": "3.11.2",
         "name": "mid"},
    ]


def test_arbitrary_language_and_manager(rig, cfg):
    env = {"language": "ruby", "versions": ["3.2.0"],
           "manager": {"name": "rbenv",
                       "plugins": [{"name": "ruby-build"}]}}
    write_env(cfg, "rb/environments.yaml", [env])
    assert_valid(rig, cfg)
    assert mod_actions(plan_ok(rig, cfg), "rb") == [
        {"type": "install_runtime", "language": "ruby", "version": "3.2.0",
         "manager": "rbenv"},
        {"type": "install_plugin", "manager": "rbenv",
         "plugin": "ruby-build"},
    ]


def test_environments_only_dir_is_module(rig, cfg):
    write_env(cfg, "tools/py/env.yaml", [py_env()])
    mod(cfg, "other")
    plan = plan_ok(rig, cfg)
    assert names(plan) == ["other", "tools/py"]
    assert mod_actions(plan, "tools/py") == [
        {"type": "install_runtime", "language": "python",
         "version": "3.11.2", "manager": "pyenv"},
    ]


def test_environments_json_config(rig, cfg):
    write(cfg, "py/env.json", jdump(env_doc([py_env()])))
    assert_valid(rig, cfg)
    assert mod_actions(plan_ok(rig, cfg), "py") == [
        {"type": "install_runtime", "language": "python",
         "version": "3.11.2", "manager": "pyenv"},
    ]


def test_environments_only_module_kept_with_os_filter(rig, cfg):
    write_env(cfg, "py/env.yaml", [py_env()])
    for os_name in ("macos", "linux"):
        plan = plan_ok(rig, cfg, "--os", os_name)
        assert names(plan) == ["py"]


def test_environments_excluded_with_module_os_mismatch(rig, cfg):
    mod(cfg, "py", os_name="linux", pm="apt", packages=["make"])
    write_env(cfg, "py/env.yaml", [py_env()])
    plan = plan_ok(rig, cfg, "--os", "macos")
    assert names(plan) == []
    plan = plan_ok(rig, cfg, "--os", "linux")
    assert [a["type"] for a in mod_actions(plan, "py")] == [
        "install_package", "install_runtime"]


def test_environment_actions_come_last(rig, cfg, home):
    write(cfg, "m/module.yaml", jdump(module_doc(
        os_name="macos", pm="brew", packages=["wget", "curl"],
        actions=[{"type": "run", "source": "setup.sh"}])))
    write(cfg, "m/setup.sh", "echo hi\n")
    write(cfg, "m/prefs.yaml", jdump({
        "version": "1", "schema": "preferences", "preferences": [{
            "name": "P", "domain": "com.x", "key": "k", "value": 1,
            "value_type": "int", "apply_command": "defaults write x"}]}))
    write(cfg, "m/dock.yaml", jdump({
        "version": "1", "schema": "dock", "os": "macos",
        "items": ["Safari"]}))
    # environments file sorts before other files alphabetically
    write_env(cfg, "m/a_env.yaml", [py_env(plugins=[{"name": "pv"}])])
    plan = plan_ok(rig, cfg, "--os", "macos")
    assert [a["type"] for a in mod_actions(plan, "m")] == [
        "install_package", "install_package", "run", "set_preference",
        "configure_dock", "install_runtime", "install_plugin",
    ]


def test_multiple_environments_files_in_module(rig, cfg):
    write_env(cfg, "m/a.yaml", [py_env(versions=["3.11.2"])])
    write_env(cfg, "m/b.yaml", [{"language": "java", "versions": ["17"],
                                 "manager": {"name": "jenv"}}])
    assert_valid(rig, cfg)
    acts = mod_actions(plan_ok(rig, cfg), "m")
    assert sorted(a["language"] for a in acts) == ["java", "python"]
    assert all(a["type"] == "install_runtime" for a in acts)


# --------------------------------------------------------------------------
# Environments validation
# --------------------------------------------------------------------------

def test_environments_schema_recognized(rig, cfg):
    write_env(cfg, "py/env.yaml", [py_env()])
    p = assert_valid(rig, cfg)
    assert p["files"] == [{"path": "py/env.yaml", "valid": True}]


@pytest.mark.parametrize("value", ["MISSING", [], "python", {"a": 1}, None])
def test_environments_field_invalid(rig, cfg, value):
    doc = {"version": "1", "schema": "environments"}
    if value != "MISSING":
        doc["environments"] = value
    write(cfg, "py/env.yaml", jdump(doc))
    errs = assert_invalid(rig, cfg, "py/env.yaml")
    assert any("environments" in e for e in errs)


@pytest.mark.parametrize("field", ["language", "versions", "manager"])
def test_environment_required_fields(rig, cfg, field):
    env = py_env()
    del env[field]
    write_env(cfg, "py/env.yaml", [env])
    errs = assert_invalid(rig, cfg, "py/env.yaml")
    assert any("environments[0]" in e and field in e for e in errs), errs


@pytest.mark.parametrize("value", ["", 5, None])
def test_environment_language_invalid(rig, cfg, value):
    env = py_env()
    env["language"] = value
    write_env(cfg, "py/env.yaml", [env])
    errs = assert_invalid(rig, cfg, "py/env.yaml")
    assert any("language" in e for e in errs), errs


@pytest.mark.parametrize("value", [[], "3.11", [""], [3.11], ["3.11", ""]])
def test_environment_versions_invalid(rig, cfg, value):
    env = py_env()
    env["versions"] = value
    write_env(cfg, "py/env.yaml", [env])
    errs = assert_invalid(rig, cfg, "py/env.yaml")
    assert any("versions" in e for e in errs), errs


@pytest.mark.parametrize("value", ["pyenv", [], None])
def test_environment_manager_not_object(rig, cfg, value):
    env = py_env()
    env["manager"] = value
    write_env(cfg, "py/env.yaml", [env])
    errs = assert_invalid(rig, cfg, "py/env.yaml")
    assert any("manager" in e for e in errs), errs


@pytest.mark.parametrize("value", ["MISSING", "", 7])
def test_environment_manager_name_invalid(rig, cfg, value):
    env = py_env()
    env["manager"] = {} if value == "MISSING" else {"name": value}
    write_env(cfg, "py/env.yaml", [env])
    errs = assert_invalid(rig, cfg, "py/env.yaml")
    assert any("manager" in e and "name" in e for e in errs), errs


@pytest.mark.parametrize("plugin", [{}, {"name": ""}, {"name": 3}])
def test_plugin_name_invalid(rig, cfg, plugin):
    write_env(cfg, "py/env.yaml", [py_env(plugins=[plugin])])
    errs = assert_invalid(rig, cfg, "py/env.yaml")
    assert any("plugins[0]" in e for e in errs), errs


@pytest.mark.parametrize("venv", [{"version": "3.11.2"},
                                  {"version": "3.11.2", "name": ""},
                                  {"name": "x"}])
def test_virtual_env_required_fields(rig, cfg, venv):
    plugins = [{"name": "pv", "virtual_environments": [venv]}]
    write_env(cfg, "py/env.yaml", [py_env(plugins=plugins)])
    errs = assert_invalid(rig, cfg, "py/env.yaml")
    assert any("virtual_environments[0]" in e for e in errs), errs


def test_virtual_env_version_not_in_versions(rig, cfg):
    plugins = [
        {"name": "other"},
        {"name": "pv", "virtual_environments": [
            {"version": "3.11.2", "name": "ok"},
            {"version": "3.9.18", "name": "bad"},
        ]},
    ]
    envs = [
        {"language": "java", "versions": ["17"], "manager": {"name": "jenv"}},
        py_env(versions=["3.11.2", "3.10.8"], plugins=plugins),
    ]
    write_env(cfg, "py/env.yaml", envs)
    errs = assert_invalid(rig, cfg, "py/env.yaml")
    assert ("environments[1].manager.plugins[1].virtual_environments[1]"
            ".version: '3.9.18' is not in the environment's versions list"
            ) in errs


def test_virtual_env_version_from_other_environment_invalid(rig, cfg):
    envs = [
        py_env(versions=["3.11.2"]),
        {"language": "java", "versions": ["17"], "manager": {
            "name": "jenv", "plugins": [{"name": "jp", "virtual_environments":
                                         [{"version": "3.11.2",
                                           "name": "x"}]}]}},
    ]
    write_env(cfg, "py/env.yaml", envs)
    errs = assert_invalid(rig, cfg, "py/env.yaml")
    assert ("environments[1].manager.plugins[0].virtual_environments[0]"
            ".version: '3.11.2' is not in the environment's versions list"
            ) in errs


# --------------------------------------------------------------------------
# depends_on validation
# --------------------------------------------------------------------------

def test_depends_on_allowed_in_every_schema(rig, cfg):
    mod(cfg, "core")
    write(cfg, "a/module.yaml", jdump(module_doc(depends_on=["core"])))
    write(cfg, "b/prefs.yaml", jdump({
        "version": "1", "schema": "preferences", "depends_on": ["core"],
        "preferences": [{
            "name": "P", "domain": "com.x", "key": "k", "value": 1,
            "value_type": "int", "apply_command": "defaults write x"}]}))
    write(cfg, "c/dock.yaml", jdump({
        "version": "1", "schema": "dock", "os": "macos",
        "depends_on": ["core"], "items": ["Safari"]}))
    write_env(cfg, "d/env.yaml", [py_env()], depends_on=["core"])
    assert_valid(rig, cfg)
    assert names(plan_ok(rig, cfg)) == ["core", "a", "b", "c", "d"]


def test_depends_on_empty_list_valid(rig, cfg):
    write(cfg, "a/module.yaml", jdump(module_doc(depends_on=[])))
    assert_valid(rig, cfg)
    assert names(plan_ok(rig, cfg)) == ["a"]


@pytest.mark.parametrize("value", ["core", [""], [1], ["core", None],
                                   {"core": True}])
def test_depends_on_invalid(rig, cfg, value):
    mod(cfg, "core")
    write(cfg, "a/module.yaml", jdump(module_doc(depends_on=value)))
    errs = assert_invalid(rig, cfg, "a/module.yaml")
    assert any("depends_on" in e for e in errs), errs


def test_depends_on_invalid_in_environments(rig, cfg):
    write_env(cfg, "a/env.yaml", [py_env()], depends_on="core")
    errs = assert_invalid(rig, cfg, "a/env.yaml")
    assert any("depends_on" in e for e in errs), errs


# --------------------------------------------------------------------------
# Module ordering
# --------------------------------------------------------------------------

def test_spec_ordering_example(rig, cfg):
    mod(cfg, "a", depends_on=["c"])
    mod(cfg, "b")
    mod(cfg, "c")
    mod(cfg, "d", depends_on=["b"])
    assert names(plan_ok(rig, cfg)) == ["b", "c", "a", "d"]


def test_alphabetical_tie_break_kahn(rig, cfg):
    # a depends on z; b free -> b and z eligible first, b wins tie
    mod(cfg, "a", depends_on=["z"])
    mod(cfg, "b")
    mod(cfg, "z")
    assert names(plan_ok(rig, cfg)) == ["b", "z", "a"]


def test_chain_ordering(rig, cfg):
    mod(cfg, "a", depends_on=["b"])
    mod(cfg, "b", depends_on=["c"])
    mod(cfg, "c", depends_on=["d"])
    mod(cfg, "d")
    assert names(plan_ok(rig, cfg)) == ["d", "c", "b", "a"]


def test_diamond_ordering(rig, cfg):
    mod(cfg, "app", depends_on=["web", "db"])
    mod(cfg, "web", depends_on=["base"])
    mod(cfg, "db", depends_on=["base"])
    mod(cfg, "base")
    mod(cfg, "aaa")
    assert names(plan_ok(rig, cfg)) == ["aaa", "base", "db", "web", "app"]


def test_nested_module_dependency(rig, cfg):
    mod(cfg, "apps/editor", depends_on=["tools/git", "tools/git"])
    mod(cfg, "tools/git")
    assert names(plan_ok(rig, cfg)) == ["tools/git", "apps/editor"]


def test_dependency_on_environments_only_module(rig, cfg):
    write_env(cfg, "zlangs/env.yaml", [py_env()])
    mod(cfg, "app", depends_on=["zlangs"])
    assert names(plan_ok(rig, cfg)) == ["zlangs", "app"]


def test_depends_on_merged_across_files(rig, cfg):
    write(cfg, "dev/module.yaml", jdump(module_doc(depends_on=["core"])))
    write_env(cfg, "dev/env.yaml", [py_env()],
              depends_on=["core", "tools", "tools"])
    mod(cfg, "core")
    mod(cfg, "tools")
    assert_valid(rig, cfg)
    assert names(plan_ok(rig, cfg)) == ["core", "tools", "dev"]


def test_depends_on_merged_dependency_from_second_file_enforced(rig, cfg):
    write(cfg, "dev/module.yaml", jdump(module_doc(depends_on=["core"])))
    write_env(cfg, "dev/env.yaml", [py_env()], depends_on=["core", "zz"])
    mod(cfg, "core")
    mod(cfg, "zz")
    # zz must come before dev even though only env.yaml declares it
    assert names(plan_ok(rig, cfg)) == ["core", "zz", "dev"]
    # and if zz is missing, it is reported
    r = rig("plan", cfg, "--module", "dev", "core")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev",
                            "missing": "zz"}


def test_depends_on_in_preferences_orders_module(rig, cfg):
    write(cfg, "a/prefs.yaml", jdump({
        "version": "1", "schema": "preferences", "depends_on": ["b"],
        "preferences": []}))
    mod(cfg, "b")
    assert names(plan_ok(rig, cfg)) == ["b", "a"]


# --------------------------------------------------------------------------
# Missing dependency
# --------------------------------------------------------------------------

def test_missing_dependency(rig, cfg):
    mod(cfg, "webserver", depends_on=["networking"])
    mod(cfg, "core")
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "missing_dependency",
                            "module": "webserver", "missing": "networking"}


def test_missing_dependency_validate_still_valid(rig, cfg):
    mod(cfg, "webserver", depends_on=["networking"])
    assert_valid(rig, cfg)


def test_missing_after_os_filter(rig, cfg):
    mod(cfg, "core", os_name="linux", pm="apt", packages=["coreutils"])
    mod(cfg, "dev", os_name="macos", depends_on=["core"])
    r = rig("plan", cfg, "--os", "macos")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev",
                            "missing": "core"}


def test_missing_after_module_filter(rig, cfg):
    mod(cfg, "core")
    mod(cfg, "dev", depends_on=["core"])
    r = rig("plan", cfg, "--module", "dev")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev",
                            "missing": "core"}
    assert names(plan_ok(rig, cfg, "--module", "dev", "core")) == [
        "core", "dev"]


def test_excluded_module_dependencies_not_evaluated(rig, cfg):
    mod(cfg, "broken", depends_on=["nope"])
    mod(cfg, "cyc1", depends_on=["cyc2"])
    mod(cfg, "cyc2", depends_on=["cyc1"])
    mod(cfg, "ok")
    assert names(plan_ok(rig, cfg, "--module", "ok")) == ["ok"]


def test_excluded_by_os_dependencies_not_evaluated(rig, cfg):
    mod(cfg, "lin", os_name="linux", depends_on=["nope"])
    mod(cfg, "mac", os_name="macos")
    assert names(plan_ok(rig, cfg, "--os", "macos")) == ["mac"]


def test_missing_dependency_dock_excluded_module(rig, cfg):
    # a dock-only module is excluded on linux, so it is missing there
    write(cfg, "dock/dock.yaml", jdump({
        "version": "1", "schema": "dock", "os": "macos",
        "items": ["Safari"]}))
    mod(cfg, "app", depends_on=["dock"])
    assert names(plan_ok(rig, cfg, "--os", "macos")) == ["dock", "app"]
    r = rig("plan", cfg, "--os", "linux")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "app",
                            "missing": "dock"}


# --------------------------------------------------------------------------
# Circular dependency
# --------------------------------------------------------------------------

def _deps_map(spec):
    return {k: set(v) for k, v in spec.items()}


def assert_cycle(r, deps):
    assert r.code == 1
    assert r.stdout.strip() == ""
    e = r.err_json()
    assert set(e) == {"error", "cycle"}, e
    assert e["error"] == "circular_dependency"
    cycle = e["cycle"]
    assert isinstance(cycle, list) and len(cycle) >= 2
    assert cycle[0] == cycle[-1]
    pairs = list(zip(cycle, cycle[1:]))
    forward = all(b in deps.get(a, set()) for a, b in pairs)
    backward = all(a in deps.get(b, set()) for a, b in pairs)
    assert forward or backward, cycle
    return cycle


def test_circular_three(rig, cfg):
    spec = {"a": ["b"], "b": ["c"], "c": ["a"]}
    for name, deps in spec.items():
        mod(cfg, name, depends_on=deps)
    cycle = assert_cycle(rig("plan", cfg), _deps_map(spec))
    assert set(cycle) == {"a", "b", "c"}
    assert len(cycle) == 4


def test_circular_two_with_bystanders(rig, cfg):
    spec = {"a": [], "x": ["y"], "y": ["x"], "w": ["x"], "b": ["a"]}
    for name, deps in spec.items():
        mod(cfg, name, depends_on=deps)
    cycle = assert_cycle(rig("plan", cfg), _deps_map(spec))
    assert set(cycle) == {"x", "y"}


def test_circular_via_environments_file(rig, cfg):
    mod(cfg, "a", depends_on=["b"])
    write_env(cfg, "b/env.yaml", [py_env()], depends_on=["a"])
    assert_cycle(rig("plan", cfg), {"a": {"b"}, "b": {"a"}})


def test_cycle_validate_still_valid(rig, cfg):
    mod(cfg, "a", depends_on=["b"])
    mod(cfg, "b", depends_on=["a"])
    assert_valid(rig, cfg)


# --------------------------------------------------------------------------
# Error precedence
# --------------------------------------------------------------------------

def test_file_not_found_before_missing_dependency(rig, cfg):
    mod(cfg, "a", depends_on=["nope"],
        actions=[{"type": "link", "source": "gone", "destination": "~/g"}])
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_file_not_found_before_cycle(rig, cfg):
    mod(cfg, "a", depends_on=["b"])
    mod(cfg, "b", depends_on=["a"],
        actions=[{"type": "run", "source": "gone.sh"}])
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def _conflicting(cfg):
    for name in ("p", "q"):
        write(cfg, f"{name}/rc", "x\n")
    return [{"type": "link", "source": "rc", "destination": "~/.rc"}]


def test_missing_dependency_before_conflict(rig, cfg):
    acts = _conflicting(cfg)
    mod(cfg, "p", actions=acts)
    mod(cfg, "q", actions=acts, depends_on=["nope"])
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "q",
                            "missing": "nope"}


def test_cycle_before_conflict(rig, cfg):
    acts = _conflicting(cfg)
    mod(cfg, "p", actions=acts, depends_on=["q"])
    mod(cfg, "q", actions=acts, depends_on=["p"])
    assert_cycle(rig("plan", cfg), {"p": {"q"}, "q": {"p"}})


def test_conflict_still_reported_with_valid_deps(rig, cfg):
    acts = _conflicting(cfg)
    mod(cfg, "p", actions=acts, depends_on=["q"])
    mod(cfg, "q", actions=acts)
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"


def test_validation_before_dependency_errors(rig, cfg):
    mod(cfg, "a", depends_on=["nope"])
    write_env(cfg, "b/env.yaml", [])
    r = rig("plan", cfg)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"
