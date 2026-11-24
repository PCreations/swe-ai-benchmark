"""QA round 1: field-level error messages must use the specification's wording.

QA reported that the value-check errors for these fields did not contain the
expected text. The spec describes the rules as:
  - os.name "must be "macos" or "linux""
  - os.package_manager "must be "brew", "apt", or "yum""
  - os.packages / os.applications are "lists of non-empty strings"
  - action `source` is a "non-empty string"
  - non-wildcard `source` "must be module-relative and not start with `/`"
These tests check that each error names the field and carries that wording.
"""
import pytest

from conftest import run_rig, write


def _module_errors(root, home, extra):
    cfg = {"version": "1", "schema": "module"}
    cfg.update(extra)
    write(root / "m" / "rig.json", cfg)
    write(root / "m" / "f", "x")
    r = run_rig(["validate", root], home)
    assert r.code == 1, r.stdout
    data = r.out_json()
    assert data["valid"] is False
    entry = [f for f in data["files"] if f["path"] == "m/rig.json"][0]
    assert entry["valid"] is False
    return entry["errors"]


def _field_errors(errors, field):
    found = [e for e in errors if e.startswith(field + ":")]
    assert found, f"no error for {field}: {errors}"
    return found


def test_os_name_invalid_mentions_allowed_values(env):
    root, home = env
    errs = _module_errors(root, home, {"os": {"name": "windows"}})
    found = _field_errors(errs, "os.name")
    assert any("macos" in e and "linux" in e for e in found), errs


def test_package_manager_invalid_mentions_allowed_values(env):
    root, home = env
    errs = _module_errors(
        root, home, {"os": {"name": "linux", "package_manager": "pacman", "packages": ["a"]}}
    )
    found = _field_errors(errs, "os.package_manager")
    assert any("brew" in e and "apt" in e and "yum" in e for e in found), errs


def test_packages_item_empty_says_non_empty_string(env):
    root, home = env
    errs = _module_errors(
        root, home, {"os": {"name": "linux", "package_manager": "apt", "packages": [""]}}
    )
    found = _field_errors(errs, "os.packages[0]")
    assert any("non-empty string" in e for e in found), errs


def test_applications_item_empty_says_non_empty_string(env):
    root, home = env
    errs = _module_errors(
        root, home, {"os": {"name": "macos", "package_manager": "brew", "applications": [""]}}
    )
    found = _field_errors(errs, "os.applications[0]")
    assert any("non-empty string" in e for e in found), errs


def test_action_source_empty_says_non_empty_string(env):
    root, home = env
    errs = _module_errors(
        root, home, {"actions": [{"type": "link", "source": "", "destination": "~/f"}]}
    )
    found = _field_errors(errs, "actions[0].source")
    assert any("non-empty string" in e for e in found), errs


def _relative_wording(e):
    return "module-relative" in e or "must not start with '/'" in e


def test_action_source_absolute_says_module_relative(env):
    root, home = env
    errs = _module_errors(
        root, home, {"actions": [{"type": "link", "source": "/etc/f", "destination": "~/f"}]}
    )
    found = _field_errors(errs, "actions[0].source")
    assert any(_relative_wording(e) for e in found), errs


def test_plan_rejects_absolute_action_source(env):
    root, home = env
    write(
        root / "git" / "rig.json",
        {
            "version": "1",
            "schema": "module",
            "actions": [{"type": "link", "source": "/etc/hosts", "destination": "~/.hosts"}],
        },
    )
    r = run_rig(["plan", root], home)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "validation_failed"
    details = err["details"]
    assert details["valid"] is False
    entry = [f for f in details["files"] if f["path"] == "git/rig.json"][0]
    assert entry["valid"] is False
    found = _field_errors(entry["errors"], "actions[0].source")
    assert any(_relative_wording(e) for e in found), entry["errors"]
    # details must equal the validate envelope
    v = run_rig(["validate", root], home)
    assert v.out_json() == details
