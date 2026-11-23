"""QA rounds 1-2: parent configs located inside the target directory.

The specification's inheritance examples (6, 7, 8, 10) place ``base.yaml`` /
``base.json`` / ``root.yaml`` next to ``app.*`` and list only the child in the
expected output, even when a rule (Example 7 ``set_env``, Example 10
``update_enabled_services``) would match the parent's own content.  A config
that is used as a parent by another config in the target directory is
therefore only an inheritance source: it is not migrated on its own, is left
untouched on disk and emits no event.  Children inherit the parent's original
content and rules are applied to the merged result.

Round 2 correction: the round-1 version of this file asserted that parents
were migrated (and emitted) first and that children inherited the migrated
parent.  QA's round-2 report rejects exactly that output (e.g. for
``legacy_rule_after_inheritance`` the reported actual output starts with a
``base.json`` event with ``b_force_env``), so those expectations were replaced.
"""

import json

from test_checkpoint3 import assert_ok, ev, events, jdump, load_yaml, run, setup


def test_qa2_inheritance_with_rules_json_parent_in_target(tmp_path):
    # Example 7 with base.json in the same directory as app.json.
    rules = {"set_env": {"type": "replace_value", "key": "environment",
                         "value": "production"}}
    base_text = jdump({"timeout": 30, "environment": "development"})
    files = {
        "inheritance/json/app.json": jdump({"extends": "base.json", "name": "myapp"}),
        "inheritance/json/base.json": base_text,
    }
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("inheritance/json/app.json", ["set_env"])]
    assert json.loads((target / "inheritance/json/app.json").read_text()) == {
        "name": "myapp", "timeout": 30, "environment": "production"}
    assert (target / "inheritance/json/base.json").read_text() == base_text


def test_qa2_legacy_rule_after_inheritance(tmp_path):
    # A checkpoint-1 rule applies to the child after the original parent
    # content was merged in; the parent itself is not migrated.
    rules = {"b_force_env": {"type": "replace_value", "key": "env", "value": "prod"}}
    base_text = jdump({"env": "dev", "debug": True})
    files = {
        "inheritance/json/base.json": base_text,
        "inheritance/json/legacy_app.json": jdump({"extends": "base.json", "app": "legacy"}),
    }
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [
        ev("inheritance/json/legacy_app.json", ["b_force_env"]),
    ]
    assert json.loads((target / "inheritance/json/legacy_app.json").read_text()) == {
        "app": "legacy", "env": "prod", "debug": True}
    assert (target / "inheritance/json/base.json").read_text() == base_text


def test_qa2_rule_order_with_inheritance(tmp_path):
    # Chain default.json <- base.json <- app.json; only the leaf is migrated.
    rules = {
        "alpha_merge_env": {"type": "merge_data", "data": {"env": {"region": "eu"}}},
    }
    default_text = jdump({"env": {"name": "default"}})
    base_text = jdump({"extends": "../default.json", "env": {"name": "base"}})
    files = {
        "inheritance/default.json": default_text,
        "inheritance/json/base.json": base_text,
        "inheritance/json/app.json": jdump({"extends": "base.json", "app": "x"}),
    }
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [
        ev("inheritance/json/app.json", ["alpha_merge_env"]),
    ]
    assert json.loads((target / "inheritance/json/app.json").read_text()) == {
        "app": "x", "env": {"name": "base", "region": "eu"}}
    assert (target / "inheritance/default.json").read_text() == default_text
    assert (target / "inheritance/json/base.json").read_text() == base_text


def test_qa2_inheritance_nested_chain(tmp_path):
    # Example 8 with all three files inside the target directory.
    root_text = "timeout: 30\nregion: us-west-2\n"
    base_text = "extends: root_chain.yaml\nretry: 3\n"
    files = {
        "inheritance/yaml/app_chain.yaml": "extends: base_chain.yaml\napp: myapp\ntimeout: 60\n",
        "inheritance/yaml/base_chain.yaml": base_text,
        "inheritance/yaml/root_chain.yaml": root_text,
    }
    rules_path, target, inh = setup(tmp_path, {}, files,
                                    inheritance={"yaml": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [ev("inheritance/yaml/app_chain.yaml", [])]
    leaf = load_yaml((target / "inheritance/yaml/app_chain.yaml").read_text())
    assert leaf == {"app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}
    assert (target / "inheritance/yaml/base_chain.yaml").read_text() == base_text
    assert (target / "inheritance/yaml/root_chain.yaml").read_text() == root_text


def test_qa2_inheritance_arrays_with_rules(tmp_path):
    # Example 10 with the parent next to the child.
    rules = {"update_enabled_services": {
        "type": "pattern_replace", "key_pattern": "services[?enabled=true].host",
        "value": "prod.example.com"}}
    base_text = jdump({"services": [
        {"name": "api", "enabled": True, "host": "localhost"},
        {"name": "worker", "enabled": False, "host": "localhost"}]})
    files = {
        "inheritance/json/services_app.json": jdump(
            {"extends": "services_base.json", "app": "myapp"}),
        "inheritance/json/services_base.json": base_text,
    }
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [
        ev("inheritance/json/services_app.json", ["update_enabled_services"]),
    ]
    app = json.loads((target / "inheritance/json/services_app.json").read_text())
    assert app == {"app": "myapp", "services": [
        {"name": "api", "enabled": True, "host": "prod.example.com"},
        {"name": "worker", "enabled": False, "host": "localhost"}]}
    assert (target / "inheritance/json/services_base.json").read_text() == base_text


def test_qa2_unreferenced_files_still_migrated(tmp_path):
    # Files that nobody inherits from are migrated normally alongside.
    rules = {"set_env": {"type": "replace_value", "key": "environment",
                         "value": "production"}}
    files = {
        "inheritance/json/app.json": jdump({"extends": "base.json", "name": "myapp"}),
        "inheritance/json/base.json": jdump({"environment": "development"}),
        "inheritance/json/other.json": jdump({"environment": "staging"}),
    }
    rules_path, target, inh = setup(tmp_path, rules, files,
                                    inheritance={"json": {"pattern": "extends"}})
    proc = run(rules_path, target, inh)
    assert_ok(proc)
    assert events(proc.stdout) == [
        ev("inheritance/json/app.json", ["set_env"]),
        ev("inheritance/json/other.json", ["set_env"]),
    ]
    assert json.loads((target / "inheritance/json/other.json").read_text()) == {
        "environment": "production"}
