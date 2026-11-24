"""Acceptance tests: manifest schema, profile composition, --profile, list-profiles."""
import json

import pytest

from helpers import errors_text, file_entry, run_rig


SPEC_MANIFEST = '''version: "1"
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
'''

SPEC_MODULES = ["core", "dev-tools", "work-apps", "media", "gaming"]


def manifest(profiles, **over):
    data = {"version": "1", "schema": "manifest", "profiles": profiles}
    data.update(over)
    return data


def plan(tree, *extra):
    return run_rig("plan", tree.root, *extra)


def ok_plan(tree, *extra):
    r = plan(tree, *extra)
    assert r.code == 0, r.stderr
    return r.out_json()


def names(p):
    return [m["name"] for m in p["modules"]]


def list_profiles(tree):
    return run_rig("list-profiles", tree.root)


def error_json(r):
    text = r.stderr.strip() or r.stdout.strip()
    return json.loads(text)


def spec_tree(tree):
    tree.write("manifest.yaml", SPEC_MANIFEST)
    for m in SPEC_MODULES:
        tree.mod(f"{m}/module.json")


# ---------------------------------------------------------------------------
# list-profiles
# ---------------------------------------------------------------------------

def test_list_profiles_spec_example(tree):
    spec_tree(tree)
    r = list_profiles(tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": [
        {"name": "full", "modules": ["core", "dev-tools", "gaming", "media", "work-apps"]},
        {"name": "minimal", "modules": ["core"]},
        {"name": "personal", "modules": ["core", "dev-tools", "gaming", "media"]},
        {"name": "work", "modules": ["core", "dev-tools", "work-apps"]},
    ]}


def test_list_profiles_no_manifest(tree):
    tree.mod("core/module.json")
    r = list_profiles(tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": []}


def test_list_profiles_empty_dir_no_manifest(tree):
    r = list_profiles(tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": []}


def test_list_profiles_json_manifest_and_dedup(tree):
    tree.write("profiles.json", manifest({
        "base": {"modules": ["core", "core"]},
        "dev": {"extends": "base", "modules": ["zsh", "core", "zsh", "alpha"]},
    }))
    for m in ["core", "zsh", "alpha"]:
        tree.mod(f"{m}/module.json")
    r = list_profiles(tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": [
        {"name": "base", "modules": ["core"]},
        {"name": "dev", "modules": ["alpha", "core", "zsh"]},
    ]}


def test_list_profiles_deep_transitive(tree):
    tree.write("manifest.yaml", manifest({
        "d": {"extends": "c", "modules": ["m4"]},
        "c": {"extends": "b", "modules": ["m3"]},
        "b": {"extends": "a", "modules": ["m2"]},
        "a": {"modules": ["m1"]},
    }))
    for m in ["m1", "m2", "m3", "m4"]:
        tree.mod(f"{m}/module.json")
    r = list_profiles(tree)
    assert r.code == 0, r.stderr
    assert r.out_json()["profiles"] == [
        {"name": "a", "modules": ["m1"]},
        {"name": "b", "modules": ["m1", "m2"]},
        {"name": "c", "modules": ["m1", "m2", "m3"]},
        {"name": "d", "modules": ["m1", "m2", "m3", "m4"]},
    ]


def test_list_profiles_does_not_include_dependencies(tree):
    tree.write("manifest.yaml", manifest({"p": {"modules": ["dev"]}}))
    tree.mod("dev/module.json", depends_on=["core"])
    tree.mod("core/module.json")
    r = list_profiles(tree)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": [{"name": "p", "modules": ["dev"]}]}


def test_list_profiles_invalid_profile_inherited(tree):
    tree.write("manifest.yaml", manifest({
        "zbase": {"modules": ["core", "ghost"]},
        "alpha": {"extends": "zbase", "modules": ["phantom", "core"]},
    }))
    tree.mod("core/module.json")
    r = list_profiles(tree)
    assert r.code == 1
    e = error_json(r)
    assert e["error"] == "invalid_profile"
    assert e["profile"] == "alpha"
    assert e["missing_modules"] == ["ghost", "phantom"]


def test_list_profiles_invalid_profile_alphabetically_first(tree):
    tree.write("manifest.yaml", manifest({
        "ok": {"modules": ["core"]},
        "zed": {"modules": ["zz-missing", "aa-missing"]},
        "mid": {"modules": ["core", "nope"]},
    }))
    tree.mod("core/module.json")
    r = list_profiles(tree)
    assert r.code == 1
    e = error_json(r)
    assert e["error"] == "invalid_profile"
    assert e["profile"] == "mid"
    assert e["missing_modules"] == ["nope"]


def test_list_profiles_circular_inheritance(tree):
    tree.write("manifest.yaml", manifest({
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "a", "modules": ["core"]},
    }))
    tree.mod("core/module.json")
    r = list_profiles(tree)
    assert r.code == 1
    e = error_json(r)
    assert e["error"] == "circular_inheritance"
    cycle = e["cycle"]
    assert cycle[0] == cycle[-1]
    assert len(cycle) == 3
    assert set(cycle) == {"a", "b"}


def test_list_profiles_three_cycle(tree):
    tree.write("manifest.yaml", manifest({
        "a": {"extends": "c", "modules": ["core"]},
        "b": {"extends": "a", "modules": ["core"]},
        "c": {"extends": "b", "modules": ["core"]},
        "base": {"modules": ["core"]},
    }))
    tree.mod("core/module.json")
    r = list_profiles(tree)
    assert r.code == 1
    e = error_json(r)
    assert e["error"] == "circular_inheritance"
    cycle = e["cycle"]
    assert cycle[0] == cycle[-1]
    assert len(cycle) == 4
    assert set(cycle) == {"a", "b", "c"}
    # consecutive entries follow the extends relation in one direction
    ext = {"a": "c", "b": "a", "c": "b"}
    forward = all(ext[x] == y for x, y in zip(cycle, cycle[1:]))
    backward = all(ext[y] == x for x, y in zip(cycle, cycle[1:]))
    assert forward or backward


def test_list_profiles_validation_error_exit_1(tree):
    tree.write("manifest.yaml", manifest({"p": {"modules": []}}))
    tree.mod("core/module.json")
    r = list_profiles(tree)
    assert r.code == 1


# ---------------------------------------------------------------------------
# plan --profile
# ---------------------------------------------------------------------------

def test_plan_profile_spec_work(tree):
    spec_tree(tree)
    p = ok_plan(tree, "--profile", "work")
    assert sorted(names(p)) == ["core", "dev-tools", "work-apps"]


def test_plan_profile_spec_minimal(tree):
    spec_tree(tree)
    assert names(ok_plan(tree, "--profile", "minimal")) == ["core"]


def test_plan_profile_spec_full(tree):
    spec_tree(tree)
    p = ok_plan(tree, "--profile", "full")
    assert sorted(names(p)) == ["core", "dev-tools", "gaming", "media", "work-apps"]


def test_plan_without_profile_uses_all_modules(tree):
    spec_tree(tree)
    tree.mod("extra/module.json")
    p = ok_plan(tree)
    assert names(p) == ["core", "dev-tools", "extra", "gaming", "media", "work-apps"]


def test_plan_profile_spec_ordering_example(tree):
    tree.write("manifest.yaml", '''version: "1"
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
''')
    tree.mod("core/module.json")
    tree.mod("shell/module.json")
    tree.mod("python-env/module.json", depends_on=["core"])
    tree.mod("other/module.json")
    p = ok_plan(tree, "--profile", "dev", "--os", "macos")
    assert names(p) == ["core", "shell", "python-env"]


def test_plan_profile_tie_break_by_resolved_order(tree):
    tree.write("manifest.yaml", manifest({
        "base": {"modules": ["zeta", "alpha"]},
        "dev": {"extends": "base", "modules": ["mid", "beta"]},
    }))
    for m in ["zeta", "alpha", "mid", "beta"]:
        tree.mod(f"{m}/module.json")
    assert names(ok_plan(tree, "--profile", "dev")) == ["zeta", "alpha", "mid", "beta"]
    assert names(ok_plan(tree)) == ["alpha", "beta", "mid", "zeta"]


def test_plan_profile_dependency_still_first(tree):
    tree.write("manifest.yaml", manifest({"p": {"modules": ["app", "lib"]}}))
    tree.mod("app/module.json", depends_on=["lib"])
    tree.mod("lib/module.json")
    assert names(ok_plan(tree, "--profile", "p")) == ["lib", "app"]


def test_plan_profile_auto_includes_dependency(tree):
    tree.write("manifest.yaml", manifest({"dev": {"modules": ["python-env"]}}))
    tree.mod("python-env/module.json", depends_on=["core"])
    tree.mod("core/module.json")
    tree.mod("unrelated/module.json")
    assert names(ok_plan(tree, "--profile", "dev")) == ["core", "python-env"]


def test_plan_profile_auto_includes_transitive_dependency(tree):
    tree.write("manifest.yaml", manifest({"dev": {"modules": ["app"]}}))
    tree.mod("app/module.json", depends_on=["lib"])
    tree.mod("lib/module.json", depends_on=["base"])
    tree.mod("base/module.json")
    tree.mod("zzz/module.json")
    assert names(ok_plan(tree, "--profile", "dev")) == ["base", "lib", "app"]


def test_plan_profile_auto_included_dependency_has_actions(tree):
    tree.write("manifest.yaml", manifest({"dev": {"modules": ["app"]}}))
    tree.mod("app/module.json", depends_on=["lib"])
    tree.mod("lib/module.json", os={"name": "macos", "package_manager": "brew",
                                     "packages": ["git"]})
    p = ok_plan(tree, "--profile", "dev")
    assert names(p) == ["lib", "app"]
    assert p["modules"][0]["actions"] == [
        {"type": "install_package", "manager": "brew", "package": "git"}]


def test_plan_profile_with_os_filter(tree):
    tree.write("manifest.yaml", manifest({"p": {"modules": ["mac", "lin", "any"]}}))
    tree.mod("mac/module.json", os={"name": "macos"})
    tree.mod("lin/module.json", os={"name": "linux"})
    tree.mod("any/module.json")
    tree.mod("other/module.json")
    assert names(ok_plan(tree, "--profile", "p", "--os", "macos")) == ["mac", "any"]
    assert names(ok_plan(tree, "--profile", "p", "--os", "linux")) == ["lin", "any"]


def test_plan_profile_with_module_intersection(tree):
    spec_tree(tree)
    p = ok_plan(tree, "--profile", "work", "--module", "core", "work-apps", "media",
                "unknown-mod")
    assert sorted(names(p)) == ["core", "work-apps"]


def test_plan_profile_with_module_empty_intersection(tree):
    spec_tree(tree)
    r = plan(tree, "--profile", "minimal", "--module", "media", "nonexistent")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}


def test_plan_profile_module_actions_preserved(tree):
    tree.write("manifest.yaml", manifest({"p": {"modules": ["shell"]}}))
    tree.write("shell/zshrc", "x")
    tree.mod("shell/module.json", actions=[
        {"type": "copy", "source": "zshrc", "destination": "/etc/zshrc"}])
    tree.mod("other/module.json")
    p = ok_plan(tree, "--profile", "p")
    assert p == {"modules": [{"name": "shell", "actions": [
        {"type": "copy", "source": tree.abs("shell/zshrc"), "destination": "/etc/zshrc",
         "elevated": False}]}]}


def test_plan_profile_includes_non_module_schema_dirs(tree):
    tree.write("manifest.yaml", manifest({"p": {"modules": ["dev"]}}))
    tree.write("dev/env.json", {"version": "1", "schema": "environments", "environments": [
        {"language": "python", "versions": ["3.12.0"], "manager": {"name": "pyenv"}}]})
    tree.mod("core/module.json")
    p = ok_plan(tree, "--profile", "p")
    assert names(p) == ["dev"]
    assert p["modules"][0]["actions"] == [
        {"type": "install_runtime", "language": "python", "version": "3.12.0",
         "manager": "pyenv"}]


def test_plan_profile_no_manifest(tree):
    tree.mod("core/module.json")
    r = plan(tree, "--profile", "work")
    assert r.code == 1
    assert r.err_json() == {"error": "no_manifest",
                            "details": "no manifest found but --profile was specified"}
    assert r.stdout.strip() == ""


def test_plan_unknown_profile(tree):
    spec_tree(tree)
    r = plan(tree, "--profile", "gamer")
    assert r.code == 1
    assert r.err_json() == {"error": "unknown_profile", "details": "unknown profile 'gamer'"}
    assert r.stdout.strip() == ""


def test_plan_invalid_profile(tree):
    tree.write("manifest.yaml", manifest({
        "base": {"modules": ["core", "zeta-missing"]},
        "dev": {"extends": "base", "modules": ["alpha-missing", "core"]},
    }))
    tree.mod("core/module.json")
    r = plan(tree, "--profile", "dev")
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "invalid_profile"
    # Both profiles are invalid; the alphabetically first one ("base") is
    # reported, regardless of which profile was requested (spec + QA round 1).
    assert e["profile"] == "base"
    assert e["missing_modules"] == ["zeta-missing"]


def test_plan_profile_os_filtered_module_not_missing(tree):
    tree.write("manifest.yaml", manifest({"p": {"modules": ["lin", "core"]}}))
    tree.mod("lin/module.json", os={"name": "linux"})
    tree.mod("core/module.json")
    assert names(ok_plan(tree, "--profile", "p", "--os", "macos")) == ["core"]


def test_plan_profile_circular_inheritance(tree):
    tree.write("manifest.yaml", manifest({
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "a", "modules": ["core"]},
    }))
    tree.mod("core/module.json")
    r = plan(tree, "--profile", "a")
    assert r.code == 1
    e = r.err_json()
    assert e["error"] == "circular_inheritance"
    assert e["cycle"][0] == e["cycle"][-1]
    assert set(e["cycle"]) == {"a", "b"}


def test_plan_profile_nested_module_name(tree):
    tree.write("manifest.yaml", manifest({"p": {"modules": ["tools/base"]}}))
    tree.mod("tools/base/module.json")
    tree.mod("core/module.json")
    assert names(ok_plan(tree, "--profile", "p")) == ["tools/base"]


# ---------------------------------------------------------------------------
# Validation of the manifest schema
# ---------------------------------------------------------------------------

def validate(tree):
    r = run_rig("validate", tree.root)
    return r, r.out_json()


def test_validate_spec_manifest_valid(tree):
    spec_tree(tree)
    r, rep = validate(tree)
    assert r.code == 0, r.stdout
    assert rep["valid"] is True
    assert file_entry(rep, "manifest.yaml")["valid"] is True


def test_validate_multiple_manifests(tree):
    tree.write("manifest.yaml", manifest({"a": {"modules": ["core"]}}))
    tree.write("profiles.json", manifest({"b": {"modules": ["core"]}}))
    tree.mod("core/module.json")
    r, rep = validate(tree)
    assert r.code == 1
    assert rep["valid"] is False
    msg = "multiple 'manifest' schemas found — only one is allowed"
    texts = [errors_text(f) for f in rep["files"] if not f["valid"]]
    assert any(msg in t for t in texts), rep
    assert file_entry(rep, "core/module.json")["valid"] is True


def test_validate_manifest_in_module_dir(tree):
    tree.mod("tools/module.json")
    tree.write("tools/manifest.yaml", manifest({"a": {"modules": ["tools"]}}))
    r, rep = validate(tree)
    assert r.code == 1
    entry = file_entry(rep, "tools/manifest.yaml")
    assert entry["valid"] is False
    assert "manifest schema must be in the root directory, found in 'tools'" in \
        errors_text(entry)


def test_validate_extends_unknown(tree):
    tree.write("manifest.yaml", manifest({
        "work": {"extends": "ghost", "modules": ["core"]}}))
    tree.mod("core/module.json")
    r, rep = validate(tree)
    assert r.code == 1
    entry = file_entry(rep, "manifest.yaml")
    assert entry["valid"] is False
    assert "profiles.work.extends: unknown profile 'ghost'" in errors_text(entry)


@pytest.mark.parametrize("data", [
    {"version": "1", "schema": "manifest"},
    manifest({}),
    manifest([]),
    manifest("work"),
    manifest({"p": {}}),
    manifest({"p": {"modules": []}}),
    manifest({"p": {"modules": "core"}}),
    manifest({"p": {"modules": ["core", 5]}}),
    manifest({"p": {"modules": ["core", ""]}}),
    manifest({"p": "core"}),
], ids=["missing-profiles", "empty-profiles", "list-profiles", "str-profiles",
        "missing-modules", "empty-modules", "str-modules", "int-entry", "empty-entry",
        "str-profile"])
def test_validate_manifest_invalid(tree, data):
    tree.write("manifest.json", data)
    tree.mod("core/module.json")
    r, rep = validate(tree)
    assert r.code == 1
    assert rep["valid"] is False
    entry = file_entry(rep, "manifest.json")
    assert entry["valid"] is False
    # the failure must be about the manifest content, not an unknown schema
    assert "unrecognized schema" not in errors_text(entry)
    assert file_entry(rep, "core/module.json")["valid"] is True


def test_invalid_manifest_fails_plan(tree):
    tree.write("manifest.yaml", manifest({"p": {"modules": []}}))
    tree.mod("core/module.json")
    r = plan(tree, "--profile", "p")
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"
