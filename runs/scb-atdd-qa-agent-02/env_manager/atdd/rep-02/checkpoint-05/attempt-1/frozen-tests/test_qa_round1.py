"""Acceptance tests reproducing QA round 1 findings."""
import json

import pytest

from helpers import errors_text, file_entry, run_rig


def _write_mod(tree, rel, **fields):
    data = {"version": "1", "schema": "module"}
    data.update(fields)
    tree.write(rel, data)


def _validate_errors(tree, rel):
    r = run_rig("validate", tree.root)
    assert r.code == 1, r.stdout
    out = r.out_json()
    assert out["valid"] is False
    e = file_entry(out, rel)
    assert e["valid"] is False
    return errors_text(e), out


# --- 1. absolute action source must mention 'module-relative' ---------------

ABS_SOURCE_ACTIONS = [
    {"type": "copy", "source": "/etc/passwd", "destination": "/tmp/passwd"},
    {"type": "run", "source": "/etc/passwd"},
]


@pytest.mark.parametrize("action", ABS_SOURCE_ACTIONS, ids=["copy", "run"])
def test_validate_absolute_source_says_module_relative(tree, action):
    _write_mod(tree, "core/module.yaml", actions=[action])
    text, _ = _validate_errors(tree, "core/module.yaml")
    lines = [l for l in text.splitlines() if "actions[0].source" in l]
    assert lines, text
    assert any("module-relative" in l for l in lines), text


@pytest.mark.parametrize("action", ABS_SOURCE_ACTIONS, ids=["copy", "run"])
def test_plan_absolute_source_says_module_relative(tree, action):
    _write_mod(tree, "core/module.yaml", actions=[action])
    r = run_rig("plan", tree.root)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "validation_failed"
    details = err["details"]
    assert isinstance(details, dict), details
    v = run_rig("validate", tree.root).out_json()
    assert details == v
    e = file_entry(details, "core/module.yaml")
    assert "actions[0].source" in errors_text(e)
    assert "module-relative" in errors_text(e)


# --- 2. empty action source must say 'non-empty' ------------------------------

def test_validate_empty_source_says_non_empty(tree):
    _write_mod(tree, "git/config.yaml", actions=[{"type": "run", "source": ""}])
    text, _ = _validate_errors(tree, "git/config.yaml")
    lines = [l for l in text.splitlines() if "actions[0].source" in l]
    assert lines, text
    assert any("non-empty" in l for l in lines), text


# --- 3. invalid os.name / package_manager list allowed values -----------------

def test_validate_bad_os_name_lists_allowed_values(tree):
    _write_mod(tree, "git/config.yaml", os={"name": "windows"})
    text, _ = _validate_errors(tree, "git/config.yaml")
    lines = [l for l in text.splitlines() if "os.name" in l]
    assert lines, text
    assert any(
        "windows" in l and "macos" in l and "linux" in l for l in lines
    ), text


def test_validate_bad_package_manager_lists_allowed_values(tree):
    _write_mod(tree, "git/config.yaml", os={"name": "linux", "package_manager": "pacman"})
    text, _ = _validate_errors(tree, "git/config.yaml")
    lines = [l for l in text.splitlines() if "os.package_manager" in l]
    assert lines, text
    assert any(
        "pacman" in l and "brew" in l and "apt" in l and "yum" in l for l in lines
    ), text


# --- 4. non-wildcard trailing-slash destination is normalised ----------------

HOME = "/some/home"


@pytest.mark.parametrize("atype", ["copy", "link"])
def test_plan_non_wildcard_trailing_slash_destination_normalised(tree, atype):
    tree.write("shell/bashrc", "x")
    _write_mod(
        tree,
        "shell/config.yaml",
        actions=[{"type": atype, "source": "bashrc", "destination": "~/cfg/"}],
    )
    r = run_rig("plan", tree.root, home=HOME)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "modules": [
            {
                "name": "shell",
                "actions": [
                    {
                        "type": atype,
                        "source": tree.abs("shell/bashrc"),
                        "destination": "/some/home/cfg",
                        "elevated": False,
                    }
                ],
            }
        ]
    }


def test_plan_wildcard_trailing_slash_still_appends_filename(tree):
    tree.write("shell/bashrc", "x")
    _write_mod(
        tree,
        "shell/config.yaml",
        actions=[{"type": "copy", "source": "*", "destination": "~/cfg/"}],
    )
    r = run_rig("plan", tree.root, home=HOME)
    assert r.code == 0, r.stderr
    acts = r.out_json()["modules"][0]["actions"]
    assert [a["destination"] for a in acts] == ["/some/home/cfg/bashrc"]
