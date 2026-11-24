"""Acceptance tests: environments schema, environment actions, module dependencies."""
import pytest

from conftest import write

MOD = 'version: "1"\nschema: "module"\n'
ENVS = 'version: "1"\nschema: "environments"\n'
PREFS = 'version: "1"\nschema: "preferences"\n'
DOCK = 'version: "1"\nschema: "dock"\n'

FULL_ENVS = ENVS + """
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


def rt(lang, ver, mgr):
    return {"type": "install_runtime", "language": lang, "version": ver, "manager": mgr}


def plug(mgr, name):
    return {"type": "install_plugin", "manager": mgr, "plugin": name}


def venv(lang, mgr, plugin, ver, name):
    return {"type": "create_virtual_env", "language": lang, "manager": mgr,
            "plugin": plugin, "version": ver, "name": name}


FULL_ENV_ACTIONS = [
    rt("python", "3.11.2", "pyenv"),
    rt("python", "3.10.8", "pyenv"),
    plug("pyenv", "pyenv-virtualenv"),
    venv("python", "pyenv", "pyenv-virtualenv", "3.11.2", "default-3.11"),
    venv("python", "pyenv", "pyenv-virtualenv", "3.10.8", "legacy"),
    rt("java", "17", "jenv"),
    rt("java", "11", "jenv"),
]


def ok_plan(r):
    assert r.code == 0, r.stderr
    return r.out_json()


def names(plan):
    return [m["name"] for m in plan["modules"]]


def err(r, kind):
    assert r.code == 1, r.stdout
    e = r.err_json()
    assert e["error"] == kind, e
    return e


def file_errors(rig, cfg, path):
    r = rig("validate", cfg)
    assert r.code == 1, r.stdout
    out = r.out_json()
    assert out["valid"] is False
    entry = next(f for f in out["files"] if f["path"] == path)
    assert entry["valid"] is False
    assert entry["errors"]
    assert not any(e.startswith("schema:") for e in entry["errors"]), entry["errors"]
    return entry["errors"]


def simple_mod(cfg, name, deps=None, os_name=None, extra=""):
    body = MOD
    if deps is not None and not deps:
        body += "depends_on: []\n"
    elif deps is not None:
        body += "depends_on:\n" + "".join(f"  - {d}\n" for d in deps)
    if os_name:
        body += f"os:\n  name: {os_name}\n"
    body += extra
    write(cfg, f"{name}/module.yaml", body)


def assert_valid_cycle(cycle, deps):
    assert isinstance(cycle, list) and len(cycle) >= 2, cycle
    assert cycle[0] == cycle[-1], cycle
    for a, b in zip(cycle, cycle[1:]):
        assert b in deps.get(a, []), (cycle, a, b)


# ------------------------------------------------------------ validation


def test_validate_full_environments_valid(rig, cfg):
    write(cfg, "dev/environments.yaml", FULL_ENVS)
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout
    assert r.out_json() == {"valid": True,
                            "files": [{"path": "dev/environments.yaml", "valid": True}]}


def test_validate_minimal_environment_valid(rig, cfg):
    write(cfg, "dev/environments.yaml",
          ENVS + "environments:\n  - language: ruby\n    versions: ['3.2.0']\n"
                 "    manager:\n      name: rbenv\n")
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


def test_validate_environments_json_valid(rig, cfg):
    write(cfg, "dev/environments.json",
          '{"version": "1", "schema": "environments", "environments": '
          '[{"language": "python", "versions": ["3.12"], "manager": {"name": "pyenv", '
          '"plugins": [{"name": "pyenv-virtualenv"}]}}]}')
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout


@pytest.mark.parametrize("body,keyword", [
    ("", "environments"),
    ("environments: []\n", "environments"),
    ("environments: foo\n", "environments"),
    ("environments:\n  - versions: ['1']\n    manager:\n      name: m\n", "environments[0].language"),
    ("environments:\n  - language: ''\n    versions: ['1']\n    manager:\n      name: m\n",
     "environments[0].language"),
    ("environments:\n  - language: py\n    manager:\n      name: m\n", "environments[0].versions"),
    ("environments:\n  - language: py\n    versions: []\n    manager:\n      name: m\n",
     "environments[0].versions"),
    ("environments:\n  - language: py\n    versions: '3.11'\n    manager:\n      name: m\n",
     "environments[0].versions"),
    ("environments:\n  - language: py\n    versions: ['3.11', '']\n    manager:\n      name: m\n",
     "environments[0].versions"),
    ("environments:\n  - language: py\n    versions: ['1']\n", "environments[0].manager"),
    ("environments:\n  - language: py\n    versions: ['1']\n    manager: pyenv\n",
     "environments[0].manager"),
    ("environments:\n  - language: py\n    versions: ['1']\n    manager: {}\n",
     "environments[0].manager.name"),
    ("environments:\n  - language: py\n    versions: ['1']\n    manager:\n      name: ''\n",
     "environments[0].manager.name"),
    ("environments:\n  - language: py\n    versions: ['1']\n    manager:\n      name: m\n"
     "      plugins:\n        - virtual_environments: []\n",
     "environments[0].manager.plugins[0].name"),
    ("environments:\n  - language: py\n    versions: ['1']\n    manager:\n      name: m\n"
     "      plugins:\n        - name: p\n          virtual_environments:\n            - version: '1'\n",
     "environments[0].manager.plugins[0].virtual_environments[0].name"),
    ("environments:\n  - language: py\n    versions: ['1']\n    manager:\n      name: m\n"
     "      plugins:\n        - name: p\n          virtual_environments:\n            - name: v\n",
     "environments[0].manager.plugins[0].virtual_environments[0].version"),
])
def test_validate_environments_invalid(rig, cfg, body, keyword):
    write(cfg, "dev/environments.yaml", ENVS + body)
    errs = file_errors(rig, cfg, "dev/environments.yaml")
    assert any(keyword in e for e in errs), errs


def test_validate_second_environment_index(rig, cfg):
    write(cfg, "dev/environments.yaml",
          ENVS + "environments:\n  - language: py\n    versions: ['1']\n    manager:\n      name: m\n"
                 "  - language: java\n    versions: ['17']\n")
    errs = file_errors(rig, cfg, "dev/environments.yaml")
    assert any("environments[1].manager" in e for e in errs), errs
    assert not any("environments[0]" in e for e in errs), errs


def test_validate_venv_version_not_in_versions_exact_message(rig, cfg):
    write(cfg, "dev/environments.yaml", ENVS + """
environments:
  - language: java
    versions: ["17"]
    manager:
      name: jenv
  - language: python
    versions: ["3.11.2", "3.10.8"]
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
    errs = file_errors(rig, cfg, "dev/environments.yaml")
    assert ("environments[1].manager.plugins[1].virtual_environments[1].version: "
            "'3.9.18' is not in the environment's versions list") in errs, errs


def test_validate_venv_version_from_other_environment_rejected(rig, cfg):
    write(cfg, "dev/environments.yaml", ENVS + """
environments:
  - language: java
    versions: ["17"]
    manager:
      name: jenv
      plugins:
        - name: p
          virtual_environments:
            - version: "3.11.2"
              name: x
  - language: python
    versions: ["3.11.2"]
    manager:
      name: pyenv
""")
    errs = file_errors(rig, cfg, "dev/environments.yaml")
    assert ("environments[0].manager.plugins[0].virtual_environments[0].version: "
            "'3.11.2' is not in the environment's versions list") in errs, errs


def test_validate_depends_on_valid_on_all_schemas(rig, cfg):
    write(cfg, "core/module.yaml", MOD)
    write(cfg, "a/module.yaml", MOD + "depends_on: [core]\n")
    write(cfg, "b/prefs.yaml", PREFS + "depends_on: [core]\npreferences: []\n")
    write(cfg, "c/dock.yaml", DOCK + "depends_on: [core]\nos: macos\nitems: [Safari]\n")
    write(cfg, "d/environments.yaml",
          ENVS + "depends_on: [core]\nenvironments:\n  - language: py\n    versions: ['1']\n"
                 "    manager:\n      name: m\n")
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


@pytest.mark.parametrize("deps", ["core", "[core, '']", "[1]", "{a: b}"])
def test_validate_depends_on_invalid(rig, cfg, deps):
    write(cfg, "a/module.yaml", MOD + f"depends_on: {deps}\n")
    errs = file_errors(rig, cfg, "a/module.yaml")
    assert any("depends_on" in e for e in errs), errs


def test_validate_depends_on_invalid_in_environments_file(rig, cfg):
    write(cfg, "a/environments.yaml",
          ENVS + "depends_on: core\nenvironments:\n  - language: py\n    versions: ['1']\n"
                 "    manager:\n      name: m\n")
    errs = file_errors(rig, cfg, "a/environments.yaml")
    assert any("depends_on" in e for e in errs), errs


def test_plan_invalid_environments_is_validation_failed(rig, cfg):
    write(cfg, "dev/environments.yaml", ENVS + "environments: []\n")
    e = err(rig("plan", cfg), "validation_failed")
    assert e["details"]["valid"] is False


# --------------------------------------------------------- env actions


def test_plan_environments_only_module(rig, cfg):
    write(cfg, "dev/environments.yaml", FULL_ENVS)
    plan = ok_plan(rig("plan", cfg))
    assert plan == {"modules": [{"name": "dev", "actions": FULL_ENV_ACTIONS}]}


def test_plan_environments_only_module_nested_name(rig, cfg):
    write(cfg, "tools/lang/envs.yml", FULL_ENVS)
    plan = ok_plan(rig("plan", cfg))
    assert names(plan) == ["tools/lang"]


def test_plan_environments_only_module_survives_os_filter(rig, cfg):
    write(cfg, "dev/environments.yaml", FULL_ENVS)
    for os_name in ("macos", "linux"):
        plan = ok_plan(rig("plan", cfg, "--os", os_name))
        assert plan == {"modules": [{"name": "dev", "actions": FULL_ENV_ACTIONS}]}


def test_plan_environments_module_filter(rig, cfg):
    write(cfg, "dev/environments.yaml", FULL_ENVS)
    write(cfg, "other/module.yaml", MOD)
    plan = ok_plan(rig("plan", cfg, "--module", "dev"))
    assert names(plan) == ["dev"]


def test_plan_environments_excluded_with_module_os(rig, cfg):
    write(cfg, "dev/module.yaml", MOD + "os:\n  name: macos\n")
    write(cfg, "dev/environments.yaml", FULL_ENVS)
    write(cfg, "x/module.yaml", MOD)
    plan = ok_plan(rig("plan", cfg, "--os", "linux"))
    assert names(plan) == ["x"]


def test_plan_spec_example(rig, cfg, home):
    write(cfg, "core/module.yaml",
          MOD + "os:\n  name: macos\n  package_manager: brew\n  packages:\n    - coreutils\n")
    write(cfg, "dev/module.yaml",
          MOD + "depends_on:\n  - core\nactions:\n  - type: link\n    source: editorconfig\n"
                "    destination: ~/.editorconfig\n")
    write(cfg, "dev/editorconfig", "root = true\n")
    write(cfg, "dev/environments.yaml", ENVS + """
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
    plan = ok_plan(rig("plan", cfg, "--os", "macos"))
    assert plan == {"modules": [
        {"name": "core", "actions": [
            {"type": "install_package", "manager": "brew", "package": "coreutils"}]},
        {"name": "dev", "actions": [
            {"type": "link", "source": str(cfg / "dev" / "editorconfig"),
             "destination": str(home / ".editorconfig"), "elevated": False},
            rt("python", "3.11.2", "pyenv"),
            plug("pyenv", "pyenv-virtualenv"),
            venv("python", "pyenv", "pyenv-virtualenv", "3.11.2", "default"),
        ]},
    ]}


def test_plan_env_actions_after_all_other_actions(rig, cfg, home):
    write(cfg, "mac/a.txt", "a")
    write(cfg, "mac/module.yaml",
          MOD + "os:\n  name: macos\n  package_manager: brew\n  packages: [zsh, git]\n"
                "  applications: [firefox]\nactions:\n  - type: copy\n    source: a.txt\n"
                "    destination: /opt/a.txt\n")
    # environments file sorts before module/prefs/dock files alphabetically
    write(cfg, "mac/aa_envs.yaml",
          ENVS + "environments:\n  - language: ruby\n    versions: ['3.2.0']\n"
                 "    manager:\n      name: rbenv\n")
    write(cfg, "mac/prefs.yaml",
          PREFS + "preferences:\n  - name: p\n    domain: d\n    key: k\n    value: 1\n"
                  "    value_type: int\n    apply_command: ap\n")
    write(cfg, "mac/zdock.yaml", DOCK + "os: macos\nitems: [Safari]\n")
    plan = ok_plan(rig("plan", cfg))
    acts = plan["modules"][0]["actions"]
    assert [a["type"] for a in acts] == [
        "install_package", "install_package", "install_application", "copy",
        "set_preference", "configure_dock", "install_runtime"]
    assert acts[-1] == rt("ruby", "3.2.0", "rbenv")


def test_plan_plugins_before_venvs_grouped_by_plugin(rig, cfg):
    write(cfg, "dev/environments.yaml", ENVS + """
environments:
  - language: python
    versions: ["3.12", "3.11", "3.10"]
    manager:
      name: pyenv
      plugins:
        - name: zeta
          virtual_environments:
            - version: "3.10"
              name: z2
            - version: "3.12"
              name: z1
        - name: alpha
        - name: mid
          virtual_environments:
            - version: "3.11"
              name: m1
""")
    plan = ok_plan(rig("plan", cfg))
    assert plan["modules"][0]["actions"] == [
        rt("python", "3.12", "pyenv"),
        rt("python", "3.11", "pyenv"),
        rt("python", "3.10", "pyenv"),
        plug("pyenv", "zeta"),
        plug("pyenv", "alpha"),
        plug("pyenv", "mid"),
        venv("python", "pyenv", "zeta", "3.10", "z2"),
        venv("python", "pyenv", "zeta", "3.12", "z1"),
        venv("python", "pyenv", "mid", "3.11", "m1"),
    ]


def test_plan_env_without_plugins_only_runtimes(rig, cfg):
    write(cfg, "dev/environments.yaml",
          ENVS + "environments:\n  - language: node\n    versions: ['20', '18']\n"
                 "    manager:\n      name: nodenv\n      plugins: []\n")
    plan = ok_plan(rig("plan", cfg))
    assert plan["modules"][0]["actions"] == [rt("node", "20", "nodenv"), rt("node", "18", "nodenv")]


# --------------------------------------------------------- dependencies


def test_dependency_ordering_example(rig, cfg):
    simple_mod(cfg, "a", ["c"])
    simple_mod(cfg, "b")
    simple_mod(cfg, "c")
    simple_mod(cfg, "d", ["b"])
    assert names(ok_plan(rig("plan", cfg))) == ["b", "c", "a", "d"]


def test_dependency_ordering_chain_reverses_alpha(rig, cfg):
    simple_mod(cfg, "a", ["b"])
    simple_mod(cfg, "b", ["c"])
    simple_mod(cfg, "c")
    assert names(ok_plan(rig("plan", cfg))) == ["c", "b", "a"]


def test_dependency_ordering_alpha_tiebreak_after_release(rig, cfg):
    # z has no deps; a and m depend on z; b depends on nothing
    simple_mod(cfg, "a", ["z"])
    simple_mod(cfg, "b")
    simple_mod(cfg, "m", ["z"])
    simple_mod(cfg, "z")
    assert names(ok_plan(rig("plan", cfg))) == ["b", "z", "a", "m"]


def test_dependency_diamond(rig, cfg):
    simple_mod(cfg, "app", ["lib1", "lib2"])
    simple_mod(cfg, "lib1", ["base"])
    simple_mod(cfg, "lib2", ["base"])
    simple_mod(cfg, "base")
    assert names(ok_plan(rig("plan", cfg))) == ["base", "lib1", "lib2", "app"]


def test_dependency_nested_module_names(rig, cfg):
    simple_mod(cfg, "aaa", ["tools/core"])
    simple_mod(cfg, "tools/core")
    assert names(ok_plan(rig("plan", cfg))) == ["tools/core", "aaa"]


def test_dependency_declared_in_environments_file(rig, cfg):
    write(cfg, "a/environments.yaml",
          ENVS + "depends_on: [z]\nenvironments:\n  - language: py\n    versions: ['1']\n"
                 "    manager:\n      name: m\n")
    simple_mod(cfg, "z")
    assert names(ok_plan(rig("plan", cfg))) == ["z", "a"]


def test_dependency_declared_in_prefs_and_dock_files(rig, cfg):
    write(cfg, "a/prefs.yaml", PREFS + "depends_on: [y]\npreferences: []\n")
    write(cfg, "b/dock.yaml", DOCK + "depends_on: [z]\nos: macos\nitems: [Safari]\n")
    simple_mod(cfg, "y", ["z"])
    simple_mod(cfg, "z")
    assert names(ok_plan(rig("plan", cfg))) == ["z", "b", "y", "a"]


def test_dependency_union_across_files_and_duplicates(rig, cfg):
    write(cfg, "a/module.yaml", MOD + "depends_on: [core, core]\n")
    write(cfg, "a/environments.yaml",
          ENVS + "depends_on: [core, tools]\nenvironments:\n  - language: py\n"
                 "    versions: ['1']\n    manager:\n      name: m\n")
    simple_mod(cfg, "core")
    simple_mod(cfg, "tools")
    plan = ok_plan(rig("plan", cfg))
    assert names(plan) == ["core", "tools", "a"]
    # union: tools is required too
    e = err(rig("plan", cfg, "--module", "a", "core"), "missing_dependency")
    assert e == {"error": "missing_dependency", "module": "a", "missing": "tools"}


def test_missing_dependency_nonexistent(rig, cfg):
    simple_mod(cfg, "webserver", ["networking"])
    simple_mod(cfg, "other")
    e = err(rig("plan", cfg), "missing_dependency")
    assert e == {"error": "missing_dependency", "module": "webserver", "missing": "networking"}


def test_missing_dependency_filtered_by_os(rig, cfg):
    simple_mod(cfg, "core", os_name="macos")
    simple_mod(cfg, "dev", ["core"], os_name="linux")
    e = err(rig("plan", cfg, "--os", "linux"), "missing_dependency")
    assert e == {"error": "missing_dependency", "module": "dev", "missing": "core"}


def test_missing_dependency_filtered_by_module(rig, cfg):
    simple_mod(cfg, "core")
    simple_mod(cfg, "dev", ["core"])
    e = err(rig("plan", cfg, "--module", "dev"), "missing_dependency")
    assert e == {"error": "missing_dependency", "module": "dev", "missing": "core"}


def test_module_filter_including_dependency_ok(rig, cfg):
    simple_mod(cfg, "core")
    simple_mod(cfg, "dev", ["core"])
    simple_mod(cfg, "x")
    assert names(ok_plan(rig("plan", cfg, "--module", "dev", "core"))) == ["core", "dev"]


def test_excluded_module_dependencies_not_evaluated(rig, cfg):
    simple_mod(cfg, "core")
    simple_mod(cfg, "broken", ["nonexistent"], os_name="macos")
    assert names(ok_plan(rig("plan", cfg, "--os", "linux"))) == ["core"]
    assert names(ok_plan(rig("plan", cfg, "--module", "core"))) == ["core"]


def test_excluded_module_cycle_not_evaluated(rig, cfg):
    simple_mod(cfg, "a", ["b"])
    simple_mod(cfg, "b", ["a"])
    simple_mod(cfg, "c")
    assert names(ok_plan(rig("plan", cfg, "--module", "c"))) == ["c"]


def test_circular_dependency_three(rig, cfg):
    deps = {"a": ["b"], "b": ["c"], "c": ["a"]}
    for m, d in deps.items():
        simple_mod(cfg, m, d)
    r = rig("plan", cfg)
    e = err(r, "circular_dependency")
    assert r.stdout.strip() == ""
    assert set(e) == {"error", "cycle"}
    assert_valid_cycle(e["cycle"], deps)
    assert set(e["cycle"]) == {"a", "b", "c"}


def test_circular_dependency_two_with_unrelated(rig, cfg):
    deps = {"m": ["n"], "n": ["m"], "z": ["m"], "a": []}
    for mod, d in deps.items():
        simple_mod(cfg, mod, d)
    e = err(rig("plan", cfg), "circular_dependency")
    assert_valid_cycle(e["cycle"], deps)
    assert set(e["cycle"]) == {"m", "n"}


def test_circular_dependency_self(rig, cfg):
    deps = {"a": ["a"]}
    simple_mod(cfg, "a", ["a"])
    e = err(rig("plan", cfg), "circular_dependency")
    assert_valid_cycle(e["cycle"], deps)


# --------------------------------------------------------- error precedence


def test_file_not_found_before_missing_dependency(rig, cfg):
    simple_mod(cfg, "a", ["nope"],
               extra="actions:\n  - type: link\n    source: missing\n    destination: ~/x\n")
    err(rig("plan", cfg), "file_not_found")


def test_file_not_found_before_circular_dependency(rig, cfg):
    simple_mod(cfg, "a", ["b"])
    simple_mod(cfg, "b", ["a"],
               extra="actions:\n  - type: run\n    source: missing.sh\n")
    err(rig("plan", cfg), "file_not_found")


def test_validation_before_dependency_errors(rig, cfg):
    simple_mod(cfg, "a", ["nope"])
    write(cfg, "b/environments.yaml", ENVS + "environments: []\n")
    err(rig("plan", cfg), "validation_failed")


def test_missing_dependency_before_conflict(rig, cfg):
    write(cfg, "a/f", "x")
    write(cfg, "b/f", "x")
    simple_mod(cfg, "a", ["nope"],
               extra="actions:\n  - type: link\n    source: f\n    destination: /opt/f\n")
    simple_mod(cfg, "b", extra="actions:\n  - type: link\n    source: f\n    destination: /opt/f\n")
    e = err(rig("plan", cfg), "missing_dependency")
    assert e == {"error": "missing_dependency", "module": "a", "missing": "nope"}


def test_circular_dependency_before_conflict(rig, cfg):
    write(cfg, "a/f", "x")
    write(cfg, "b/f", "x")
    simple_mod(cfg, "a", ["b"],
               extra="actions:\n  - type: link\n    source: f\n    destination: /opt/f\n")
    simple_mod(cfg, "b", ["a"],
               extra="actions:\n  - type: link\n    source: f\n    destination: /opt/f\n")
    e = err(rig("plan", cfg), "circular_dependency")
    assert_valid_cycle(e["cycle"], {"a": ["b"], "b": ["a"]})


def test_conflict_still_reported_with_valid_deps(rig, cfg):
    write(cfg, "a/f", "x")
    write(cfg, "b/f", "x")
    simple_mod(cfg, "a", ["b"],
               extra="actions:\n  - type: link\n    source: f\n    destination: /opt/f\n")
    simple_mod(cfg, "b", extra="actions:\n  - type: copy\n    source: f\n    destination: /opt/f\n")
    err(rig("plan", cfg), "conflict")
