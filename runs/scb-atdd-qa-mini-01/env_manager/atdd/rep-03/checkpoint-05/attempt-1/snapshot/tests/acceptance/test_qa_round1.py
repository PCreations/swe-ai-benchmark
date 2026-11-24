"""Acceptance tests reproducing QA round 1 failures."""

GOOD = 'version: "1"\nschema: "module"\n'


def _file_errors(payload, path):
    for f in payload["files"]:
        if f["path"] == path:
            return f.get("errors") or []
    raise AssertionError(f"{path} not in {payload}")


def _any_contains(errors, *subs):
    assert isinstance(errors, list) and errors, errors
    return any(all(s in e for s in subs) for e in errors)


# --- non-wildcard destination with trailing slash is emitted as a normalized path


def test_plan_non_wildcard_trailing_slash_destination(rig, tree, home):
    tree("git/gitconfig", "x")
    tree(
        "git/config.yaml",
        GOOD
        + "actions:\n"
        + "  - type: link\n    source: gitconfig\n    destination: ~/cfg/\n",
    )
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    actions = r.out_json()["modules"][0]["actions"]
    assert len(actions) == 1
    dest = actions[0]["destination"]
    assert dest == str(home) + "/cfg", dest
    assert not dest.endswith("/")


def test_plan_non_wildcard_trailing_slash_absolute_destination(rig, tree, home):
    tree("git/logo.png", "x")
    target = str(home) + "/abs/cfg/"
    tree(
        "git/config.yaml",
        GOOD
        + "actions:\n"
        + f"  - type: copy\n    source: logo.png\n    destination: {target}\n",
    )
    r = rig("plan", tree.base)
    assert r.code == 0, r.stderr
    dest = r.out_json()["modules"][0]["actions"][0]["destination"]
    assert dest == str(home) + "/abs/cfg", dest


# --- absolute action source error message must say module-relative / not '/'


ABS_SOURCE = (
    GOOD
    + "actions:\n"
    + "  - type: link\n    source: /etc/hosts\n    destination: ~/hosts\n"
)


def _assert_abs_source_error(errors):
    assert _any_contains(errors, "actions[0].source", "module-relative", "/"), errors


def test_validate_rejects_absolute_action_source_message(rig, tree):
    tree("git/config.yaml", ABS_SOURCE)
    r = rig("validate", tree.base)
    assert r.code == 1
    out = r.out_json()
    assert out["valid"] is False
    _assert_abs_source_error(_file_errors(out, "git/config.yaml"))


def test_plan_rejects_absolute_action_source_message(rig, tree):
    tree("git/config.yaml", ABS_SOURCE)
    r = rig("plan", tree.base)
    assert r.code == 1
    assert r.stdout.strip() == ""
    err = r.err_json()
    assert err["error"] == "validation_failed"
    _assert_abs_source_error(_file_errors(err["details"], "git/config.yaml"))


# --- os.name invalid value message must name the allowed values


def test_validate_rejects_invalid_os_name_message(rig, tree):
    tree("win/config.yaml", GOOD + "os:\n  name: windows\n")
    r = rig("validate", tree.base)
    assert r.code == 1
    errors = _file_errors(r.out_json(), "win/config.yaml")
    assert _any_contains(errors, "os.name", "must be", "macos", "linux"), errors


# --- os.package_manager invalid value message must name the allowed values


def test_validate_rejects_invalid_package_manager_message(rig, tree):
    tree(
        "arch/config.yaml",
        GOOD + "os:\n  name: linux\n  package_manager: pacman\n  packages: [git]\n",
    )
    r = rig("validate", tree.base)
    assert r.code == 1
    errors = _file_errors(r.out_json(), "arch/config.yaml")
    assert _any_contains(
        errors, "os.package_manager", "must be", "brew", "apt", "yum"
    ), errors
