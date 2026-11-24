"""Checkpoint: environments schema, depends_on, dependency-aware module ordering."""
import pytest

from conftest import run_rig, write


def module(root, name, cfg=None, files=(), cfg_name="module.json"):
    d = root / name
    full = {"version": "1", "schema": "module"}
    full.update(cfg or {})
    write(d / cfg_name, full)
    for f in files:
        write(d / f, "content")
    return d


def envs(root, name, environments, extra=None, cfg_name="environments.json"):
    d = root / name
    cfg = {"version": "1", "schema": "environments", "environments": environments}
    if extra:
        cfg.update(extra)
    write(d / cfg_name, cfg)
    return d


PY_ENV = {
    "language": "python",
    "versions": ["3.11.2", "3.10.8"],
    "manager": {
        "name": "pyenv",
        "plugins": [
            {
                "name": "pyenv-virtualenv",
                "virtual_environments": [
                    {"version": "3.11.2", "name": "default-3.11"},
                    {"version": "3.10.8", "name": "legacy"},
                ],
            }
        ],
    },
}
JAVA_ENV = {"language": "java", "versions": ["17", "11"], "manager": {"name": "jenv"}}


def plan_ok(args, home):
    r = run_rig(["plan"] + [str(a) for a in args], home)
    assert r.code == 0, r.stderr
    return r.out_json()


def plan_err(args, home):
    r = run_rig(["plan"] + [str(a) for a in args], home)
    assert r.code == 1, r.stdout
    assert r.stdout.strip() == "" or r.stdout.strip() != "", None
    return r.err_json()


def names(data):
    return [m["name"] for m in data["modules"]]


def validate(root, home):
    r = run_rig(["validate", root], home)
    return r


def file_errors(root, home, path):
    r = validate(root, home)
    assert r.code == 1, r.stdout
    data = r.out_json()
    assert data["valid"] is False
    entry = [f for f in data["files"] if f["path"] == path][0]
    assert entry["valid"] is False
    return entry["errors"]


# ---------------------------------------------------------------- environments plan


def test_environments_only_directory_is_module(env):
    root, home = env
    envs(root, "dev", [JAVA_ENV])
    data = plan_ok([root], home)
    assert data == {
        "modules": [
            {
                "name": "dev",
                "actions": [
                    {"type": "install_runtime", "language": "java", "version": "17", "manager": "jenv"},
                    {"type": "install_runtime", "language": "java", "version": "11", "manager": "jenv"},
                ],
            }
        ]
    }


def test_environment_action_sequence_spec_example(env):
    root, home = env
    envs(root, "dev", [PY_ENV, JAVA_ENV])
    acts = plan_ok([root], home)["modules"][0]["actions"]
    assert acts == [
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


def test_environments_yaml_spec_example(env):
    root, home = env
    write(root / "dev" / "environments.yaml", """version: "1"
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
""")
    acts = plan_ok([root], home)["modules"][0]["actions"]
    summary = [tuple(v for k, v in a.items()) for a in acts]
    assert summary == [
        ("install_runtime", "python", "3.11.2", "pyenv"),
        ("install_runtime", "python", "3.10.8", "pyenv"),
        ("install_plugin", "pyenv", "pyenv-virtualenv"),
        ("create_virtual_env", "python", "pyenv", "pyenv-virtualenv", "3.11.2", "default-3.11"),
        ("create_virtual_env", "python", "pyenv", "pyenv-virtualenv", "3.10.8", "legacy"),
        ("install_runtime", "java", "17", "jenv"),
        ("install_runtime", "java", "11", "jenv"),
    ]


def test_plugins_before_venvs_grouped_by_plugin_order(env):
    root, home = env
    e = {
        "language": "ruby",
        "versions": ["3.2.0", "3.1.0"],
        "manager": {
            "name": "rbenv",
            "plugins": [
                {"name": "zeta-plugin", "virtual_environments": [
                    {"version": "3.1.0", "name": "z2"},
                    {"version": "3.2.0", "name": "z1"},
                ]},
                {"name": "alpha-plugin"},
                {"name": "mid-plugin", "virtual_environments": [
                    {"version": "3.2.0", "name": "m1"},
                ]},
            ],
        },
    }
    envs(root, "dev", [e])
    acts = plan_ok([root], home)["modules"][0]["actions"]
    assert [a["type"] for a in acts] == [
        "install_runtime", "install_runtime",
        "install_plugin", "install_plugin", "install_plugin",
        "create_virtual_env", "create_virtual_env", "create_virtual_env",
    ]
    assert [a["version"] for a in acts[:2]] == ["3.2.0", "3.1.0"]
    assert [a["plugin"] for a in acts[2:5]] == ["zeta-plugin", "alpha-plugin", "mid-plugin"]
    assert [(a["plugin"], a["name"], a["version"]) for a in acts[5:]] == [
        ("zeta-plugin", "z2", "3.1.0"),
        ("zeta-plugin", "z1", "3.2.0"),
        ("mid-plugin", "m1", "3.2.0"),
    ]
    assert acts[5] == {"type": "create_virtual_env", "language": "ruby", "manager": "rbenv",
                       "plugin": "zeta-plugin", "version": "3.1.0", "name": "z2"}


def test_environment_actions_after_all_other_actions(env):
    root, home = env
    module(root, "dev", {
        "os": {"name": "macos", "package_manager": "brew",
               "packages": ["zsh", "git"], "applications": ["iterm2"]},
        "actions": [{"type": "link", "source": "editorconfig", "destination": "~/.editorconfig"}],
    }, files=["editorconfig"])
    write(root / "dev" / "preferences.json", {
        "version": "1", "schema": "preferences",
        "preferences": [{"name": "P", "domain": "com.apple.dock", "key": "k", "value": False,
                         "value_type": "bool", "apply_command": "defaults write x"}],
    })
    write(root / "dev" / "dock.json", {"version": "1", "schema": "dock", "os": "macos",
                                       "items": ["/Applications/Safari.app"]})
    # environments file sorts alphabetically before others; must still come last
    envs(root, "dev", [JAVA_ENV], cfg_name="a-environments.json")
    acts = plan_ok([root, "--os", "macos"], home)["modules"][0]["actions"]
    assert [a["type"] for a in acts] == [
        "install_package", "install_package", "install_application", "link",
        "set_preference", "configure_dock", "install_runtime", "install_runtime",
    ]


def test_spec_full_example_yaml(env):
    root, home = env
    write(root / "core" / "module.yaml", """version: "1"
schema: "module"

os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
""")
    write(root / "dev" / "module.yaml", """version: "1"
schema: "module"
depends_on:
  - core

actions:
  - type: link
    source: editorconfig
    destination: ~/.editorconfig
""")
    write(root / "dev" / "editorconfig", "root = true\n")
    write(root / "dev" / "environments.yaml", """version: "1"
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
    data = plan_ok([root, "--os", "macos"], home)
    assert data == {
        "modules": [
            {"name": "core", "actions": [
                {"type": "install_package", "manager": "brew", "package": "coreutils"}]},
            {"name": "dev", "actions": [
                {"type": "link", "source": str(root / "dev" / "editorconfig"),
                 "destination": str(home / ".editorconfig"), "elevated": False},
                {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
                {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
                {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
                 "plugin": "pyenv-virtualenv", "version": "3.11.2", "name": "default"},
            ]},
        ]
    }


# ---------------------------------------------------------------- environments validation


def test_validate_environments_valid(env):
    root, home = env
    envs(root, "dev", [PY_ENV, JAVA_ENV])
    r = validate(root, home)
    assert r.code == 0, r.stdout
    assert r.out_json() == {"valid": True, "files": [{"path": "dev/environments.json", "valid": True}]}


@pytest.mark.parametrize("bad", [
    {"environments": []},
    {"environments": "python"},
    {},
])
def test_validate_environments_list_required(env, bad):
    root, home = env
    cfg = {"version": "1", "schema": "environments"}
    cfg.update(bad)
    write(root / "dev" / "environments.json", cfg)
    errs = file_errors(root, home, "dev/environments.json")
    assert any(e.startswith("environments") for e in errs), errs


@pytest.mark.parametrize("field", ["language", "versions", "manager"])
def test_validate_environment_required_fields(env, field):
    root, home = env
    e = dict(JAVA_ENV)
    del e[field]
    envs(root, "dev", [e])
    errs = file_errors(root, home, "dev/environments.json")
    assert any(e.startswith("environments[0].%s" % field) for e in errs), errs


@pytest.mark.parametrize("path,mutate", [
    ("environments[0].language", lambda e: e.update(language="")),
    ("environments[0].versions", lambda e: e.update(versions=[])),
    ("environments[0].versions", lambda e: e.update(versions="17")),
    ("environments[0].versions", lambda e: e.update(versions=["17", ""])),
    ("environments[0].versions", lambda e: e.update(versions=[17])),
    ("environments[0].manager", lambda e: e.update(manager="jenv")),
    ("environments[0].manager.name", lambda e: e.update(manager={})),
    ("environments[0].manager.name", lambda e: e.update(manager={"name": ""})),
    ("environments[0].manager.plugins[0].name", lambda e: e.update(
        manager={"name": "jenv", "plugins": [{}]})),
    ("environments[0].manager.plugins[0].name", lambda e: e.update(
        manager={"name": "jenv", "plugins": [{"name": ""}]})),
    ("environments[0].manager.plugins[0].virtual_environments[0].name", lambda e: e.update(
        manager={"name": "jenv", "plugins": [{"name": "p", "virtual_environments": [{"version": "17"}]}]})),
    ("environments[0].manager.plugins[0].virtual_environments[0].version", lambda e: e.update(
        manager={"name": "jenv", "plugins": [{"name": "p", "virtual_environments": [{"name": "x"}]}]})),
])
def test_validate_environment_field_errors(env, path, mutate):
    root, home = env
    e = {"language": "java", "versions": ["17", "11"], "manager": {"name": "jenv"}}
    mutate(e)
    envs(root, "dev", [e])
    errs = file_errors(root, home, "dev/environments.json")
    assert any(x.startswith(path) for x in errs), errs


def test_validate_venv_version_not_in_versions(env):
    root, home = env
    py = {
        "language": "python",
        "versions": ["3.11.2", "3.10.8"],
        "manager": {"name": "pyenv", "plugins": [
            {"name": "other"},
            {"name": "pyenv-virtualenv", "virtual_environments": [
                {"version": "3.11.2", "name": "ok"},
                {"version": "3.9.18", "name": "bad"},
            ]},
        ]},
    }
    envs(root, "dev", [JAVA_ENV, py])
    errs = file_errors(root, home, "dev/environments.json")
    assert (
        "environments[1].manager.plugins[1].virtual_environments[1].version: "
        "'3.9.18' is not in the environment's versions list"
    ) in errs, errs


def test_plan_invalid_environments_is_validation_failed(env):
    root, home = env
    envs(root, "dev", [{"language": "java", "versions": [], "manager": {"name": "jenv"}}])
    err = plan_err([root], home)
    assert err["error"] == "validation_failed"


# ---------------------------------------------------------------- depends_on validation


@pytest.mark.parametrize("bad", ["core", [""], [1], {"a": 1}, ["core", None]])
def test_validate_depends_on_must_be_list_of_non_empty_strings(env, bad):
    root, home = env
    module(root, "core")
    module(root, "dev", {"depends_on": bad})
    errs = file_errors(root, home, "dev/module.json")
    assert any(e.startswith("depends_on") for e in errs), errs


@pytest.mark.parametrize("schema_cfg,fname", [
    ({"schema": "module"}, "module.json"),
    ({"schema": "environments", "environments": [JAVA_ENV]}, "environments.json"),
    ({"schema": "preferences", "preferences": [{"name": "P", "domain": "d", "key": "k", "value": 1,
                                                "value_type": "int", "apply_command": "x"}]},
     "preferences.json"),
    ({"schema": "dock", "os": "macos", "items": ["/Applications/Safari.app"]}, "dock.json"),
])
def test_depends_on_accepted_on_every_schema(env, schema_cfg, fname):
    root, home = env
    module(root, "core")
    cfg = {"version": "1", "depends_on": ["core"]}
    cfg.update(schema_cfg)
    write(root / "zdev" / fname, cfg)
    r = validate(root, home)
    assert r.code == 0, r.stdout
    data = plan_ok([root], home)
    assert names(data) == ["core", "zdev"]


@pytest.mark.parametrize("schema_cfg,fname", [
    ({"schema": "environments", "environments": [JAVA_ENV]}, "environments.json"),
    ({"schema": "preferences", "preferences": [{"name": "P", "domain": "d", "key": "k", "value": 1,
                                                "value_type": "int", "apply_command": "x"}]},
     "preferences.json"),
    ({"schema": "dock", "os": "macos", "items": ["/Applications/Safari.app"]}, "dock.json"),
])
def test_dependency_from_non_module_schema_orders_modules(env, schema_cfg, fname):
    root, home = env
    module(root, "zcore")
    cfg = {"version": "1", "depends_on": ["zcore"]}
    cfg.update(schema_cfg)
    write(root / "adev" / fname, cfg)
    assert names(plan_ok([root], home)) == ["zcore", "adev"]


# ---------------------------------------------------------------- ordering


def test_module_ordering_spec_example(env):
    root, home = env
    module(root, "a", {"depends_on": ["c"]})
    module(root, "b")
    module(root, "c")
    module(root, "d", {"depends_on": ["b"]})
    assert names(plan_ok([root], home)) == ["b", "c", "a", "d"]


def test_no_dependencies_keeps_alphabetical(env):
    root, home = env
    for n in ["delta", "alpha", "charlie", "bravo"]:
        module(root, n)
    assert names(plan_ok([root], home)) == ["alpha", "bravo", "charlie", "delta"]


def test_chain_ordering(env):
    root, home = env
    module(root, "a", {"depends_on": ["b"]})
    module(root, "b", {"depends_on": ["c"]})
    module(root, "c", {"depends_on": ["d"]})
    module(root, "d")
    assert names(plan_ok([root], home)) == ["d", "c", "b", "a"]


def test_diamond_and_tie_break(env):
    root, home = env
    module(root, "app", {"depends_on": ["web", "db"]})
    module(root, "web", {"depends_on": ["base"]})
    module(root, "db", {"depends_on": ["base"]})
    module(root, "base")
    module(root, "aaa")
    module(root, "zzz", {"depends_on": ["aaa"]})
    assert names(plan_ok([root], home)) == ["aaa", "base", "db", "web", "app", "zzz"]


def test_nested_module_names_as_dependencies(env):
    root, home = env
    module(root, "apps/editor", {"depends_on": ["tools/core"]})
    module(root, "tools/core")
    assert names(plan_ok([root], home)) == ["tools/core", "apps/editor"]


def test_depends_on_union_across_files_and_dedup(env):
    root, home = env
    module(root, "x", {"depends_on": ["core", "core"]})
    envs(root, "x", [JAVA_ENV], extra={"depends_on": ["core", "tools"]})
    module(root, "core")
    module(root, "tools")
    data = plan_ok([root], home)
    assert names(data) == ["core", "tools", "x"]
    # union: removing tools must cause a missing dependency
    (root / "tools" / "module.json").unlink()
    (root / "tools").rmdir()
    err = plan_err([root], home)
    assert err == {"error": "missing_dependency", "module": "x", "missing": "tools"}


def test_dependency_actions_unchanged_by_reordering(env):
    root, home = env
    module(root, "a", {"os": {"name": "linux", "package_manager": "apt", "packages": ["vim"]},
                       "depends_on": ["b"]})
    module(root, "b", {"os": {"name": "linux", "package_manager": "apt", "packages": ["git"]}})
    data = plan_ok([root], home)
    assert data == {"modules": [
        {"name": "b", "actions": [{"type": "install_package", "manager": "apt", "package": "git"}]},
        {"name": "a", "actions": [{"type": "install_package", "manager": "apt", "package": "vim"}]},
    ]}


# ---------------------------------------------------------------- missing dependency


def test_missing_dependency_nonexistent(env):
    root, home = env
    module(root, "webserver", {"depends_on": ["networking"]})
    r = run_rig(["plan", root], home)
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "webserver", "missing": "networking"}


def test_missing_dependency_excluded_by_os(env):
    root, home = env
    module(root, "core", {"os": {"name": "linux"}})
    module(root, "dev", {"os": {"name": "macos"}, "depends_on": ["core"]})
    err = plan_err([root, "--os", "macos"], home)
    assert err == {"error": "missing_dependency", "module": "dev", "missing": "core"}


def test_missing_dependency_excluded_by_module_filter(env):
    root, home = env
    module(root, "core")
    module(root, "dev", {"depends_on": ["core"]})
    err = plan_err([root, "--module", "dev"], home)
    assert err == {"error": "missing_dependency", "module": "dev", "missing": "core"}
    data = plan_ok([root, "--module", "dev", "core"], home)
    assert names(data) == ["core", "dev"]


def test_excluded_module_dependencies_not_evaluated(env):
    root, home = env
    module(root, "core")
    module(root, "broken", {"depends_on": ["nonexistent"]})
    module(root, "cyc1", {"depends_on": ["cyc2"]})
    module(root, "cyc2", {"depends_on": ["cyc1"]})
    assert names(plan_ok([root, "--module", "core"], home)) == ["core"]


def test_excluded_by_os_dependencies_not_evaluated(env):
    root, home = env
    module(root, "core", {"os": {"name": "macos"}})
    module(root, "lin", {"os": {"name": "linux"}, "depends_on": ["nope"]})
    assert names(plan_ok([root, "--os", "macos"], home)) == ["core"]


def test_depends_on_directory_without_config_is_missing(env):
    root, home = env
    write(root / "shared" / "file.txt", "x")
    module(root, "dev", {"depends_on": ["shared"]})
    err = plan_err([root], home)
    assert err == {"error": "missing_dependency", "module": "dev", "missing": "shared"}


# ---------------------------------------------------------------- circular dependency


def _check_cycle(err, deps):
    assert err["error"] == "circular_dependency"
    cycle = err["cycle"]
    assert isinstance(cycle, list)
    assert len(cycle) >= 2
    assert cycle[0] == cycle[-1]
    for a, b in zip(cycle, cycle[1:]):
        assert b in deps[a], (a, b, cycle)


def test_circular_dependency_three(env):
    root, home = env
    deps = {"a": ["b"], "b": ["c"], "c": ["a"]}
    for n, d in deps.items():
        module(root, n, {"depends_on": d})
    r = run_rig(["plan", root], home)
    assert r.code == 1
    err = r.err_json()
    _check_cycle(err, deps)
    assert sorted(set(err["cycle"])) == ["a", "b", "c"]
    assert len(err["cycle"]) == 4


def test_circular_dependency_two_with_others(env):
    root, home = env
    deps = {"base": [], "x": ["base", "y"], "y": ["x"], "z": ["base"]}
    for n, d in deps.items():
        module(root, n, {"depends_on": d})
    err = plan_err([root], home)
    _check_cycle(err, deps)
    assert sorted(set(err["cycle"])) == ["x", "y"]


def test_self_dependency_is_cycle(env):
    root, home = env
    module(root, "solo", {"depends_on": ["solo"]})
    err = plan_err([root], home)
    assert err == {"error": "circular_dependency", "cycle": ["solo", "solo"]}


def test_downstream_of_cycle_still_reports_cycle(env):
    root, home = env
    deps = {"top": ["p"], "p": ["q"], "q": ["p"]}
    for n, d in deps.items():
        module(root, n, {"depends_on": d})
    err = plan_err([root], home)
    _check_cycle(err, deps)
    assert "top" not in err["cycle"]


# ---------------------------------------------------------------- error precedence


def test_validation_failed_before_dependency_errors(env):
    root, home = env
    module(root, "dev", {"depends_on": ["missing"]})
    module(root, "bad", {"os": {"name": "windows"}})
    err = plan_err([root], home)
    assert err["error"] == "validation_failed"


def test_file_not_found_before_missing_dependency(env):
    root, home = env
    module(root, "dev", {"depends_on": ["nope"],
                         "actions": [{"type": "link", "source": "ghost", "destination": "~/.g"}]})
    err = plan_err([root], home)
    assert err["error"] == "file_not_found"


def test_file_not_found_before_circular_dependency(env):
    root, home = env
    module(root, "a", {"depends_on": ["b"]})
    module(root, "b", {"depends_on": ["a"],
                       "actions": [{"type": "copy", "source": "ghost", "destination": "~/.g"}]})
    err = plan_err([root], home)
    assert err["error"] == "file_not_found"


def test_missing_dependency_before_conflict(env):
    root, home = env
    module(root, "a", {"depends_on": ["nope"],
                       "actions": [{"type": "link", "source": "f", "destination": "~/.same"}]},
           files=["f"])
    module(root, "b", {"actions": [{"type": "link", "source": "f", "destination": "~/.same"}]},
           files=["f"])
    err = plan_err([root], home)
    assert err == {"error": "missing_dependency", "module": "a", "missing": "nope"}


def test_circular_dependency_before_conflict(env):
    root, home = env
    module(root, "a", {"depends_on": ["b"],
                       "actions": [{"type": "link", "source": "f", "destination": "~/.same"}]},
           files=["f"])
    module(root, "b", {"depends_on": ["a"],
                       "actions": [{"type": "link", "source": "f", "destination": "~/.same"}]},
           files=["f"])
    err = plan_err([root], home)
    assert err["error"] == "circular_dependency"


def test_conflict_still_reported_with_valid_deps(env):
    root, home = env
    module(root, "a", {"depends_on": ["b"],
                       "actions": [{"type": "link", "source": "f", "destination": "~/.same"}]},
           files=["f"])
    module(root, "b", {"actions": [{"type": "link", "source": "f", "destination": "~/.same"}]},
           files=["f"])
    err = plan_err([root], home)
    assert err["error"] == "conflict"
