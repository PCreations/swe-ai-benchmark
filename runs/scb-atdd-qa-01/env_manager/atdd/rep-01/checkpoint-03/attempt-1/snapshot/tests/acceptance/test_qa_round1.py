"""QA round 1: error messages for invalid field values must follow the
specification's wording ("must be ...") rather than ad-hoc phrasings.

Spec field requirements:
- `os.name` required and must be "macos" or "linux".
- `os.package_manager` must be "brew", "apt", or "yum".
- each action requires a non-empty string `source`.
"""


def mod(**extra):
    cfg = {"version": "1", "schema": "module"}
    cfg.update(extra)
    return cfg


def file_errors(payload, path):
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    e = matches[0]
    assert e["valid"] is False, payload
    assert isinstance(e.get("errors"), list) and e["errors"], payload
    return e["errors"]


def has_error(errors, *needles):
    return any(all(n in msg for n in needles) for msg in errors)


def test_action_source_empty_message(rig, tree):
    tree.write("a/rig.json", mod(actions=[{"type": "link", "source": "",
                                           "destination": "~/x"}]))
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = file_errors(r.out_json(), "a/rig.json")
    assert has_error(errs, "actions[0].source", "must be a non-empty string"), errs


def test_os_name_invalid_message(rig, tree):
    tree.write("a/rig.json", mod(os={"name": "windows"}))
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = file_errors(r.out_json(), "a/rig.json")
    assert has_error(errs, "os.name", "must be", "macos", "linux"), errs


def test_package_manager_invalid_message(rig, tree):
    tree.write("a/rig.json", mod(os={"name": "linux", "package_manager": "pacman",
                                     "packages": ["git"]}))
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = file_errors(r.out_json(), "a/rig.json")
    assert has_error(errs, "os.package_manager", "must be", "brew", "apt", "yum"), errs
