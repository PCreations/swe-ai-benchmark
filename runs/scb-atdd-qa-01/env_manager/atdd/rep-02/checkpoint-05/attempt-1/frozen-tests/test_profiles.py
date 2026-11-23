"""Acceptance tests: manifest schema, profile composition, --profile, list-profiles."""
import json

import pytest

from conftest import write


def mod(**kw):
    d = {"version": "1", "schema": "module"}
    d.update(kw)
    return d


def manifest(profiles, **kw):
    d = {"version": "1", "schema": "manifest", "profiles": profiles}
    d.update(kw)
    return d


SPEC_MANIFEST_YAML = """\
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


def spec_setup(cfgdir):
    write(cfgdir, "manifest.yaml", SPEC_MANIFEST_YAML)
    for m in SPEC_MODULES:
        write(cfgdir, f"{m}/module.json", mod())


def names(plan):
    return [m["name"] for m in plan["modules"]]


def plan_ok(rig, *args):
    r = rig("plan", *args)
    assert r.code == 0, r.stderr
    return r.out_json()


def plan_fail(rig, *args):
    r = rig("plan", *args)
    assert r.code == 1, (r.stdout, r.stderr)
    return r.err_json()


def lp_ok(rig, d):
    r = rig("list-profiles", d)
    assert r.code == 0, (r.stdout, r.stderr)
    return r.out_json()


def lp_fail(rig, d):
    r = rig("list-profiles", d)
    assert r.code == 1, (r.stdout, r.stderr)
    text = r.stderr.strip() or r.stdout.strip()
    return json.loads(text)


def file_entry(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f
    raise AssertionError(f"{path} not in {payload['files']}")


# ----------------------------------------------------------- list-profiles


def test_list_profiles_spec_example(rig, cfgdir):
    spec_setup(cfgdir)
    assert lp_ok(rig, cfgdir) == {
        "profiles": [
            {"name": "full", "modules": ["core", "dev-tools", "gaming", "media", "work-apps"]},
            {"name": "minimal", "modules": ["core"]},
            {"name": "personal", "modules": ["core", "dev-tools", "gaming", "media"]},
            {"name": "work", "modules": ["core", "dev-tools", "work-apps"]},
        ]
    }


def test_list_profiles_no_manifest(rig, cfgdir):
    write(cfgdir, "core/module.json", mod())
    assert lp_ok(rig, cfgdir) == {"profiles": []}


def test_list_profiles_json_manifest_and_dedup(rig, cfgdir):
    write(cfgdir, "rig.json", manifest({
        "base": {"modules": ["core", "core", "shell"]},
        "dev": {"extends": "base", "modules": ["core", "python", "python"]},
    }))
    for m in ("core", "shell", "python"):
        write(cfgdir, f"{m}/module.json", mod())
    assert lp_ok(rig, cfgdir) == {"profiles": [
        {"name": "base", "modules": ["core", "shell"]},
        {"name": "dev", "modules": ["core", "python", "shell"]},
    ]}


def test_list_profiles_transitive_deep_chain(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({
        "d": {"extends": "c", "modules": ["m4"]},
        "c": {"extends": "b", "modules": ["m3"]},
        "b": {"extends": "a", "modules": ["m2"]},
        "a": {"modules": ["m1"]},
    }))
    for m in ("m1", "m2", "m3", "m4"):
        write(cfgdir, f"{m}/module.json", mod())
    out = lp_ok(rig, cfgdir)
    assert out == {"profiles": [
        {"name": "a", "modules": ["m1"]},
        {"name": "b", "modules": ["m1", "m2"]},
        {"name": "c", "modules": ["m1", "m2", "m3"]},
        {"name": "d", "modules": ["m1", "m2", "m3", "m4"]},
    ]}


def test_list_profiles_does_not_include_dependencies(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": ["app"]}}))
    write(cfgdir, "app/module.json", mod(depends_on=["lib"]))
    write(cfgdir, "lib/module.json", mod())
    assert lp_ok(rig, cfgdir) == {"profiles": [{"name": "p", "modules": ["app"]}]}


def test_list_profiles_nested_module_name(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": ["tools/git"]}}))
    write(cfgdir, "tools/git/module.json", mod())
    assert lp_ok(rig, cfgdir) == {"profiles": [{"name": "p", "modules": ["tools/git"]}]}


def test_list_profiles_invalid_profile(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({
        "ok": {"modules": ["core"]},
        "zed": {"modules": ["nope"]},
        "bad": {"extends": "ok", "modules": ["zz-missing", "aa-missing"]},
    }))
    write(cfgdir, "core/module.json", mod())
    err = lp_fail(rig, cfgdir)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "bad"
    assert err["missing_modules"] == ["aa-missing", "zz-missing"]


def test_list_profiles_invalid_profile_inherited_missing(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({
        "base": {"modules": ["ghost"]},
        "child": {"extends": "base", "modules": ["core"]},
    }))
    write(cfgdir, "core/module.json", mod())
    err = lp_fail(rig, cfgdir)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "base"
    assert err["missing_modules"] == ["ghost"]


def test_list_profiles_circular_inheritance(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "a", "modules": ["core"]},
    }))
    write(cfgdir, "core/module.json", mod())
    err = lp_fail(rig, cfgdir)
    assert err["error"] == "circular_inheritance"
    assert_cycle(err["cycle"], {"a": "b", "b": "a"}, {"a", "b"})


def test_list_profiles_validation_error_exit_1(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": []}}))
    write(cfgdir, "core/module.json", mod())
    r = rig("list-profiles", cfgdir)
    assert r.code == 1


# --------------------------------------------------------------- inheritance cycles


def assert_cycle(cycle, extends, members):
    assert isinstance(cycle, list)
    assert len(cycle) >= 2
    assert cycle[0] == cycle[-1]
    assert set(cycle[:-1]) == members
    forward = all(extends.get(cycle[i]) == cycle[i + 1] for i in range(len(cycle) - 1))
    backward = all(extends.get(cycle[i + 1]) == cycle[i] for i in range(len(cycle) - 1))
    assert forward or backward, cycle


def test_plan_circular_inheritance_three(rig, cfgdir):
    ext = {"a": "b", "b": "c", "c": "a"}
    write(cfgdir, "manifest.json", manifest({
        k: {"extends": v, "modules": ["core"]} for k, v in ext.items()
    }))
    write(cfgdir, "core/module.json", mod())
    err = plan_fail(rig, cfgdir, "--profile", "a")
    assert err["error"] == "circular_inheritance"
    assert_cycle(err["cycle"], ext, {"a", "b", "c"})
    assert len(err["cycle"]) == 4


# ------------------------------------------------------------------- plan --profile


def test_plan_profile_spec_example(rig, cfgdir):
    write(cfgdir, "manifest.yaml", """\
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
""")
    write(cfgdir, "core/module.json", mod())
    write(cfgdir, "shell/module.json", mod())
    write(cfgdir, "python-env/module.json", mod(depends_on=["core"]))
    write(cfgdir, "other/module.json", mod())
    plan = plan_ok(rig, cfgdir, "--profile", "dev", "--os", "macos")
    assert names(plan) == ["core", "shell", "python-env"]


def test_plan_profile_restricts_modules(rig, cfgdir):
    spec_setup(cfgdir)
    write(cfgdir, "extra/module.json", mod())
    assert sorted(names(plan_ok(rig, cfgdir, "--profile", "work"))) == [
        "core", "dev-tools", "work-apps"]
    assert names(plan_ok(rig, cfgdir, "--profile", "minimal")) == ["core"]


def test_plan_profile_ties_follow_resolved_profile_order(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({
        "base": {"modules": ["zeta", "mid"]},
        "p": {"extends": "base", "modules": ["alpha"]},
    }))
    for m in ("alpha", "mid", "zeta"):
        write(cfgdir, f"{m}/module.json", mod())
    assert names(plan_ok(rig, cfgdir, "--profile", "p")) == ["zeta", "mid", "alpha"]
    # without --profile, ordering stays alphabetical
    assert names(plan_ok(rig, cfgdir)) == ["alpha", "mid", "zeta"]


def test_plan_profile_dependency_before_dependent(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": ["app", "lib", "aaa"]}}))
    write(cfgdir, "app/module.json", mod(depends_on=["lib"]))
    write(cfgdir, "lib/module.json", mod())
    write(cfgdir, "aaa/module.json", mod())
    assert names(plan_ok(rig, cfgdir, "--profile", "p")) == ["lib", "app", "aaa"]


def test_plan_profile_auto_includes_dependency(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": ["python-env"]}}))
    write(cfgdir, "python-env/module.json", mod(depends_on=["core"]))
    write(cfgdir, "core/module.json", mod())
    write(cfgdir, "unrelated/module.json", mod())
    assert names(plan_ok(rig, cfgdir, "--profile", "p")) == ["core", "python-env"]


def test_plan_profile_auto_includes_transitive_dependencies(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": ["app"]}}))
    write(cfgdir, "app/module.json", mod(depends_on=["lib"]))
    write(cfgdir, "lib/module.json", mod(depends_on=["base"]))
    write(cfgdir, "base/module.json", mod())
    write(cfgdir, "zzz/module.json", mod())
    assert names(plan_ok(rig, cfgdir, "--profile", "p")) == ["base", "lib", "app"]


def test_plan_profile_actions_present(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": ["core"]}}))
    write(cfgdir, "core/module.json", mod(os={"name": "linux", "package_manager": "apt",
                                              "packages": ["git"]}))
    plan = plan_ok(rig, cfgdir, "--profile", "p")
    assert plan == {"modules": [{"name": "core", "actions": [
        {"type": "install_package", "manager": "apt", "package": "git"}]}]}


def test_plan_profile_with_os_filter(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": ["mac", "lin", "any"]}}))
    write(cfgdir, "mac/module.json", mod(os={"name": "macos"}))
    write(cfgdir, "lin/module.json", mod(os={"name": "linux"}))
    write(cfgdir, "any/module.json", mod())
    write(cfgdir, "other/module.json", mod(os={"name": "macos"}))
    assert names(plan_ok(rig, cfgdir, "--profile", "p", "--os", "macos")) == ["mac", "any"]
    assert names(plan_ok(rig, cfgdir, "--profile", "p", "--os", "linux")) == ["lin", "any"]


def test_plan_profile_with_module_intersection(rig, cfgdir):
    spec_setup(cfgdir)
    plan = plan_ok(rig, cfgdir, "--profile", "work", "--module", "dev-tools", "media",
                   "unknown")
    assert names(plan) == ["dev-tools"]


def test_plan_profile_with_module_empty_intersection(rig, cfgdir):
    spec_setup(cfgdir)
    plan = plan_ok(rig, cfgdir, "--profile", "minimal", "--module", "gaming")
    assert plan == {"modules": []}


def test_plan_without_profile_ignores_manifest(rig, cfgdir):
    spec_setup(cfgdir)
    write(cfgdir, "extra/module.json", mod())
    assert names(plan_ok(rig, cfgdir)) == sorted(SPEC_MODULES + ["extra"])


def test_plan_profile_no_manifest(rig, cfgdir):
    write(cfgdir, "core/module.json", mod())
    err = plan_fail(rig, cfgdir, "--profile", "work")
    assert err == {"error": "no_manifest",
                   "details": "no manifest found but --profile was specified"}


def test_plan_unknown_profile(rig, cfgdir):
    spec_setup(cfgdir)
    err = plan_fail(rig, cfgdir, "--profile", "gamer")
    assert err == {"error": "unknown_profile", "details": "unknown profile 'gamer'"}


def test_plan_invalid_profile(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({
        "base": {"modules": ["core", "missing-b"]},
        "p": {"extends": "base", "modules": ["missing-a", "core"]},
    }))
    write(cfgdir, "core/module.json", mod())
    err = plan_fail(rig, cfgdir, "--profile", "p")
    assert err["error"] == "invalid_profile"
    assert err["profile"] in ("base", "p")
    if err["profile"] == "p":
        assert err["missing_modules"] == ["missing-a", "missing-b"]


def test_plan_invalid_profile_single(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({
        "p": {"modules": ["core", "zz", "aa"]},
    }))
    write(cfgdir, "core/module.json", mod())
    err = plan_fail(rig, cfgdir, "--profile", "p")
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "p"
    assert err["missing_modules"] == ["aa", "zz"]


def test_plan_profile_module_excluded_by_os_is_not_missing(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": ["lin", "core"]}}))
    write(cfgdir, "lin/module.json", mod(os={"name": "linux"}))
    write(cfgdir, "core/module.json", mod())
    assert names(plan_ok(rig, cfgdir, "--profile", "p", "--os", "macos")) == ["core"]


# ------------------------------------------------------------------- validation


def test_validate_valid_manifest(rig, cfgdir):
    spec_setup(cfgdir)
    r = rig("validate", cfgdir)
    assert r.code == 0, r.stdout
    p = r.out_json()
    assert p["valid"] is True
    assert file_entry(p, "manifest.yaml") == {"path": "manifest.yaml", "valid": True}


def test_validate_multiple_manifests(rig, cfgdir):
    write(cfgdir, "a.json", manifest({"p": {"modules": ["core"]}}))
    write(cfgdir, "b.json", manifest({"q": {"modules": ["core"]}}))
    write(cfgdir, "core/module.json", mod())
    r = rig("validate", cfgdir)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    msg = "multiple 'manifest' schemas found — only one is allowed"
    errs = file_entry(p, "a.json").get("errors", []) + file_entry(p, "b.json").get("errors", [])
    assert msg in errs


def test_validate_manifest_in_module_directory(rig, cfgdir):
    write(cfgdir, "core/module.json", mod())
    write(cfgdir, "core/manifest.json", manifest({"p": {"modules": ["core"]}}))
    r = rig("validate", cfgdir)
    assert r.code == 1
    p = r.out_json()
    entry = file_entry(p, "core/manifest.json")
    assert entry["valid"] is False
    assert "manifest schema must be in the root directory, found in 'core'" in entry["errors"]


def test_validate_extends_unknown_profile(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"extends": "ghost", "modules": ["core"]}}))
    write(cfgdir, "core/module.json", mod())
    r = rig("validate", cfgdir)
    assert r.code == 1
    entry = file_entry(r.out_json(), "manifest.json")
    assert entry["valid"] is False
    assert "profiles.p.extends: unknown profile 'ghost'" in entry["errors"]


@pytest.mark.parametrize("profiles", [
    None,  # missing
    {},
    [],
    "x",
    {"p": {}},
    {"p": {"modules": []}},
    {"p": {"modules": "core"}},
    {"p": {"modules": ["core", ""]}},
    {"p": {"modules": ["core", 3]}},
    {"p": "core"},
], ids=["missing", "empty", "list", "string", "no-modules", "empty-modules",
        "modules-string", "empty-entry", "non-string-entry", "profile-not-object"])
def test_validate_invalid_manifest(rig, cfgdir, profiles):
    data = {"version": "1", "schema": "manifest"}
    if profiles is not None:
        data["profiles"] = profiles
    write(cfgdir, "manifest.json", data)
    write(cfgdir, "core/module.json", mod())
    r = rig("validate", cfgdir)
    assert r.code == 1
    p = r.out_json()
    assert p["valid"] is False
    entry = file_entry(p, "manifest.json")
    assert entry["valid"] is False
    assert entry["errors"]
    assert file_entry(p, "core/module.json")["valid"] is True


def test_validate_manifest_schema_recognized(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": ["core"]}}))
    write(cfgdir, "core/module.json", mod())
    r = rig("validate", cfgdir)
    assert r.code == 0, r.stdout
    assert r.out_json() == {"valid": True, "files": [
        {"path": "core/module.json", "valid": True},
        {"path": "manifest.json", "valid": True},
    ]}


def test_plan_invalid_manifest_validation_failed(rig, cfgdir):
    write(cfgdir, "manifest.json", manifest({"p": {"modules": []}}))
    write(cfgdir, "core/module.json", mod())
    err = plan_fail(rig, cfgdir, "--profile", "p")
    assert err["error"] == "validation_failed"
