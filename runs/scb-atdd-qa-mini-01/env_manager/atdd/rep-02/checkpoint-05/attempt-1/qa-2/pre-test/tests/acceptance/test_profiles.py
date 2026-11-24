"""Checkpoint: manifest schema, profile composition, --profile, list-profiles."""
import json

import pytest

from conftest import run_rig, write


def module(root, name, cfg=None, files=()):
    full = {"version": "1", "schema": "module"}
    full.update(cfg or {})
    write(root / name / "module.json", full)
    for f in files:
        write(root / name / f, "content")


def manifest(root, profiles, fname="manifest.json"):
    write(root / fname, {"version": "1", "schema": "manifest", "profiles": profiles})


SPEC_MANIFEST_YAML = """version: "1"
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


def spec_tree(root):
    write(root / "manifest.yaml", SPEC_MANIFEST_YAML)
    for m in SPEC_MODULES:
        module(root, m)


def names(data):
    return [m["name"] for m in data["modules"]]


def plan(root, home, *args):
    return run_rig(["plan", root] + list(args), home)


def plan_ok(root, home, *args):
    r = plan(root, home, *args)
    assert r.code == 0, r.stderr
    return r.out_json()


def plan_err(root, home, *args):
    r = plan(root, home, *args)
    assert r.code == 1, r.stdout
    assert r.stdout.strip() == ""
    return r.err_json()


def list_profiles(root, home):
    return run_rig(["list-profiles", root], home)


def list_err(root, home):
    r = list_profiles(root, home)
    assert r.code == 1, r.stdout
    text = r.stderr.strip() or r.stdout.strip()
    return json.loads(text)


def assert_cycle(cycle, extends, members):
    assert isinstance(cycle, list)
    assert len(cycle) >= 2
    assert cycle[0] == cycle[-1]
    assert set(cycle) == set(members)
    assert len(cycle) == len(members) + 1
    pairs = list(zip(cycle, cycle[1:]))
    forward = all(extends.get(a) == b for a, b in pairs)
    backward = all(extends.get(b) == a for a, b in pairs)
    assert forward or backward, cycle


# ---------------------------------------------------------------- list-profiles


def test_list_profiles_spec_example(env):
    root, home = env
    spec_tree(root)
    r = list_profiles(root, home)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "profiles": [
            {"name": "full", "modules": ["core", "dev-tools", "gaming", "media", "work-apps"]},
            {"name": "minimal", "modules": ["core"]},
            {"name": "personal", "modules": ["core", "dev-tools", "gaming", "media"]},
            {"name": "work", "modules": ["core", "dev-tools", "work-apps"]},
        ]
    }


def test_list_profiles_no_manifest(env):
    root, home = env
    module(root, "core")
    r = list_profiles(root, home)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": []}


def test_list_profiles_dedups_inherited_and_local(env):
    root, home = env
    for m in ["core", "shell", "zsh"]:
        module(root, m)
    manifest(root, {
        "base": {"modules": ["core", "shell", "core"]},
        "dev": {"extends": "base", "modules": ["zsh", "core", "zsh"]},
    })
    r = list_profiles(root, home)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "profiles": [
            {"name": "base", "modules": ["core", "shell"]},
            {"name": "dev", "modules": ["core", "shell", "zsh"]},
        ]
    }


def test_list_profiles_does_not_add_dependencies(env):
    root, home = env
    module(root, "core")
    module(root, "app", {"depends_on": ["core"]})
    manifest(root, {"p": {"modules": ["app"]}})
    r = list_profiles(root, home)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": [{"name": "p", "modules": ["app"]}]}


def test_list_profiles_invalid_profile(env):
    root, home = env
    module(root, "core")
    manifest(root, {
        "base": {"modules": ["core", "ghost"]},
        "dev": {"extends": "base", "modules": ["alpha-missing"]},
        "zz": {"modules": ["nope"]},
    })
    err = list_err(root, home)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "base"
    assert err["missing_modules"] == ["ghost"]


def test_list_profiles_invalid_profile_includes_inherited_missing(env):
    root, home = env
    module(root, "core")
    manifest(root, {
        "zbase": {"modules": ["core", "ghost"]},
        "child": {"extends": "zbase", "modules": ["core", "absent"]},
    })
    err = list_err(root, home)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "child"
    assert err["missing_modules"] == ["absent", "ghost"]


def test_list_profiles_circular_inheritance(env):
    root, home = env
    module(root, "core")
    ext = {"a": "b", "b": "c", "c": "a"}
    manifest(root, {
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "c", "modules": ["core"]},
        "c": {"extends": "a", "modules": ["core"]},
    })
    err = list_err(root, home)
    assert err["error"] == "circular_inheritance"
    assert_cycle(err["cycle"], ext, ["a", "b", "c"])


def test_list_profiles_validation_error_exit_1(env):
    root, home = env
    module(root, "core")
    manifest(root, {"a": {"extends": "nope", "modules": ["core"]}})
    r = list_profiles(root, home)
    assert r.code == 1


# ---------------------------------------------------------------- plan --profile


def test_plan_profile_restricts_modules(env):
    root, home = env
    spec_tree(root)
    assert sorted(names(plan_ok(root, home, "--profile", "work"))) == [
        "core", "dev-tools", "work-apps"]
    assert names(plan_ok(root, home, "--profile", "minimal")) == ["core"]


def test_plan_without_profile_uses_all_modules_even_with_manifest(env):
    root, home = env
    spec_tree(root)
    assert names(plan_ok(root, home)) == sorted(SPEC_MODULES)


def test_plan_profile_order_follows_resolved_profile(env):
    root, home = env
    for m in ["alpha", "beta", "zeta", "mid"]:
        module(root, m)
    manifest(root, {
        "base": {"modules": ["zeta", "alpha"]},
        "dev": {"extends": "base", "modules": ["mid", "beta", "zeta"]},
    })
    assert names(plan_ok(root, home, "--profile", "dev")) == ["zeta", "alpha", "mid", "beta"]


def test_plan_profile_spec_example(env):
    root, home = env
    write(root / "manifest.yaml", """version: "1"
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
""")
    module(root, "core", {"os": {"name": "macos"}})
    module(root, "shell", {"os": {"name": "macos"}})
    module(root, "python-env", {"os": {"name": "macos"}, "depends_on": ["core"]})
    data = plan_ok(root, home, "--profile", "dev", "--os", "macos")
    assert names(data) == ["core", "shell", "python-env"]


def test_plan_profile_dependencies_respected_before_profile_order(env):
    root, home = env
    module(root, "core")
    module(root, "app", {"depends_on": ["core"]})
    module(root, "zed")
    manifest(root, {"p": {"modules": ["app", "zed", "core"]}})
    order = names(plan_ok(root, home, "--profile", "p"))
    assert sorted(order) == ["app", "core", "zed"]
    assert order.index("core") < order.index("app")


def test_plan_profile_auto_includes_dependencies(env):
    root, home = env
    module(root, "core")
    module(root, "python-env", {"depends_on": ["core"]})
    module(root, "other")
    manifest(root, {"p": {"modules": ["python-env"]}})
    assert names(plan_ok(root, home, "--profile", "p")) == ["core", "python-env"]


def test_plan_profile_auto_includes_transitive_dependencies(env):
    root, home = env
    module(root, "core")
    module(root, "lib", {"depends_on": ["core"]})
    module(root, "app", {"depends_on": ["lib"]})
    module(root, "unrelated")
    manifest(root, {"p": {"modules": ["app"]}})
    assert names(plan_ok(root, home, "--profile", "p")) == ["core", "lib", "app"]


def test_plan_profile_with_os_filter(env):
    root, home = env
    module(root, "mac", {"os": {"name": "macos"}})
    module(root, "lin", {"os": {"name": "linux"}})
    module(root, "any")
    module(root, "outside", {"os": {"name": "macos"}})
    manifest(root, {"p": {"modules": ["mac", "lin", "any"]}})
    assert sorted(names(plan_ok(root, home, "--profile", "p", "--os", "macos"))) == ["any", "mac"]
    assert sorted(names(plan_ok(root, home, "--profile", "p", "--os", "linux"))) == ["any", "lin"]


def test_plan_profile_with_module_intersection(env):
    root, home = env
    spec_tree(root)
    data = plan_ok(root, home, "--profile", "work", "--module", "dev-tools", "media", "unknown-x")
    assert names(data) == ["dev-tools"]


def test_plan_profile_with_module_empty_intersection(env):
    root, home = env
    spec_tree(root)
    data = plan_ok(root, home, "--profile", "minimal", "--module", "gaming")
    assert data == {"modules": []}


def test_plan_profile_actions_unchanged(env):
    root, home = env
    module(root, "git", {"actions": [{"type": "link", "source": "gitconfig",
                                      "destination": "~/.gitconfig"}]}, files=["gitconfig"])
    module(root, "other")
    manifest(root, {"p": {"modules": ["git"]}})
    full = plan_ok(root, home)
    prof = plan_ok(root, home, "--profile", "p")
    assert prof == {"modules": [m for m in full["modules"] if m["name"] == "git"]}


def test_plan_profile_no_manifest(env):
    root, home = env
    module(root, "core")
    err = plan_err(root, home, "--profile", "work")
    assert err["error"] == "no_manifest"
    assert err["details"] == "no manifest found but --profile was specified"


def test_plan_unknown_profile(env):
    root, home = env
    spec_tree(root)
    err = plan_err(root, home, "--profile", "gamer")
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'gamer'"


def test_plan_invalid_profile(env):
    root, home = env
    module(root, "core")
    manifest(root, {
        "base": {"modules": ["core", "zmissing"]},
        "dev": {"extends": "base", "modules": ["amissing", "core"]},
    })
    err = plan_err(root, home, "--profile", "dev")
    assert err["error"] == "invalid_profile"
    assert err["profile"] in ("base", "dev")
    if err["profile"] == "dev":
        assert err["missing_modules"] == ["amissing", "zmissing"]
    else:
        assert err["missing_modules"] == ["zmissing"]


def test_plan_invalid_profile_single(env):
    root, home = env
    module(root, "core")
    manifest(root, {"only": {"modules": ["core", "ghost", "absent"]}})
    err = plan_err(root, home, "--profile", "only")
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "only"
    assert err["missing_modules"] == ["absent", "ghost"]


def test_plan_circular_inheritance(env):
    root, home = env
    module(root, "core")
    manifest(root, {
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "a", "modules": ["core"]},
    })
    err = plan_err(root, home, "--profile", "a")
    assert err["error"] == "circular_inheritance"
    assert_cycle(err["cycle"], {"a": "b", "b": "a"}, ["a", "b"])


# ---------------------------------------------------------------- validation


def validate(root, home):
    return run_rig(["validate", root], home)


def manifest_entry(root, home, path="manifest.json"):
    r = validate(root, home)
    assert r.code == 1, r.stdout
    data = r.out_json()
    assert data["valid"] is False
    return [f for f in data["files"] if f["path"] == path][0]


def test_validate_manifest_valid(env):
    root, home = env
    spec_tree(root)
    r = validate(root, home)
    assert r.code == 0, r.stdout
    data = r.out_json()
    assert data["valid"] is True
    assert {"path": "manifest.yaml", "valid": True} in data["files"]


@pytest.mark.parametrize("profiles", [
    {},
    [],
    "x",
    None,
    {"p": {}},
    {"p": {"modules": []}},
    {"p": {"modules": "core"}},
    {"p": {"modules": [""]}},
    {"p": {"modules": [5]}},
    {"p": {"modules": ["core", ""]}},
])
def test_validate_manifest_invalid(env, profiles):
    root, home = env
    module(root, "core")
    write(root / "manifest.json", {"version": "1", "schema": "manifest", "profiles": profiles})
    entry = manifest_entry(root, home)
    assert entry["valid"] is False
    assert entry["errors"]


def test_validate_manifest_profiles_required(env):
    root, home = env
    module(root, "core")
    write(root / "manifest.json", {"version": "1", "schema": "manifest"})
    entry = manifest_entry(root, home)
    assert entry["valid"] is False


def test_validate_manifest_extends_unknown(env):
    root, home = env
    module(root, "core")
    manifest(root, {"work": {"extends": "nope", "modules": ["core"]}})
    entry = manifest_entry(root, home)
    assert "profiles.work.extends: unknown profile 'nope'" in entry["errors"]


def test_validate_multiple_manifests(env):
    root, home = env
    module(root, "core")
    manifest(root, {"a": {"modules": ["core"]}}, fname="manifest.json")
    manifest(root, {"b": {"modules": ["core"]}}, fname="profiles.yaml")
    r = validate(root, home)
    assert r.code == 1
    data = r.out_json()
    assert data["valid"] is False
    files = {f["path"]: f for f in data["files"]}
    msg = "multiple 'manifest' schemas found — only one is allowed"
    assert files["manifest.json"]["valid"] is False
    assert files["profiles.yaml"]["valid"] is False
    assert msg in files["manifest.json"]["errors"] + files["profiles.yaml"]["errors"]
    assert files["core/module.json"]["valid"] is True


def test_validate_manifest_in_module_dir(env):
    root, home = env
    module(root, "core")
    write(root / "core" / "manifest.json",
          {"version": "1", "schema": "manifest", "profiles": {"a": {"modules": ["core"]}}})
    r = validate(root, home)
    assert r.code == 1
    data = r.out_json()
    files = {f["path"]: f for f in data["files"]}
    assert files["core/manifest.json"]["valid"] is False
    assert ("manifest schema must be in the root directory, found in 'core'"
            in files["core/manifest.json"]["errors"])


def test_plan_invalid_manifest_is_validation_failed(env):
    root, home = env
    module(root, "core")
    manifest(root, {"p": {"modules": []}})
    err = plan_err(root, home)
    assert err["error"] == "validation_failed"
    assert err["details"]["valid"] is False


def test_plan_profile_invalid_manifest_is_validation_failed(env):
    root, home = env
    module(root, "core")
    manifest(root, {"p": {"extends": "ghost", "modules": ["core"]}})
    err = plan_err(root, home, "--profile", "p")
    assert err["error"] == "validation_failed"
