"""Acceptance tests: manifest schema, profile inheritance/resolution,
`plan --profile` and `list-profiles`."""
import json

import pytest

from helpers import module, run, stderr_json, stdout_json, write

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

MULTI_MANIFEST = "multiple 'manifest' schemas found \u2014 only one is allowed"


def manifest(profiles):
    return {"version": "1", "schema": "manifest", "profiles": profiles}


def spec_tree(base):
    write(base, "manifest.yaml", SPEC_MANIFEST)
    for m in ("core", "dev-tools", "work-apps", "media", "gaming"):
        write(base, "%s/config.json" % m, module())


def names(plan):
    return [m["name"] for m in plan["modules"]]


def plan_ok(*args):
    p = run("plan", *args)
    assert p.returncode == 0, p.stdout + p.stderr
    return stdout_json(p)


def plan_err(*args):
    p = run("plan", *args)
    assert p.returncode == 1, p.stdout + p.stderr
    assert p.stdout.strip() == "", p.stdout
    return stderr_json(p)


def list_ok(base):
    p = run("list-profiles", base)
    assert p.returncode == 0, p.stdout + p.stderr
    return stdout_json(p)


def list_err(base):
    p = run("list-profiles", base)
    assert p.returncode == 1, p.stdout + p.stderr
    text = p.stderr.strip() or p.stdout.strip()
    return json.loads(text)


def all_errors(validate_payload):
    return [e for f in validate_payload["files"] for e in f.get("errors", [])]


# ---------------------------------------------------------------------------
# list-profiles
# ---------------------------------------------------------------------------


def test_list_profiles_spec_example(tmp_path):
    spec_tree(tmp_path)
    assert list_ok(tmp_path) == {
        "profiles": [
            {"name": "full", "modules": ["core", "dev-tools", "gaming", "media", "work-apps"]},
            {"name": "minimal", "modules": ["core"]},
            {"name": "personal", "modules": ["core", "dev-tools", "gaming", "media"]},
            {"name": "work", "modules": ["core", "dev-tools", "work-apps"]},
        ]
    }


def test_list_profiles_no_manifest(tmp_path):
    write(tmp_path, "core/config.json", module())
    assert list_ok(tmp_path) == {"profiles": []}


def test_list_profiles_dedup_within_and_across_chain(tmp_path):
    write(tmp_path, "rig.json", manifest({
        "base": {"modules": ["core", "core"]},
        "child": {"extends": "base", "modules": ["zed", "core", "zed", "alpha"]},
    }))
    for m in ("core", "zed", "alpha"):
        write(tmp_path, "%s/m.json" % m, module())
    assert list_ok(tmp_path) == {
        "profiles": [
            {"name": "base", "modules": ["core"]},
            {"name": "child", "modules": ["alpha", "core", "zed"]},
        ]
    }


def test_list_profiles_does_not_include_dependencies(tmp_path):
    write(tmp_path, "rig.json", manifest({"p": {"modules": ["app"]}}))
    write(tmp_path, "core/m.json", module())
    write(tmp_path, "app/m.json", module(depends_on=["core"]))
    assert list_ok(tmp_path) == {"profiles": [{"name": "p", "modules": ["app"]}]}


def test_list_profiles_invalid_profile_inherited_missing(tmp_path):
    write(tmp_path, "rig.json", manifest({
        "base": {"modules": ["core", "ghost-b"]},
        "child": {"extends": "base", "modules": ["ghost-a"]},
    }))
    write(tmp_path, "core/m.json", module())
    err = list_err(tmp_path)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "base"
    assert err["missing_modules"] == ["ghost-b"]


def test_list_profiles_invalid_profile_alphabetically_first(tmp_path):
    write(tmp_path, "rig.json", manifest({
        "zeta": {"modules": ["nope-z"]},
        "ok": {"modules": ["core"]},
        "beta": {"modules": ["core", "zz-missing", "aa-missing"]},
    }))
    write(tmp_path, "core/m.json", module())
    err = list_err(tmp_path)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "beta"
    assert err["missing_modules"] == ["aa-missing", "zz-missing"]


def test_list_profiles_missing_modules_include_inherited(tmp_path):
    write(tmp_path, "rig.json", manifest({
        "a-child": {"extends": "z-base", "modules": ["core", "ghost-local"]},
        "z-base": {"modules": ["ghost-inherited"]},
    }))
    write(tmp_path, "core/m.json", module())
    err = list_err(tmp_path)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "a-child"
    assert err["missing_modules"] == ["ghost-inherited", "ghost-local"]


def test_list_profiles_circular_inheritance(tmp_path):
    write(tmp_path, "rig.json", manifest({
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "c", "modules": ["core"]},
        "c": {"extends": "a", "modules": ["core"]},
    }))
    write(tmp_path, "core/m.json", module())
    err = list_err(tmp_path)
    assert err["error"] == "circular_inheritance"
    cycle = err["cycle"]
    assert isinstance(cycle, list) and len(cycle) >= 3
    assert cycle[0] == cycle[-1]
    assert set(cycle) == {"a", "b", "c"}


def test_list_profiles_invalid_manifest_exit_1(tmp_path):
    write(tmp_path, "rig.json", manifest({"p": {"modules": []}}))
    write(tmp_path, "core/m.json", module())
    p = run("list-profiles", tmp_path)
    assert p.returncode == 1, p.stdout + p.stderr


# ---------------------------------------------------------------------------
# plan --profile
# ---------------------------------------------------------------------------


def test_plan_profile_restricts_modules(tmp_path):
    spec_tree(tmp_path)
    plan = plan_ok(tmp_path, "--profile", "minimal")
    assert names(plan) == ["core"]


def test_plan_profile_inherited_modules_in_profile_order(tmp_path):
    spec_tree(tmp_path)
    plan = plan_ok(tmp_path, "--profile", "work")
    assert names(plan) == ["core", "dev-tools", "work-apps"]
    plan = plan_ok(tmp_path, "--profile", "full")
    assert names(plan) == ["core", "dev-tools", "work-apps", "media", "gaming"]


def test_plan_without_profile_uses_all_modules(tmp_path):
    spec_tree(tmp_path)
    plan = plan_ok(tmp_path)
    assert names(plan) == ["core", "dev-tools", "gaming", "media", "work-apps"]


def test_plan_profile_spec_example(tmp_path):
    write(tmp_path, "manifest.yaml", """\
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
    write(tmp_path, "core/m.json", module())
    write(tmp_path, "shell/m.json", module())
    write(tmp_path, "python-env/m.json", module(depends_on=["core"]))
    write(tmp_path, "other/m.json", module())
    plan = plan_ok(tmp_path, "--profile", "dev", "--os", "macos")
    assert names(plan) == ["core", "shell", "python-env"]


def test_plan_profile_tie_break_by_profile_order(tmp_path):
    write(tmp_path, "rig.json", manifest({"p": {"modules": ["zeta", "alpha", "mid"]}}))
    for m in ("zeta", "alpha", "mid", "extra"):
        write(tmp_path, "%s/m.json" % m, module())
    assert names(plan_ok(tmp_path, "--profile", "p")) == ["zeta", "alpha", "mid"]


def test_plan_profile_dependencies_before_dependents(tmp_path):
    write(tmp_path, "rig.json", manifest({"p": {"modules": ["app", "lib", "core"]}}))
    write(tmp_path, "core/m.json", module())
    write(tmp_path, "lib/m.json", module(depends_on=["core"]))
    write(tmp_path, "app/m.json", module(depends_on=["lib"]))
    assert names(plan_ok(tmp_path, "--profile", "p")) == ["core", "lib", "app"]


def test_plan_profile_auto_includes_dependency(tmp_path):
    write(tmp_path, "rig.json", manifest({"p": {"modules": ["python-env"]}}))
    write(tmp_path, "core/m.json", module())
    write(tmp_path, "python-env/m.json", module(depends_on=["core"]))
    write(tmp_path, "unrelated/m.json", module())
    assert names(plan_ok(tmp_path, "--profile", "p")) == ["core", "python-env"]


def test_plan_profile_auto_includes_transitive_dependencies(tmp_path):
    write(tmp_path, "rig.json", manifest({"p": {"modules": ["a"]}}))
    write(tmp_path, "a/m.json", module(depends_on=["b"]))
    write(tmp_path, "b/m.json", module(depends_on=["c"]))
    write(tmp_path, "c/m.json", module())
    write(tmp_path, "d/m.json", module())
    assert names(plan_ok(tmp_path, "--profile", "p")) == ["c", "b", "a"]


def test_plan_profile_combined_with_os(tmp_path):
    write(tmp_path, "rig.json", manifest({"p": {"modules": ["zlin", "mac", "common"]}}))
    write(tmp_path, "zlin/m.json", module(os={"name": "linux"}))
    write(tmp_path, "mac/m.json", module(os={"name": "macos"}))
    write(tmp_path, "common/m.json", module())
    write(tmp_path, "alin/m.json", module(os={"name": "linux"}))
    assert names(plan_ok(tmp_path, "--profile", "p", "--os", "linux")) == ["zlin", "common"]


def test_plan_profile_intersect_with_module(tmp_path):
    write(tmp_path, "rig.json", manifest({"p": {"modules": ["c", "b", "a"]}}))
    for m in ("a", "b", "c", "d"):
        write(tmp_path, "%s/m.json" % m, module())
    plan = plan_ok(tmp_path, "--profile", "p", "--module", "a", "c", "d", "ghost")
    assert names(plan) == ["c", "a"]


def test_plan_profile_intersection_empty(tmp_path):
    write(tmp_path, "rig.json", manifest({"p": {"modules": ["a"]}}))
    write(tmp_path, "a/m.json", module())
    write(tmp_path, "b/m.json", module())
    assert plan_ok(tmp_path, "--profile", "p", "--module", "b") == {"modules": []}


def test_plan_profile_actions_still_generated(tmp_path):
    write(tmp_path, "rig.json", manifest({"p": {"modules": ["git"]}}))
    write(tmp_path, "git/m.json", module(os={"name": "macos", "package_manager": "brew",
                                             "packages": ["git"]}))
    plan = plan_ok(tmp_path, "--profile", "p")
    assert plan == {"modules": [{"name": "git", "actions": [
        {"type": "install_package", "manager": "brew", "package": "git"}]}]}


def test_plan_profile_no_manifest(tmp_path):
    write(tmp_path, "core/m.json", module())
    err = plan_err(tmp_path, "--profile", "work")
    assert err == {"error": "no_manifest",
                   "details": "no manifest found but --profile was specified"}


def test_plan_unknown_profile(tmp_path):
    spec_tree(tmp_path)
    err = plan_err(tmp_path, "--profile", "nope")
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'nope'"


def test_plan_invalid_profile(tmp_path):
    write(tmp_path, "rig.json", manifest({
        "base": {"modules": ["core", "ghost-z"]},
        "child": {"extends": "base", "modules": ["ghost-a", "core"]},
    }))
    write(tmp_path, "core/m.json", module())
    err = plan_err(tmp_path, "--profile", "child")
    # Spec: the invalid_profile check runs for plan as for list-profiles, and
    # the alphabetically first invalid profile ("base") is reported (QA round 1).
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "base"
    assert err["missing_modules"] == ["ghost-z"]


def test_plan_circular_inheritance(tmp_path):
    write(tmp_path, "rig.json", manifest({
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "a", "modules": ["core"]},
    }))
    write(tmp_path, "core/m.json", module())
    err = plan_err(tmp_path, "--profile", "a")
    assert err["error"] == "circular_inheritance"
    cycle = err["cycle"]
    assert cycle[0] == cycle[-1]
    assert set(cycle) == {"a", "b"}
    assert len(cycle) >= 3


# ---------------------------------------------------------------------------
# validate: manifest schema
# ---------------------------------------------------------------------------


def test_validate_manifest_valid(tmp_path):
    spec_tree(tmp_path)
    p = run("validate", tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    out = stdout_json(p)
    assert out["valid"] is True
    entry = [f for f in out["files"] if f["path"] == "manifest.yaml"]
    assert entry == [{"path": "manifest.yaml", "valid": True}]


def test_validate_multiple_manifests(tmp_path):
    write(tmp_path, "a.json", manifest({"p": {"modules": ["core"]}}))
    write(tmp_path, "b.yaml", 'version: "1"\nschema: manifest\nprofiles:\n  q:\n    modules: [core]\n')
    write(tmp_path, "core/m.json", module())
    p = run("validate", tmp_path)
    assert p.returncode == 1
    out = stdout_json(p)
    assert out["valid"] is False
    flagged = [f["path"] for f in out["files"] if MULTI_MANIFEST in f.get("errors", [])]
    assert flagged
    assert set(flagged) <= {"a.json", "b.yaml"}
    core = [f for f in out["files"] if f["path"] == "core/m.json"]
    assert core == [{"path": "core/m.json", "valid": True}]


def test_validate_manifest_in_module_dir(tmp_path):
    write(tmp_path, "core/m.json", module())
    write(tmp_path, "core/manifest.json", manifest({"p": {"modules": ["core"]}}))
    p = run("validate", tmp_path)
    assert p.returncode == 1
    out = stdout_json(p)
    assert ("manifest schema must be in the root directory, found in 'core'"
            in all_errors(out))


def test_validate_manifest_extends_unknown(tmp_path):
    write(tmp_path, "rig.json", manifest({
        "p": {"extends": "ghost", "modules": ["core"]},
    }))
    write(tmp_path, "core/m.json", module())
    p = run("validate", tmp_path)
    assert p.returncode == 1
    out = stdout_json(p)
    assert "profiles.p.extends: unknown profile 'ghost'" in all_errors(out)


@pytest.mark.parametrize("profiles", [
    None,
    {},
    [],
    "x",
    {"p": {}},
    {"p": {"modules": []}},
    {"p": {"modules": "core"}},
    {"p": {"modules": [""]}},
    {"p": {"modules": [5]}},
    {"p": {"modules": ["core", None]}},
])
def test_validate_manifest_invalid_fields(tmp_path, profiles):
    cfg = {"version": "1", "schema": "manifest"}
    if profiles is not None:
        cfg["profiles"] = profiles
    write(tmp_path, "rig.json", cfg)
    write(tmp_path, "core/m.json", module())
    p = run("validate", tmp_path)
    assert p.returncode == 1, p.stdout
    out = stdout_json(p)
    entry = [f for f in out["files"] if f["path"] == "rig.json"]
    assert len(entry) == 1 and entry[0]["valid"] is False and entry[0]["errors"]


def test_plan_fails_on_invalid_manifest(tmp_path):
    write(tmp_path, "rig.json", manifest({"p": {"extends": "ghost", "modules": ["core"]}}))
    write(tmp_path, "core/m.json", module())
    err = plan_err(tmp_path, "--profile", "p")
    assert err["error"] == "validation_failed"
