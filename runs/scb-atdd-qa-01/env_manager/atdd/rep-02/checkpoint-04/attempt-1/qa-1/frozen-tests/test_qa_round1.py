"""Acceptance tests reproducing QA round 1 findings.

Error-message tests check that the messages use the wording of the
specification. That means the allowed values for enumerated fields, the
"non-empty string" requirement for `source`, and the "must not start with '/'"
rule for non-wildcard sources.
"""
from conftest import write


def mod(**kw):
    d = {"version": "1", "schema": "module"}
    d.update(kw)
    return d


def _errors_for(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            assert f["valid"] is False, f
            return f["errors"]
    raise AssertionError(f"{path} not in {payload['files']}")


def _validate_errors(rig, cfgdir, cfg):
    write(cfgdir, "m/config.json", cfg)
    r = rig("validate", cfgdir)
    assert r.code == 1, r.stdout
    p = r.out_json()
    assert p["valid"] is False
    return _errors_for(p, "m/config.json")


def _field_errors(errors, field):
    return [e for e in errors if e.startswith(field + ":") or e.startswith(field + " ")]


# ------------------------------------------------------------ os-name-invalid


def test_validate_os_name_invalid_lists_allowed_values(rig, cfgdir):
    errors = _validate_errors(rig, cfgdir, mod(os={"name": "windows"}))
    relevant = _field_errors(errors, "os.name")
    assert relevant, errors
    assert any("'macos'" in e and "'linux'" in e for e in relevant), errors


# ---------------------------------------------------- package-manager-invalid


def test_validate_package_manager_invalid_lists_allowed_values(rig, cfgdir):
    errors = _validate_errors(
        rig,
        cfgdir,
        mod(os={"name": "linux", "package_manager": "pacman", "packages": ["git"]}),
    )
    relevant = _field_errors(errors, "os.package_manager")
    assert relevant, errors
    assert any(
        "'brew'" in e and "'apt'" in e and "'yum'" in e for e in relevant
    ), errors


# -------------------------------------------------------- action-source-empty


def test_validate_action_source_empty_requires_non_empty_string(rig, cfgdir):
    errors = _validate_errors(
        rig, cfgdir, mod(actions=[{"type": "run", "source": ""}])
    )
    relevant = _field_errors(errors, "actions[0].source")
    assert relevant, errors
    assert any("non-empty string" in e for e in relevant), errors


# ----------------------------------------------------- action-source-relative


def test_validate_action_source_absolute_must_not_start_with_slash(rig, cfgdir):
    errors = _validate_errors(
        rig,
        cfgdir,
        mod(actions=[{"type": "link", "source": "/etc/hosts", "destination": "~/h"}]),
    )
    relevant = _field_errors(errors, "actions[0].source")
    assert relevant, errors
    assert any("must not start with '/'" in e for e in relevant), errors


def test_plan_rejects_absolute_action_source(rig, cfgdir):
    write(cfgdir, "git/gitconfig", "x")
    write(
        cfgdir,
        "git/config.json",
        mod(actions=[{"type": "link", "source": "/etc/hosts", "destination": "~/h"}]),
    )
    v = rig("validate", cfgdir)
    r = rig("plan", cfgdir)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "validation_failed"
    assert err["details"] == v.out_json()
    errors = _errors_for(err["details"], "git/config.json")
    relevant = _field_errors(errors, "actions[0].source")
    assert relevant, errors
    assert any("must not start with '/'" in e for e in relevant), errors


# ------------------------------------- non-wildcard destination trailing slash


def test_plan_non_wildcard_trailing_slash_destination(rig, cfgdir, home):
    write(cfgdir, "m/f.txt", "x")
    write(
        cfgdir,
        "m/config.json",
        mod(actions=[{"type": "copy", "source": "f.txt", "destination": "~/cfg/"}]),
    )
    r = rig("plan", cfgdir)
    assert r.code == 0, r.stderr
    actions = r.out_json()["modules"][0]["actions"]
    # A non-wildcard destination is used as given (no filename appended); it is
    # emitted as a normalized absolute path with no trailing slash.
    assert actions == [
        {
            "type": "copy",
            "source": str(cfgdir / "m" / "f.txt"),
            "destination": str(home / "cfg"),
            "elevated": False,
        }
    ]
