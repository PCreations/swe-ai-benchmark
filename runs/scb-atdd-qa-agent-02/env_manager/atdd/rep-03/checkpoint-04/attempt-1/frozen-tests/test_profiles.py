"""Acceptance tests: manifest schema, profile composition, --profile, list-profiles."""
import pytest

from conftest import write

MOD = 'version: "1"\nschema: "module"\n'
MANIFEST = 'version: "1"\nschema: "manifest"\n'

SPEC_MANIFEST = MANIFEST + """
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

SPEC_LIST = {"profiles": [
    {"name": "full", "modules": ["core", "dev-tools", "gaming", "media", "work-apps"]},
    {"name": "minimal", "modules": ["core"]},
    {"name": "personal", "modules": ["core", "dev-tools", "gaming", "media"]},
    {"name": "work", "modules": ["core", "dev-tools", "work-apps"]},
]}


def mod(cfg, name, deps=None, os_name=None):
    body = MOD
    if deps:
        body += "depends_on:\n" + "".join(f"  - {d}\n" for d in deps)
    if os_name:
        body += f"os:\n  name: {os_name}\n"
    write(cfg, f"{name}/module.yaml", body)


def manifest(cfg, profiles_yaml, fname="manifest.yaml"):
    write(cfg, fname, MANIFEST + profiles_yaml)


def ok(r):
    assert r.code == 0, (r.stdout, r.stderr)
    return r.out_json()


def names(plan):
    return [m["name"] for m in plan["modules"]]


def err(r, kind):
    assert r.code == 1, (r.stdout, r.stderr)
    e = r.err_json()
    assert e["error"] == kind, e
    return e


def spec_modules(cfg):
    for n in ["core", "dev-tools", "work-apps", "media", "gaming"]:
        mod(cfg, n)


def file_entry(rig, cfg, path):
    r = rig("validate", cfg)
    out = r.out_json()
    return r, out, next(f for f in out["files"] if f["path"] == path)


def assert_cycle(cycle, extends):
    assert isinstance(cycle, list) and len(cycle) >= 2, cycle
    assert cycle[0] == cycle[-1], cycle
    for a, b in zip(cycle, cycle[1:]):
        assert extends.get(a) == b, (cycle, a, b)


# ------------------------------------------------------------ validation


def test_validate_spec_manifest_valid(rig, cfg):
    spec_modules(cfg)
    write(cfg, "manifest.yaml", SPEC_MANIFEST)
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout
    out = r.out_json()
    assert out["valid"] is True
    assert {"path": "manifest.yaml", "valid": True} in out["files"]


def test_validate_manifest_json_valid(rig, cfg):
    mod(cfg, "core")
    write(cfg, "profiles.json",
          '{"version": "1", "schema": "manifest", "profiles": {"a": {"modules": ["core"]}}}')
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout
    assert {"path": "profiles.json", "valid": True} in r.out_json()["files"]


def test_validate_multiple_manifests(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, "profiles:\n  a:\n    modules: [core]\n", "a.yaml")
    manifest(cfg, "profiles:\n  b:\n    modules: [core]\n", "b.yaml")
    r = rig("validate", cfg)
    assert r.code == 1, r.stdout
    out = r.out_json()
    assert out["valid"] is False
    msg = "multiple 'manifest' schemas found — only one is allowed"
    all_errs = [e for f in out["files"] for e in f.get("errors", [])]
    assert msg in all_errs, out


def test_validate_manifest_in_module_dir(rig, cfg):
    mod(cfg, "tools")
    write(cfg, "tools/manifest.yaml", MANIFEST + "profiles:\n  a:\n    modules: [tools]\n")
    r, out, entry = file_entry(rig, cfg, "tools/manifest.yaml")
    assert r.code == 1
    assert out["valid"] is False
    assert entry["valid"] is False
    assert "manifest schema must be in the root directory, found in 'tools'" in entry["errors"]


def test_validate_extends_unknown_profile(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, "profiles:\n  work:\n    extends: ghost\n    modules: [core]\n")
    r, out, entry = file_entry(rig, cfg, "manifest.yaml")
    assert r.code == 1
    assert entry["valid"] is False
    assert "profiles.work.extends: unknown profile 'ghost'" in entry["errors"]


@pytest.mark.parametrize("body", [
    "",  # profiles missing
    "profiles: {}\n",
    "profiles: []\n",
    "profiles: hello\n",
    "profiles:\n  a: {}\n",  # modules missing
    "profiles:\n  a:\n    modules: []\n",
    "profiles:\n  a:\n    modules: core\n",
    "profiles:\n  a:\n    modules: ['']\n",
    "profiles:\n  a:\n    modules: [1]\n",
    "profiles:\n  a:\n    modules: [core, null]\n",
])
def test_validate_manifest_invalid(rig, cfg, body):
    mod(cfg, "core")
    manifest(cfg, body)
    r, out, entry = file_entry(rig, cfg, "manifest.yaml")
    assert r.code == 1, r.stdout
    assert out["valid"] is False
    assert entry["valid"] is False
    assert entry["errors"]
    assert not any(e.startswith("schema:") for e in entry["errors"]), entry["errors"]


def test_plan_invalid_manifest_is_validation_failed(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, "profiles:\n  a:\n    modules: []\n")
    err(rig("plan", cfg), "validation_failed")


def test_list_profiles_invalid_manifest_fails(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, "profiles:\n  a:\n    modules: []\n")
    r = rig("list-profiles", cfg)
    assert r.code == 1, r.stdout


# --------------------------------------------------------- list-profiles


def test_list_profiles_spec_example(rig, cfg):
    spec_modules(cfg)
    write(cfg, "manifest.yaml", SPEC_MANIFEST)
    assert ok(rig("list-profiles", cfg)) == SPEC_LIST


def test_list_profiles_no_manifest(rig, cfg):
    mod(cfg, "core")
    assert ok(rig("list-profiles", cfg)) == {"profiles": []}


def test_list_profiles_dedup_and_sorting(rig, cfg):
    for n in ["zsh", "core", "apps"]:
        mod(cfg, n)
    manifest(cfg, "profiles:\n"
                  "  zeta:\n    modules: [zsh, core, zsh]\n"
                  "  alpha:\n    extends: zeta\n    modules: [core, apps, zsh]\n")
    assert ok(rig("list-profiles", cfg)) == {"profiles": [
        {"name": "alpha", "modules": ["apps", "core", "zsh"]},
        {"name": "zeta", "modules": ["core", "zsh"]},
    ]}


def test_list_profiles_invalid_profile_inherited_missing(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, "profiles:\n"
                  "  base:\n    modules: [core, zz-missing, aa-missing]\n"
                  "  child:\n    extends: base\n    modules: [core]\n")
    e = err(rig("list-profiles", cfg), "invalid_profile")
    assert e["profile"] == "base"
    assert e["missing_modules"] == ["aa-missing", "zz-missing"]


def test_list_profiles_invalid_profile_alphabetically_first(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, "profiles:\n"
                  "  zed:\n    modules: [nope1]\n"
                  "  mid:\n    modules: [core, nope2]\n"
                  "  abc:\n    modules: [core]\n")
    e = err(rig("list-profiles", cfg), "invalid_profile")
    assert e["profile"] == "mid"
    assert e["missing_modules"] == ["nope2"]


def test_list_profiles_circular_inheritance(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, "profiles:\n"
                  "  a:\n    extends: b\n    modules: [core]\n"
                  "  b:\n    extends: c\n    modules: [core]\n"
                  "  c:\n    extends: a\n    modules: [core]\n")
    e = err(rig("list-profiles", cfg), "circular_inheritance")
    assert_cycle(e["cycle"], {"a": "b", "b": "c", "c": "a"})
    assert set(e["cycle"]) == {"a", "b", "c"}


def test_list_profiles_self_inheritance(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, "profiles:\n  a:\n    extends: a\n    modules: [core]\n")
    e = err(rig("list-profiles", cfg), "circular_inheritance")
    assert e["cycle"] == ["a", "a"]


# ------------------------------------------------------------ plan --profile


def test_plan_profile_spec_example(rig, cfg):
    mod(cfg, "core")
    mod(cfg, "shell")
    mod(cfg, "python-env", deps=["core"])
    mod(cfg, "extra")
    manifest(cfg, "profiles:\n"
                  "  base:\n    modules: [core, shell]\n"
                  "  dev:\n    extends: base\n    modules: [python-env]\n")
    plan = ok(rig("plan", cfg, "--profile", "dev", "--os", "macos"))
    assert names(plan) == ["core", "shell", "python-env"]


def test_plan_profile_restricts_modules(rig, cfg):
    spec_modules(cfg)
    write(cfg, "manifest.yaml", SPEC_MANIFEST)
    assert names(ok(rig("plan", cfg, "--profile", "minimal"))) == ["core"]
    assert sorted(names(ok(rig("plan", cfg, "--profile", "work")))) == \
        ["core", "dev-tools", "work-apps"]
    assert sorted(names(ok(rig("plan", cfg, "--profile", "full")))) == \
        ["core", "dev-tools", "gaming", "media", "work-apps"]


def test_plan_profile_tiebreak_follows_profile_order(rig, cfg):
    for n in ["zsh", "core", "apps", "bat"]:
        mod(cfg, n)
    manifest(cfg, "profiles:\n"
                  "  base:\n    modules: [zsh, core]\n"
                  "  dev:\n    extends: base\n    modules: [apps]\n")
    assert names(ok(rig("plan", cfg, "--profile", "dev"))) == ["zsh", "core", "apps"]


def test_plan_profile_dependency_before_dependent(rig, cfg):
    mod(cfg, "app", deps=["lib"])
    mod(cfg, "lib")
    mod(cfg, "zz")
    manifest(cfg, "profiles:\n  p:\n    modules: [zz, app, lib]\n")
    assert names(ok(rig("plan", cfg, "--profile", "p"))) == ["zz", "lib", "app"]


def test_plan_profile_auto_includes_dependencies(rig, cfg):
    mod(cfg, "core")
    mod(cfg, "lang", deps=["core"])
    mod(cfg, "python-env", deps=["lang"])
    mod(cfg, "other")
    manifest(cfg, "profiles:\n  p:\n    modules: [python-env]\n")
    assert names(ok(rig("plan", cfg, "--profile", "p"))) == ["core", "lang", "python-env"]


def test_plan_profile_with_os_filter(rig, cfg):
    mod(cfg, "core")
    mod(cfg, "mac-apps", os_name="macos")
    mod(cfg, "linux-apps", os_name="linux")
    manifest(cfg, "profiles:\n  p:\n    modules: [core, mac-apps, linux-apps]\n")
    assert names(ok(rig("plan", cfg, "--profile", "p", "--os", "linux"))) == \
        ["core", "linux-apps"]


def test_plan_profile_module_intersection(rig, cfg):
    spec_modules(cfg)
    write(cfg, "manifest.yaml", SPEC_MANIFEST)
    plan = ok(rig("plan", cfg, "--profile", "work", "--module", "core", "media", "unknown"))
    assert names(plan) == ["core"]


def test_plan_profile_module_intersection_empty(rig, cfg):
    spec_modules(cfg)
    write(cfg, "manifest.yaml", SPEC_MANIFEST)
    plan = ok(rig("plan", cfg, "--profile", "minimal", "--module", "gaming", "ghost"))
    assert plan == {"modules": []}


def test_plan_without_profile_uses_all_modules(rig, cfg):
    spec_modules(cfg)
    mod(cfg, "unlisted")
    write(cfg, "manifest.yaml", SPEC_MANIFEST)
    assert names(ok(rig("plan", cfg))) == \
        ["core", "dev-tools", "gaming", "media", "unlisted", "work-apps"]


def test_plan_profile_no_manifest(rig, cfg):
    mod(cfg, "core")
    e = err(rig("plan", cfg, "--profile", "work"), "no_manifest")
    assert e == {"error": "no_manifest",
                 "details": "no manifest found but --profile was specified"}


def test_plan_unknown_profile(rig, cfg):
    spec_modules(cfg)
    write(cfg, "manifest.yaml", SPEC_MANIFEST)
    e = err(rig("plan", cfg, "--profile", "ghost"), "unknown_profile")
    assert e == {"error": "unknown_profile", "details": "unknown profile 'ghost'"}


def test_plan_profile_invalid_profile_inherited(rig, cfg):
    mod(cfg, "dev-tools")
    manifest(cfg, "profiles:\n"
                  "  minimal:\n    modules: [core]\n"
                  "  work:\n    extends: minimal\n    modules: [dev-tools, work-apps]\n")
    e = err(rig("plan", cfg, "--profile", "work"), "invalid_profile")
    # Either only the requested profile is checked (fully resolved, incl. inherited),
    # or all profiles are checked and the alphabetically first invalid one is reported.
    assert (e["profile"], e["missing_modules"]) in [
        ("work", ["core", "work-apps"]),
        ("minimal", ["core"]),
    ], e


def test_plan_profile_invalid_single(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, "profiles:\n  only:\n    modules: [core, zeta, beta]\n")
    e = err(rig("plan", cfg, "--profile", "only"), "invalid_profile")
    assert e["profile"] == "only"
    assert e["missing_modules"] == ["beta", "zeta"]


def test_plan_profile_circular_inheritance(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, "profiles:\n"
                  "  a:\n    extends: b\n    modules: [core]\n"
                  "  b:\n    extends: a\n    modules: [core]\n")
    e = err(rig("plan", cfg, "--profile", "a"), "circular_inheritance")
    assert_cycle(e["cycle"], {"a": "b", "b": "a"})
