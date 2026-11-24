"""Acceptance tests: manifest schema, profile composition, --profile, list-profiles."""

import json

import pytest

from conftest import write

MOD = 'version: "1"\nschema: "module"\n'
MAN = 'version: "1"\nschema: "manifest"\n'

SPEC_MANIFEST = MAN + """
profiles:
  minimal:
    modules:
      - core

  work:
    extends: minimal
    modules:
      - dev-tools
      - work-apps

  personal:
    extends: minimal
    modules:
      - dev-tools
      - media
      - gaming

  full:
    extends: work
    modules:
      - media
      - gaming
"""

SPEC_MODULES = ["core", "dev-tools", "work-apps", "media", "gaming"]


def deps(*names):
    return "depends_on:\n" + "".join(f"  - {n}\n" for n in names)


def mods(tree, *names, body=""):
    for n in names:
        write(tree, f"{n}/module.yaml", MOD + body)


def plan_ok(r):
    assert r.code == 0, r.stderr
    return r.out_json()


def names(plan):
    return [m["name"] for m in plan["modules"]]


def err_payload(r):
    """Error JSON; plan errors go to stderr. Accept stdout as fallback for list-profiles."""
    text = r.stderr.strip() or r.stdout.strip()
    return json.loads(text)


def file_errors(payload, path):
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    return matches[0].get("errors", [])


def spec_tree(tree):
    mods(tree, *SPEC_MODULES)
    write(tree, "manifest.yaml", SPEC_MANIFEST)


# --------------------------------------------------------------------------
# list-profiles
# --------------------------------------------------------------------------

def test_list_profiles_spec_example(rig, tree):
    spec_tree(tree)
    r = rig("list-profiles", tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "profiles": [
            {"name": "full", "modules": ["core", "dev-tools", "gaming", "media", "work-apps"]},
            {"name": "minimal", "modules": ["core"]},
            {"name": "personal", "modules": ["core", "dev-tools", "gaming", "media"]},
            {"name": "work", "modules": ["core", "dev-tools", "work-apps"]},
        ]
    }


def test_list_profiles_no_manifest(rig, tree):
    mods(tree, "core", "shell")
    r = rig("list-profiles", tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": []}


def test_list_profiles_empty_dir(rig, tree):
    r = rig("list-profiles", tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": []}


def test_list_profiles_dedup_within_and_across(rig, tree):
    mods(tree, "core", "zsh", "git")
    write(tree, "manifest.yaml", MAN + """profiles:
  base:
    modules: [zsh, core, zsh]
  dev:
    extends: base
    modules: [core, git, git, zsh]
""")
    r = rig("list-profiles", tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "profiles": [
            {"name": "base", "modules": ["core", "zsh"]},
            {"name": "dev", "modules": ["core", "git", "zsh"]},
        ]
    }


def test_list_profiles_json_manifest(rig, tree):
    mods(tree, "core", "shell")
    write(tree, "manifest.json", json.dumps({
        "version": "1", "schema": "manifest",
        "profiles": {"b": {"modules": ["shell"], "extends": "a"},
                     "a": {"modules": ["core"]}},
    }))
    r = rig("list-profiles", tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "profiles": [
            {"name": "a", "modules": ["core"]},
            {"name": "b", "modules": ["core", "shell"]},
        ]
    }


def test_list_profiles_deep_transitive(rig, tree):
    mods(tree, "m1", "m2", "m3", "m4")
    write(tree, "manifest.yaml", MAN + """profiles:
  l1: {modules: [m1]}
  l2: {extends: l1, modules: [m2]}
  l3: {extends: l2, modules: [m3]}
  l4: {extends: l3, modules: [m4]}
""")
    r = rig("list-profiles", tree)
    assert r.code == 0, r.stderr
    got = {p["name"]: p["modules"] for p in r.out_json()["profiles"]}
    assert got == {"l1": ["m1"], "l2": ["m1", "m2"], "l3": ["m1", "m2", "m3"],
                   "l4": ["m1", "m2", "m3", "m4"]}


def test_list_profiles_does_not_include_dependencies(rig, tree):
    write(tree, "core/module.yaml", MOD)
    write(tree, "python-env/module.yaml", MOD + deps("core"))
    write(tree, "manifest.yaml", MAN + "profiles:\n  p:\n    modules: [python-env]\n")
    r = rig("list-profiles", tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": [{"name": "p", "modules": ["python-env"]}]}


def test_list_profiles_invalid_profile(rig, tree):
    mods(tree, "core")
    write(tree, "manifest.yaml", MAN + """profiles:
  ok:
    modules: [core]
  zbad:
    modules: [core, nope, alsonope]
""")
    r = rig("list-profiles", tree)
    assert r.code == 1
    err = err_payload(r)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "zbad"
    assert err["missing_modules"] == ["alsonope", "nope"]


def test_list_profiles_invalid_profile_inherited_and_first_alphabetical(rig, tree):
    mods(tree, "core", "git")
    write(tree, "manifest.yaml", MAN + """profiles:
  zbase:
    modules: [core, ghost]
  child:
    extends: zbase
    modules: [git, phantom]
""")
    r = rig("list-profiles", tree)
    assert r.code == 1
    err = err_payload(r)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "child"
    assert err["missing_modules"] == ["ghost", "phantom"]


def _assert_inheritance_cycle(r, extends):
    assert r.code == 1
    err = err_payload(r)
    assert err["error"] == "circular_inheritance"
    cycle = err["cycle"]
    assert isinstance(cycle, list) and len(cycle) >= 2
    assert cycle[0] == cycle[-1]
    for x, y in zip(cycle, cycle[1:]):
        assert extends[x] == y, (cycle, extends)
    return cycle


CYCLE_MANIFEST = MAN + """profiles:
  a: {extends: b, modules: [core]}
  b: {extends: c, modules: [core]}
  c: {extends: a, modules: [core]}
"""


def test_list_profiles_circular_inheritance(rig, tree):
    mods(tree, "core")
    write(tree, "manifest.yaml", CYCLE_MANIFEST)
    cycle = _assert_inheritance_cycle(rig("list-profiles", tree),
                                      {"a": "b", "b": "c", "c": "a"})
    assert sorted(set(cycle)) == ["a", "b", "c"]


def test_list_profiles_circular_inheritance_two(rig, tree):
    mods(tree, "core")
    write(tree, "manifest.yaml", MAN + """profiles:
  x: {extends: y, modules: [core]}
  y: {extends: x, modules: [core]}
""")
    cycle = _assert_inheritance_cycle(rig("list-profiles", tree), {"x": "y", "y": "x"})
    assert sorted(set(cycle)) == ["x", "y"]


def test_list_profiles_validation_error_exit_1(rig, tree):
    mods(tree, "core")
    write(tree, "manifest.yaml", MAN + "profiles:\n  a:\n    extends: nope\n    modules: [core]\n")
    r = rig("list-profiles", tree)
    assert r.code == 1


# --------------------------------------------------------------------------
# plan --profile
# --------------------------------------------------------------------------

def test_plan_profile_restricts_modules(rig, tree):
    spec_tree(tree)
    assert names(plan_ok(rig("plan", tree, "--profile", "minimal"))) == ["core"]
    assert sorted(names(plan_ok(rig("plan", tree, "--profile", "work")))) == [
        "core", "dev-tools", "work-apps"]
    assert sorted(names(plan_ok(rig("plan", tree, "--profile", "full")))) == sorted(SPEC_MODULES)


def test_plan_without_profile_uses_all_modules_with_manifest_present(rig, tree):
    spec_tree(tree)
    write(tree, "extra/module.yaml", MOD)
    assert sorted(names(plan_ok(rig("plan", tree)))) == sorted(SPEC_MODULES + ["extra"])


def test_plan_spec_example_ordering(rig, tree):
    write(tree, "core/module.yaml", MOD)
    write(tree, "shell/module.yaml", MOD)
    write(tree, "python-env/module.yaml", MOD + deps("core"))
    write(tree, "manifest.yaml", MAN + """profiles:
  base:
    modules:
      - core
      - shell
  dev:
    extends: base
    modules:
      - python-env
""")
    plan = plan_ok(rig("plan", tree, "--profile", "dev", "--os", "macos"))
    assert names(plan) == ["core", "shell", "python-env"]


def test_plan_profile_ties_follow_profile_order(rig, tree):
    mods(tree, "alpha", "mid", "zeta")
    write(tree, "manifest.yaml", MAN + """profiles:
  base:
    modules: [zeta]
  p:
    extends: base
    modules: [mid, alpha]
""")
    assert names(plan_ok(rig("plan", tree, "--profile", "p"))) == ["zeta", "mid", "alpha"]
    # without --profile, alphabetical tie-break is unchanged
    assert names(plan_ok(rig("plan", tree))) == ["alpha", "mid", "zeta"]


def test_plan_profile_dependencies_before_dependents(rig, tree):
    write(tree, "app/module.yaml", MOD + deps("lib"))
    write(tree, "lib/module.yaml", MOD)
    write(tree, "other/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + "profiles:\n  p:\n    modules: [app, other, lib]\n")
    plan = plan_ok(rig("plan", tree, "--profile", "p"))
    order = names(plan)
    assert sorted(order) == ["app", "lib", "other"]
    assert order.index("lib") < order.index("app")


def test_plan_profile_auto_includes_dependency(rig, tree):
    write(tree, "core/module.yaml", MOD)
    write(tree, "python-env/module.yaml", MOD + deps("core"))
    write(tree, "media/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + "profiles:\n  p:\n    modules: [python-env]\n")
    plan = plan_ok(rig("plan", tree, "--profile", "p"))
    assert names(plan) == ["core", "python-env"]


def test_plan_profile_auto_includes_transitive_dependency(rig, tree):
    write(tree, "base/module.yaml", MOD)
    write(tree, "core/module.yaml", MOD + deps("base"))
    write(tree, "python-env/module.yaml", MOD + deps("core"))
    write(tree, "unrelated/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + "profiles:\n  p:\n    modules: [python-env]\n")
    plan = plan_ok(rig("plan", tree, "--profile", "p"))
    assert names(plan) == ["base", "core", "python-env"]


def test_plan_profile_with_os_filter(rig, tree):
    write(tree, "core/module.yaml", MOD)
    write(tree, "linuxonly/module.yaml", MOD + "os:\n  name: linux\n")
    write(tree, "maconly/module.yaml", MOD + "os:\n  name: macos\n")
    write(tree, "outside/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + "profiles:\n  p:\n    modules: [core, linuxonly, maconly]\n")
    assert sorted(names(plan_ok(rig("plan", tree, "--profile", "p", "--os", "macos")))) == [
        "core", "maconly"]
    assert sorted(names(plan_ok(rig("plan", tree, "--profile", "p", "--os", "linux")))) == [
        "core", "linuxonly"]


def test_plan_profile_module_intersection(rig, tree):
    spec_tree(tree)
    plan = plan_ok(rig("plan", tree, "--profile", "work", "--module", "dev-tools", "media",
                       "unknown-mod"))
    assert names(plan) == ["dev-tools"]


def test_plan_profile_module_intersection_empty(rig, tree):
    spec_tree(tree)
    plan = plan_ok(rig("plan", tree, "--profile", "minimal", "--module", "media"))
    assert plan == {"modules": []}


def test_plan_profile_module_unknown_only_empty(rig, tree):
    spec_tree(tree)
    plan = plan_ok(rig("plan", tree, "--profile", "full", "--module", "nope"))
    assert plan == {"modules": []}


def test_plan_profile_module_intersection_then_dependency_inclusion(rig, tree):
    write(tree, "core/module.yaml", MOD)
    write(tree, "python-env/module.yaml", MOD + deps("core"))
    write(tree, "media/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + "profiles:\n  p:\n    modules: [python-env, media]\n")
    plan = plan_ok(rig("plan", tree, "--profile", "p", "--module", "python-env"))
    assert names(plan) == ["core", "python-env"]


def test_plan_profile_actions_unchanged(rig, tree, home):
    write(tree, "core/module.yaml", MOD + "actions:\n  - type: link\n    source: rc\n"
          "    destination: ~/.rc\n")
    write(tree, "core/rc", "x")
    write(tree, "manifest.yaml", MAN + "profiles:\n  p:\n    modules: [core]\n")
    plan = plan_ok(rig("plan", tree, "--profile", "p"))
    assert plan == {"modules": [{"name": "core", "actions": [
        {"type": "link", "source": str(tree / "core" / "rc"),
         "destination": f"{home}/.rc", "elevated": False}]}]}


def test_plan_profile_no_manifest(rig, tree):
    mods(tree, "core")
    r = rig("plan", tree, "--profile", "work")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "no_manifest",
                            "details": "no manifest found but --profile was specified"}


def test_plan_unknown_profile(rig, tree):
    spec_tree(tree)
    r = rig("plan", tree, "--profile", "gaming-rig")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "unknown_profile", "details": "unknown profile 'gaming-rig'"}


def test_plan_invalid_profile(rig, tree):
    mods(tree, "core")
    write(tree, "manifest.yaml", MAN + """profiles:
  base:
    modules: [core, ghost]
  dev:
    extends: base
    modules: [core, zed, alpha]
""")
    r = rig("plan", tree, "--profile", "dev")
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "invalid_profile"
    # Spec: "If multiple profiles are invalid at once, we report the
    # alphabetically first invalid profile name" -> 'base' (resolved: core, ghost).
    assert err["profile"] == "base"
    assert err["missing_modules"] == ["ghost"]


def test_plan_circular_inheritance(rig, tree):
    mods(tree, "core")
    write(tree, "manifest.yaml", CYCLE_MANIFEST)
    r = rig("plan", tree, "--profile", "a")
    assert r.stdout.strip() == ""
    cycle = _assert_inheritance_cycle(r, {"a": "b", "b": "c", "c": "a"})
    assert sorted(set(cycle)) == ["a", "b", "c"]


# --------------------------------------------------------------------------
# validation of the manifest schema
# --------------------------------------------------------------------------

def test_validate_manifest_valid(rig, tree):
    spec_tree(tree)
    r = rig("validate", tree)
    assert r.code == 0, r.stdout
    payload = r.out_json()
    assert payload["valid"] is True
    entry = next(f for f in payload["files"] if f["path"] == "manifest.yaml")
    assert entry["valid"] is True


def test_validate_manifest_json_valid(rig, tree):
    mods(tree, "core")
    write(tree, "manifest.json", json.dumps(
        {"version": "1", "schema": "manifest", "profiles": {"a": {"modules": ["core"]}}}))
    r = rig("validate", tree)
    assert r.code == 0, r.stdout
    assert r.out_json()["valid"] is True


def test_validate_unknown_extends(rig, tree):
    mods(tree, "core")
    write(tree, "manifest.yaml", MAN + "profiles:\n  a:\n    extends: nope\n    modules: [core]\n")
    r = rig("validate", tree)
    assert r.code == 1
    errs = file_errors(r.out_json(), "manifest.yaml")
    assert "profiles.a.extends: unknown profile 'nope'" in errs


def test_validate_multiple_manifests(rig, tree):
    mods(tree, "core")
    write(tree, "manifest.yaml", MAN + "profiles:\n  a:\n    modules: [core]\n")
    write(tree, "profiles.yaml", MAN + "profiles:\n  b:\n    modules: [core]\n")
    r = rig("validate", tree)
    assert r.code == 1
    payload = r.out_json()
    assert payload["valid"] is False
    msg = "multiple 'manifest' schemas found \u2014 only one is allowed"
    all_errs = file_errors(payload, "manifest.yaml") + file_errors(payload, "profiles.yaml")
    assert msg in all_errs


def test_validate_manifest_in_module_dir(rig, tree):
    write(tree, "core/module.yaml", MOD)
    write(tree, "core/manifest.yaml", MAN + "profiles:\n  a:\n    modules: [core]\n")
    r = rig("validate", tree)
    assert r.code == 1
    errs = file_errors(r.out_json(), "core/manifest.yaml")
    assert "manifest schema must be in the root directory, found in 'core'" in errs


@pytest.mark.parametrize("body", [
    "",
    "profiles: {}\n",
    "profiles: []\n",
    "profiles: hello\n",
    "profiles:\n  a: {}\n",
    "profiles:\n  a:\n    modules: []\n",
    "profiles:\n  a:\n    modules: core\n",
    "profiles:\n  a:\n    modules: ['']\n",
    "profiles:\n  a:\n    modules: [core, 5]\n",
    "profiles:\n  a:\n    modules: [core]\n  b:\n    modules: []\n",
], ids=["missing", "empty-obj", "list", "string", "no-modules", "empty-modules",
        "modules-string", "empty-entry", "non-string-entry", "second-profile-empty"])
def test_validate_manifest_invalid(rig, tree, body):
    mods(tree, "core")
    write(tree, "manifest.yaml", MAN + body)
    r = rig("validate", tree)
    assert r.code == 1
    payload = r.out_json()
    assert payload["valid"] is False
    errs = file_errors(payload, "manifest.yaml")
    assert errs
    assert not any("unrecognized schema" in e for e in errs), errs


def test_plan_fails_on_invalid_manifest(rig, tree):
    mods(tree, "core")
    write(tree, "manifest.yaml", MAN + "profiles: {}\n")
    r = rig("plan", tree)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"
