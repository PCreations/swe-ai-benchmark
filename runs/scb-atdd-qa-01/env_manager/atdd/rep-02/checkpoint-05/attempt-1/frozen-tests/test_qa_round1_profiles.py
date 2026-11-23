"""QA round 1 (profile composition checkpoint): invalid_profile reporting in `plan`.

The spec says the invalid_profile check "runs for both `plan` and
`list-profiles`" and "If multiple profiles are invalid at once, we report the
alphabetically first invalid profile name." QA expects `plan --profile X` to
apply the same whole-manifest rule, not just check the requested profile.
"""
from conftest import write


def mod(**kw):
    d = {"version": "1", "schema": "module"}
    d.update(kw)
    return d


def manifest(profiles):
    return {"version": "1", "schema": "manifest", "profiles": profiles}


def plan_fail(rig, *args):
    r = rig("plan", *args)
    assert r.code == 1, (r.stdout, r.stderr)
    return r.err_json()


def test_plan_invalid_profile_inherited_missing_only(rig, cfgdir):
    # child only lists existing modules; the missing one is inherited from base.
    write(cfgdir, "manifest.json", manifest({
        "base": {"modules": ["missing-mod"]},
        "child": {"extends": "base", "modules": ["core"]},
    }))
    write(cfgdir, "core/module.json", mod())
    err = plan_fail(rig, cfgdir, "--profile", "child")
    assert err == {
        "error": "invalid_profile",
        "profile": "base",
        "missing_modules": ["missing-mod"],
    }


def test_plan_reports_alphabetically_first_invalid_profile(rig, cfgdir):
    # Requesting zeta: alpha is also invalid and comes first alphabetically.
    write(cfgdir, "manifest.json", manifest({
        "alpha": {"modules": ["core", "missing-alpha"]},
        "zeta": {"modules": ["core", "missing-zeta"]},
    }))
    write(cfgdir, "core/module.json", mod())
    err = plan_fail(rig, cfgdir, "--profile", "zeta")
    assert err == {
        "error": "invalid_profile",
        "profile": "alpha",
        "missing_modules": ["missing-alpha"],
    }
