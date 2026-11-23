"""QA round 2 (checkpoint 3): rule_order_with_inheritance.

QA expects ``inheritance/default.json`` -- a parent config inside the target
directory that sorts before its child -- to be migrated and emitted itself
(``rules_applied: ['alpha_merge_env']``), followed by the child
``inheritance/json/order_app.json``.  Files are processed in sorted
relative-path order; a parent is only skipped when an earlier child has
already consumed it (Examples 7/8/10, where the child sorts first).
"""
import json

from conftest import run_migrate, write_rules, write_tree


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_parent_sorted_before_child_is_migrated_and_emitted(workspace):
    tmp, configs = workspace
    inh = tmp / "inheritance.json"
    inh.write_text(json.dumps({"json": {"pattern": "extends"}}), encoding="utf-8")
    rules = write_rules(tmp / "rules.json", {
        "beta_set_name": {"type": "replace_value", "key": "name", "value": "beta-app"},
        "alpha_merge_env": {"type": "merge_data", "glob": "**/*.json",
                            "data": {"settings": {"env": "alpha"}}},
    })
    write_tree(configs, {
        "inheritance/default.json": json.dumps({"settings": {"region": "eu"}}, indent=2),
        "inheritance/json/order_app.json": json.dumps(
            {"extends": "../default.json", "name": "app", "settings": {"env": "dev"}}, indent=2),
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "inheritance/default.json",
         "rules_applied": ["alpha_merge_env"]},
        {"event": "file_updated", "file": "inheritance/json/order_app.json",
         "rules_applied": ["alpha_merge_env", "beta_set_name"]},
    ]
    assert read_json(configs / "inheritance/default.json") == {
        "settings": {"region": "eu", "env": "alpha"}}
    assert read_json(configs / "inheritance/json/order_app.json") == {
        "name": "beta-app", "settings": {"env": "alpha", "region": "eu"}}
