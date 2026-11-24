"""QA round 1 (profile composition): plan --profile must validate all
profiles like list-profiles and report the alphabetically first invalid one."""
import json

from helpers import module, run, stderr_json, write

MANIFEST_ZETA_ALPHA = """\
version: "1"
schema: "manifest"

profiles:
  zeta:
    modules:
      - missing-zeta
  alpha:
    modules:
      - missing-alpha
"""

MANIFEST_BASE_CHILD = """\
version: "1"
schema: "manifest"

profiles:
  base:
    modules:
      - core
      - missing-mod
  child:
    extends: base
    modules:
      - shell
"""


def plan_err(*args):
    p = run("plan", *args)
    assert p.returncode == 1, p.stdout + p.stderr
    assert p.stdout.strip() == "", p.stdout
    return stderr_json(p)


def test_plan_reports_requested_invalid_alphabetically_first(tmp_path):
    write(tmp_path, "manifest.yaml", MANIFEST_ZETA_ALPHA)
    err = plan_err(tmp_path, "--profile", "zeta")
    assert err == {"error": "invalid_profile", "profile": "alpha",
                   "missing_modules": ["missing-alpha"]}


def test_plan_invalid_profile_inherited_missing_only(tmp_path):
    write(tmp_path, "manifest.yaml", MANIFEST_BASE_CHILD)
    write(tmp_path, "core/config.json", module())
    write(tmp_path, "shell/config.json", module())
    err = plan_err(tmp_path, "--profile", "child")
    assert err == {"error": "invalid_profile", "profile": "base",
                   "missing_modules": ["missing-mod"]}


def test_plan_and_list_profiles_agree_on_invalid_profile(tmp_path):
    write(tmp_path, "manifest.yaml", MANIFEST_BASE_CHILD)
    write(tmp_path, "core/config.json", module())
    write(tmp_path, "shell/config.json", module())
    lp = run("list-profiles", tmp_path)
    assert lp.returncode == 1, lp.stdout + lp.stderr
    listed = json.loads(lp.stderr.strip() or lp.stdout.strip())
    assert plan_err(tmp_path, "--profile", "child") == listed
