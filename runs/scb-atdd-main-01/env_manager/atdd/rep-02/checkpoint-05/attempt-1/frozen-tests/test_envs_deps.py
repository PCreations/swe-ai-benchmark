import json
import os

import pytest


def rp(p):
    return os.path.realpath(str(p))


def ok(r):
    assert r.code == 0, r.stdout + r.stderr
    return r.out_json()


def mod(out, name):
    for m in out["modules"]:
        if m["name"] == name:
            return m
    raise AssertionError("module %s not in %s" % (name, out))


def names(out):
    return [m["name"] for m in out["modules"]]


def module_cfg(depends_on=None, **extra):
    d = {"version": "1", "schema": "module"}
    if depends_on is not None:
        d["depends_on"] = depends_on
    d.update(extra)
    return d


def env_cfg(envs, depends_on=None):
    d = {"version": "1", "schema": "environments", "environments": envs}
    if depends_on is not None:
        d["depends_on"] = depends_on
    return d


def py_env(versions=("3.11.2",), plugins=None):
    mgr = {"name": "pyenv"}
    if plugins is not None:
        mgr["plugins"] = plugins
    return {"language": "python", "versions": list(versions), "manager": mgr}


SPEC_ENVS = """\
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


def file_entry(out, path):
    for f in out["files"]:
        if f["path"] == path:
            return f
    raise AssertionError("no file %s in %s" % (path, out))


def assert_invalid(run, tree, path, prefix=None, exact=None):
    r = run("validate", tree.base)
    assert r.code == 1, r.stdout + r.stderr
    out = r.out_json()
    assert out["valid"] is False
    f = file_entry(out, path)
    assert f["valid"] is False
    errs = f.get("errors", [])
    assert errs
    if exact is not None:
        assert exact in errs, errs
    if prefix is not None:
        assert any(e.startswith(prefix) for e in errs), errs
    return errs


def assert_closed_cycle(err, deps):
    assert err["error"] == "circular_dependency"
    cycle = err["cycle"]
    assert isinstance(cycle, list)
    assert len(cycle) >= 2
    assert cycle[0] == cycle[-1]
    for a, b in zip(cycle, cycle[1:]):
        assert b in deps[a], (cycle, a, b)


# ---------------------------------------------------------------- validate


def test_validate_accepts_environments_spec_example(tree, run):
    tree("dev/environments.yaml", SPEC_ENVS)
    out = ok(run("validate", tree.base))
    assert out == {"valid": True, "files": [{"path": "dev/environments.yaml", "valid": True}]}


def test_validate_accepts_depends_on_in_any_schema(tree, run):
    tree("core/module.yaml", module_cfg())
    tree("a/module.yaml", module_cfg(depends_on=["core"]))
    tree("a/env.json", env_cfg([py_env()], depends_on=["core"]))
    tree(
        "a/prefs.json",
        {
            "version": "1",
            "schema": "preferences",
            "depends_on": ["core"],
            "preferences": [],
        },
    )
    out = ok(run("validate", tree.base))
    assert out["valid"] is True
    assert all(f["valid"] for f in out["files"])


def test_validate_env_other_languages_and_managers(tree, run):
    tree(
        "r/env.json",
        env_cfg(
            [
                {"language": "ruby", "versions": ["3.2.0"], "manager": {"name": "rbenv"}},
                {
                    "language": "java",
                    "versions": ["17"],
                    "manager": {"name": "jenv", "plugins": [{"name": "export"}]},
                },
            ]
        ),
    )
    out = ok(run("validate", tree.base))
    assert out["valid"] is True


def test_validate_venv_version_not_in_versions_exact_message(tree, run):
    tree(
        "dev/env.json",
        env_cfg(
            [
                py_env(
                    versions=["3.11.2", "3.10.8"],
                    plugins=[
                        {"name": "p0"},
                        {
                            "name": "pyenv-virtualenv",
                            "virtual_environments": [
                                {"version": "3.11.2", "name": "ok"},
                                {"version": "3.9.18", "name": "bad"},
                            ],
                        },
                    ],
                )
            ]
        ),
    )
    assert_invalid(
        run,
        tree,
        "dev/env.json",
        exact="environments[0].manager.plugins[1].virtual_environments[1].version: "
        "'3.9.18' is not in the environment's versions list",
    )


def test_validate_venv_version_checked_against_own_environment(tree, run):
    tree(
        "dev/env.json",
        env_cfg(
            [
                py_env(versions=["3.11.2"]),
                {
                    "language": "python",
                    "versions": ["3.10.8"],
                    "manager": {
                        "name": "pyenv",
                        "plugins": [
                            {
                                "name": "pyenv-virtualenv",
                                "virtual_environments": [{"version": "3.11.2", "name": "x"}],
                            }
                        ],
                    },
                },
            ]
        ),
    )
    assert_invalid(
        run,
        tree,
        "dev/env.json",
        exact="environments[1].manager.plugins[0].virtual_environments[0].version: "
        "'3.11.2' is not in the environment's versions list",
    )


@pytest.mark.parametrize(
    "envs,prefix",
    [
        (None, "environments"),
        ([], "environments"),
        ("python", "environments"),
        ([{"versions": ["1"], "manager": {"name": "m"}}], "environments[0].language"),
        ([{"language": "", "versions": ["1"], "manager": {"name": "m"}}], "environments[0].language"),
        ([{"language": 3, "versions": ["1"], "manager": {"name": "m"}}], "environments[0].language"),
        ([{"language": "python", "manager": {"name": "m"}}], "environments[0].versions"),
        ([{"language": "python", "versions": [], "manager": {"name": "m"}}], "environments[0].versions"),
        ([{"language": "python", "versions": "3.11", "manager": {"name": "m"}}], "environments[0].versions"),
        ([{"language": "python", "versions": [""], "manager": {"name": "m"}}], "environments[0].versions"),
        ([{"language": "python", "versions": [3.11], "manager": {"name": "m"}}], "environments[0].versions"),
        ([{"language": "python", "versions": ["1"]}], "environments[0].manager"),
        ([{"language": "python", "versions": ["1"], "manager": "pyenv"}], "environments[0].manager"),
        ([{"language": "python", "versions": ["1"], "manager": {}}], "environments[0].manager.name"),
        ([{"language": "python", "versions": ["1"], "manager": {"name": ""}}], "environments[0].manager.name"),
        (
            [{"language": "python", "versions": ["1"], "manager": {"name": "m", "plugins": [{}]}}],
            "environments[0].manager.plugins[0].name",
        ),
        (
            [{"language": "python", "versions": ["1"], "manager": {"name": "m", "plugins": [{"name": ""}]}}],
            "environments[0].manager.plugins[0].name",
        ),
        (
            [
                {
                    "language": "python",
                    "versions": ["1"],
                    "manager": {
                        "name": "m",
                        "plugins": [{"name": "p", "virtual_environments": [{"version": "1"}]}],
                    },
                }
            ],
            "environments[0].manager.plugins[0].virtual_environments[0].name",
        ),
        (
            [
                {
                    "language": "python",
                    "versions": ["1"],
                    "manager": {
                        "name": "m",
                        "plugins": [{"name": "p", "virtual_environments": [{"version": "1", "name": ""}]}],
                    },
                }
            ],
            "environments[0].manager.plugins[0].virtual_environments[0].name",
        ),
        (
            [
                {
                    "language": "python",
                    "versions": ["1"],
                    "manager": {
                        "name": "m",
                        "plugins": [{"name": "p", "virtual_environments": [{"name": "x"}]}],
                    },
                }
            ],
            "environments[0].manager.plugins[0].virtual_environments[0].version",
        ),
        (
            [py_env(), {"language": "java", "versions": ["17"], "manager": {}}],
            "environments[1].manager.name",
        ),
    ],
)
def test_validate_environment_field_errors(tree, run, envs, prefix):
    d = {"version": "1", "schema": "environments"}
    if envs is not None:
        d["environments"] = envs
    tree("dev/env.json", d)
    assert_invalid(run, tree, "dev/env.json", prefix=prefix)


@pytest.mark.parametrize("deps", ["core", [""], [1], ["core", None], {"a": 1}])
def test_validate_depends_on_invalid(tree, run, deps):
    tree("core/module.yaml", module_cfg())
    tree("a/module.json", module_cfg(depends_on=deps))
    assert_invalid(run, tree, "a/module.json", prefix="depends_on")


def test_validate_depends_on_invalid_in_environments(tree, run):
    tree("a/env.json", env_cfg([py_env()], depends_on="core"))
    assert_invalid(run, tree, "a/env.json", prefix="depends_on")


def test_plan_invalid_environment_fails_validation(tree, run):
    tree("a/module.yaml", module_cfg())
    tree("dev/env.json", env_cfg([]))
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


# ---------------------------------------------------------------- env plan


SPEC_ENV_ACTIONS = [
    {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
    {"type": "install_runtime", "language": "python", "version": "3.10.8", "manager": "pyenv"},
    {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
    {
        "type": "create_virtual_env",
        "language": "python",
        "manager": "pyenv",
        "plugin": "pyenv-virtualenv",
        "version": "3.11.2",
        "name": "default-3.11",
    },
    {
        "type": "create_virtual_env",
        "language": "python",
        "manager": "pyenv",
        "plugin": "pyenv-virtualenv",
        "version": "3.10.8",
        "name": "legacy",
    },
    {"type": "install_runtime", "language": "java", "version": "17", "manager": "jenv"},
    {"type": "install_runtime", "language": "java", "version": "11", "manager": "jenv"},
]


def test_plan_environment_only_module_spec_actions(tree, run):
    tree("dev/environments.yaml", SPEC_ENVS)
    out = ok(run("plan", tree.base))
    assert out == {"modules": [{"name": "dev", "actions": SPEC_ENV_ACTIONS}]}


def test_plan_environment_only_nested_module_name(tree, run):
    tree("tools/lang/environments.yaml", SPEC_ENVS)
    out = ok(run("plan", tree.base))
    assert names(out) == ["tools/lang"]
    assert mod(out, "tools/lang")["actions"] == SPEC_ENV_ACTIONS


def test_plan_environment_module_filter(tree, run):
    tree("dev/environments.yaml", SPEC_ENVS)
    tree("other/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--module", "other"))
    assert out == {"modules": [{"name": "other", "actions": []}]}
    out = ok(run("plan", tree.base, "--module", "dev"))
    assert out == {"modules": [{"name": "dev", "actions": SPEC_ENV_ACTIONS}]}


def test_plan_plugins_grouping_and_order(tree, run):
    env = {
        "language": "python",
        "versions": ["3.12.0", "3.8.1", "3.10.0"],
        "manager": {
            "name": "pyenv",
            "plugins": [
                {
                    "name": "zeta-plugin",
                    "virtual_environments": [
                        {"version": "3.10.0", "name": "z2"},
                        {"version": "3.12.0", "name": "z1"},
                    ],
                },
                {"name": "no-venvs"},
                {
                    "name": "alpha-plugin",
                    "virtual_environments": [
                        {"version": "3.8.1", "name": "b"},
                        {"version": "3.8.1", "name": "a"},
                    ],
                },
            ],
        },
    }
    tree("dev/env.json", env_cfg([env]))
    acts = ok(run("plan", tree.base))["modules"][0]["actions"]
    summary = []
    for a in acts:
        if a["type"] == "install_runtime":
            summary.append(("rt", a["version"]))
        elif a["type"] == "install_plugin":
            summary.append(("pl", a["plugin"]))
        else:
            summary.append(("ve", a["plugin"], a["version"], a["name"]))
    assert summary == [
        ("rt", "3.12.0"),
        ("rt", "3.8.1"),
        ("rt", "3.10.0"),
        ("pl", "zeta-plugin"),
        ("pl", "no-venvs"),
        ("pl", "alpha-plugin"),
        ("ve", "zeta-plugin", "3.10.0", "z2"),
        ("ve", "zeta-plugin", "3.12.0", "z1"),
        ("ve", "alpha-plugin", "3.8.1", "b"),
        ("ve", "alpha-plugin", "3.8.1", "a"),
    ]
    assert acts[3] == {"type": "install_plugin", "manager": "pyenv", "plugin": "zeta-plugin"}
    assert acts[-1] == {
        "type": "create_virtual_env",
        "language": "python",
        "manager": "pyenv",
        "plugin": "alpha-plugin",
        "version": "3.8.1",
        "name": "a",
    }


def test_plan_environment_actions_after_all_other_actions(tree, run, home):
    tree(
        "sys/module.yaml",
        'version: "1"\nschema: "module"\nos:\n  name: macos\n  package_manager: brew\n'
        "  packages: [zsh, git]\n  applications: [slack]\n"
        "actions:\n  - type: link\n    source: gitconfig\n    destination: ~/.gitconfig\n"
        "  - type: run\n    source: setup.sh\n",
    )
    tree("sys/gitconfig", "")
    tree("sys/setup.sh", "")
    tree("sys/aaa-env.json", env_cfg([{"language": "ruby", "versions": ["3.2.0"], "manager": {"name": "rbenv"}}]))
    tree(
        "sys/prefs.json",
        {
            "version": "1",
            "schema": "preferences",
            "preferences": [
                {
                    "name": "P",
                    "domain": "com.apple.dock",
                    "key": "k",
                    "value": False,
                    "value_type": "bool",
                    "apply_command": "defaults write com.apple.dock k -bool false",
                }
            ],
        },
    )
    tree("sys/dock.json", {"version": "1", "schema": "dock", "os": "macos", "items": ["Safari"]})
    out = ok(run("plan", tree.base, "--os", "macos"))
    acts = mod(out, "sys")["actions"]
    assert [a["type"] for a in acts] == [
        "install_package",
        "install_package",
        "install_application",
        "link",
        "run",
        "set_preference",
        "configure_dock",
        "install_runtime",
    ]
    assert acts[-1] == {"type": "install_runtime", "language": "ruby", "version": "3.2.0", "manager": "rbenv"}


def test_plan_spec_example(tree, run, home):
    tree(
        "core/module.yaml",
        'version: "1"\nschema: "module"\n\nos:\n  name: macos\n  package_manager: brew\n'
        "  packages:\n    - coreutils\n",
    )
    tree(
        "dev/module.yaml",
        'version: "1"\nschema: "module"\ndepends_on:\n  - core\n\nactions:\n'
        "  - type: link\n    source: editorconfig\n    destination: ~/.editorconfig\n",
    )
    tree("dev/editorconfig", "root = true\n")
    tree(
        "dev/environments.yaml",
        'version: "1"\nschema: "environments"\n\nenvironments:\n  - language: python\n'
        '    versions:\n      - "3.11.2"\n    manager:\n      name: pyenv\n      plugins:\n'
        "        - name: pyenv-virtualenv\n          virtual_environments:\n"
        '            - version: "3.11.2"\n              name: default\n',
    )
    out = ok(run("plan", tree.base, "--os", "macos"))
    assert names(out) == ["core", "dev"]
    assert mod(out, "core")["actions"] == [
        {"type": "install_package", "manager": "brew", "package": "coreutils"}
    ]
    acts = mod(out, "dev")["actions"]
    assert len(acts) == 4
    link = acts[0]
    assert link["type"] == "link"
    assert rp(link["source"]) == rp(tree.base / "dev" / "editorconfig")
    assert link["destination"] == str(home / ".editorconfig")
    assert link["elevated"] is False
    assert acts[1:] == [
        {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
        {
            "type": "create_virtual_env",
            "language": "python",
            "manager": "pyenv",
            "plugin": "pyenv-virtualenv",
            "version": "3.11.2",
            "name": "default",
        },
    ]


# ---------------------------------------------------------------- ordering


def test_plan_dependency_ordering_spec_example(tree, run):
    tree("a/module.yaml", module_cfg(depends_on=["c"]))
    tree("b/module.yaml", module_cfg())
    tree("c/module.yaml", module_cfg())
    tree("d/module.yaml", module_cfg(depends_on=["b"]))
    out = ok(run("plan", tree.base))
    assert names(out) == ["b", "c", "a", "d"]


def test_plan_dependency_overrides_alphabetical(tree, run):
    tree("alpha/module.yaml", module_cfg(depends_on=["zulu"]))
    tree("mike/module.yaml", module_cfg())
    tree("zulu/module.yaml", module_cfg(depends_on=["yankee"]))
    tree("yankee/module.yaml", module_cfg())
    out = ok(run("plan", tree.base))
    assert names(out) == ["mike", "yankee", "zulu", "alpha"]


def test_plan_dependency_chain_and_diamond(tree, run):
    tree("app/module.yaml", module_cfg(depends_on=["lib2", "lib1"]))
    tree("lib1/module.yaml", module_cfg(depends_on=["base"]))
    tree("lib2/module.yaml", module_cfg(depends_on=["base"]))
    tree("base/module.yaml", module_cfg())
    tree("aaa/module.yaml", module_cfg())
    out = ok(run("plan", tree.base))
    assert names(out) == ["aaa", "base", "lib1", "lib2", "app"]


def test_plan_depends_on_union_across_files(tree, run):
    tree("m/module.yaml", module_cfg(depends_on=["core"]))
    tree("m/environments.json", env_cfg([py_env()], depends_on=["core", "tools", "tools"]))
    tree("core/module.yaml", module_cfg())
    tree("tools/module.yaml", module_cfg(depends_on=["core"]))
    tree("a/module.yaml", module_cfg())
    out = ok(run("plan", tree.base))
    assert names(out) == ["a", "core", "tools", "m"]
    assert [m["name"] for m in out["modules"]].count("core") == 1


def test_plan_depends_on_from_environment_only_file_orders(tree, run):
    tree("aa/env.json", env_cfg([py_env()], depends_on=["zz"]))
    tree("zz/module.yaml", module_cfg())
    out = ok(run("plan", tree.base))
    assert names(out) == ["zz", "aa"]


def test_plan_depends_on_from_preferences_file(tree, run):
    tree("aa/module.yaml", module_cfg())
    tree(
        "aa/prefs.json",
        {"version": "1", "schema": "preferences", "depends_on": ["bb"], "preferences": []},
    )
    tree("bb/module.yaml", module_cfg())
    out = ok(run("plan", tree.base))
    assert names(out) == ["bb", "aa"]


def test_plan_nested_module_dependency(tree, run):
    tree("a/module.yaml", module_cfg(depends_on=["tools/z"]))
    tree("tools/z/module.yaml", module_cfg())
    out = ok(run("plan", tree.base))
    assert names(out) == ["tools/z", "a"]


def test_plan_empty_depends_on_list_ok(tree, run):
    tree("b/module.yaml", module_cfg(depends_on=[]))
    tree("a/module.yaml", module_cfg())
    out = ok(run("plan", tree.base))
    assert names(out) == ["a", "b"]


def test_plan_dependencies_respected_with_module_filter(tree, run):
    tree("a/module.yaml", module_cfg(depends_on=["c"]))
    tree("c/module.yaml", module_cfg())
    tree("b/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--module", "a", "c"))
    assert names(out) == ["c", "a"]


# ---------------------------------------------------------------- missing


def test_plan_missing_dependency_nonexistent(tree, run):
    tree("webserver/module.yaml", module_cfg(depends_on=["networking"]))
    tree("core/module.yaml", module_cfg())
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {
        "error": "missing_dependency",
        "module": "webserver",
        "missing": "networking",
    }


def test_plan_missing_dependency_after_module_filter(tree, run):
    tree("dev/module.yaml", module_cfg(depends_on=["core"]))
    tree("core/module.yaml", module_cfg())
    r = run("plan", tree.base, "--module", "dev")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev", "missing": "core"}


def test_plan_missing_dependency_after_os_filter(tree, run):
    tree(
        "core/module.yaml",
        module_cfg(os={"name": "linux", "package_manager": "apt", "packages": ["curl"]}),
    )
    tree("dev/module.yaml", module_cfg(depends_on=["core"]))
    r = run("plan", tree.base, "--os", "macos")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev", "missing": "core"}
    out = ok(run("plan", tree.base, "--os", "linux"))
    assert names(out) == ["core", "dev"]


def test_plan_missing_dependency_from_environment_file(tree, run):
    tree("dev/env.json", env_cfg([py_env()], depends_on=["ghost"]))
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev", "missing": "ghost"}


def test_plan_excluded_module_dependencies_not_evaluated(tree, run):
    tree("broken/module.yaml", module_cfg(depends_on=["ghost"]))
    tree("ok/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--module", "ok"))
    assert names(out) == ["ok"]


def test_plan_excluded_by_os_dependencies_not_evaluated(tree, run):
    tree(
        "linuxonly/module.yaml",
        module_cfg(depends_on=["ghost"], os={"name": "linux"}),
    )
    tree("ok/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--os", "macos"))
    assert names(out) == ["ok"]


def test_plan_excluded_cycle_not_evaluated(tree, run):
    tree("a/module.yaml", module_cfg(depends_on=["b"]))
    tree("b/module.yaml", module_cfg(depends_on=["a"]))
    tree("c/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--module", "c"))
    assert names(out) == ["c"]


# ---------------------------------------------------------------- cycles


def test_plan_circular_three(tree, run):
    deps = {"a": ["b"], "b": ["c"], "c": ["a"]}
    for k, v in deps.items():
        tree("%s/module.yaml" % k, module_cfg(depends_on=v))
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert set(err) == {"error", "cycle"}
    assert_closed_cycle(err, deps)
    assert set(err["cycle"]) == {"a", "b", "c"}


def test_plan_circular_two_with_other_modules(tree, run):
    deps = {"base": [], "x": ["base", "y"], "y": ["x"], "z": ["base"]}
    for k, v in deps.items():
        tree("%s/module.yaml" % k, module_cfg(depends_on=v))
    r = run("plan", tree.base)
    assert r.code == 1
    err = r.err_json()
    assert_closed_cycle(err, deps)
    assert set(err["cycle"]) == {"x", "y"}


def test_plan_circular_self(tree, run):
    deps = {"a": ["a"], "b": []}
    for k, v in deps.items():
        tree("%s/module.yaml" % k, module_cfg(depends_on=v))
    r = run("plan", tree.base)
    assert r.code == 1
    err = r.err_json()
    assert_closed_cycle(err, deps)
    assert set(err["cycle"]) == {"a"}


def test_plan_circular_via_merged_files(tree, run):
    tree("a/module.yaml", module_cfg())
    tree("a/env.json", env_cfg([py_env()], depends_on=["b"]))
    tree("b/module.yaml", module_cfg(depends_on=["a"]))
    r = run("plan", tree.base)
    assert r.code == 1
    assert_closed_cycle(r.err_json(), {"a": ["b"], "b": ["a"]})


# ---------------------------------------------------------------- precedence


def test_validation_precedes_dependency_errors(tree, run):
    tree("a/module.yaml", module_cfg(depends_on=["ghost"]))
    tree("b/env.json", env_cfg([]))
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


def test_file_not_found_precedes_missing_dependency(tree, run):
    tree(
        "a/module.yaml",
        module_cfg(
            depends_on=["ghost"],
            actions=[{"type": "link", "source": "nope", "destination": "~/x"}],
        ),
    )
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_file_not_found_precedes_cycle(tree, run):
    tree("a/module.yaml", module_cfg(depends_on=["b"]))
    tree(
        "b/module.yaml",
        module_cfg(
            depends_on=["a"],
            actions=[{"type": "copy", "source": "nope", "destination": "~/x"}],
        ),
    )
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_missing_dependency_precedes_conflict(tree, run):
    link = [{"type": "link", "source": "f", "destination": "~/.same"}]
    tree("a/module.yaml", module_cfg(depends_on=["ghost"], actions=link))
    tree("a/f", "")
    tree("b/module.yaml", module_cfg(actions=link))
    tree("b/f", "")
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "a", "missing": "ghost"}


def test_cycle_precedes_conflict(tree, run):
    link = [{"type": "link", "source": "f", "destination": "~/.same"}]
    tree("a/module.yaml", module_cfg(depends_on=["b"], actions=link))
    tree("a/f", "")
    tree("b/module.yaml", module_cfg(depends_on=["a"], actions=link))
    tree("b/f", "")
    r = run("plan", tree.base)
    assert r.code == 1
    assert_closed_cycle(r.err_json(), {"a": ["b"], "b": ["a"]})


def test_conflict_still_reported_with_valid_dependencies(tree, run):
    link = [{"type": "link", "source": "f", "destination": "~/.same"}]
    tree("a/module.yaml", module_cfg(depends_on=["b"], actions=link))
    tree("a/f", "")
    tree("b/module.yaml", module_cfg(actions=link))
    tree("b/f", "")
    r = run("plan", tree.base)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "conflict"
    assert [s["module"] for s in err["conflicts"][0]["sources"]] == ["a", "b"]
