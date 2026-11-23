"""QA round 1: files are processed one at a time in sorted path order and a
parent config is loaded from disk when its child is processed.  A parent that
sorts before its child has therefore already been migrated (rules applied,
own inheritance resolved, written back) when the child inherits from it, so
the child inherits the migrated values and a rule that no longer changes the
child is not reported in its ``rules_applied``."""

import json

from test_checkpoint3 import assert_ok, ev, events, jdump, load_yaml, run, setup


def test_qa1_inheritance_with_rules_json_parent_migrated_first(tmp_path):
    # Example 7 fixture extended with a second child sorting after base.json.
    rules = {"set_env": {"type": "replace_value", "key": "environment",
                         "value": "production"}}
    files = {
        "inheritance/json/app.json": jdump({"extends": "base.json", "name": "myapp"}),
        "inheritance/json/base.json": jdump({"timeout": 30, "environment": "development"}),
        "inheritance/json/legacy_app.json": jdump({"extends": "base.json", "name": "legacy"}),
    }
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [
        ev("inheritance/json/app.json", ["set_env"]),
        ev("inheritance/json/base.json", ["set_env"]),
        # base.json already says production when legacy_app.json inherits it
        ev("inheritance/json/legacy_app.json", []),
    ]
    for name, extra in (("app.json", {"name": "myapp"}),
                        ("legacy_app.json", {"name": "legacy"})):
        data = json.loads((target / "inheritance/json" / name).read_text())
        assert data == {**extra, "timeout": 30, "environment": "production"}
    assert json.loads((target / "inheritance/json/base.json").read_text()) == {
        "timeout": 30, "environment": "production"}


def test_qa1_legacy_rule_after_inheritance(tmp_path):
    # A checkpoint-1 rule on a parent that sorts before its child.
    rules = {"b_force_env": {"type": "replace_value", "key": "env", "value": "prod"}}
    files = {
        "inheritance/json/base.json": jdump({"env": "dev", "debug": True}),
        "inheritance/json/legacy_app.json": jdump({"extends": "base.json", "app": "legacy"}),
    }
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [
        ev("inheritance/json/base.json", ["b_force_env"]),
        ev("inheritance/json/legacy_app.json", []),
    ]
    assert json.loads((target / "inheritance/json/legacy_app.json").read_text()) == {
        "app": "legacy", "env": "prod", "debug": True}


def test_qa1_rule_order_with_inheritance(tmp_path):
    # merge_data on a parent in a parent directory, processed before the child.
    rules = {
        "alpha_merge_env": {"type": "merge_data", "data": {"env": {"region": "eu"}}},
    }
    files = {
        "inheritance/default.json": jdump({"env": {"name": "default"}}),
        "inheritance/json/base.json": jdump({"extends": "../default.json",
                                             "env": {"name": "base"}}),
    }
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [
        ev("inheritance/default.json", ["alpha_merge_env"]),
        # region already inherited from the migrated default.json
        ev("inheritance/json/base.json", []),
    ]
    assert json.loads((target / "inheritance/json/base.json").read_text()) == {
        "env": {"name": "base", "region": "eu"}}


def test_qa1_inheritance_nested_chain_parents_first(tmp_path):
    rules = {"set_timeout": {"type": "replace_value", "key": "timeout", "value": 99}}
    files = {
        "inheritance/yaml/a_root.yaml": "timeout: 30\nregion: us-west-2\n",
        "inheritance/yaml/b_mid.yaml": "extends: a_root.yaml\nretry: 3\n",
        "inheritance/yaml/c_leaf.yaml": "extends: b_mid.yaml\napp: myapp\n",
    }
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"yaml": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [
        ev("inheritance/yaml/a_root.yaml", ["set_timeout"]),
        ev("inheritance/yaml/b_mid.yaml", []),
        ev("inheritance/yaml/c_leaf.yaml", []),
    ]
    leaf = load_yaml((target / "inheritance/yaml/c_leaf.yaml").read_text())
    assert leaf == {"app": "myapp", "retry": 3, "timeout": 99, "region": "us-west-2"}


def test_qa1_inheritance_arrays_with_rules(tmp_path):
    # Example 10 rule; parent sorts before child.
    rules = {"update_enabled_services": {
        "type": "pattern_replace", "key_pattern": "services[?enabled=true].host",
        "value": "prod.example.com"}}
    base = {"services": [{"name": "api", "enabled": True, "host": "localhost"},
                         {"name": "worker", "enabled": False, "host": "localhost"}]}
    files = {
        "inheritance/json/services_a_base.json": jdump(base),
        "inheritance/json/services_b_app.json": jdump(
            {"extends": "services_a_base.json", "app": "myapp"}),
    }
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [
        ev("inheritance/json/services_a_base.json", ["update_enabled_services"]),
        ev("inheritance/json/services_b_app.json", []),
    ]
    app = json.loads((target / "inheritance/json/services_b_app.json").read_text())
    assert app["services"][0]["host"] == "prod.example.com"
    assert app["services"][1]["host"] == "localhost"
