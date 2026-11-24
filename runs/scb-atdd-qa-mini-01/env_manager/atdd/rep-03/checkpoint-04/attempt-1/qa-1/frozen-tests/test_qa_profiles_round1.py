"""QA round 1 (profile composition): plan's invalid_profile reporting.

Spec: "This check runs for both `plan` and `list-profiles`. If multiple
profiles are invalid at once, we report the alphabetically first invalid
profile name." So `plan --profile X` validates all profiles and reports the
alphabetically first invalid one, not necessarily X.
"""

MOD = 'version: "1"\nschema: "module"\n'
MAN = 'version: "1"\nschema: "manifest"\n'


def test_plan_invalid_profile_inherited_missing_only(rig, tree):
    tree("core/module.yaml", MOD)
    tree("extra/module.yaml", MOD)
    tree("manifest.yaml", MAN + """\
profiles:
  base:
    modules: [core, missing-mod]
  child:
    extends: base
    modules: [extra]
""")
    r = rig("plan", tree.base, "--profile", "child")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {
        "error": "invalid_profile",
        "profile": "base",
        "missing_modules": ["missing-mod"],
    }


def test_plan_reports_alphabetically_first_invalid_profile(rig, tree):
    tree("core/module.yaml", MOD)
    tree("manifest.yaml", MAN + """\
profiles:
  zeta:
    modules: [core, missing-zeta]
  alpha:
    modules: [core, missing-alpha]
""")
    r = rig("plan", tree.base, "--profile", "zeta")
    assert r.code == 1
    assert r.stdout.strip() == ""
    assert r.err_json() == {
        "error": "invalid_profile",
        "profile": "alpha",
        "missing_modules": ["missing-alpha"],
    }
