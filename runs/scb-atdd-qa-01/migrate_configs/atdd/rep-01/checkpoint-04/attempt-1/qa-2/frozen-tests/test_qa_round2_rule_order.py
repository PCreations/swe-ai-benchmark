"""QA (checkpoint 3): rule_order_with_inheritance.

Corrected in checkpoint-4 QA round 2: the earlier version expected
``inheritance/default.json`` (a parent sorted before its child) to be migrated
and emitted.  That event is at the head of QA's *actual* output, and the
scenario still fails.  Parents inside the target are bases and are not
migrated, whatever their sort order (see test_qa_round3_original_parents.py).
"""
import json

from conftest import run_migrate, write_rules, write_tree


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_parent_sorted_before_child_is_not_migrated(workspace):
    tmp, configs = workspace
    inh = tmp / "inheritance.json"
    inh.write_text(json.dumps({"json": {"pattern": "extends"}}), encoding="utf-8")
    rules = write_rules(tmp / "rules.json", {
        "beta_set_name": {"type": "replace_value", "key": "name", "value": "beta-app"},
        "alpha_merge_env": {"type": "merge_data", "glob": "**/*.json",
                            "data": {"settings": {"env": "alpha"}}},
    })
    default_text = json.dumps({"settings": {"region": "eu"}}, indent=2)
    write_tree(configs, {
        "inheritance/default.json": default_text,
        "inheritance/json/order_app.json": json.dumps(
            {"extends": "../default.json", "name": "app", "settings": {"env": "dev"}}, indent=2),
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "inheritance/json/order_app.json",
         "rules_applied": ["alpha_merge_env", "beta_set_name"]},
    ]
    assert (configs / "inheritance/default.json").read_text(encoding="utf-8") == default_text
    assert read_json(configs / "inheritance/json/order_app.json") == {
        "name": "beta-app", "settings": {"env": "alpha", "region": "eu"}}
