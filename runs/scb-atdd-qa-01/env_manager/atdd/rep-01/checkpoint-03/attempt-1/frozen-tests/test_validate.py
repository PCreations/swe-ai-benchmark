"""Acceptance tests for `python rig.py validate <dir>`."""


def mod(**extra):
    cfg = {"version": "1", "schema": "module"}
    cfg.update(extra)
    return cfg


def entry(payload, path):
    matches = [f for f in payload["files"] if f["path"] == path]
    assert len(matches) == 1, payload
    return matches[0]


def errors_of(payload, path):
    e = entry(payload, path)
    assert e["valid"] is False, payload
    assert isinstance(e["errors"], list) and e["errors"], payload
    return e["errors"]


def has_error(errors, *needles):
    return any(all(n in msg for n in needles) for msg in errors)


def test_valid_tree_envelope(rig, tree):
    tree.write("git/config.yaml", 'version: "1"\nschema: "module"\n')
    r = rig("validate", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json() == {
        "valid": True,
        "files": [{"path": "git/config.yaml", "valid": True}],
    }


def test_files_sorted_and_relative_with_slashes(rig, tree):
    tree.write("zsh/rig.yml", 'version: "1"\nschema: module\n')
    tree.write("a/b/c/rig.json", mod())
    tree.write("git/config.yaml", 'version: "1"\nschema: "module"\n')
    tree.write("root.json", mod())
    r = rig("validate", tree.path)
    assert r.code == 0, r.stderr
    payload = r.out_json()
    paths = [f["path"] for f in payload["files"]]
    assert paths == sorted(paths)
    assert paths == ["a/b/c/rig.json", "git/config.yaml", "root.json", "zsh/rig.yml"]
    assert payload["valid"] is True
    assert "errors" not in payload
    for f in payload["files"]:
        assert f == {"path": f["path"], "valid": True}


def test_non_versioned_and_other_files_ignored(rig, tree):
    tree.write("git/config.yaml", 'version: "1"\nschema: "module"\n')
    tree.write("git/other.yaml", "name: foo\n")
    tree.write("git/data.json", {"foo": 1})
    tree.write("git/notes.txt", "version: 1\n")
    tree.write("git/gitconfig", "[user]\n")
    r = rig("validate", tree.path)
    assert r.code == 0
    assert [f["path"] for f in r.out_json()["files"]] == ["git/config.yaml"]


def test_git_directory_skipped(rig, tree):
    tree.write(".git/rig.json", {"version": 5})
    tree.write("sub/.git/rig.json", {"version": 5})
    tree.write("git/rig.json", mod())
    r = rig("validate", tree.path)
    assert r.code == 0, r.stdout
    assert [f["path"] for f in r.out_json()["files"]] == ["git/rig.json"]


def test_parse_error_reported(rig, tree):
    tree.write("git/rig.json", mod())
    tree.write("bad/rig.yaml", "version: [unclosed\n  - : :\n")
    tree.write("bad2/rig.json", "{not json")
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    assert payload["valid"] is False
    for p in ("bad/rig.yaml", "bad2/rig.json"):
        errs = errors_of(payload, p)
        assert any(e.startswith("parse error:") for e in errs), errs
    assert entry(payload, "git/rig.json") == {"path": "git/rig.json", "valid": True}


def test_mixed_validity_exit_one(rig, tree):
    tree.write("a/rig.json", mod())
    tree.write("b/rig.json", {"version": "1", "schema": "nope"})
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    assert payload["valid"] is False
    assert entry(payload, "a/rig.json") == {"path": "a/rig.json", "valid": True}
    errors_of(payload, "b/rig.json")


def test_version_must_be_string(rig, tree):
    tree.write("a/rig.json", {"version": 1, "schema": "module"})
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = errors_of(r.out_json(), "a/rig.json")
    assert has_error(errs, "version: must be a string"), errs


def test_unsupported_version(rig, tree):
    tree.write("a/rig.json", {"version": "2", "schema": "module"})
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = errors_of(r.out_json(), "a/rig.json")
    assert has_error(errs, "unsupported version '2'"), errs


def test_version_error_then_missing_schema(rig, tree):
    tree.write("a/rig.json", {"version": "2"})
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = errors_of(r.out_json(), "a/rig.json")
    assert len(errs) >= 2, errs
    assert "unsupported version '2'" in errs[0]
    assert "schema" in errs[1]


def test_schema_missing_wrong_type_unknown(rig, tree):
    tree.write("a/rig.json", {"version": "1"})
    tree.write("b/rig.json", {"version": "1", "schema": 3})
    tree.write("c/rig.json", {"version": "1", "schema": "other"})
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    for p in ("a/rig.json", "b/rig.json", "c/rig.json"):
        assert has_error(errors_of(payload, p), "schema"), payload


def test_os_must_be_object(rig, tree):
    tree.write("a/rig.json", mod(os="macos"))
    r = rig("validate", tree.path)
    assert r.code == 1
    assert has_error(errors_of(r.out_json(), "a/rig.json"), "os")


def test_os_name_required_and_valid(rig, tree):
    tree.write("a/rig.json", mod(os={}))
    tree.write("b/rig.json", mod(os={"name": "windows"}))
    tree.write("c/rig.json", mod(os={"name": 7}))
    tree.write("ok1/rig.json", mod(os={"name": "linux"}))
    tree.write("ok2/rig.json", mod(os={"name": "macos"}))
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    for p in ("a/rig.json", "b/rig.json", "c/rig.json"):
        assert has_error(errors_of(payload, p), "os.name"), payload
    assert entry(payload, "ok1/rig.json")["valid"] is True
    assert entry(payload, "ok2/rig.json")["valid"] is True


def test_package_manager_required_with_packages(rig, tree):
    tree.write("a/rig.json", mod(os={"name": "linux", "packages": ["git"]}))
    tree.write("b/rig.json", mod(os={"name": "linux", "applications": ["vlc"]}))
    tree.write("c/rig.json", mod(os={"name": "linux", "package_manager": "pacman",
                                     "packages": ["git"]}))
    tree.write("d/rig.json", mod(os={"name": "linux", "package_manager": 1}))
    tree.write("ok/rig.json", mod(os={"name": "linux"}))
    tree.write("ok2/rig.json", mod(os={"name": "linux", "package_manager": "yum",
                                       "packages": ["git"], "applications": ["x"]}))
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    for p in ("a/rig.json", "b/rig.json", "c/rig.json", "d/rig.json"):
        assert has_error(errors_of(payload, p), "package_manager"), payload
    assert entry(payload, "ok/rig.json")["valid"] is True
    assert entry(payload, "ok2/rig.json")["valid"] is True


def test_packages_and_applications_lists(rig, tree):
    base = {"name": "macos", "package_manager": "brew"}
    tree.write("a/rig.json", mod(os={**base, "packages": "git"}))
    tree.write("b/rig.json", mod(os={**base, "packages": ["git", ""]}))
    tree.write("c/rig.json", mod(os={**base, "packages": [3]}))
    tree.write("d/rig.json", mod(os={**base, "applications": "x"}))
    tree.write("e/rig.json", mod(os={**base, "applications": [""]}))
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    for p in ("a/rig.json", "b/rig.json", "c/rig.json"):
        assert has_error(errors_of(payload, p), "packages"), payload
    for p in ("d/rig.json", "e/rig.json"):
        assert has_error(errors_of(payload, p), "applications"), payload


def test_actions_type_and_items(rig, tree):
    tree.write("a/rig.json", mod(actions={"type": "run"}))
    tree.write("b/rig.json", mod(actions=["run"]))
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    assert has_error(errors_of(payload, "a/rig.json"), "actions")
    assert has_error(errors_of(payload, "b/rig.json"), "actions")


def test_action_type_checks(rig, tree):
    tree.write("a/rig.json", mod(actions=[{"source": "x", "destination": "~/x"}]))
    tree.write("b/rig.json", mod(actions=[{"type": "move", "source": "x",
                                           "destination": "~/x"}]))
    tree.write("c/rig.json", mod(actions=[{"type": 1, "source": "x",
                                           "destination": "~/x"}]))
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    for p in ("a/rig.json", "b/rig.json", "c/rig.json"):
        assert has_error(errors_of(payload, p), "actions[0].type"), payload


def test_action_source_checks(rig, tree):
    tree.write("a/rig.json", mod(actions=[{"type": "link", "destination": "~/x"}]))
    tree.write("b/rig.json", mod(actions=[{"type": "link", "source": "",
                                           "destination": "~/x"}]))
    tree.write("c/rig.json", mod(actions=[{"type": "link", "source": 5,
                                           "destination": "~/x"}]))
    tree.write("d/rig.json", mod(actions=[{"type": "link", "source": "/etc/hosts",
                                           "destination": "~/x"}]))
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    for p in ("a/rig.json", "b/rig.json", "c/rig.json", "d/rig.json"):
        assert has_error(errors_of(payload, p), "actions[0].source"), payload


def test_action_destination_checks(rig, tree):
    tree.write("a/rig.json", mod(actions=[{"type": "link", "source": "x"}]))
    tree.write("b/rig.json", mod(actions=[{"type": "copy", "source": "x"}]))
    tree.write("c/rig.json", mod(actions=[{"type": "copy", "source": "x",
                                           "destination": "relative/x"}]))
    tree.write("d/rig.json", mod(actions=[{"type": "copy", "source": "x",
                                           "destination": 4}]))
    tree.write("e/rig.json", mod(actions=[{"type": "link", "source": "*",
                                           "destination": "~/conf"}]))
    tree.write("ok/rig.json", mod(actions=[
        {"type": "run", "source": "x"},
        {"type": "link", "source": "*", "destination": "~/conf/"},
        {"type": "copy", "source": "x", "destination": "/opt/x"},
    ]))
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    for p in ("a/rig.json", "b/rig.json", "c/rig.json", "d/rig.json", "e/rig.json"):
        assert has_error(errors_of(payload, p), "actions[0].destination"), payload
    assert entry(payload, "ok/rig.json")["valid"] is True


def test_action_index_in_error(rig, tree):
    tree.write("a/rig.json", mod(actions=[
        {"type": "run", "source": "x"},
        {"type": "link", "source": "y", "destination": "nope"},
    ]))
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = errors_of(r.out_json(), "a/rig.json")
    assert has_error(errs, "actions[1].destination"), errs
    assert not has_error(errs, "actions[0]"), errs


def test_hidden_elevated_must_be_bool(rig, tree):
    tree.write("a/rig.json", mod(actions=[{"type": "run", "source": "x",
                                           "hidden": "yes"}]))
    tree.write("b/rig.json", mod(actions=[{"type": "run", "source": "x",
                                           "elevated": 1}]))
    tree.write("ok/rig.json", mod(actions=[{"type": "run", "source": "x",
                                            "hidden": True, "elevated": False}]))
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    assert has_error(errors_of(payload, "a/rig.json"), "actions[0].hidden")
    assert has_error(errors_of(payload, "b/rig.json"), "actions[0].elevated")
    assert entry(payload, "ok/rig.json")["valid"] is True


def test_validation_order_within_file(rig, tree):
    tree.write("a/rig.json", {
        "version": "1", "schema": "module",
        "os": {"name": "bsd", "package_manager": "brew", "packages": [1]},
        "actions": [{"type": "zap", "source": "", "destination": "rel",
                     "elevated": "x"}],
    })
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = errors_of(r.out_json(), "a/rig.json")
    keys = ["os.name", "os.packages", "actions[0].type", "actions[0].source",
            "actions[0].destination", "actions[0].elevated"]
    idx = []
    for k in keys:
        pos = [i for i, e in enumerate(errs) if k in e]
        assert pos, (k, errs)
        idx.append(pos[0])
    assert idx == sorted(idx), errs


def test_duplicate_module_schema(rig, tree):
    tree.write("git/a.json", mod())
    tree.write("git/b.yaml", 'version: "1"\nschema: module\n')
    tree.write("zsh/rig.json", mod())
    r = rig("validate", tree.path)
    assert r.code == 1
    payload = r.out_json()
    assert payload["valid"] is False
    all_errs = []
    for p in ("git/a.json", "git/b.yaml"):
        e = entry(payload, p)
        all_errs += e.get("errors", [])
    assert "duplicate 'module' schema in 'git'" in all_errs, payload
    assert entry(payload, "zsh/rig.json") == {"path": "zsh/rig.json", "valid": True}


def test_yaml_and_json_extensions_supported(rig, tree):
    tree.write("a/rig.yaml", 'version: "1"\nschema: module\nactions:\n  - type: run\n    source: x\n')
    tree.write("b/rig.yml", 'version: "1"\nschema: module\n')
    tree.write("c/rig.json", mod())
    r = rig("validate", tree.path)
    assert r.code == 0, r.stdout
    assert [f["path"] for f in r.out_json()["files"]] == ["a/rig.yaml", "b/rig.yml", "c/rig.json"]


def test_yaml_unquoted_version_number_is_not_string(rig, tree):
    tree.write("a/rig.yaml", "version: 1\nschema: module\n")
    r = rig("validate", tree.path)
    assert r.code == 1
    assert has_error(errors_of(r.out_json(), "a/rig.yaml"), "version: must be a string")


def test_validate_empty_dir(rig, tree):
    r = rig("validate", tree.path)
    assert r.code == 0
    assert r.out_json() == {"valid": True, "files": []}
