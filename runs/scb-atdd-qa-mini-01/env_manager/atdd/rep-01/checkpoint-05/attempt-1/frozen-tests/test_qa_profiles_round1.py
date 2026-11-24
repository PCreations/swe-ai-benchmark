"""QA round 1 (profile composition): invalid_profile reporting from `plan`."""

from conftest import write

MOD = 'version: "1"\nschema: "module"\n'
MAN = 'version: "1"\nschema: "manifest"\n'


def test_plan_invalid_profile_inherited_missing_only(rig, tree):
    # 'child' has only valid local modules but inherits a missing one from
    # 'base'. Both resolve as invalid; alphabetically first is 'base'.
    write(tree, "core/module.yaml", MOD)
    write(tree, "git/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + """profiles:
  base:
    modules: [core, missing-mod]
  child:
    extends: base
    modules: [git]
""")
    r = rig("plan", tree, "--profile", "child")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {
        "error": "invalid_profile",
        "profile": "base",
        "missing_modules": ["missing-mod"],
    }


def test_plan_reports_alphabetically_first_invalid_not_requested(rig, tree):
    write(tree, "core/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + """profiles:
  zeta:
    modules: [core, missing-zeta]
  alpha:
    modules: [core, missing-alpha]
  ok:
    modules: [core]
""")
    r = rig("plan", tree, "--profile", "zeta")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {
        "error": "invalid_profile",
        "profile": "alpha",
        "missing_modules": ["missing-alpha"],
    }


def test_plan_valid_profile_fails_when_other_profile_invalid(rig, tree):
    write(tree, "core/module.yaml", MOD)
    write(tree, "manifest.yaml", MAN + """profiles:
  alpha:
    modules: [core, ghost]
  ok:
    modules: [core]
""")
    r = rig("plan", tree, "--profile", "ok")
    assert r.code == 1
    assert r.err_json() == {
        "error": "invalid_profile",
        "profile": "alpha",
        "missing_modules": ["ghost"],
    }
