"""Acceptance tests reproducing QA round 1 failures."""

import pytest

from conftest import write

MOD = 'version: "1"\nschema: "module"\n'


def _errors(payload, path):
    entry = next(f for f in payload["files"] if f["path"] == path)
    assert entry["valid"] is False
    return entry["errors"]


def test_plan_non_wildcard_trailing_slash_destination(rig, tree, home):
    # A non-wildcard destination is used as the target path itself; it is
    # resolved to a normalized absolute path (no trailing slash kept).
    write(
        tree,
        "m/config.yaml",
        MOD + "actions:\n  - type: copy\n    source: a\n    destination: ~/cfg/\n",
    )
    write(tree, "m/a", "x")
    r = rig("plan", tree)
    assert r.code == 0, r.stderr
    assert r.out_json()["modules"][0]["actions"] == [
        {
            "type": "copy",
            "source": str(tree / "m" / "a"),
            "destination": f"{home}/cfg",
            "elevated": False,
        }
    ]


ABS_SOURCE = MOD + "actions:\n  - type: link\n    source: /etc/hosts\n    destination: ~/a\n"


def _assert_absolute_source_error(errs):
    assert any(
        e.startswith("actions[0].source:")
        and "must be module-relative" in e
        and "not start with '/'" in e
        for e in errs
    ), errs


def test_plan_rejects_absolute_action_source(rig, tree):
    write(tree, "git/config.yaml", ABS_SOURCE)
    r = rig("plan", tree)
    assert r.code == 1
    err = r.err_json()
    assert err["error"] == "validation_failed"
    _assert_absolute_source_error(_errors(err["details"], "git/config.yaml"))


@pytest.mark.parametrize(
    "body,expected",
    [
        pytest.param(
            MOD + "actions:\n  - type: link\n    source: ''\n    destination: ~/a\n",
            "actions[0].source: must be a non-empty string",
            id="action-source-empty",
        ),
        pytest.param(
            MOD + "os:\n  name: windows\n",
            "os.name: must be 'macos' or 'linux'",
            id="os-name-invalid",
        ),
        pytest.param(
            MOD + "os:\n  name: linux\n  package_manager: pacman\n  packages: [git]\n",
            "os.package_manager: must be 'brew', 'apt', or 'yum'",
            id="package-manager-invalid",
        ),
    ],
)
def test_validate_rejects_invalid_fields(rig, tree, body, expected):
    write(tree, "git/config.yaml", body)
    r = rig("validate", tree)
    assert r.code == 1, r.stdout
    errs = _errors(r.out_json(), "git/config.yaml")
    assert any(expected in e for e in errs), errs


def test_validate_rejects_relative_violation_absolute_source(rig, tree):
    write(tree, "git/config.yaml", ABS_SOURCE)
    r = rig("validate", tree)
    assert r.code == 1, r.stdout
    _assert_absolute_source_error(_errors(r.out_json(), "git/config.yaml"))
