"""QA round 2 (checkpoint 4): multiphase_inheritance_move and the checkpoint 3
regression rule_order_with_inheritance.

Hypothesis behind both reports: QA keeps the tool's own input files (rules
file / inheritance config, e.g. ``inheritance/default.json``) inside the
target directory.  They are inputs of the tool, not configs to migrate, so a
``merge_data`` rule must not rewrite them, emit events for them or move them.
"""

import json

from test_checkpoint4 import (YAML_INH, assert_ok, events, moved, ref_update,
                              run, write, yaml_file)


def _ev(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def test_qa2_example9_with_control_files_inside_target(tmp_path):
    target = tmp_path / "configs"
    rules = {
        "add_environment": {"type": "merge_data", "data": {"environment": "production"}},
        "move_to_deploy": {"type": "content_rename", "scope": "file",
                           "file_pattern": "*.json",
                           "variables": {"env": "environment"},
                           "new_path": "deploy/${env}.json"},
        "move_yaml": {"type": "content_rename", "scope": "file",
                      "file_pattern": "*.yaml",
                      "variables": {"env": "environment"},
                      "new_path": "deploy/${env}.yaml"},
    }
    rules_text = json.dumps(rules)
    inh_text = json.dumps(YAML_INH)
    write(target / "rules.json", rules_text)
    write(target / "inheritance.json", inh_text)
    write(target / "base.yaml", "timeout: 30\n")
    write(target / "app.yaml", "extends: base.yaml\napp: myapp\n")
    proc = run(target / "rules.json", target, target / "inheritance.json")
    assert_ok(proc)
    assert events(proc.stdout) == [
        _ev("app.yaml", ["add_environment"]),
        moved("app.yaml", "deploy/production.yaml"),
        ref_update("deploy/production.yaml"),
    ]
    assert yaml_file(target / "deploy/production.yaml") == {
        "extends": "../base.yaml", "app": "myapp", "timeout": 30,
        "environment": "production"}
    assert (target / "rules.json").read_text(encoding="utf-8") == rules_text
    assert (target / "inheritance.json").read_text(encoding="utf-8") == inh_text


def test_qa2_rule_order_with_inheritance_config_inside_target(tmp_path):
    target = tmp_path / "configs"
    rules = {
        "beta_set_region": {"type": "replace_value", "key": "env.region", "value": "us"},
        "alpha_merge_env": {"type": "merge_data", "data": {"env": {"region": "eu"}}},
    }
    rules_path = tmp_path / "rules.json"
    write(rules_path, json.dumps(rules))
    inh_text = json.dumps({"json": {"pattern": "extends"}}, indent=2) + "\n"
    write(target / "inheritance/default.json", inh_text)
    write(target / "inheritance/json/base.json", json.dumps({"env": {"name": "base"}}))
    write(target / "inheritance/json/order_app.json",
          json.dumps({"extends": "base.json", "app": "x"}))
    proc = run(rules_path, target, target / "inheritance/default.json")
    assert_ok(proc)
    assert events(proc.stdout) == [
        _ev("inheritance/json/order_app.json", ["alpha_merge_env", "beta_set_region"]),
    ]
    assert json.loads((target / "inheritance/json/order_app.json").read_text()) == {
        "app": "x", "env": {"name": "base", "region": "us"}}
    assert (target / "inheritance/default.json").read_text(encoding="utf-8") == inh_text
