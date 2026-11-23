"""Acceptance tests: environments schema and module dependencies."""
import pytest

from conftest import write


def mod(**kw):
    d = {"version": "1", "schema": "module"}
    d.update(kw)
    return d


def envs(*entries, **kw):
    d = {"version": "1", "schema": "environments", "environments": list(entries)}
    d.update(kw)
    return d


def env(language="python", versions=("3.11.2",), manager="pyenv", plugins=None):
    m = {"name": manager}
    if plugins is not None:
        m["plugins"] = plugins
    return {"language": language, "versions": list(versions), "manager": m}


def plan_ok(rig, *args):
    r = rig("plan", *args)
    assert r.code == 0, r.stderr
    return r.out_json()


def names(plan):
    return [m["name"] for m in plan["modules"]]


def module_actions(plan, name):
    for m in plan["modules"]:
        if m["name"] == name:
            return m["actions"]
    raise AssertionError(f"{name} not in {plan}")


def file_entry(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f
    raise AssertionError(f"{path} not in {payload['files']}")


def validate_errors(rig, cfgdir, rel, cfg):
    write(cfgdir, rel, cfg)
    r = rig("validate", cfgdir)
    assert r.code == 1, r.stdout
    p = r.out_json()
    assert p["valid"] is False
    e = file_entry(p, rel)
    assert e["valid"] is False
    return e["errors"]


def plan_fail(rig, *args):
    r = rig("plan", *args)
    assert r.code == 1, r.stdout
    assert r.stdout.strip() == ""
    return r.err_json()


def assert_cycle(err, deps, allowed):
    """deps: module -> set of dependency names."""
    assert err["error"] == "circular_dependency", err
    cycle = err["cycle"]
    assert isinstance(cycle, list) and len(cycle) >= 2, err
    assert cycle[0] == cycle[-1], err
    # consecutive entries must be connected by dependency edges,
    # in one consistent direction
    forward = all(b in deps.get(a, set()) for a, b in zip(cycle, cycle[1:]))
    backward = all(a in deps.get(b, set()) for a, b in zip(cycle, cycle[1:]))
    assert forward or backward, err
    assert set(cycle) <= set(allowed), err


# ------------------------------------------------------------ spec examples


SPEC_ENVS_YAML = """version: "1"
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


def test_spec_environments_action_sequence(rig, cfgdir):
    write(cfgdir, "dev/environments.yaml", SPEC_ENVS_YAML)
    plan = plan_ok(rig, cfgdir)
    assert plan == {"modules": [{"name": "dev", "actions": [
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


def test_spec_environments_validate_ok(rig, cfgdir):
    write(cfgdir, "dev/environments.yaml", SPEC_ENVS_YAML)
    r = rig("validate", cfgdir)
    assert r.code == 0, r.stdout
    assert r.out_json() == {"valid": True, "files": [
        {"path": "dev/environments.yaml", "valid": True}]}


def test_spec_full_example(rig, cfgdir, home):
    write(cfgdir, "dotfiles/core/module.yaml", """version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
""")
    write(cfgdir, "dotfiles/dev/module.yaml", """version: "1"
schema: "module"
depends_on:
  - core

actions:
  - type: link
    source: editorconfig
    destination: ~/.editorconfig
""")
    write(cfgdir, "dotfiles/dev/editorconfig", "")
    write(cfgdir, "dotfiles/dev/environments.yaml", """version: "1"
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
    root = cfgdir / "dotfiles"
    plan = plan_ok(rig, root, "--os", "macos")
    assert plan == {"modules": [
        {"name": "core", "actions": [
            {"type": "install_package", "manager": "brew", "package": "coreutils"}]},
        {"name": "dev", "actions": [
            {"type": "link", "source": f"{root}/dev/editorconfig",
             "destination": f"{home}/.editorconfig", "elevated": False},
            {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
            {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
            {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
             "plugin": "pyenv-virtualenv", "version": "3.11.2", "name": "default"},
        ]},
    ]}


# ------------------------------------------------------ environment actions


def test_environments_only_directory_is_module_nested_name(rig, cfgdir):
    write(cfgdir, "lang/ruby/envs.json", envs(env("ruby", ["3.2.0"], "rbenv")))
    plan = plan_ok(rig, cfgdir)
    assert plan == {"modules": [{"name": "lang/ruby", "actions": [
        {"type": "install_runtime", "language": "ruby", "version": "3.2.0", "manager": "rbenv"},
    ]}]}


def test_plugins_and_venvs_grouped_by_plugin(rig, cfgdir):
    e = env("python", ["3.12.0", "3.11.2"], "pyenv", plugins=[
        {"name": "p-b", "virtual_environments": [
            {"version": "3.11.2", "name": "zz"},
            {"version": "3.12.0", "name": "aa"},
        ]},
        {"name": "p-a"},
        {"name": "p-c", "virtual_environments": [
            {"version": "3.12.0", "name": "mm"},
        ]},
    ])
    write(cfgdir, "dev/envs.json", envs(e))
    plan = plan_ok(rig, cfgdir)

    def venv(plugin, version, name):
        return {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
                "plugin": plugin, "version": version, "name": name}

    assert module_actions(plan, "dev") == [
        {"type": "install_runtime", "language": "python", "version": "3.12.0", "manager": "pyenv"},
        {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "p-b"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "p-a"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "p-c"},
        venv("p-b", "3.11.2", "zz"),
        venv("p-b", "3.12.0", "aa"),
        venv("p-c", "3.12.0", "mm"),
    ]


def test_plugin_with_empty_venv_list(rig, cfgdir):
    e = env("python", ["3.11.2"], "pyenv",
            plugins=[{"name": "pyenv-virtualenv", "virtual_environments": []}])
    write(cfgdir, "dev/envs.json", envs(e))
    plan = plan_ok(rig, cfgdir)
    assert module_actions(plan, "dev") == [
        {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
    ]


def test_environment_config_order_not_alphabetical(rig, cfgdir):
    write(cfgdir, "dev/envs.json", envs(
        env("ruby", ["3.2.0"], "rbenv"),
        env("java", ["21"], "jenv"),
    ))
    plan = plan_ok(rig, cfgdir)
    assert [(a["language"], a["version"]) for a in module_actions(plan, "dev")] == [
        ("ruby", "3.2.0"), ("java", "21")]


def test_environment_actions_after_all_other_actions(rig, cfgdir, home):
    write(cfgdir, "sys/setup.sh", "")
    write(cfgdir, "sys/module.json", mod(
        os={"name": "macos", "package_manager": "brew", "packages": ["git"],
            "applications": ["slack"]},
        actions=[{"type": "run", "source": "setup.sh"}],
    ))
    write(cfgdir, "sys/a_envs.json", envs(env("java", ["17"], "jenv")))
    write(cfgdir, "sys/prefs.json", {"version": "1", "schema": "preferences", "preferences": [{
        "name": "P", "domain": "d", "key": "k", "value": True, "value_type": "bool",
        "apply_command": "defaults write d k -bool true"}]})
    write(cfgdir, "sys/dock.json", {"version": "1", "schema": "dock", "os": "macos",
                                    "items": ["Safari"]})
    plan = plan_ok(rig, cfgdir, "--os", "macos")
    assert [a["type"] for a in module_actions(plan, "sys")] == [
        "install_package", "install_application", "run", "set_preference",
        "configure_dock", "install_runtime"]


def test_environment_module_os_filtered_out_with_module(rig, cfgdir):
    write(cfgdir, "srv/module.json", mod(os={"name": "linux"}))
    write(cfgdir, "srv/envs.json", envs(env()))
    write(cfgdir, "other/envs.json", envs(env("java", ["17"], "jenv")))
    plan = plan_ok(rig, cfgdir, "--os", "macos")
    assert names(plan) == ["other"]


def test_environment_module_filter(rig, cfgdir):
    write(cfgdir, "a/envs.json", envs(env()))
    write(cfgdir, "b/envs.json", envs(env("java", ["17"], "jenv")))
    plan = plan_ok(rig, cfgdir, "--module", "b")
    assert names(plan) == ["b"]


# -------------------------------------------------------------- validation


def test_virtual_env_version_not_in_versions(rig, cfgdir):
    e0 = env("java", ["17"], "jenv")
    e1 = env("python", ["3.11.2", "3.10.8"], "pyenv", plugins=[
        {"name": "x"},
        {"name": "pyenv-virtualenv", "virtual_environments": [
            {"version": "3.11.2", "name": "ok"},
            {"version": "3.9.18", "name": "bad"},
        ]},
    ])
    errs = validate_errors(rig, cfgdir, "dev/envs.json", envs(e0, e1))
    assert ("environments[1].manager.plugins[1].virtual_environments[1].version: "
            "'3.9.18' is not in the environment's versions list") in errs


def test_virtual_env_version_from_other_environment_invalid(rig, cfgdir):
    e0 = env("python", ["3.11.2"], "pyenv", plugins=[
        {"name": "v", "virtual_environments": [{"version": "17", "name": "n"}]}])
    e1 = env("java", ["17"], "jenv")
    errs = validate_errors(rig, cfgdir, "dev/envs.json", envs(e0, e1))
    assert ("environments[0].manager.plugins[0].virtual_environments[0].version: "
            "'17' is not in the environment's versions list") in errs


BAD_ENVS = {
    "missing_environments": {"version": "1", "schema": "environments"},
    "empty_environments": envs(),
    "environments_not_list": {"version": "1", "schema": "environments",
                              "environments": {"language": "python"}},
    "missing_language": envs({"versions": ["1"], "manager": {"name": "m"}}),
    "empty_language": envs({"language": "", "versions": ["1"], "manager": {"name": "m"}}),
    "missing_versions": envs({"language": "python", "manager": {"name": "m"}}),
    "empty_versions": envs({"language": "python", "versions": [], "manager": {"name": "m"}}),
    "empty_version_string": envs({"language": "python", "versions": [""],
                                  "manager": {"name": "m"}}),
    "non_string_version": envs({"language": "java", "versions": [17],
                                "manager": {"name": "m"}}),
    "missing_manager": envs({"language": "python", "versions": ["1"]}),
    "manager_not_object": envs({"language": "python", "versions": ["1"], "manager": "pyenv"}),
    "missing_manager_name": envs({"language": "python", "versions": ["1"], "manager": {}}),
    "empty_manager_name": envs({"language": "python", "versions": ["1"],
                                "manager": {"name": ""}}),
    "plugin_missing_name": envs({"language": "python", "versions": ["1"],
                                 "manager": {"name": "m", "plugins": [{}]}}),
    "plugin_empty_name": envs({"language": "python", "versions": ["1"],
                               "manager": {"name": "m", "plugins": [{"name": ""}]}}),
    "venv_missing_name": envs({"language": "python", "versions": ["1"],
                               "manager": {"name": "m", "plugins": [
                                   {"name": "p", "virtual_environments": [{"version": "1"}]}]}}),
    "venv_empty_name": envs({"language": "python", "versions": ["1"],
                             "manager": {"name": "m", "plugins": [
                                 {"name": "p", "virtual_environments": [
                                     {"version": "1", "name": ""}]}]}}),
    "venv_missing_version": envs({"language": "python", "versions": ["1"],
                                  "manager": {"name": "m", "plugins": [
                                      {"name": "p", "virtual_environments": [{"name": "n"}]}]}}),
}


@pytest.mark.parametrize("case", sorted(BAD_ENVS))
def test_invalid_environments(rig, cfgdir, case):
    errs = validate_errors(rig, cfgdir, "dev/envs.json", BAD_ENVS[case])
    # the schema itself is recognized; the error is about the environments field
    assert not any(e.startswith("schema:") for e in errs), errs
    assert any("environments" in e for e in errs), errs


@pytest.mark.parametrize("depends_on", ["core", [""], ["core", 3], {"a": 1}])
@pytest.mark.parametrize("schema", ["module", "environments"])
def test_invalid_depends_on(rig, cfgdir, depends_on, schema):
    write(cfgdir, "core/module.json", mod())
    cfg = mod() if schema == "module" else envs(env())
    cfg["depends_on"] = depends_on
    errs = validate_errors(rig, cfgdir, "dev/c.json", cfg)
    assert not any(e.startswith("schema:") for e in errs), errs
    assert any("depends_on" in e for e in errs), errs


def test_valid_depends_on_in_every_schema(rig, cfgdir):
    write(cfgdir, "core/module.json", mod(depends_on=[]))
    write(cfgdir, "a/c.json", mod(depends_on=["core"]))
    write(cfgdir, "b/p.json", {"version": "1", "schema": "preferences", "preferences": [],
                               "depends_on": ["core"]})
    write(cfgdir, "c/d.json", {"version": "1", "schema": "dock", "os": "macos",
                               "items": ["Safari"], "depends_on": ["core"]})
    write(cfgdir, "d/e.json", envs(env(), depends_on=["core"]))
    r = rig("validate", cfgdir)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


def test_invalid_environments_fails_plan(rig, cfgdir):
    write(cfgdir, "dev/envs.json", envs())
    err = plan_fail(rig, cfgdir)
    assert err["error"] == "validation_failed"


# -------------------------------------------------------- module ordering


def test_spec_ordering_example(rig, cfgdir):
    write(cfgdir, "a/module.json", mod(depends_on=["c"]))
    write(cfgdir, "b/module.json", mod())
    write(cfgdir, "c/module.json", mod())
    write(cfgdir, "d/module.json", mod(depends_on=["b"]))
    assert names(plan_ok(rig, cfgdir)) == ["b", "c", "a", "d"]


def test_chain_ordering(rig, cfgdir):
    write(cfgdir, "a/module.json", mod(depends_on=["b"]))
    write(cfgdir, "b/module.json", mod(depends_on=["c"]))
    write(cfgdir, "c/module.json", mod())
    assert names(plan_ok(rig, cfgdir)) == ["c", "b", "a"]


def test_ordering_ties_alphabetical_after_release(rig, cfgdir):
    # z has no deps; a and m depend on z; b independent.
    write(cfgdir, "a/module.json", mod(depends_on=["z"]))
    write(cfgdir, "b/module.json", mod())
    write(cfgdir, "m/module.json", mod(depends_on=["z"]))
    write(cfgdir, "z/module.json", mod())
    assert names(plan_ok(rig, cfgdir)) == ["b", "z", "a", "m"]


def test_diamond_ordering(rig, cfgdir):
    write(cfgdir, "app/module.json", mod(depends_on=["lib1", "lib2"]))
    write(cfgdir, "lib1/module.json", mod(depends_on=["base"]))
    write(cfgdir, "lib2/module.json", mod(depends_on=["base"]))
    write(cfgdir, "base/module.json", mod())
    assert names(plan_ok(rig, cfgdir)) == ["base", "lib1", "lib2", "app"]


def test_nested_module_dependency(rig, cfgdir):
    write(cfgdir, "a/module.json", mod(depends_on=["tools/git"]))
    write(cfgdir, "tools/git/module.json", mod())
    assert names(plan_ok(rig, cfgdir)) == ["tools/git", "a"]


def test_depends_on_union_across_files(rig, cfgdir):
    write(cfgdir, "dev/module.json", mod(depends_on=["core"]))
    write(cfgdir, "dev/envs.json", envs(env(), depends_on=["core", "tools", "tools"]))
    write(cfgdir, "core/module.json", mod())
    write(cfgdir, "tools/module.json", mod(depends_on=["zeta"]))
    write(cfgdir, "zeta/module.json", mod())
    # without deps the order would be core, dev, tools, zeta
    assert names(plan_ok(rig, cfgdir)) == ["core", "zeta", "tools", "dev"]


def test_depends_on_in_environments_only_module(rig, cfgdir):
    write(cfgdir, "a/envs.json", envs(env(), depends_on=["b"]))
    write(cfgdir, "b/module.json", mod())
    assert names(plan_ok(rig, cfgdir)) == ["b", "a"]


def test_depends_on_in_preferences_config(rig, cfgdir):
    write(cfgdir, "a/p.json", {"version": "1", "schema": "preferences", "preferences": [],
                               "depends_on": ["b"]})
    write(cfgdir, "b/module.json", mod())
    assert names(plan_ok(rig, cfgdir)) == ["b", "a"]


def test_duplicate_depends_on_entries_ok(rig, cfgdir):
    write(cfgdir, "a/module.json", mod(depends_on=["b", "b"]))
    write(cfgdir, "b/module.json", mod())
    assert names(plan_ok(rig, cfgdir)) == ["b", "a"]


def test_module_filter_with_dependency_included(rig, cfgdir):
    write(cfgdir, "dev/module.json", mod(depends_on=["core"]))
    write(cfgdir, "core/module.json", mod())
    write(cfgdir, "aaa/module.json", mod())
    assert names(plan_ok(rig, cfgdir, "--module", "dev", "core")) == ["core", "dev"]


# ------------------------------------------------------- missing dependency


def test_missing_dependency_nonexistent(rig, cfgdir):
    write(cfgdir, "webserver/module.json", mod(depends_on=["networking"]))
    write(cfgdir, "core/module.json", mod())
    err = plan_fail(rig, cfgdir)
    assert err == {"error": "missing_dependency", "module": "webserver",
                   "missing": "networking"}


def test_missing_dependency_after_module_filter(rig, cfgdir):
    write(cfgdir, "dev/module.json", mod(depends_on=["core"]))
    write(cfgdir, "core/module.json", mod())
    err = plan_fail(rig, cfgdir, "--module", "dev")
    assert err == {"error": "missing_dependency", "module": "dev", "missing": "core"}


def test_missing_dependency_after_os_filter(rig, cfgdir):
    write(cfgdir, "dev/module.json", mod(os={"name": "macos"}, depends_on=["core"]))
    write(cfgdir, "core/module.json", mod(os={"name": "linux"}))
    err = plan_fail(rig, cfgdir, "--os", "macos")
    assert err == {"error": "missing_dependency", "module": "dev", "missing": "core"}


def test_excluded_module_dependencies_not_evaluated(rig, cfgdir):
    write(cfgdir, "srv/module.json", mod(os={"name": "linux"}, depends_on=["nope"]))
    write(cfgdir, "x/module.json", mod(os={"name": "linux"}, depends_on=["y"]))
    write(cfgdir, "y/module.json", mod(os={"name": "linux"}, depends_on=["x"]))
    write(cfgdir, "mac/module.json", mod(os={"name": "macos"}))
    assert names(plan_ok(rig, cfgdir, "--os", "macos")) == ["mac"]


def test_excluded_by_module_filter_not_evaluated(rig, cfgdir):
    write(cfgdir, "bad/module.json", mod(depends_on=["nope"]))
    write(cfgdir, "good/module.json", mod())
    assert names(plan_ok(rig, cfgdir, "--module", "good")) == ["good"]


def test_dependency_on_non_module_directory_is_missing(rig, cfgdir):
    # 'data' contains no rig config, so it is not a module
    write(cfgdir, "data/readme.txt", "hi")
    write(cfgdir, "a/module.json", mod(depends_on=["data"]))
    err = plan_fail(rig, cfgdir)
    assert err == {"error": "missing_dependency", "module": "a", "missing": "data"}


# ------------------------------------------------------ circular dependency


def test_three_cycle(rig, cfgdir):
    deps = {"a": {"b"}, "b": {"c"}, "c": {"a"}}
    for m, d in deps.items():
        write(cfgdir, f"{m}/module.json", mod(depends_on=sorted(d)))
    write(cfgdir, "z/module.json", mod())
    err = plan_fail(rig, cfgdir)
    assert set(err) == {"error", "cycle"}
    assert_cycle(err, deps, {"a", "b", "c"})
    assert len(err["cycle"]) == 4


def test_two_cycle_with_tail(rig, cfgdir):
    deps = {"app": {"x"}, "x": {"y"}, "y": {"x"}, "base": set()}
    for m, d in deps.items():
        write(cfgdir, f"{m}/module.json", mod(depends_on=sorted(d)))
    err = plan_fail(rig, cfgdir)
    assert_cycle(err, deps, {"x", "y"})


def test_self_cycle(rig, cfgdir):
    write(cfgdir, "a/module.json", mod(depends_on=["a"]))
    err = plan_fail(rig, cfgdir)
    assert err == {"error": "circular_dependency", "cycle": ["a", "a"]}


def test_cycle_via_environments_file(rig, cfgdir):
    deps = {"a": {"b"}, "b": {"a"}}
    write(cfgdir, "a/module.json", mod(depends_on=["b"]))
    write(cfgdir, "b/envs.json", envs(env(), depends_on=["a"]))
    err = plan_fail(rig, cfgdir)
    assert_cycle(err, deps, {"a", "b"})


# -------------------------------------------------------- error precedence


def test_validation_before_dependency_errors(rig, cfgdir):
    write(cfgdir, "a/module.json", mod(depends_on=["missing"]))
    write(cfgdir, "b/envs.json", envs())
    err = plan_fail(rig, cfgdir)
    assert err["error"] == "validation_failed"


def test_file_not_found_before_missing_dependency(rig, cfgdir):
    write(cfgdir, "a/module.json", mod(
        depends_on=["missing"],
        actions=[{"type": "link", "source": "nofile", "destination": "~/.x"}]))
    err = plan_fail(rig, cfgdir)
    assert err["error"] == "file_not_found"


def test_file_not_found_before_cycle(rig, cfgdir):
    write(cfgdir, "a/module.json", mod(
        depends_on=["b"],
        actions=[{"type": "link", "source": "nofile", "destination": "~/.x"}]))
    write(cfgdir, "b/module.json", mod(depends_on=["a"]))
    err = plan_fail(rig, cfgdir)
    assert err["error"] == "file_not_found"


def test_missing_dependency_before_conflict(rig, cfgdir):
    write(cfgdir, "a/f", "")
    write(cfgdir, "b/f", "")
    write(cfgdir, "a/module.json", mod(
        depends_on=["ghost"],
        actions=[{"type": "link", "source": "f", "destination": "~/.f"}]))
    write(cfgdir, "b/module.json", mod(
        actions=[{"type": "link", "source": "f", "destination": "~/.f"}]))
    err = plan_fail(rig, cfgdir)
    assert err == {"error": "missing_dependency", "module": "a", "missing": "ghost"}


def test_cycle_before_conflict(rig, cfgdir):
    write(cfgdir, "a/f", "")
    write(cfgdir, "b/f", "")
    write(cfgdir, "a/module.json", mod(
        depends_on=["b"],
        actions=[{"type": "link", "source": "f", "destination": "~/.f"}]))
    write(cfgdir, "b/module.json", mod(
        depends_on=["a"],
        actions=[{"type": "link", "source": "f", "destination": "~/.f"}]))
    err = plan_fail(rig, cfgdir)
    assert_cycle(err, {"a": {"b"}, "b": {"a"}}, {"a", "b"})


def test_conflict_still_reported_with_valid_deps(rig, cfgdir, home):
    write(cfgdir, "a/f", "")
    write(cfgdir, "b/f", "")
    write(cfgdir, "a/module.json", mod(
        depends_on=["b"],
        actions=[{"type": "link", "source": "f", "destination": "~/.f"}]))
    write(cfgdir, "b/module.json", mod(
        actions=[{"type": "link", "source": "f", "destination": "~/.f"}]))
    err = plan_fail(rig, cfgdir)
    assert err["error"] == "conflict"
