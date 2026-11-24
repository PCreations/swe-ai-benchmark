"""Acceptance tests: environments schema, environment plan actions,
module dependencies (depends_on), dependency-aware ordering and errors."""
import json

import pytest

from helpers import HOME, module, run, stderr_json, stdout_json, write


def plan_ok(*args):
    p = run("plan", *args)
    assert p.returncode == 0, p.stdout + p.stderr
    return stdout_json(p)


def plan_err(*args):
    p = run("plan", *args)
    assert p.returncode == 1, p.stdout + p.stderr
    assert p.stdout.strip() == "", p.stdout
    return stderr_json(p)


def names(plan):
    return [m["name"] for m in plan["modules"]]


def mod(plan, name):
    ms = [m for m in plan["modules"] if m["name"] == name]
    assert len(ms) == 1, plan
    return ms[0]


def envs_cfg(*envs, **kw):
    d = {"version": "1", "schema": "environments", "environments": list(envs)}
    d.update(kw)
    return d


def env(language="python", versions=("3.11.2",), manager="pyenv", plugins=None):
    m = {"name": manager}
    if plugins is not None:
        m["plugins"] = plugins
    return {"language": language, "versions": list(versions), "manager": m}


def validate_entry(tmp_path, path):
    p = run("validate", tmp_path)
    payload = stdout_json(p)
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    return p, payload, matches[0]


def validate_errors(tmp_path, path):
    p, payload, entry = validate_entry(tmp_path, path)
    assert p.returncode == 1, p.stdout + p.stderr
    assert payload["valid"] is False
    assert entry["valid"] is False, payload
    return entry["errors"]


def deps_only(*deps, schema="module"):
    d = {"version": "1", "schema": schema}
    if deps:
        d["depends_on"] = list(deps)
    return d


SPEC_ENV_YAML = """\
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

SPEC_ENV_ACTIONS = [
    {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
    {"type": "install_runtime", "language": "python", "version": "3.10.8", "manager": "pyenv"},
    {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
    {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
     "plugin": "pyenv-virtualenv", "version": "3.11.2", "name": "default-3.11"},
    {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
     "plugin": "pyenv-virtualenv", "version": "3.10.8", "name": "legacy"},
    {"type": "install_runtime", "language": "java", "version": "17", "manager": "jenv"},
    {"type": "install_runtime", "language": "java", "version": "11", "manager": "jenv"},
]


# ---------------------------------------------------------------------------
# Environments schema: planning
# ---------------------------------------------------------------------------

def test_spec_environments_yaml_actions(tmp_path):
    write(tmp_path, "dev/environments.yaml", SPEC_ENV_YAML)
    plan = plan_ok(tmp_path)
    assert plan == {"modules": [{"name": "dev", "actions": SPEC_ENV_ACTIONS}]}


def test_spec_environments_yaml_validates(tmp_path):
    write(tmp_path, "dev/environments.yaml", SPEC_ENV_YAML)
    p = run("validate", tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert stdout_json(p) == {"valid": True, "files": [
        {"path": "dev/environments.yaml", "valid": True}]}


def test_environments_only_dir_is_module_nested_name(tmp_path):
    write(tmp_path, "tools/lang/envs.json", envs_cfg(env()))
    plan = plan_ok(tmp_path)
    assert names(plan) == ["tools/lang"]
    assert mod(plan, "tools/lang")["actions"] == [
        {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
    ]


@pytest.mark.parametrize("os_name", ["macos", "linux"])
def test_environments_only_module_survives_os_filter(tmp_path, os_name):
    write(tmp_path, "dev/envs.json", envs_cfg(env(language="ruby", versions=["3.2.0"],
                                                  manager="rbenv")))
    plan = plan_ok(tmp_path, "--os", os_name)
    assert plan == {"modules": [{"name": "dev", "actions": [
        {"type": "install_runtime", "language": "ruby", "version": "3.2.0", "manager": "rbenv"},
    ]}]}


def test_environments_module_filter(tmp_path):
    write(tmp_path, "a/envs.json", envs_cfg(env()))
    write(tmp_path, "b/envs.json", envs_cfg(env(language="java", versions=["17"],
                                                manager="jenv")))
    plan = plan_ok(tmp_path, "--module", "b")
    assert names(plan) == ["b"]


def test_plugins_installed_before_any_virtual_env_grouped_by_plugin(tmp_path):
    e = env(versions=["3.12.0", "3.11.2"], plugins=[
        {"name": "plug-b", "virtual_environments": [
            {"version": "3.11.2", "name": "zeta"},
            {"version": "3.12.0", "name": "alpha"},
        ]},
        {"name": "plug-a"},
        {"name": "plug-c", "virtual_environments": [
            {"version": "3.12.0", "name": "mid"},
        ]},
    ])
    write(tmp_path, "dev/envs.json", envs_cfg(e))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert acts == [
        {"type": "install_runtime", "language": "python", "version": "3.12.0", "manager": "pyenv"},
        {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "plug-b"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "plug-a"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "plug-c"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "plug-b", "version": "3.11.2", "name": "zeta"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "plug-b", "version": "3.12.0", "name": "alpha"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "plug-c", "version": "3.12.0", "name": "mid"},
    ]


def test_environment_blocks_in_config_order_not_sorted(tmp_path):
    write(tmp_path, "dev/envs.json", envs_cfg(
        env(language="ruby", versions=["3.2.0", "2.7.8"], manager="rbenv",
            plugins=[{"name": "ruby-build"}]),
        env(language="java", versions=["21"], manager="jenv"),
        env(language="python", versions=["3.9.18"], manager="pyenv"),
    ))
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert acts == [
        {"type": "install_runtime", "language": "ruby", "version": "3.2.0", "manager": "rbenv"},
        {"type": "install_runtime", "language": "ruby", "version": "2.7.8", "manager": "rbenv"},
        {"type": "install_plugin", "manager": "rbenv", "plugin": "ruby-build"},
        {"type": "install_runtime", "language": "java", "version": "21", "manager": "jenv"},
        {"type": "install_runtime", "language": "python", "version": "3.9.18", "manager": "pyenv"},
    ]


def test_full_action_ordering_with_environments(tmp_path):
    d = tmp_path / "sys"
    write(d, "zshrc", "x")
    write(d, "setup.sh", "x")
    # file names chosen so that alphabetical file order differs from action order
    write(tmp_path, "sys/a_envs.json", envs_cfg(env(plugins=[
        {"name": "pyenv-virtualenv",
         "virtual_environments": [{"version": "3.11.2", "name": "default"}]}])))
    write(tmp_path, "sys/b_dock.json", {"version": "1", "schema": "dock", "os": "macos",
                                        "items": ["Safari"]})
    write(tmp_path, "sys/c_module.json", module(
        os={"name": "macos", "package_manager": "brew",
            "packages": ["wget", "curl"], "applications": ["iterm2"]},
        actions=[
            {"type": "run", "source": "setup.sh"},
            {"type": "link", "source": "zshrc", "destination": "~/.zshrc"},
        ],
    ))
    write(tmp_path, "sys/d_prefs.json", {"version": "1", "schema": "preferences",
                                         "preferences": [{
                                             "name": "p", "domain": "com.x", "key": "k",
                                             "value": 1, "value_type": "int",
                                             "apply_command": "defaults write com.x k 1"}]})
    acts = plan_ok(tmp_path)["modules"][0]["actions"]
    assert [a["type"] for a in acts] == [
        "install_package", "install_package", "install_application", "run", "link",
        "set_preference", "configure_dock", "install_runtime", "install_plugin",
        "create_virtual_env",
    ]
    assert acts[0]["package"] == "curl"


def test_spec_example_dev_core(tmp_path):
    root = tmp_path / "dotfiles"
    write(root, "core/module.yaml", """\
version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
""")
    write(root, "dev/module.yaml", """\
version: "1"
schema: "module"
depends_on:
  - core

actions:
  - type: link
    source: editorconfig
    destination: ~/.editorconfig
""")
    write(root, "dev/editorconfig", "root = true\n")
    write(root, "dev/environments.yaml", """\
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
""")
    plan = plan_ok(root, "--os", "macos")
    assert plan == {"modules": [
        {"name": "core", "actions": [
            {"type": "install_package", "manager": "brew", "package": "coreutils"}]},
        {"name": "dev", "actions": [
            {"type": "link", "source": str(root / "dev" / "editorconfig"),
             "destination": HOME + "/.editorconfig", "elevated": False},
            {"type": "install_runtime", "language": "python", "version": "3.11.2",
             "manager": "pyenv"},
            {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
            {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
             "plugin": "pyenv-virtualenv", "version": "3.11.2", "name": "default"},
        ]},
    ]}


# ---------------------------------------------------------------------------
# Environments schema: validation
# ---------------------------------------------------------------------------

def test_virtual_env_version_not_in_versions(tmp_path):
    e0 = env()
    e1 = env(versions=["3.11.2", "3.10.8"], plugins=[
        {"name": "first"},
        {"name": "pyenv-virtualenv", "virtual_environments": [
            {"version": "3.11.2", "name": "ok"},
            {"version": "3.9.18", "name": "bad"},
        ]},
    ])
    write(tmp_path, "dev/envs.json", envs_cfg(e0, e1))
    errs = validate_errors(tmp_path, "dev/envs.json")
    assert ("environments[1].manager.plugins[1].virtual_environments[1].version: "
            "'3.9.18' is not in the environment's versions list") in errs


def test_virtual_env_version_from_other_environment_rejected(tmp_path):
    write(tmp_path, "dev/envs.json", envs_cfg(
        env(language="java", versions=["17"], manager="jenv"),
        env(versions=["3.11.2"], plugins=[{"name": "pv", "virtual_environments": [
            {"version": "17", "name": "x"}]}]),
    ))
    errs = validate_errors(tmp_path, "dev/envs.json")
    assert ("environments[1].manager.plugins[0].virtual_environments[0].version: "
            "'17' is not in the environment's versions list") in errs


def test_invalid_environments_fails_plan(tmp_path):
    write(tmp_path, "dev/envs.json", envs_cfg(env(plugins=[
        {"name": "pv", "virtual_environments": [{"version": "1.0", "name": "x"}]}])))
    err = plan_err(tmp_path)
    assert err["error"] == "validation_failed"
    assert "is not in the environment's versions list" in json.dumps(err["details"])


@pytest.mark.parametrize("value", [[], None, "python", {"language": "python"}])
def test_environments_field_must_be_nonempty_list(tmp_path, value):
    write(tmp_path, "dev/envs.json", {"version": "1", "schema": "environments",
                                      "environments": value})
    errs = validate_errors(tmp_path, "dev/envs.json")
    assert any("environments" in e for e in errs), errs


def test_environments_field_missing(tmp_path):
    write(tmp_path, "dev/envs.json", {"version": "1", "schema": "environments"})
    errs = validate_errors(tmp_path, "dev/envs.json")
    assert any("environments" in e for e in errs), errs


@pytest.mark.parametrize("field", ["language", "versions", "manager"])
def test_environment_required_fields(tmp_path, field):
    e = env()
    del e[field]
    write(tmp_path, "dev/envs.json", envs_cfg(e))
    errs = validate_errors(tmp_path, "dev/envs.json")
    assert any(field in x for x in errs), errs


@pytest.mark.parametrize("field,value", [
    ("language", ""),
    ("language", 3),
    ("versions", []),
    ("versions", "3.11.2"),
    ("versions", ["3.11.2", ""]),
    ("versions", [3.11]),
    ("manager", "pyenv"),
    ("manager", {}),
    ("manager", {"name": ""}),
    ("manager", {"name": 5}),
])
def test_environment_field_invalid_values(tmp_path, field, value):
    e = env()
    e[field] = value
    write(tmp_path, "dev/envs.json", envs_cfg(e))
    errs = validate_errors(tmp_path, "dev/envs.json")
    assert any(field in x for x in errs), errs


@pytest.mark.parametrize("plugins", [
    [{"virtual_environments": []}],
    [{"name": ""}],
    [{"name": "pv", "virtual_environments": [{"version": "3.11.2"}]}],
    [{"name": "pv", "virtual_environments": [{"version": "3.11.2", "name": ""}]}],
    [{"name": "pv", "virtual_environments": [{"name": "x"}]}],
])
def test_plugin_and_virtual_env_invalid(tmp_path, plugins):
    write(tmp_path, "dev/envs.json", envs_cfg(env(plugins=plugins)))
    errs = validate_errors(tmp_path, "dev/envs.json")
    assert any("plugins[0]" in x for x in errs), errs


def test_environment_minimal_valid_without_plugins(tmp_path):
    write(tmp_path, "dev/envs.json", envs_cfg(
        env(), env(plugins=[]), env(plugins=[{"name": "p", "virtual_environments": []}])))
    p, payload, entry = validate_entry(tmp_path, "dev/envs.json")
    assert p.returncode == 0, p.stdout
    assert entry == {"path": "dev/envs.json", "valid": True}


# ---------------------------------------------------------------------------
# depends_on validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["core", ["core", ""], ["core", 3], {"core": True}])
def test_depends_on_invalid(tmp_path, value):
    cfg = module()
    cfg["depends_on"] = value
    write(tmp_path, "core/m.json", module())
    write(tmp_path, "dev/m.json", cfg)
    errs = validate_errors(tmp_path, "dev/m.json")
    assert any("depends_on" in e for e in errs), errs


@pytest.mark.parametrize("schema_cfg", [
    {"version": "1", "schema": "preferences", "preferences": []},
    {"version": "1", "schema": "dock", "os": "macos", "items": ["Safari"]},
    {"version": "1", "schema": "environments",
     "environments": [{"language": "python", "versions": ["3.11.2"],
                       "manager": {"name": "pyenv"}}]},
])
def test_depends_on_invalid_in_any_schema(tmp_path, schema_cfg):
    cfg = dict(schema_cfg)
    cfg["depends_on"] = ["ok", ""]
    write(tmp_path, "dev/x.json", cfg)
    errs = validate_errors(tmp_path, "dev/x.json")
    assert any("depends_on" in e for e in errs), errs


def test_depends_on_valid_in_validate(tmp_path):
    write(tmp_path, "core/m.json", module())
    write(tmp_path, "dev/m.json", module(depends_on=["core"]))
    p = run("validate", tmp_path)
    assert p.returncode == 0, p.stdout
    assert stdout_json(p)["valid"] is True


# ---------------------------------------------------------------------------
# Dependency ordering
# ---------------------------------------------------------------------------

def test_spec_ordering_example(tmp_path):
    write(tmp_path, "a/m.json", deps_only("c"))
    write(tmp_path, "b/m.json", deps_only())
    write(tmp_path, "c/m.json", deps_only())
    write(tmp_path, "d/m.json", deps_only("b"))
    assert names(plan_ok(tmp_path)) == ["b", "c", "a", "d"]


def test_ordering_reverses_alphabetical_chain(tmp_path):
    write(tmp_path, "a/m.json", deps_only("b"))
    write(tmp_path, "b/m.json", deps_only("c"))
    write(tmp_path, "c/m.json", deps_only())
    assert names(plan_ok(tmp_path)) == ["c", "b", "a"]


def test_ordering_tie_break_alphabetical_when_eligible(tmp_path):
    # z has no deps; a depends on m; m has no deps.
    # Eligible at start: m, z -> m; then a, z eligible -> a; then z.
    write(tmp_path, "a/m.json", deps_only("m"))
    write(tmp_path, "m/m.json", deps_only())
    write(tmp_path, "z/m.json", deps_only())
    assert names(plan_ok(tmp_path)) == ["m", "a", "z"]


def test_ordering_diamond(tmp_path):
    write(tmp_path, "app/m.json", deps_only("left", "right"))
    write(tmp_path, "left/m.json", deps_only("base"))
    write(tmp_path, "right/m.json", deps_only("base"))
    write(tmp_path, "base/m.json", deps_only())
    write(tmp_path, "aaa/m.json", deps_only())
    assert names(plan_ok(tmp_path)) == ["aaa", "base", "left", "right", "app"]


def test_ordering_no_deps_is_alphabetical(tmp_path):
    for n in ["zeta", "alpha", "mid"]:
        write(tmp_path, n + "/m.json", deps_only())
    assert names(plan_ok(tmp_path)) == ["alpha", "mid", "zeta"]


def test_depends_on_merged_across_configs(tmp_path):
    # b needs both c (via module) and d (via environments config); a has none.
    write(tmp_path, "a/m.json", deps_only())
    write(tmp_path, "b/module.json", deps_only("c"))
    write(tmp_path, "b/environments.json", envs_cfg(env(), depends_on=["c", "d", "d"]))
    write(tmp_path, "c/m.json", deps_only())
    write(tmp_path, "d/m.json", deps_only())
    assert names(plan_ok(tmp_path)) == ["a", "c", "d", "b"]


def test_depends_on_in_preferences_and_dock_schemas(tmp_path):
    write(tmp_path, "a/prefs.json", {"version": "1", "schema": "preferences",
                                     "preferences": [], "depends_on": ["z"]})
    write(tmp_path, "b/dock.json", {"version": "1", "schema": "dock", "os": "macos",
                                    "items": ["Safari"], "depends_on": ["a"]})
    write(tmp_path, "z/m.json", deps_only())
    assert names(plan_ok(tmp_path)) == ["z", "a", "b"]


def test_nested_module_dependency_names(tmp_path):
    write(tmp_path, "apps/web/m.json", deps_only("lib/net"))
    write(tmp_path, "lib/net/m.json", deps_only())
    assert names(plan_ok(tmp_path)) == ["lib/net", "apps/web"]


def test_duplicate_deps_in_one_list_ok(tmp_path):
    write(tmp_path, "a/m.json", deps_only("b", "b"))
    write(tmp_path, "b/m.json", deps_only())
    assert names(plan_ok(tmp_path)) == ["b", "a"]


def test_dependency_ordering_with_os_filter(tmp_path):
    write(tmp_path, "a/m.json", module(depends_on=["b"], os={"name": "macos"}))
    write(tmp_path, "b/m.json", module(os={"name": "macos"}))
    write(tmp_path, "c/m.json", module(os={"name": "linux"}, depends_on=["nope"]))
    assert names(plan_ok(tmp_path, "--os", "macos")) == ["b", "a"]


# ---------------------------------------------------------------------------
# Missing dependency
# ---------------------------------------------------------------------------

def test_missing_dependency_nonexistent(tmp_path):
    write(tmp_path, "webserver/m.json", module(depends_on=["networking"]))
    err = plan_err(tmp_path)
    assert err["error"] == "missing_dependency"
    assert err["module"] == "webserver"
    assert err["missing"] == "networking"


def test_missing_dependency_after_os_filter(tmp_path):
    write(tmp_path, "core/m.json", module(os={"name": "linux"}))
    write(tmp_path, "dev/m.json", module(os={"name": "macos"}, depends_on=["core"]))
    err = plan_err(tmp_path, "--os", "macos")
    assert err["error"] == "missing_dependency"
    assert err["module"] == "dev"
    assert err["missing"] == "core"


def test_missing_dependency_after_module_filter(tmp_path):
    write(tmp_path, "core/m.json", module())
    write(tmp_path, "dev/m.json", module(depends_on=["core"]))
    err = plan_err(tmp_path, "--module", "dev")
    assert err["error"] == "missing_dependency"
    assert err["module"] == "dev"
    assert err["missing"] == "core"


def test_module_filter_including_dependency_ok(tmp_path):
    write(tmp_path, "core/m.json", module())
    write(tmp_path, "dev/m.json", module(depends_on=["core"]))
    write(tmp_path, "other/m.json", module(depends_on=["missing"]))
    assert names(plan_ok(tmp_path, "--module", "dev", "core")) == ["core", "dev"]


def test_excluded_module_deps_not_evaluated(tmp_path):
    write(tmp_path, "a/m.json", module())
    write(tmp_path, "b/m.json", module(depends_on=["ghost"]))
    write(tmp_path, "c/m.json", module(depends_on=["c2"]))
    write(tmp_path, "c2/m.json", module(depends_on=["c"]))
    assert names(plan_ok(tmp_path, "--module", "a")) == ["a"]


def test_missing_dependency_dock_dropped_by_linux_filter(tmp_path):
    # dock-only module is excluded with --os linux, so it is missing for dependents
    write(tmp_path, "dock/dock.json", {"version": "1", "schema": "dock", "os": "macos",
                                       "items": ["Safari"]})
    write(tmp_path, "dev/m.json", module(depends_on=["dock"]))
    err = plan_err(tmp_path, "--os", "linux")
    assert err["error"] == "missing_dependency"
    assert err["module"] == "dev"
    assert err["missing"] == "dock"


def test_root_level_config_is_not_a_module_dependency(tmp_path):
    write(tmp_path, "rig.json", module())
    write(tmp_path, "dev/m.json", module(depends_on=["rig"]))
    err = plan_err(tmp_path)
    assert err["error"] == "missing_dependency"
    assert err["missing"] == "rig"


# ---------------------------------------------------------------------------
# Circular dependency
# ---------------------------------------------------------------------------

def _graph_from(tmp_path, graph):
    for name, deps in graph.items():
        write(tmp_path, name + "/m.json", deps_only(*deps))


def _assert_closed_cycle(err, graph):
    assert err["error"] == "circular_dependency", err
    cycle = err["cycle"]
    assert isinstance(cycle, list) and len(cycle) >= 2, err
    assert cycle[0] == cycle[-1], err
    for a, b in zip(cycle, cycle[1:]):
        # every consecutive pair is a dependency edge (in either declared direction)
        assert b in graph.get(a, []) or a in graph.get(b, []), err
    # direction must be consistent along the whole cycle
    forward = all(b in graph.get(a, []) for a, b in zip(cycle, cycle[1:]))
    backward = all(a in graph.get(b, []) for a, b in zip(cycle, cycle[1:]))
    assert forward or backward, err


def test_circular_three_cycle(tmp_path):
    graph = {"a": ["b"], "b": ["c"], "c": ["a"]}
    _graph_from(tmp_path, graph)
    err = plan_err(tmp_path)
    _assert_closed_cycle(err, graph)
    assert set(err["cycle"]) == {"a", "b", "c"}
    assert len(err["cycle"]) == 4


def test_circular_two_cycle_with_unrelated_modules(tmp_path):
    graph = {"base": [], "x": ["y", "base"], "y": ["x"], "z": ["base"]}
    _graph_from(tmp_path, graph)
    err = plan_err(tmp_path)
    _assert_closed_cycle(err, graph)
    assert set(err["cycle"]) == {"x", "y"}


def test_circular_self_dependency(tmp_path):
    graph = {"a": ["a"]}
    _graph_from(tmp_path, graph)
    err = plan_err(tmp_path)
    assert err["error"] == "circular_dependency"
    assert err["cycle"][0] == err["cycle"][-1] == "a"
    assert set(err["cycle"]) == {"a"}


def test_circular_downstream_of_acyclic_part(tmp_path):
    graph = {"app": ["lib"], "lib": ["p"], "p": ["q"], "q": ["r"], "r": ["p"]}
    _graph_from(tmp_path, graph)
    err = plan_err(tmp_path)
    _assert_closed_cycle(err, graph)
    assert set(err["cycle"]) == {"p", "q", "r"}


def test_circular_via_merged_depends_on(tmp_path):
    write(tmp_path, "a/module.json", deps_only("b"))
    write(tmp_path, "b/module.json", deps_only())
    write(tmp_path, "b/envs.json", envs_cfg(env(), depends_on=["a"]))
    err = plan_err(tmp_path)
    _assert_closed_cycle(err, {"a": ["b"], "b": ["a"]})


def test_cycle_excluded_by_filter_not_reported(tmp_path):
    write(tmp_path, "a/m.json", module(os={"name": "linux"}, depends_on=["b"]))
    write(tmp_path, "b/m.json", module(os={"name": "linux"}, depends_on=["a"]))
    write(tmp_path, "c/m.json", module(os={"name": "macos"}))
    assert names(plan_ok(tmp_path, "--os", "macos")) == ["c"]


# ---------------------------------------------------------------------------
# Error precedence
# ---------------------------------------------------------------------------

def test_validation_failed_before_dependency_errors(tmp_path):
    write(tmp_path, "a/m.json", module(depends_on=["ghost"]))
    write(tmp_path, "b/m.json", {"version": "1", "schema": "bogus"})
    err = plan_err(tmp_path)
    assert err["error"] == "validation_failed"


def test_file_not_found_before_missing_dependency(tmp_path):
    write(tmp_path, "a/m.json", module(depends_on=["ghost"]))
    write(tmp_path, "z/m.json", module(actions=[
        {"type": "link", "source": "nope", "destination": "~/nope"}]))
    err = plan_err(tmp_path)
    assert err["error"] == "file_not_found"


def test_file_not_found_before_circular_dependency(tmp_path):
    write(tmp_path, "a/m.json", module(depends_on=["b"]))
    write(tmp_path, "b/m.json", module(depends_on=["a"]))
    write(tmp_path, "z/m.json", module(actions=[{"type": "run", "source": "missing.sh"}]))
    err = plan_err(tmp_path)
    assert err["error"] == "file_not_found"


def test_missing_dependency_before_conflict(tmp_path):
    write(tmp_path, "a/vimrc", "x")
    write(tmp_path, "b/vimrc", "y")
    write(tmp_path, "a/m.json", module(depends_on=["ghost"], actions=[
        {"type": "link", "source": "vimrc", "destination": "~/.vimrc"}]))
    write(tmp_path, "b/m.json", module(actions=[
        {"type": "link", "source": "vimrc", "destination": "~/.vimrc"}]))
    err = plan_err(tmp_path)
    assert err["error"] == "missing_dependency"
    assert err["module"] == "a"
    assert err["missing"] == "ghost"


def test_circular_dependency_before_conflict(tmp_path):
    write(tmp_path, "a/vimrc", "x")
    write(tmp_path, "b/vimrc", "y")
    write(tmp_path, "a/m.json", module(depends_on=["b"], actions=[
        {"type": "link", "source": "vimrc", "destination": "~/.vimrc"}]))
    write(tmp_path, "b/m.json", module(depends_on=["a"], actions=[
        {"type": "link", "source": "vimrc", "destination": "~/.vimrc"}]))
    err = plan_err(tmp_path)
    _assert_closed_cycle(err, {"a": ["b"], "b": ["a"]})


def test_conflict_still_reported_with_valid_deps(tmp_path):
    write(tmp_path, "a/vimrc", "x")
    write(tmp_path, "b/vimrc", "y")
    write(tmp_path, "a/m.json", module(depends_on=["b"], actions=[
        {"type": "link", "source": "vimrc", "destination": "~/.vimrc"}]))
    write(tmp_path, "b/m.json", module(actions=[
        {"type": "link", "source": "vimrc", "destination": "~/.vimrc"}]))
    err = plan_err(tmp_path)
    assert err["error"] == "conflict"
    assert [c["destination"] for c in err["conflicts"]] == [HOME + "/.vimrc"]


def test_deterministic_with_deps_and_envs(tmp_path):
    write(tmp_path, "dev/environments.yaml", SPEC_ENV_YAML)
    write(tmp_path, "dev/m.json", module(depends_on=["core", "base"]))
    write(tmp_path, "core/m.json", module(depends_on=["base"]))
    write(tmp_path, "base/m.json", module())
    a = run("plan", tmp_path)
    b = run("plan", tmp_path)
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout
    assert names(stdout_json(a)) == ["base", "core", "dev"]
