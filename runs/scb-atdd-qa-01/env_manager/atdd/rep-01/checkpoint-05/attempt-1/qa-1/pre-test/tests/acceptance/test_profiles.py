"""Acceptance tests for profile composition: the `manifest` schema,
`plan --profile` and `list-profiles`."""

import json

import pytest


def mod(**extra):
    cfg = {"version": "1", "schema": "module"}
    cfg.update(extra)
    return cfg


def manifest(profiles):
    return {"version": "1", "schema": "manifest", "profiles": profiles}


def names(plan):
    return [m["name"] for m in plan["modules"]]


def error_payload(r):
    """Error JSON; prefer stderr, fall back to stdout."""
    text = r.stderr.strip() or r.stdout.strip()
    return json.loads(text)


def all_errors(payload):
    out = []
    for f in payload["files"]:
        out.extend(f.get("errors", []))
    return out


SPEC_MANIFEST = """\
version: "1"
schema: "manifest"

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


def spec_tree(tree):
    tree.write("manifest.yaml", SPEC_MANIFEST)
    for m in SPEC_MODULES:
        tree.module(m, mod())


# --------------------------------------------------------------------------
# list-profiles
# --------------------------------------------------------------------------

def test_list_profiles_spec_example(rig, tree):
    spec_tree(tree)
    r = rig("list-profiles", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "profiles": [
            {"name": "full",
             "modules": ["core", "dev-tools", "gaming", "media", "work-apps"]},
            {"name": "minimal", "modules": ["core"]},
            {"name": "personal",
             "modules": ["core", "dev-tools", "gaming", "media"]},
            {"name": "work", "modules": ["core", "dev-tools", "work-apps"]},
        ]
    }


def test_list_profiles_no_manifest(rig, tree):
    tree.module("core", mod())
    r = rig("list-profiles", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": []}


def test_list_profiles_deduplicates(rig, tree):
    tree.write("manifest.json", manifest({
        "base": {"modules": ["core", "core"]},
        "child": {"extends": "base", "modules": ["core", "shell", "shell"]},
    }))
    tree.module("core", mod())
    tree.module("shell", mod())
    r = rig("list-profiles", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": [
        {"name": "base", "modules": ["core"]},
        {"name": "child", "modules": ["core", "shell"]},
    ]}


def test_list_profiles_invalid_profile_first_alphabetical(rig, tree):
    tree.write("manifest.json", manifest({
        "beta": {"modules": ["ghost"]},
        "base": {"modules": ["core", "phantom"]},
        "alpha": {"extends": "base", "modules": ["nope"]},
        "ok": {"modules": ["core"]},
    }))
    tree.module("core", mod())
    r = rig("list-profiles", tree.path)
    assert r.code == 1, r.stdout
    err = error_payload(r)
    assert err["error"] == "invalid_profile", err
    assert err["profile"] == "alpha", err
    assert err["missing_modules"] == ["nope", "phantom"], err


def test_list_profiles_invalid_profile_inherited_only(rig, tree):
    tree.write("manifest.json", manifest({
        "parent": {"modules": ["zzz", "core", "aaa"]},
        "zchild": {"extends": "parent", "modules": ["core"]},
    }))
    tree.module("core", mod())
    r = rig("list-profiles", tree.path)
    assert r.code == 1
    err = error_payload(r)
    assert err["error"] == "invalid_profile", err
    assert err["profile"] == "parent", err
    assert err["missing_modules"] == ["aaa", "zzz"], err


def _check_inherit_cycle(r, extends):
    assert r.code == 1, r.stdout
    err = error_payload(r)
    assert err["error"] == "circular_inheritance", err
    cycle = err["cycle"]
    assert isinstance(cycle, list) and len(cycle) >= 2, err
    assert cycle[0] == cycle[-1], err
    for x, y in zip(cycle, cycle[1:]):
        assert extends.get(x) == y, (x, y, err)
    return cycle


CYCLE_PROFILES = {
    "a": {"extends": "b", "modules": ["core"]},
    "b": {"extends": "c", "modules": ["core"]},
    "c": {"extends": "a", "modules": ["core"]},
    "plain": {"modules": ["core"]},
}
CYCLE_EXTENDS = {"a": "b", "b": "c", "c": "a"}


def test_list_profiles_circular_inheritance(rig, tree):
    tree.write("manifest.json", manifest(CYCLE_PROFILES))
    tree.module("core", mod())
    cycle = _check_inherit_cycle(rig("list-profiles", tree.path), CYCLE_EXTENDS)
    assert set(cycle) == {"a", "b", "c"}


def test_list_profiles_circular_two(rig, tree):
    tree.write("manifest.json", manifest({
        "x": {"extends": "y", "modules": ["core"]},
        "y": {"extends": "x", "modules": ["core"]},
    }))
    tree.module("core", mod())
    _check_inherit_cycle(rig("list-profiles", tree.path), {"x": "y", "y": "x"})


def test_list_profiles_validation_error_exit_1(rig, tree):
    tree.write("manifest.json", manifest({"p": {"modules": []}}))
    tree.module("core", mod())
    r = rig("list-profiles", tree.path)
    assert r.code == 1


def test_list_profiles_nested_module_names(rig, tree):
    tree.write("manifest.json", manifest({"p": {"modules": ["tools/git", "core"]}}))
    tree.module("core", mod())
    tree.module("tools/git", mod())
    r = rig("list-profiles", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": [
        {"name": "p", "modules": ["core", "tools/git"]}]}


# --------------------------------------------------------------------------
# plan --profile
# --------------------------------------------------------------------------

def test_plan_profile_restricts_modules(rig, tree):
    spec_tree(tree)
    r = rig("plan", tree.path, "--profile", "work")
    assert r.code == 0, r.stderr
    assert sorted(names(r.out_json())) == ["core", "dev-tools", "work-apps"]


def test_plan_profile_minimal(rig, tree):
    spec_tree(tree)
    r = rig("plan", tree.path, "--profile", "minimal")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["core"]


def test_plan_without_profile_uses_all_modules(rig, tree):
    spec_tree(tree)
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == sorted(SPEC_MODULES)


def test_plan_profile_order_follows_resolved_profile(rig, tree):
    tree.write("manifest.json", manifest({
        "base": {"modules": ["zeta", "mid"]},
        "top": {"extends": "base", "modules": ["alpha"]},
    }))
    for m in ("alpha", "mid", "zeta", "other"):
        tree.module(m, mod())
    r = rig("plan", tree.path, "--profile", "top")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["zeta", "mid", "alpha"]


SPEC_EX_MANIFEST = """\
version: "1"
schema: "manifest"

profiles:
  base:
    modules:
      - core
      - shell
  dev:
    extends: base
    modules:
      - python-env
"""


def test_plan_profile_spec_example(rig, tree):
    tree.write("manifest.yaml", SPEC_EX_MANIFEST)
    tree.module("core", mod())
    tree.module("shell", mod())
    tree.module("python-env", mod(depends_on=["core"]))
    r = rig("plan", tree.path, "--profile", "dev", "--os", "macos")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["core", "shell", "python-env"]


def test_plan_profile_dependency_before_dependent(rig, tree):
    tree.write("manifest.json", manifest({
        "p": {"modules": ["app", "lib"]},
    }))
    tree.module("app", mod(depends_on=["lib"]))
    tree.module("lib", mod())
    r = rig("plan", tree.path, "--profile", "p")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["lib", "app"]


def test_plan_profile_auto_includes_dependency(rig, tree):
    tree.write("manifest.json", manifest({"p": {"modules": ["python-env"]}}))
    tree.module("core", mod())
    tree.module("python-env", mod(depends_on=["core"]))
    tree.module("other", mod())
    r = rig("plan", tree.path, "--profile", "p")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["core", "python-env"]


def test_plan_profile_with_os_filter(rig, tree):
    tree.write("manifest.json", manifest({"p": {"modules": ["a", "b"]}}))
    tree.module("a", mod(os={"name": "macos"}))
    tree.module("b", mod(os={"name": "linux"}))
    tree.module("c", mod(os={"name": "macos"}))
    r = rig("plan", tree.path, "--profile", "p", "--os", "macos")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["a"]


def test_plan_profile_with_module_intersection(rig, tree):
    spec_tree(tree)
    r = rig("plan", tree.path, "--profile", "work",
            "--module", "dev-tools", "media", "unknown")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["dev-tools"]


def test_plan_profile_with_module_empty_intersection(rig, tree):
    spec_tree(tree)
    r = rig("plan", tree.path, "--profile", "minimal", "--module", "media")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}


def test_plan_profile_no_manifest(rig, tree):
    tree.module("core", mod())
    r = rig("plan", tree.path, "--profile", "work")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {
        "error": "no_manifest",
        "details": "no manifest found but --profile was specified",
    }


def test_plan_unknown_profile(rig, tree):
    spec_tree(tree)
    r = rig("plan", tree.path, "--profile", "nope")
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "unknown_profile", err
    assert err["details"] == "unknown profile 'nope'", err


def test_plan_invalid_profile_requested(rig, tree):
    tree.write("manifest.json", manifest({"work": {"modules": ["core", "ghost"]}}))
    tree.module("core", mod())
    r = rig("plan", tree.path, "--profile", "work")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "invalid_profile", err
    assert err["profile"] == "work", err
    assert err["missing_modules"] == ["ghost"], err


def test_plan_circular_inheritance(rig, tree):
    tree.write("manifest.json", manifest(CYCLE_PROFILES))
    tree.module("core", mod())
    r = rig("plan", tree.path, "--profile", "a")
    assert r.stdout.strip() == ""
    _check_inherit_cycle(r, CYCLE_EXTENDS)


# --------------------------------------------------------------------------
# validate: manifest schema
# --------------------------------------------------------------------------

def test_validate_accepts_manifest(rig, tree):
    spec_tree(tree)
    r = rig("validate", tree.path)
    assert r.code == 0, r.stdout
    payload = r.out_json()
    assert payload["valid"] is True
    entry = [f for f in payload["files"] if f["path"] == "manifest.yaml"]
    assert entry == [{"path": "manifest.yaml", "valid": True}]


def _invalid_manifest(rig, tree, cfg, *needles):
    tree.write("manifest.json", cfg)
    tree.module("core", mod())
    r = rig("validate", tree.path)
    assert r.code == 1, r.stdout
    payload = r.out_json()
    assert payload["valid"] is False
    entry = [f for f in payload["files"] if f["path"] == "manifest.json"][0]
    assert entry["valid"] is False, payload
    errs = entry["errors"]
    assert any(all(n in e for n in needles) for e in errs), errs
    return errs


def test_manifest_profiles_required(rig, tree):
    _invalid_manifest(rig, tree, {"version": "1", "schema": "manifest"}, "profiles")


@pytest.mark.parametrize("value", [{}, [], "work", ["core"]])
def test_manifest_profiles_invalid(rig, tree, value):
    _invalid_manifest(rig, tree, manifest(value), "profiles")


@pytest.mark.parametrize("profile", [
    {},
    {"modules": []},
    {"modules": "core"},
    {"extends": "x"},
])
def test_manifest_profile_modules_invalid(rig, tree, profile):
    profiles = {"broken": profile, "x": {"modules": ["core"]}}
    _invalid_manifest(rig, tree, manifest(profiles), "modules")


@pytest.mark.parametrize("modules", [[""], ["core", 3], ["core", None]])
def test_manifest_module_entries_must_be_nonempty_strings(rig, tree, modules):
    _invalid_manifest(rig, tree, manifest({"p": {"modules": modules}}), "modules")


def test_manifest_unknown_extends(rig, tree):
    errs = _invalid_manifest(rig, tree, manifest({
        "work": {"extends": "ghost", "modules": ["core"]},
    }), "extends")
    assert "profiles.work.extends: unknown profile 'ghost'" in errs, errs


def test_manifest_in_module_directory(rig, tree):
    tree.module("core", mod(), name="module.json")
    tree.write("core/manifest.json", manifest({"p": {"modules": ["core"]}}))
    r = rig("validate", tree.path)
    assert r.code == 1, r.stdout
    payload = r.out_json()
    assert payload["valid"] is False
    msg = "manifest schema must be in the root directory, found in 'core'"
    entry = [f for f in payload["files"] if f["path"] == "core/manifest.json"][0]
    assert msg in entry.get("errors", []), payload


def test_multiple_manifests(rig, tree):
    tree.write("manifest.json", manifest({"p": {"modules": ["core"]}}))
    tree.write("profiles.yaml",
               'version: "1"\nschema: "manifest"\nprofiles:\n'
               '  q:\n    modules:\n      - core\n')
    tree.module("core", mod())
    r = rig("validate", tree.path)
    assert r.code == 1, r.stdout
    payload = r.out_json()
    assert payload["valid"] is False
    msg = "multiple 'manifest' schemas found \u2014 only one is allowed"
    assert msg in all_errors(payload), payload
    flagged = [f["path"] for f in payload["files"] if msg in f.get("errors", [])]
    assert flagged and set(flagged) <= {"manifest.json", "profiles.yaml"}
    core = [f for f in payload["files"] if f["path"] == "core/rig.json"][0]
    assert core == {"path": "core/rig.json", "valid": True}


def test_invalid_manifest_blocks_plan(rig, tree):
    tree.write("manifest.json", manifest({"p": {"modules": []}}))
    tree.module("core", mod())
    r = rig("plan", tree.path)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


def test_plan_profile_auto_includes_transitive_dependencies(rig, tree):
    tree.write("manifest.json", manifest({"p": {"modules": ["app"]}}))
    tree.module("app", mod(depends_on=["lib"]))
    tree.module("lib", mod(depends_on=["base"]))
    tree.module("base", mod())
    tree.module("unrelated", mod())
    r = rig("plan", tree.path, "--profile", "p")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["base", "lib", "app"]
