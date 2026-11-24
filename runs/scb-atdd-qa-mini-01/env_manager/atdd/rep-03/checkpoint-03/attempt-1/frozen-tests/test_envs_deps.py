"""Acceptance tests: environments schema, depends_on, module ordering."""
import os

MOD = 'version: "1"\nschema: "module"\n'
ENV_HDR = 'version: "1"\nschema: "environments"\n'


def rp(p):
    return os.path.realpath(str(p))


def file_errors(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f.get("errors") or []
    raise AssertionError(f"{path} not in {payload}")


def names(plan):
    return [m["name"] for m in plan["modules"]]


def module_by_name(plan, name):
    for m in plan["modules"]:
        if m["name"] == name:
            return m
    raise AssertionError(f"module {name} not in {plan}")


def deps(*mods):
    if not mods:
        return ""
    return "depends_on:\n" + "".join(f"  - {m}\n" for m in mods)


def is_cycle(cycle, edges):
    """cycle must be closed and follow real dependency edges."""
    assert isinstance(cycle, list) and len(cycle) >= 2, cycle
    assert cycle[0] == cycle[-1], cycle
    for a, b in zip(cycle, cycle[1:]):
        assert b in edges.get(a, ()), (cycle, a, b)
    return True


FULL_ENV = ENV_HDR + """\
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

FULL_ENV_ACTIONS = [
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
# Environments: plan
# ---------------------------------------------------------------------------

def test_environments_only_module_full_ordering(rig, tree):
    tree("dev/environments.yaml", FULL_ENV)
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "dev", "actions": FULL_ENV_ACTIONS}]}


def test_environments_only_module_included_with_os_filter(rig, tree):
    tree("dev/environments.yaml", FULL_ENV)
    for os_name in ("macos", "linux"):
        r = rig("plan", tree.base, "--os", os_name)
        assert r.code == 0, r.stderr
        assert r.out_json() == {"modules": [{"name": "dev", "actions": FULL_ENV_ACTIONS}]}


def test_environments_validate_valid(rig, tree):
    tree("dev/environments.yaml", FULL_ENV)
    r = rig("validate", tree.base)
    assert r.code == 0, r.stdout
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "dev/environments.yaml", "valid": True}],
    }


def test_environments_json_config(rig, tree):
    import json
    tree("tools/env.json", json.dumps({
        "version": "1", "schema": "environments",
        "environments": [{"language": "ruby", "versions": ["3.2.0"],
                          "manager": {"name": "rbenv"}}],
    }))
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "tools", "actions": [
        {"type": "install_runtime", "language": "ruby", "version": "3.2.0", "manager": "rbenv"},
    ]}]}


def test_nested_module_name_for_environments(rig, tree):
    tree("lang/ruby/env.yaml", ENV_HDR + """\
environments:
  - language: ruby
    versions: ["3.2.0"]
    manager: {name: rbenv}
""")
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["lang/ruby"]


def test_multiple_plugins_grouped_and_plugins_before_venvs(rig, tree):
    tree("dev/environments.yaml", ENV_HDR + """\
environments:
  - language: python
    versions: ["3.12.1", "3.11.2"]
    manager:
      name: pyenv
      plugins:
        - name: pyenv-virtualenv
          virtual_environments:
            - {version: "3.12.1", name: zeta}
            - {version: "3.11.2", name: alpha}
        - name: pyenv-doctor
        - name: pyenv-extra
          virtual_environments:
            - {version: "3.11.2", name: beta}
""")
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert acts == [
        {"type": "install_runtime", "language": "python", "version": "3.12.1", "manager": "pyenv"},
        {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-doctor"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-extra"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "pyenv-virtualenv", "version": "3.12.1", "name": "zeta"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "pyenv-virtualenv", "version": "3.11.2", "name": "alpha"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "pyenv-extra", "version": "3.11.2", "name": "beta"},
    ]


def test_spec_example_env_and_deps(rig, tree, home):
    tree("core/module.yaml", MOD + """\
os:
  name: macos
  package_manager: brew
  packages:
    - coreutils
""")
    tree("dev/module.yaml", MOD + deps("core") + """\
actions:
  - type: link
    source: editorconfig
    destination: ~/.editorconfig
""")
    tree("dev/editorconfig", "root = true\n")
    tree("dev/environments.yaml", ENV_HDR + """\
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
    r = rig("plan", tree.base, "--os", "macos")
    assert r.code == 0, r.stderr
    plan = r.out_json()
    assert names(plan) == ["core", "dev"]
    assert plan["modules"][0]["actions"] == [
        {"type": "install_package", "manager": "brew", "package": "coreutils"}
    ]
    dev = plan["modules"][1]["actions"]
    assert len(dev) == 4
    assert dev[0]["type"] == "link"
    assert rp(dev[0]["source"]) == rp(tree.base / "dev" / "editorconfig")
    assert dev[0]["destination"] == os.path.join(str(home), ".editorconfig")
    assert dev[0]["elevated"] is False
    assert dev[1:] == [
        {"type": "install_runtime", "language": "python", "version": "3.11.2", "manager": "pyenv"},
        {"type": "install_plugin", "manager": "pyenv", "plugin": "pyenv-virtualenv"},
        {"type": "create_virtual_env", "language": "python", "manager": "pyenv",
         "plugin": "pyenv-virtualenv", "version": "3.11.2", "name": "default"},
    ]


def test_full_action_order_in_module(rig, tree):
    tree("sys/module.yaml", MOD + """\
os:
  name: macos
  package_manager: brew
  packages: [zz, aa]
  applications: [Zed, Arc]
actions:
  - type: run
    source: setup.sh
""")
    tree("sys/setup.sh", "echo hi\n")
    tree("sys/a_env.yaml", ENV_HDR + """\
environments:
  - language: java
    versions: ["17"]
    manager: {name: jenv}
""")
    tree("sys/prefs.yaml", 'version: "1"\nschema: "preferences"\npreferences:\n'
         '  - name: "P"\n    domain: d\n    key: k\n    value: true\n'
         '    value_type: bool\n    apply_command: "defaults write d k -bool true"\n')
    tree("sys/dock.yaml", 'version: "1"\nschema: "dock"\nos: macos\nitems:\n  - Safari\n')
    r = rig("plan", tree.base, "--os", "macos")
    assert r.code == 0, r.stderr
    types = [a["type"] for a in r.out_json()["modules"][0]["actions"]]
    assert types == [
        "install_package", "install_package",
        "install_application", "install_application",
        "run", "set_preference", "configure_dock", "install_runtime",
    ]


# ---------------------------------------------------------------------------
# Environments: validation
# ---------------------------------------------------------------------------

def _validate_env(rig, tree, body):
    tree("dev/environments.yaml", ENV_HDR + body)
    r = rig("validate", tree.base)
    assert r.code == 1, r.stdout
    out = r.out_json()
    assert out["valid"] is False
    errs = file_errors(out, "dev/environments.yaml")
    assert errs, out
    # the 'environments' schema itself must be recognized
    assert not any("unrecognized schema" in e for e in errs), errs
    return errs


def test_venv_version_not_in_versions_message(rig, tree):
    errs = _validate_env(rig, tree, """\
environments:
  - language: java
    versions: ["17"]
    manager: {name: jenv}
  - language: python
    versions: ["3.11.2", "3.10.8"]
    manager:
      name: pyenv
      plugins:
        - name: other
        - name: pyenv-virtualenv
          virtual_environments:
            - {version: "3.11.2", name: ok}
            - {version: "3.9.18", name: bad}
""")
    assert (
        "environments[1].manager.plugins[1].virtual_environments[1].version: "
        "'3.9.18' is not in the environment's versions list"
    ) in errs


def test_venv_version_not_in_versions_fails_plan(rig, tree):
    tree("dev/environments.yaml", ENV_HDR + """\
environments:
  - language: python
    versions: ["3.11.2"]
    manager:
      name: pyenv
      plugins:
        - name: pyenv-virtualenv
          virtual_environments:
            - {version: "3.9.18", name: bad}
""")
    r = rig("plan", tree.base)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
    errs = file_errors(err["details"], "dev/environments.yaml")
    assert (
        "environments[0].manager.plugins[0].virtual_environments[0].version: "
        "'3.9.18' is not in the environment's versions list"
    ) in errs


def test_environments_missing(rig, tree):
    _validate_env(rig, tree, "")


def test_environments_empty_list(rig, tree):
    _validate_env(rig, tree, "environments: []\n")


def test_environments_not_list(rig, tree):
    _validate_env(rig, tree, "environments:\n  language: python\n")


def test_environment_missing_language(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - versions: ["1"]
    manager: {name: m}
""")


def test_environment_empty_language(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - language: ""
    versions: ["1"]
    manager: {name: m}
""")


def test_environment_missing_versions(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - language: python
    manager: {name: m}
""")


def test_environment_empty_versions(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - language: python
    versions: []
    manager: {name: m}
""")


def test_environment_empty_version_string(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - language: python
    versions: ["3.11", ""]
    manager: {name: m}
""")


def test_environment_missing_manager(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - language: python
    versions: ["3.11"]
""")


def test_environment_manager_not_object(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - language: python
    versions: ["3.11"]
    manager: pyenv
""")


def test_environment_manager_missing_name(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - language: python
    versions: ["3.11"]
    manager: {plugins: []}
""")


def test_environment_manager_empty_name(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - language: python
    versions: ["3.11"]
    manager: {name: ""}
""")


def test_plugin_missing_name(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - language: python
    versions: ["3.11"]
    manager:
      name: pyenv
      plugins:
        - virtual_environments: []
""")


def test_venv_missing_name(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - language: python
    versions: ["3.11"]
    manager:
      name: pyenv
      plugins:
        - name: pyenv-virtualenv
          virtual_environments:
            - {version: "3.11"}
""")


def test_venv_missing_version(rig, tree):
    _validate_env(rig, tree, """\
environments:
  - language: python
    versions: ["3.11"]
    manager:
      name: pyenv
      plugins:
        - name: pyenv-virtualenv
          virtual_environments:
            - {name: x}
""")


def test_depends_on_must_be_list_of_nonempty_strings(rig, tree):
    for i, bad in enumerate(["depends_on: core\n", 'depends_on: [""]\n', "depends_on: [1]\n"]):
        sub = tree.base / f"c{i}"
        p = sub / "a" / "module.yaml"
        p.parent.mkdir(parents=True)
        p.write_text(MOD + bad)
        r = rig("validate", sub)
        assert r.code == 1, (bad, r.stdout)
        assert file_errors(r.out_json(), "a/module.yaml"), bad


def test_depends_on_valid_on_any_schema(rig, tree):
    tree("core/module.yaml", MOD)
    tree("a/prefs.yaml", 'version: "1"\nschema: "preferences"\n' + deps("core")
         + "preferences: []\n")
    tree("b/env.yaml", ENV_HDR + deps("core") + """\
environments:
  - language: ruby
    versions: ["3"]
    manager: {name: rbenv}
""")
    r = rig("validate", tree.base)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


# ---------------------------------------------------------------------------
# Module ordering
# ---------------------------------------------------------------------------

def test_topological_order_with_alphabetical_ties(rig, tree):
    tree("a/module.yaml", MOD + deps("c"))
    tree("b/module.yaml", MOD)
    tree("c/module.yaml", MOD)
    tree("d/module.yaml", MOD + deps("b"))
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["b", "c", "a", "d"]


def test_order_chain_reverse_alpha(rig, tree):
    tree("a/module.yaml", MOD + deps("b"))
    tree("b/module.yaml", MOD + deps("c"))
    tree("c/module.yaml", MOD)
    tree("z/module.yaml", MOD)
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["c", "b", "a", "z"]


def test_order_lexicographic_tie_break_after_release(rig, tree):
    tree("m/module.yaml", MOD + deps("z"))
    tree("x/module.yaml", MOD)
    tree("z/module.yaml", MOD)
    tree("a/module.yaml", MOD + deps("m"))
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    # eligible initially: x, z -> x; then z; then m; then a
    assert names(r.out_json()) == ["x", "z", "m", "a"]


def test_depends_on_merged_across_files_and_deduped(rig, tree):
    tree("app/module.yaml", MOD + deps("core", "core"))
    tree("app/environments.yaml", ENV_HDR + deps("core", "tools") + """\
environments:
  - language: ruby
    versions: ["3"]
    manager: {name: rbenv}
""")
    tree("core/module.yaml", MOD)
    tree("tools/module.yaml", MOD)
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["core", "tools", "app"]
    assert module_by_name(r.out_json(), "app")["actions"] == [
        {"type": "install_runtime", "language": "ruby", "version": "3", "manager": "rbenv"},
    ]


def test_depends_on_in_secondary_file_only(rig, tree):
    tree("aa/module.yaml", MOD)
    tree("aa/prefs.yaml", 'version: "1"\nschema: "preferences"\n' + deps("zz")
         + "preferences: []\n")
    tree("zz/module.yaml", MOD)
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["zz", "aa"]


def test_depends_on_nested_module_name(rig, tree):
    tree("a/module.yaml", MOD + deps("lang/ruby"))
    tree("lang/ruby/module.yaml", MOD)
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["lang/ruby", "a"]


def test_dependency_order_with_module_filter(rig, tree):
    tree("a/module.yaml", MOD + deps("b"))
    tree("b/module.yaml", MOD)
    tree("c/module.yaml", MOD)
    r = rig("plan", tree.base, "--module", "a", "b")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["b", "a"]


# ---------------------------------------------------------------------------
# Errors: missing dependency
# ---------------------------------------------------------------------------

def test_missing_dependency_nonexistent(rig, tree):
    tree("webserver/module.yaml", MOD + deps("networking"))
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {
        "error": "missing_dependency", "module": "webserver", "missing": "networking",
    }


def test_missing_dependency_after_module_filter(rig, tree):
    tree("dev/module.yaml", MOD + deps("core"))
    tree("core/module.yaml", MOD)
    r = rig("plan", tree.base, "--module", "dev")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev", "missing": "core"}


def test_missing_dependency_after_os_filter(rig, tree):
    tree("dev/module.yaml", MOD + "os:\n  name: macos\n" + deps("core"))
    tree("core/module.yaml", MOD + "os:\n  name: linux\n")
    r = rig("plan", tree.base, "--os", "macos")
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "dev", "missing": "core"}


def test_excluded_module_dependencies_not_checked(rig, tree):
    tree("dev/module.yaml", MOD + "os:\n  name: linux\n" + deps("nothing"))
    tree("core/module.yaml", MOD + "os:\n  name: macos\n")
    r = rig("plan", tree.base, "--os", "macos")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["core"]
    r = rig("plan", tree.base, "--module", "core")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["core"]


def test_excluded_cycle_not_checked(rig, tree):
    tree("a/module.yaml", MOD + deps("b"))
    tree("b/module.yaml", MOD + deps("a"))
    tree("c/module.yaml", MOD)
    r = rig("plan", tree.base, "--module", "c")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["c"]


# ---------------------------------------------------------------------------
# Errors: circular dependency
# ---------------------------------------------------------------------------

def test_circular_dependency_three(rig, tree):
    tree("a/module.yaml", MOD + deps("b"))
    tree("b/module.yaml", MOD + deps("c"))
    tree("c/module.yaml", MOD + deps("a"))
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert set(err) == {"error", "cycle"}
    assert err["error"] == "circular_dependency"
    is_cycle(err["cycle"], {"a": {"b"}, "b": {"c"}, "c": {"a"}})
    assert set(err["cycle"]) == {"a", "b", "c"}


def test_circular_dependency_self(rig, tree):
    tree("a/module.yaml", MOD + deps("a"))
    r = rig("plan", tree.base)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "circular_dependency"
    assert err["cycle"] == ["a", "a"]


def test_circular_dependency_with_acyclic_parts(rig, tree):
    tree("base/module.yaml", MOD)
    tree("x/module.yaml", MOD + deps("base", "y"))
    tree("y/module.yaml", MOD + deps("x"))
    tree("z/module.yaml", MOD + deps("x"))
    r = rig("plan", tree.base)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "circular_dependency"
    is_cycle(err["cycle"], {"x": {"base", "y"}, "y": {"x"}, "z": {"x"}})
    assert set(err["cycle"]) == {"x", "y"}


# ---------------------------------------------------------------------------
# Error precedence
# ---------------------------------------------------------------------------

def test_file_not_found_before_missing_dependency(rig, tree):
    tree("a/module.yaml", MOD + deps("ghost") + """\
actions:
  - type: link
    source: nope
    destination: ~/.nope
""")
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def test_file_not_found_before_circular(rig, tree):
    tree("a/module.yaml", MOD + deps("b"))
    tree("b/module.yaml", MOD + deps("a") + """\
actions:
  - type: copy
    source: nope
    destination: ~/.nope
""")
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "file_not_found"


def _conflicting(tree):
    tree("a/f", "x")
    tree("b/f", "y")
    link = "actions:\n  - type: link\n    source: f\n    destination: ~/.same\n"
    return link


def test_missing_dependency_before_conflict(rig, tree):
    link = _conflicting(tree)
    tree("a/module.yaml", MOD + deps("ghost") + link)
    tree("b/module.yaml", MOD + link)
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.err_json() == {"error": "missing_dependency", "module": "a", "missing": "ghost"}


def test_circular_before_conflict(rig, tree):
    link = _conflicting(tree)
    tree("a/module.yaml", MOD + deps("b") + link)
    tree("b/module.yaml", MOD + deps("a") + link)
    r = rig("plan", tree.base)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "circular_dependency"
    is_cycle(err["cycle"], {"a": {"b"}, "b": {"a"}})


def test_conflict_still_reported_with_valid_deps(rig, tree):
    link = _conflicting(tree)
    tree("a/module.yaml", MOD + deps("b") + link)
    tree("b/module.yaml", MOD + link)
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "conflict"
