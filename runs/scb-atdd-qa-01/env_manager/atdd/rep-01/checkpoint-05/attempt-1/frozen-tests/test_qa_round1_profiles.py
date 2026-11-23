"""QA round 1 regressions: `plan --profile` must check every profile in the
manifest and report the alphabetically first invalid profile name (the
spec's rule "If multiple profiles are invalid at once, we report the
alphabetically first invalid profile name" applies to plan as well)."""


def manifest(profiles):
    return {"version": "1", "schema": "manifest", "profiles": profiles}


def mod():
    return {"version": "1", "schema": "module"}


def test_plan_invalid_profile_inherited_missing_only(rig, tree):
    # child only inherits the missing module from base; both are invalid,
    # and 'base' is alphabetically first.
    tree.write("manifest.json", manifest({
        "base": {"modules": ["core", "missing-mod"]},
        "child": {"extends": "base", "modules": ["core"]},
    }))
    tree.module("core", mod())
    r = rig("plan", tree.path, "--profile", "child")
    assert r.code == 1, r.stdout
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "invalid_profile", "profile": "base",
                            "missing_modules": ["missing-mod"]}


def test_plan_reports_alphabetically_first_invalid_profile(rig, tree):
    tree.write("manifest.json", manifest({
        "zeta": {"modules": ["core", "missing-zeta"]},
        "alpha": {"modules": ["core", "missing-alpha"]},
    }))
    tree.module("core", mod())
    r = rig("plan", tree.path, "--profile", "zeta")
    assert r.code == 1, r.stdout
    assert r.stdout.strip() == ""
    assert r.err_json() == {"error": "invalid_profile", "profile": "alpha",
                            "missing_modules": ["missing-alpha"]}
