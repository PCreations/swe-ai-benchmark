"""Acceptance tests: manifest schema, profile composition, list-profiles."""
import json

MOD = 'version: "1"\nschema: "module"\n'
MAN = 'version: "1"\nschema: "manifest"\n'

EXAMPLE = MAN + """\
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

ALL_MODS = ["core", "dev-tools", "work-apps", "media", "gaming"]


def names(plan):
    return [m["name"] for m in plan["modules"]]


def deps(*mods):
    return "depends_on:\n" + "".join(f"  - {m}\n" for m in mods)


def mods(tree, *names_, extra=None):
    extra = extra or {}
    for n in names_:
        tree(f"{n}/module.yaml", MOD + extra.get(n, ""))


def err_payload(r):
    """Error JSON: on stderr (as other plan errors), falling back to stdout."""
    text = r.stderr.strip() or r.stdout.strip()
    return json.loads(text)


def file_errors(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f.get("errors") or []
    raise AssertionError(f"{path} not in {payload}")


def is_cycle(cycle, edges):
    assert isinstance(cycle, list) and len(cycle) >= 2, cycle
    assert cycle[0] == cycle[-1], cycle
    for a, b in zip(cycle, cycle[1:]):
        assert edges.get(a) == b, (cycle, a, b)
    return True


# ---------------------------------------------------------------------------
# list-profiles
# ---------------------------------------------------------------------------

def test_list_profiles_example(rig, tree):
    mods(tree, *ALL_MODS)
    tree("manifest.yaml", EXAMPLE)
    r = rig("list-profiles", tree.base)
    assert r.code == 0, (r.stdout, r.stderr)
    assert r.out_json() == {
        "profiles": [
            {"name": "full", "modules": ["core", "dev-tools", "gaming", "media", "work-apps"]},
            {"name": "minimal", "modules": ["core"]},
            {"name": "personal", "modules": ["core", "dev-tools", "gaming", "media"]},
            {"name": "work", "modules": ["core", "dev-tools", "work-apps"]},
        ]
    }


def test_list_profiles_no_manifest(rig, tree):
    mods(tree, "core")
    r = rig("list-profiles", tree.base)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"profiles": []}


def test_list_profiles_dedup_within_and_across_chain(rig, tree):
    mods(tree, "core", "shell", "zsh")
    tree("profiles.yaml", MAN + """\
profiles:
  base:
    modules: [core, core, shell]
  top:
    extends: base
    modules: [zsh, core, shell, zsh]
""")
    r = rig("list-profiles", tree.base)
    assert r.code == 0, (r.stdout, r.stderr)
    assert r.out_json() == {
        "profiles": [
            {"name": "base", "modules": ["core", "shell"]},
            {"name": "top", "modules": ["core", "shell", "zsh"]},
        ]
    }


def test_list_profiles_json_manifest(rig, tree):
    mods(tree, "core", "b")
    tree("manifest.json", json.dumps({
        "version": "1", "schema": "manifest",
        "profiles": {"z": {"modules": ["b"]}, "a": {"modules": ["core"], "extends": "z"}},
    }))
    r = rig("list-profiles", tree.base)
    assert r.code == 0, (r.stdout, r.stderr)
    assert r.out_json() == {
        "profiles": [
            {"name": "a", "modules": ["b", "core"]},
            {"name": "z", "modules": ["b"]},
        ]
    }


def test_list_profiles_invalid_profile(rig, tree):
    mods(tree, "core")
    tree("manifest.yaml", MAN + """\
profiles:
  base:
    modules: [core, ghost]
  child:
    extends: base
    modules: [core, apparition]
""")
    r = rig("list-profiles", tree.base)
    assert r.code == 1
    err = err_payload(r)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "base"
    assert err["missing_modules"] == ["ghost"]


def test_list_profiles_invalid_profile_inherited_missing_sorted(rig, tree):
    mods(tree, "core")
    tree("manifest.yaml", MAN + """\
profiles:
  zzz:
    modules: [core]
  mid:
    extends: zzz
    modules: [core]
  child:
    extends: mid
    modules: [zeta, alpha, core]
""")
    r = rig("list-profiles", tree.base)
    assert r.code == 1
    err = err_payload(r)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "child"
    assert err["missing_modules"] == ["alpha", "zeta"]


def test_list_profiles_invalid_profile_alphabetically_first(rig, tree):
    mods(tree, "core")
    tree("manifest.yaml", MAN + """\
profiles:
  aaa:
    modules: [core]
  zed:
    modules: [nope]
  mmm:
    modules: [core, missing-b, missing-a]
  mzz:
    extends: mmm
    modules: [core]
""")
    r = rig("list-profiles", tree.base)
    assert r.code == 1
    err = err_payload(r)
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "mmm"
    assert err["missing_modules"] == ["missing-a", "missing-b"]


def test_list_profiles_circular_two(rig, tree):
    mods(tree, "core")
    tree("manifest.yaml", MAN + """\
profiles:
  a:
    extends: b
    modules: [core]
  b:
    extends: a
    modules: [core]
""")
    r = rig("list-profiles", tree.base)
    assert r.code == 1
    err = err_payload(r)
    assert err["error"] == "circular_inheritance"
    is_cycle(err["cycle"], {"a": "b", "b": "a"})
    assert set(err["cycle"]) == {"a", "b"}


def test_list_profiles_circular_three(rig, tree):
    mods(tree, "core")
    tree("manifest.yaml", MAN + """\
profiles:
  base:
    modules: [core]
  x:
    extends: y
    modules: [core]
  y:
    extends: z
    modules: [core]
  z:
    extends: x
    modules: [core]
""")
    r = rig("list-profiles", tree.base)
    assert r.code == 1
    err = err_payload(r)
    assert err["error"] == "circular_inheritance"
    is_cycle(err["cycle"], {"x": "y", "y": "z", "z": "x"})
    assert set(err["cycle"]) == {"x", "y", "z"}


def test_list_profiles_validation_error_exit_1(rig, tree):
    mods(tree, "core")
    tree("manifest.yaml", MAN + "profiles:\n  a:\n    modules: []\n")
    r = rig("list-profiles", tree.base)
    assert r.code == 1


# ---------------------------------------------------------------------------
# plan --profile
# ---------------------------------------------------------------------------

def test_plan_profile_restricts_modules(rig, tree):
    mods(tree, *ALL_MODS)
    tree("manifest.yaml", EXAMPLE)
    r = rig("plan", tree.base, "--profile", "minimal")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["core"]
    r = rig("plan", tree.base, "--profile", "work")
    assert r.code == 0, r.stderr
    assert sorted(names(r.out_json())) == ["core", "dev-tools", "work-apps"]
    r = rig("plan", tree.base, "--profile", "full")
    assert r.code == 0, r.stderr
    assert sorted(names(r.out_json())) == sorted(ALL_MODS)


def test_plan_without_profile_uses_all_modules(rig, tree):
    mods(tree, *ALL_MODS)
    tree("manifest.yaml", EXAMPLE)
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == sorted(ALL_MODS)


def test_plan_profile_example_ordering(rig, tree):
    mods(tree, "core", "shell", "python-env", extra={"python-env": deps("core")})
    tree("manifest.yaml", MAN + """\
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
    r = rig("plan", tree.base, "--profile", "dev", "--os", "macos")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["core", "shell", "python-env"]


def test_plan_profile_tie_break_by_profile_order(rig, tree):
    mods(tree, "alpha", "mid", "zeta")
    tree("manifest.yaml", MAN + "profiles:\n  p:\n    modules: [zeta, alpha, mid]\n")
    r = rig("plan", tree.base, "--profile", "p")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["zeta", "alpha", "mid"]


def test_plan_profile_inherited_order_first(rig, tree):
    mods(tree, "aaa", "zzz", "mmm")
    tree("manifest.yaml", MAN + """\
profiles:
  base:
    modules: [zzz]
  child:
    extends: base
    modules: [aaa, mmm, zzz]
""")
    r = rig("plan", tree.base, "--profile", "child")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["zzz", "aaa", "mmm"]


def test_plan_profile_dependency_before_dependent(rig, tree):
    mods(tree, "a", "b", "c", extra={"a": deps("c")})
    tree("manifest.yaml", MAN + "profiles:\n  p:\n    modules: [a, b, c]\n")
    r = rig("plan", tree.base, "--profile", "p")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["b", "c", "a"]


def test_plan_profile_auto_includes_dependencies(rig, tree):
    mods(tree, "app", "core", "other", extra={"app": deps("core")})
    tree("manifest.yaml", MAN + "profiles:\n  p:\n    modules: [app]\n")
    r = rig("plan", tree.base, "--profile", "p")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["core", "app"]


def test_plan_profile_auto_includes_transitive_dependencies(rig, tree):
    mods(tree, "app", "lib", "base", "other",
         extra={"app": deps("lib"), "lib": deps("base")})
    tree("manifest.yaml", MAN + "profiles:\n  p:\n    modules: [app]\n")
    r = rig("plan", tree.base, "--profile", "p")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["base", "lib", "app"]


def test_plan_profile_with_os_filter(rig, tree):
    mods(tree, "core", "linux-only", "mac-only", "other",
         extra={"linux-only": "os:\n  name: linux\n", "mac-only": "os:\n  name: macos\n"})
    tree("manifest.yaml", MAN + "profiles:\n  p:\n    modules: [mac-only, linux-only, core]\n")
    r = rig("plan", tree.base, "--profile", "p", "--os", "macos")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["mac-only", "core"]
    r = rig("plan", tree.base, "--profile", "p", "--os", "linux")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["linux-only", "core"]


def test_plan_profile_intersect_with_module(rig, tree):
    mods(tree, *ALL_MODS)
    tree("manifest.yaml", EXAMPLE)
    r = rig("plan", tree.base, "--profile", "work", "--module", "dev-tools", "media", "unknown")
    assert r.code == 0, r.stderr
    assert names(r.out_json()) == ["dev-tools"]


def test_plan_profile_intersect_empty(rig, tree):
    mods(tree, *ALL_MODS)
    tree("manifest.yaml", EXAMPLE)
    r = rig("plan", tree.base, "--profile", "minimal", "--module", "media", "nothing")
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}


def test_plan_profile_actions_preserved(rig, tree, home):
    tree("git/gitconfig", "x")
    tree("git/module.yaml", MOD + "actions:\n  - type: link\n    source: gitconfig\n"
         "    destination: ~/.gitconfig\n")
    mods(tree, "other")
    tree("manifest.yaml", MAN + "profiles:\n  p:\n    modules: [git]\n")
    r_all = rig("plan", tree.base, "--module", "git")
    r = rig("plan", tree.base, "--profile", "p")
    assert r.code == 0, r.stderr
    assert r.out_json() == r_all.out_json()
    assert names(r.out_json()) == ["git"]


def test_plan_profile_no_manifest(rig, tree):
    mods(tree, "core")
    r = rig("plan", tree.base, "--profile", "work")
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "no_manifest"
    assert err["details"] == "no manifest found but --profile was specified"


def test_plan_profile_unknown(rig, tree):
    mods(tree, *ALL_MODS)
    tree("manifest.yaml", EXAMPLE)
    r = rig("plan", tree.base, "--profile", "nope")
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "unknown_profile"
    assert err["details"] == "unknown profile 'nope'"


def test_plan_profile_invalid_missing_inherited(rig, tree):
    mods(tree, "core", "dev-tools")
    tree("manifest.yaml", MAN + """\
profiles:
  base:
    modules: [core, ghost]
  dev:
    extends: base
    modules: [dev-tools, banshee]
""")
    r = rig("plan", tree.base, "--profile", "dev")
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "invalid_profile"
    assert err["profile"] in ("base", "dev")
    if err["profile"] == "dev":
        assert err["missing_modules"] == ["banshee", "ghost"]
    else:
        assert err["missing_modules"] == ["ghost"]


def test_plan_profile_invalid_single(rig, tree):
    mods(tree, "core")
    tree("manifest.yaml", MAN + "profiles:\n  p:\n    modules: [core, zz, aa]\n")
    r = rig("plan", tree.base, "--profile", "p")
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "invalid_profile"
    assert err["profile"] == "p"
    assert err["missing_modules"] == ["aa", "zz"]


def test_plan_profile_circular(rig, tree):
    mods(tree, "core")
    tree("manifest.yaml", MAN + """\
profiles:
  a:
    extends: b
    modules: [core]
  b:
    extends: a
    modules: [core]
""")
    r = rig("plan", tree.base, "--profile", "a")
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "circular_inheritance"
    is_cycle(err["cycle"], {"a": "b", "b": "a"})


# ---------------------------------------------------------------------------
# validate: manifest schema
# ---------------------------------------------------------------------------

def test_validate_manifest_valid(rig, tree):
    mods(tree, *ALL_MODS)
    tree("manifest.yaml", EXAMPLE)
    r = rig("validate", tree.base)
    assert r.code == 0, r.stdout
    out = r.out_json()
    assert out["valid"] is True
    assert {"path": "manifest.yaml", "valid": True} in out["files"]


def test_validate_multiple_manifests(rig, tree):
    mods(tree, "core")
    tree("a.yaml", MAN + "profiles:\n  p:\n    modules: [core]\n")
    tree("b.yaml", MAN + "profiles:\n  q:\n    modules: [core]\n")
    r = rig("validate", tree.base)
    assert r.code == 1
    out = r.out_json()
    msg = "multiple 'manifest' schemas found \u2014 only one is allowed"
    all_errs = file_errors(out, "a.yaml") + file_errors(out, "b.yaml")
    assert msg in all_errs, out


def test_validate_manifest_in_module_dir(rig, tree):
    mods(tree, "core")
    tree("core/manifest.yaml", MAN + "profiles:\n  p:\n    modules: [core]\n")
    r = rig("validate", tree.base)
    assert r.code == 1
    errs = file_errors(r.out_json(), "core/manifest.yaml")
    assert "manifest schema must be in the root directory, found in 'core'" in errs, errs


def test_validate_manifest_in_nested_module_dir(rig, tree):
    tree("lang/ruby/module.yaml", MOD)
    tree("lang/ruby/manifest.yaml", MAN + "profiles:\n  p:\n    modules: [lang/ruby]\n")
    r = rig("validate", tree.base)
    assert r.code == 1
    errs = file_errors(r.out_json(), "lang/ruby/manifest.yaml")
    assert "manifest schema must be in the root directory, found in 'lang/ruby'" in errs, errs


def test_validate_manifest_extends_unknown(rig, tree):
    mods(tree, "core")
    tree("manifest.yaml", MAN + "profiles:\n  work:\n    extends: ghost\n    modules: [core]\n")
    r = rig("validate", tree.base)
    assert r.code == 1
    errs = file_errors(r.out_json(), "manifest.yaml")
    assert "profiles.work.extends: unknown profile 'ghost'" in errs, errs


def test_validate_manifest_bad_profiles(rig, tree):
    bodies = [
        "",
        "profiles: {}\n",
        "profiles: []\n",
        "profiles: foo\n",
        "profiles:\n  p: {}\n",
        "profiles:\n  p:\n    extends: q\n  q:\n    modules: [core]\n",
        "profiles:\n  p:\n    modules: []\n",
        "profiles:\n  p:\n    modules: core\n",
        "profiles:\n  p:\n    modules: ['']\n",
        "profiles:\n  p:\n    modules: [1]\n",
        "profiles:\n  p:\n    modules: [core, null]\n",
    ]
    for i, body in enumerate(bodies):
        sub = tree.base / f"c{i}"
        (sub / "core").mkdir(parents=True)
        (sub / "core" / "module.yaml").write_text(MOD)
        (sub / "manifest.yaml").write_text(MAN + body)
        r = rig("validate", sub)
        assert r.code == 1, (body, r.stdout)
        assert file_errors(r.out_json(), "manifest.yaml"), body


def test_plan_validation_failed_on_bad_manifest(rig, tree):
    mods(tree, "core")
    tree("manifest.yaml", MAN + "profiles:\n  p:\n    modules: []\n")
    r = rig("plan", tree.base)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
