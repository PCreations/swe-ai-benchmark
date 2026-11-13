import json

import pytest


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


def module_cfg(depends_on=None, os_name=None):
    d = {"version": "1", "schema": "module"}
    if depends_on is not None:
        d["depends_on"] = depends_on
    if os_name is not None:
        d["os"] = {"name": os_name}
    return d


def manifest(profiles):
    return {"version": "1", "schema": "manifest", "profiles": profiles}


def ok(r):
    assert r.code == 0, r.stdout + r.stderr
    return r.out_json()


def names(out):
    return [m["name"] for m in out["modules"]]


def err_any(r):
    """Error JSON from stderr (preferred) or stdout."""
    text = r.stderr.strip() or r.stdout.strip()
    return json.loads(text)


def make_modules(tree, mods):
    for m in mods:
        tree("%s/module.yaml" % m, module_cfg())


def spec_tree(tree):
    tree("manifest.yaml", SPEC_MANIFEST)
    make_modules(tree, SPEC_MODULES)


def file_entry(out, path):
    for f in out["files"]:
        if f["path"] == path:
            return f
    raise AssertionError("no file %s in %s" % (path, out))


def assert_closed_inheritance_cycle(err, extends):
    assert err["error"] == "circular_inheritance"
    cycle = err["cycle"]
    assert isinstance(cycle, list)
    assert len(cycle) >= 2
    assert cycle[0] == cycle[-1]
    pairs = list(zip(cycle, cycle[1:]))
    forward = all(extends.get(a) == b for a, b in pairs)
    backward = all(extends.get(b) == a for a, b in pairs)
    assert forward or backward, cycle


# ---------------------------------------------------------------- list-profiles


def test_list_profiles_spec_example(tree, run):
    spec_tree(tree)
    out = ok(run("list-profiles", tree.base))
    assert out == {
        "profiles": [
            {"name": "full", "modules": ["core", "dev-tools", "gaming", "media", "work-apps"]},
            {"name": "minimal", "modules": ["core"]},
            {"name": "personal", "modules": ["core", "dev-tools", "gaming", "media"]},
            {"name": "work", "modules": ["core", "dev-tools", "work-apps"]},
        ]
    }


def test_list_profiles_no_manifest(tree, run):
    make_modules(tree, ["core"])
    r = run("list-profiles", tree.base)
    assert r.code == 0, r.stdout + r.stderr
    assert r.out_json() == {"profiles": []}


def test_list_profiles_no_manifest_empty_dir(tree, run):
    r = run("list-profiles", tree.base)
    assert r.code == 0, r.stdout + r.stderr
    assert r.out_json() == {"profiles": []}


def test_list_profiles_dedup_within_and_across(tree, run):
    tree(
        "manifest.yaml",
        manifest(
            {
                "base": {"modules": ["core", "core"]},
                "top": {"extends": "base", "modules": ["core", "zed", "alpha", "zed"]},
            }
        ),
    )
    make_modules(tree, ["core", "zed", "alpha"])
    out = ok(run("list-profiles", tree.base))
    assert out == {
        "profiles": [
            {"name": "base", "modules": ["core"]},
            {"name": "top", "modules": ["alpha", "core", "zed"]},
        ]
    }


def test_list_profiles_json_manifest_and_yml(tree, run):
    tree("profiles.json", manifest({"only": {"modules": ["b", "a"]}}))
    make_modules(tree, ["a", "b"])
    out = ok(run("list-profiles", tree.base))
    assert out == {"profiles": [{"name": "only", "modules": ["a", "b"]}]}


def test_list_profiles_discovered_non_module_schema_counts(tree, run):
    tree("manifest.yaml", manifest({"p": {"modules": ["dev"]}}))
    tree(
        "dev/environments.yaml",
        {
            "version": "1",
            "schema": "environments",
            "environments": [
                {"language": "python", "versions": ["3.11.2"], "manager": {"name": "pyenv"}}
            ],
        },
    )
    out = ok(run("list-profiles", tree.base))
    assert out == {"profiles": [{"name": "p", "modules": ["dev"]}]}


def test_list_profiles_invalid_profile_missing_modules(tree, run):
    tree(
        "manifest.yaml",
        manifest({"p": {"modules": ["core", "zzz", "ghost"]}}),
    )
    make_modules(tree, ["core"])
    r = run("list-profiles", tree.base)
    assert r.code == 1
    err = err_any(r)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "p"
    assert err["missing_modules"] == ["ghost", "zzz"]


def test_list_profiles_invalid_profile_inherited_missing(tree, run):
    tree(
        "manifest.yaml",
        manifest(
            {
                "base": {"modules": ["core"]},
                "child": {"extends": "base", "modules": ["extra"]},
            }
        ),
    )
    make_modules(tree, ["extra"])
    r = run("list-profiles", tree.base)
    assert r.code == 1
    err = err_any(r)
    assert err["error"] == "invalid_profile"
    # base is alphabetically first among invalid profiles (base, child)
    assert err["profile"] == "base"
    assert err["missing_modules"] == ["core"]


def test_list_profiles_inherited_missing_reported_on_child(tree, run):
    tree(
        "manifest.yaml",
        manifest(
            {
                "zbase": {"modules": ["ghost"]},
                "alpha": {"extends": "zbase", "modules": ["core", "phantom"]},
            }
        ),
    )
    make_modules(tree, ["core"])
    r = run("list-profiles", tree.base)
    assert r.code == 1
    err = err_any(r)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "alpha"
    assert err["missing_modules"] == ["ghost", "phantom"]


def test_list_profiles_multiple_invalid_first_alphabetical(tree, run):
    tree(
        "manifest.yaml",
        manifest(
            {
                "zeta": {"modules": ["z-missing"]},
                "good": {"modules": ["core"]},
                "beta": {"modules": ["b-missing", "core"]},
            }
        ),
    )
    make_modules(tree, ["core"])
    r = run("list-profiles", tree.base)
    assert r.code == 1
    err = err_any(r)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "beta"
    assert err["missing_modules"] == ["b-missing"]


def test_list_profiles_circular_inheritance(tree, run):
    ext = {"a": "b", "b": "c", "c": "a"}
    tree(
        "manifest.yaml",
        manifest({k: {"extends": v, "modules": ["core"]} for k, v in ext.items()}),
    )
    make_modules(tree, ["core"])
    r = run("list-profiles", tree.base)
    assert r.code == 1
    assert_closed_inheritance_cycle(err_any(r), ext)


def test_list_profiles_validation_error_exit_1(tree, run):
    tree(
        "manifest.yaml",
        manifest({"p": {"extends": "nope", "modules": ["core"]}}),
    )
    make_modules(tree, ["core"])
    r = run("list-profiles", tree.base)
    assert r.code == 1


# ---------------------------------------------------------------- validate


def test_validate_accepts_spec_manifest(tree, run):
    spec_tree(tree)
    r = run("validate", tree.base)
    assert r.code == 0, r.stdout + r.stderr
    out = r.out_json()
    assert out["valid"] is True
    assert file_entry(out, "manifest.yaml") == {"path": "manifest.yaml", "valid": True}


def _invalid_manifest_errors(run, tree, path="manifest.yaml"):
    r = run("validate", tree.base)
    assert r.code == 1, r.stdout + r.stderr
    out = r.out_json()
    assert out["valid"] is False
    f = file_entry(out, path)
    assert f["valid"] is False
    assert f.get("errors")
    return f["errors"]


def test_validate_multiple_manifests(tree, run):
    tree("a.yaml", manifest({"p": {"modules": ["core"]}}))
    tree("b.yaml", manifest({"q": {"modules": ["core"]}}))
    make_modules(tree, ["core"])
    r = run("validate", tree.base)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    msg = "multiple 'manifest' schemas found — only one is allowed"
    all_errs = [e for f in out["files"] for e in f.get("errors", [])]
    assert msg in all_errs, all_errs


def test_validate_manifest_in_module_dir(tree, run):
    tree("core/module.yaml", module_cfg())
    tree("core/manifest.yaml", manifest({"p": {"modules": ["core"]}}))
    errs = _invalid_manifest_errors(run, tree, "core/manifest.yaml")
    assert "manifest schema must be in the root directory, found in 'core'" in errs


def test_validate_unknown_extends_message(tree, run):
    tree("manifest.yaml", manifest({"work": {"extends": "ghost", "modules": ["core"]}}))
    make_modules(tree, ["core"])
    errs = _invalid_manifest_errors(run, tree)
    assert "profiles.work.extends: unknown profile 'ghost'" in errs


@pytest.mark.parametrize(
    "body",
    [
        {"version": "1", "schema": "manifest"},
        manifest({}),
        manifest([]),
        manifest("p"),
        manifest({"p": {}}),
        manifest({"p": {"modules": []}}),
        manifest({"p": {"modules": "core"}}),
        manifest({"p": {"modules": ["core", ""]}}),
        manifest({"p": {"modules": ["core", 3]}}),
        manifest({"p": {"modules": [None]}}),
    ],
    ids=[
        "missing_profiles",
        "empty_profiles",
        "profiles_list",
        "profiles_string",
        "no_modules",
        "empty_modules",
        "modules_not_list",
        "empty_string_module",
        "int_module",
        "null_module",
    ],
)
def test_validate_manifest_field_errors(tree, run, body):
    tree("manifest.yaml", body)
    make_modules(tree, ["core"])
    _invalid_manifest_errors(run, tree)


def test_plan_invalid_manifest_is_validation_failed(tree, run):
    tree("manifest.yaml", manifest({"p": {"modules": []}}))
    make_modules(tree, ["core"])
    r = run("plan", tree.base)
    assert r.code == 1
    assert r.err_json()["error"] == "validation_failed"


# ---------------------------------------------------------------- plan --profile


def test_plan_without_profile_uses_all_modules(tree, run):
    tree("manifest.yaml", manifest({"p": {"modules": ["a"]}}))
    make_modules(tree, ["a", "b", "c"])
    out = ok(run("plan", tree.base))
    assert names(out) == ["a", "b", "c"]


def test_plan_profile_restricts_modules(tree, run):
    spec_tree(tree)
    tree("unlisted/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--profile", "minimal"))
    assert out == {"modules": [{"name": "core", "actions": []}]}
    out = ok(run("plan", tree.base, "--profile", "work"))
    assert sorted(names(out)) == ["core", "dev-tools", "work-apps"]


def test_plan_profile_full_transitive(tree, run):
    spec_tree(tree)
    tree("unlisted/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--profile", "full"))
    assert sorted(names(out)) == ["core", "dev-tools", "gaming", "media", "work-apps"]


def test_plan_profile_order_follows_resolved_profile(tree, run):
    tree("manifest.yaml", manifest({"p": {"modules": ["zeta", "mid", "alpha"]}}))
    make_modules(tree, ["alpha", "mid", "zeta"])
    out = ok(run("plan", tree.base, "--profile", "p"))
    assert names(out) == ["zeta", "mid", "alpha"]


def test_plan_profile_order_inherited_first(tree, run):
    tree(
        "manifest.yaml",
        manifest(
            {
                "base": {"modules": ["shell", "core"]},
                "dev": {"extends": "base", "modules": ["zz", "core", "apps"]},
            }
        ),
    )
    make_modules(tree, ["shell", "core", "zz", "apps"])
    out = ok(run("plan", tree.base, "--profile", "dev"))
    assert names(out) == ["shell", "core", "zz", "apps"]


def test_plan_profile_spec_example(tree, run):
    tree(
        "manifest.yaml",
        """\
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
""",
    )
    tree("core/module.yaml", module_cfg())
    tree("shell/module.yaml", module_cfg())
    tree("python-env/module.yaml", module_cfg(depends_on=["core"]))
    tree("other/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--profile", "dev", "--os", "macos"))
    assert names(out) == ["core", "shell", "python-env"]


def test_plan_profile_dependencies_before_dependents(tree, run):
    tree("manifest.yaml", manifest({"p": {"modules": ["app", "lib", "zz"]}}))
    tree("app/module.yaml", module_cfg(depends_on=["lib"]))
    tree("lib/module.yaml", module_cfg())
    tree("zz/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--profile", "p"))
    n = names(out)
    assert sorted(n) == ["app", "lib", "zz"]
    assert n.index("lib") < n.index("app")


def test_plan_profile_auto_includes_dependency(tree, run):
    tree("manifest.yaml", manifest({"dev": {"modules": ["python-env"]}}))
    tree("python-env/module.yaml", module_cfg(depends_on=["core"]))
    tree("core/module.yaml", module_cfg())
    tree("unrelated/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--profile", "dev"))
    assert names(out) == ["core", "python-env"]


def test_plan_profile_auto_includes_transitive_dependency(tree, run):
    tree("manifest.yaml", manifest({"dev": {"modules": ["top"]}}))
    tree("top/module.yaml", module_cfg(depends_on=["mid"]))
    tree("mid/module.yaml", module_cfg(depends_on=["base"]))
    tree("base/module.yaml", module_cfg())
    tree("unrelated/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--profile", "dev"))
    assert names(out) == ["base", "mid", "top"]


def test_plan_profile_with_os_filter(tree, run):
    tree("manifest.yaml", manifest({"p": {"modules": ["mac", "lin", "any"]}}))
    tree("mac/module.yaml", module_cfg(os_name="macos"))
    tree("lin/module.yaml", module_cfg(os_name="linux"))
    tree("any/module.yaml", module_cfg())
    tree("extra/module.yaml", module_cfg(os_name="macos"))
    out = ok(run("plan", tree.base, "--profile", "p", "--os", "macos"))
    assert names(out) == ["mac", "any"]
    out = ok(run("plan", tree.base, "--profile", "p", "--os", "linux"))
    assert names(out) == ["lin", "any"]


def test_plan_profile_module_intersection(tree, run):
    spec_tree(tree)
    out = ok(
        run("plan", tree.base, "--profile", "work", "--module", "dev-tools", "media", "ghost")
    )
    assert names(out) == ["dev-tools"]


def test_plan_profile_module_intersection_empty(tree, run):
    spec_tree(tree)
    out = ok(run("plan", tree.base, "--profile", "minimal", "--module", "gaming", "ghost"))
    assert out == {"modules": []}


def test_plan_profile_includes_actions(tree, run, home):
    tree("manifest.yaml", manifest({"p": {"modules": ["git"]}}))
    tree(
        "git/module.yaml",
        {
            "version": "1",
            "schema": "module",
            "actions": [{"type": "link", "source": "gitconfig", "destination": "~/.gitconfig"}],
        },
    )
    tree("git/gitconfig", "x")
    tree("other/module.yaml", module_cfg())
    out = ok(run("plan", tree.base, "--profile", "p"))
    assert len(out["modules"]) == 1
    m = out["modules"][0]
    assert m["name"] == "git"
    assert m["actions"][0]["type"] == "link"
    assert m["actions"][0]["destination"] == str(home) + "/.gitconfig"


# ---------------------------------------------------------------- plan errors


def test_plan_profile_no_manifest(tree, run):
    make_modules(tree, ["core"])
    r = run("plan", tree.base, "--profile", "work")
    assert r.code == 1
    assert r.err_json() == {
        "error": "no_manifest",
        "details": "no manifest found but --profile was specified",
    }


def test_plan_unknown_profile(tree, run):
    spec_tree(tree)
    r = run("plan", tree.base, "--profile", "gamer")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'gamer'"


def test_plan_invalid_profile(tree, run):
    tree(
        "manifest.yaml",
        manifest(
            {
                "base": {"modules": ["core", "ghost"]},
                "dev": {"extends": "base", "modules": ["core", "absent"]},
            }
        ),
    )
    make_modules(tree, ["core"])
    r = run("plan", tree.base, "--profile", "dev")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "dev"
    assert err["missing_modules"] == ["absent", "ghost"]


def test_plan_circular_inheritance(tree, run):
    ext = {"x": "y", "y": "x"}
    tree(
        "manifest.yaml",
        manifest({"x": {"extends": "y", "modules": ["core"]}, "y": {"extends": "x", "modules": ["core"]}}),
    )
    make_modules(tree, ["core"])
    r = run("plan", tree.base, "--profile", "x")
    assert r.code == 1
    assert_closed_inheritance_cycle(r.err_json(), ext)
