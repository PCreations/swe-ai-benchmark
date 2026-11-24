"""QA round 1 (profile composition): plan --profile must check all manifest
profiles and report the alphabetically first invalid one."""
from helpers import run_rig


def manifest(profiles):
    return {"version": "1", "schema": "manifest", "profiles": profiles}


def test_plan_reports_alphabetically_first_invalid_not_requested(tree):
    tree.write("manifest.yaml", manifest({
        "zeta": {"modules": ["missing-zeta"]},
        "alpha": {"modules": ["missing-alpha"]},
    }))
    r = run_rig("plan", tree.root, "--profile", "zeta")
    assert r.code == 1, r.stdout
    assert r.err_json() == {
        "error": "invalid_profile",
        "profile": "alpha",
        "missing_modules": ["missing-alpha"],
    }


def test_plan_invalid_profile_inherited_missing_only(tree):
    tree.write("manifest.yaml", manifest({
        "base": {"modules": ["core", "missing-mod"]},
        "child": {"extends": "base", "modules": ["shell"]},
    }))
    tree.mod("core/module.json")
    tree.mod("shell/module.json")
    r = run_rig("plan", tree.root, "--profile", "child")
    assert r.code == 1, r.stdout
    assert r.err_json() == {
        "error": "invalid_profile",
        "profile": "base",
        "missing_modules": ["missing-mod"],
    }


def test_plan_matches_list_profiles_invalid_report(tree):
    tree.write("manifest.yaml", manifest({
        "zeta": {"modules": ["missing-zeta"]},
        "alpha": {"modules": ["missing-alpha"]},
    }))
    lp = run_rig("list-profiles", tree.root)
    pl = run_rig("plan", tree.root, "--profile", "zeta")
    assert lp.code == 1 and pl.code == 1
    assert pl.err_json() == lp.err_json()
