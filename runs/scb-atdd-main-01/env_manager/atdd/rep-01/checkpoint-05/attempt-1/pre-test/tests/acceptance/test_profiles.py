import json

from conftest import write


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def module_doc(os_name=None, packages=None, depends_on=None):
    doc = {"version": "1", "schema": "module"}
    if depends_on is not None:
        doc["depends_on"] = depends_on
    if os_name is not None:
        pm = "brew" if os_name == "macos" else "apt"
        doc["os"] = {"name": os_name, "package_manager": pm,
                     "packages": list(packages or [])}
    return doc


def mod(cfg, name, **kw):
    write(cfg, f"{name}/module.yaml", json.dumps(module_doc(**kw)))


def manifest(cfg, profiles, rel="manifest.yaml"):
    doc = {"version": "1", "schema": "manifest", "profiles": profiles}
    write(cfg, rel, json.dumps(doc))


def names(plan):
    return [m["name"] for m in plan["modules"]]


def plan_ok(rig, *args):
    r = rig("plan", *args)
    assert r.code == 0, r.stderr
    return r.out_json()


def plan_err(rig, *args):
    r = rig("plan", *args)
    assert r.code == 1, r.stdout
    return r.err_json()


def any_err_json(r):
    for stream in (r.stderr, r.stdout):
        try:
            obj = json.loads(stream)
        except Exception:
            continue
        if isinstance(obj, dict) and "error" in obj:
            return obj
    raise AssertionError(f"no error json: {r.stdout!r} {r.stderr!r}")


def file_entry(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f
    raise AssertionError(f"{path} not in {payload}")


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

SPEC_MODULES = ("core", "dev-tools", "work-apps", "media", "gaming")


def spec_tree(cfg):
    write(cfg, "manifest.yaml", SPEC_MANIFEST)
    for n in SPEC_MODULES:
        mod(cfg, n)


# --------------------------------------------------------------------------
# list-profiles
# --------------------------------------------------------------------------

def test_list_profiles_spec_example(rig, cfg):
    spec_tree(cfg)
    r = rig("list-profiles", cfg)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": [
        {"name": "full",
         "modules": ["core", "dev-tools", "gaming", "media", "work-apps"]},
        {"name": "minimal", "modules": ["core"]},
        {"name": "personal",
         "modules": ["core", "dev-tools", "gaming", "media"]},
        {"name": "work", "modules": ["core", "dev-tools", "work-apps"]},
    ]}


def test_list_profiles_no_manifest(rig, cfg):
    mod(cfg, "core")
    r = rig("list-profiles", cfg)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": []}


def test_list_profiles_dedup(rig, cfg):
    for n in ("a", "b", "c"):
        mod(cfg, n)
    manifest(cfg, {
        "base": {"modules": ["a", "b", "a"]},
        "child": {"extends": "base", "modules": ["c", "a", "c", "b"]},
    })
    r = rig("list-profiles", cfg)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": [
        {"name": "base", "modules": ["a", "b"]},
        {"name": "child", "modules": ["a", "b", "c"]},
    ]}


def test_list_profiles_yml_manifest(rig, cfg):
    mod(cfg, "core")
    write(cfg, "profiles.yml",
          'version: "1"\nschema: "manifest"\nprofiles:\n'
          '  only:\n    modules: [core]\n')
    r = rig("list-profiles", cfg)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": [{"name": "only",
                                          "modules": ["core"]}]}


def test_list_profiles_invalid_profile(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {
        "zeta": {"modules": ["nope"]},
        "beta": {"extends": "alpha", "modules": ["zz-missing", "core"]},
        "alpha": {"modules": ["core", "aa-missing"]},
    })
    r = rig("list-profiles", cfg)
    assert r.code == 1
    err = any_err_json(r)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "alpha"
    assert err["missing_modules"] == ["aa-missing"]


def test_list_profiles_invalid_profile_inherited_missing(rig, cfg):
    mod(cfg, "core")
    mod(cfg, "extra")
    manifest(cfg, {
        "a-child": {"extends": "z-parent", "modules": ["extra", "m2"]},
        "z-parent": {"modules": ["core", "m1"]},
    })
    r = rig("list-profiles", cfg)
    assert r.code == 1
    err = any_err_json(r)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "a-child"
    assert err["missing_modules"] == ["m1", "m2"]


def test_list_profiles_circular(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "a", "modules": ["core"]},
    })
    r = rig("list-profiles", cfg)
    assert r.code == 1
    err = any_err_json(r)
    assert err["error"] == "circular_inheritance"
    cycle = err["cycle"]
    assert cycle[0] == cycle[-1]
    assert len(cycle) == 3
    assert set(cycle) == {"a", "b"}


def test_list_profiles_validation_error_exit(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {"p": {"modules": []}})
    r = rig("list-profiles", cfg)
    assert r.code == 1


# --------------------------------------------------------------------------
# plan --profile
# --------------------------------------------------------------------------

def test_plan_profile_spec_example(rig, cfg):
    write(cfg, "manifest.yaml", """\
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
    mod(cfg, "core")
    mod(cfg, "shell")
    mod(cfg, "python-env", depends_on=["core"])
    plan = plan_ok(rig, cfg, "--profile", "dev", "--os", "macos")
    assert names(plan) == ["core", "shell", "python-env"]


def test_plan_profile_filters_modules(rig, cfg):
    spec_tree(cfg)
    mod(cfg, "unlisted")
    plan = plan_ok(rig, cfg, "--profile", "minimal")
    assert names(plan) == ["core"]
    plan = plan_ok(rig, cfg, "--profile", "work")
    assert sorted(names(plan)) == ["core", "dev-tools", "work-apps"]


def test_plan_profile_order_follows_resolved_list(rig, cfg):
    for n in ("alpha", "mid", "zeta"):
        mod(cfg, n)
    manifest(cfg, {
        "base": {"modules": ["zeta"]},
        "p": {"extends": "base", "modules": ["mid", "alpha"]},
    })
    plan = plan_ok(rig, cfg, "--profile", "p")
    assert names(plan) == ["zeta", "mid", "alpha"]


def test_plan_profile_deps_before_dependents(rig, cfg):
    mod(cfg, "alpha")
    mod(cfg, "zeta", depends_on=["alpha"])
    mod(cfg, "mid")
    manifest(cfg, {"p": {"modules": ["zeta", "alpha", "mid"]}})
    plan = plan_ok(rig, cfg, "--profile", "p")
    assert names(plan) == ["alpha", "zeta", "mid"]


def test_plan_without_profile_alphabetical_with_manifest(rig, cfg):
    for n in ("alpha", "mid", "zeta"):
        mod(cfg, n)
    manifest(cfg, {"p": {"modules": ["zeta", "mid"]}})
    plan = plan_ok(rig, cfg)
    assert names(plan) == ["alpha", "mid", "zeta"]


def test_plan_profile_auto_includes_dependency(rig, cfg):
    mod(cfg, "core", os_name="macos", packages=["coreutils"])
    mod(cfg, "python-env", depends_on=["core"])
    mod(cfg, "other")
    manifest(cfg, {"p": {"modules": ["python-env"]}})
    plan = plan_ok(rig, cfg, "--profile", "p")
    assert names(plan) == ["core", "python-env"]
    assert plan["modules"][0]["actions"] == [
        {"type": "install_package", "manager": "brew",
         "package": "coreutils"}]


def test_plan_profile_auto_includes_transitive_dependency(rig, cfg):
    mod(cfg, "base")
    mod(cfg, "core", depends_on=["base"])
    mod(cfg, "python-env", depends_on=["core"])
    mod(cfg, "other")
    manifest(cfg, {"p": {"modules": ["python-env"]}})
    plan = plan_ok(rig, cfg, "--profile", "p")
    assert names(plan) == ["base", "core", "python-env"]


def test_plan_profile_with_os_filter(rig, cfg):
    mod(cfg, "mac", os_name="macos", packages=["a"])
    mod(cfg, "lin", os_name="linux", packages=["b"])
    mod(cfg, "any")
    mod(cfg, "mac2", os_name="macos", packages=["c"])
    manifest(cfg, {"p": {"modules": ["mac", "lin", "any"]}})
    plan = plan_ok(rig, cfg, "--profile", "p", "--os", "macos")
    assert names(plan) == ["mac", "any"]
    plan = plan_ok(rig, cfg, "--profile", "p", "--os", "linux")
    assert names(plan) == ["lin", "any"]


def test_plan_profile_module_intersection(rig, cfg):
    spec_tree(cfg)
    plan = plan_ok(rig, cfg, "--profile", "work",
                   "--module", "dev-tools", "media", "ghost")
    assert names(plan) == ["dev-tools"]


def test_plan_profile_module_intersection_empty(rig, cfg):
    spec_tree(cfg)
    plan = plan_ok(rig, cfg, "--profile", "minimal", "--module", "media")
    assert plan == {"modules": []}


def test_plan_profile_no_manifest(rig, cfg):
    mod(cfg, "core")
    err = plan_err(rig, cfg, "--profile", "work")
    assert err == {"error": "no_manifest",
                   "details": "no manifest found but --profile was specified"}


def test_plan_unknown_profile(rig, cfg):
    spec_tree(cfg)
    err = plan_err(rig, cfg, "--profile", "nope")
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'nope'"


def test_plan_invalid_profile(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {
        "base": {"modules": ["core", "zmissing"]},
        "p": {"extends": "base", "modules": ["core", "amissing"]},
    })
    err = plan_err(rig, cfg, "--profile", "p")
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "p" or err["profile"] == "base"
    if err["profile"] == "p":
        assert err["missing_modules"] == ["amissing", "zmissing"]


def test_plan_invalid_profile_single(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {"p": {"modules": ["core", "zz", "aa"]}})
    err = plan_err(rig, cfg, "--profile", "p")
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "p"
    assert err["missing_modules"] == ["aa", "zz"]


def test_plan_circular_inheritance(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {
        "a": {"extends": "b", "modules": ["core"]},
        "b": {"extends": "c", "modules": ["core"]},
        "c": {"extends": "a", "modules": ["core"]},
    })
    err = plan_err(rig, cfg, "--profile", "a")
    assert err["error"] == "circular_inheritance"
    cycle = err["cycle"]
    assert cycle[0] == cycle[-1]
    assert len(cycle) == 4
    assert set(cycle) == {"a", "b", "c"}


def test_plan_self_extends_circular(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {"a": {"extends": "a", "modules": ["core"]}})
    err = plan_err(rig, cfg, "--profile", "a")
    assert err["error"] == "circular_inheritance"
    assert err["cycle"][0] == err["cycle"][-1] == "a"
    assert set(err["cycle"]) == {"a"}


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------

def test_validate_manifest_valid(rig, cfg):
    spec_tree(cfg)
    r = rig("validate", cfg)
    assert r.code == 0, r.stdout
    p = r.out_json()
    assert p["valid"] is True
    assert file_entry(p, "manifest.yaml")["valid"] is True


def test_plan_with_manifest_no_profile_all_modules(rig, cfg):
    spec_tree(cfg)
    mod(cfg, "unlisted")
    plan = plan_ok(rig, cfg)
    assert names(plan) == sorted(list(SPEC_MODULES) + ["unlisted"])


def _invalid_manifest(rig, cfg, path="manifest.yaml"):
    r = rig("validate", cfg)
    assert r.code == 1, r.stdout
    p = r.out_json()
    assert p["valid"] is False
    entry = file_entry(p, path)
    assert entry["valid"] is False
    assert entry["errors"]
    pl = rig("plan", cfg)
    assert pl.code == 1
    assert pl.err_json()["error"] == "validation_failed"
    return entry["errors"], p


def test_multiple_manifests(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {"a": {"modules": ["core"]}}, rel="manifest.yaml")
    manifest(cfg, {"b": {"modules": ["core"]}}, rel="profiles.yaml")
    r = rig("validate", cfg)
    assert r.code == 1
    p = r.out_json()
    msg = "multiple 'manifest' schemas found — only one is allowed"
    flagged = [f["path"] for f in p["files"]
               if not f["valid"] and msg in f["errors"]]
    assert flagged, p
    assert set(flagged) <= {"manifest.yaml", "profiles.yaml"}
    assert rig("plan", cfg).code == 1
    assert rig("list-profiles", cfg).code == 1


def test_manifest_in_module_dir(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {"a": {"modules": ["core"]}}, rel="core/manifest.yaml")
    errs, _ = _invalid_manifest(rig, cfg, "core/manifest.yaml")
    assert ("manifest schema must be in the root directory, found in 'core'"
            in errs)


def test_manifest_unknown_extends(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {"a": {"extends": "ghost", "modules": ["core"]}})
    errs, _ = _invalid_manifest(rig, cfg)
    assert "profiles.a.extends: unknown profile 'ghost'" in errs


def test_manifest_profiles_missing(rig, cfg):
    mod(cfg, "core")
    write(cfg, "manifest.yaml",
          json.dumps({"version": "1", "schema": "manifest"}))
    _invalid_manifest(rig, cfg)


def test_manifest_profiles_empty(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {})
    _invalid_manifest(rig, cfg)


def test_manifest_profiles_not_object(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, ["core"])
    _invalid_manifest(rig, cfg)


def test_manifest_profile_modules_missing(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {"a": {"extends": "b"}, "b": {"modules": ["core"]}})
    _invalid_manifest(rig, cfg)


def test_manifest_profile_modules_empty(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {"a": {"modules": []}})
    _invalid_manifest(rig, cfg)


def test_manifest_profile_modules_not_list(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {"a": {"modules": "core"}})
    _invalid_manifest(rig, cfg)


def test_manifest_profile_module_entry_empty_string(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {"a": {"modules": ["core", ""]}})
    _invalid_manifest(rig, cfg)


def test_manifest_profile_module_entry_not_string(rig, cfg):
    mod(cfg, "core")
    manifest(cfg, {"a": {"modules": ["core", 5]}})
    _invalid_manifest(rig, cfg)
