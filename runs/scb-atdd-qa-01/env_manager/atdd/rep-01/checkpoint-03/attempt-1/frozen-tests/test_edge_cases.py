"""Additional acceptance tests for edge cases of the spec."""


def mod(**extra):
    cfg = {"version": "1", "schema": "module"}
    cfg.update(extra)
    return cfg


def test_run_destination_still_validated_when_present(rig, tree):
    tree.write("m/rig.json", mod(actions=[
        {"type": "run", "source": "s.sh", "destination": "relative"}]))
    r = rig("validate", tree.path)
    assert r.code == 1
    errs = r.out_json()["files"][0]["errors"]
    assert any("actions[0].destination" in e for e in errs), errs


def test_wildcard_source_absolute_not_required_to_exist(rig, tree):
    tree.write("m/rig.json", mod(actions=[
        {"type": "copy", "source": "*", "destination": "/opt/"}]))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": [{"name": "m", "actions": []}]}


def test_tilde_alone_destination(rig, tree, home):
    tree.write("m/f", "x")
    tree.write("m/rig.json", mod(actions=[
        {"type": "link", "source": "f", "destination": "~"}]))
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json()["modules"][0]["actions"][0]["destination"] == str(home)


def test_only_root_configs_gives_empty_plan(rig, tree):
    tree.write("rig.json", mod())
    r = rig("plan", tree.path)
    assert r.code == 0, r.stderr
    assert r.out_json() == {"modules": []}


def test_module_flag_repeated(rig, tree):
    for n in ("a", "b", "c"):
        tree.write(f"{n}/rig.json", mod())
    r = rig("plan", tree.path, "--module", "a", "--module", "c")
    assert r.code == 0, r.stderr
    assert [m["name"] for m in r.out_json()["modules"]] == ["a", "c"]
