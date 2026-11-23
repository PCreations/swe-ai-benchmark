"""QA (checkpoint 3): legacy_rule_after_inheritance and rule_order_with_inheritance.

Corrected in checkpoint-4 QA round 2.  The earlier version of these tests
asserted that a parent sorted before its child is migrated and emitted itself.
QA's reports show exactly that event (``inheritance/json/base.json`` /
``['b_force_env']``, ``inheritance/default.json`` / ``['alpha_merge_env']``) at
the head of the *actual* output, and the scenarios still fail.  It contradicts
spec Example 9 too: ``merge_data`` without a glob would change ``base.yaml``,
but the parent gets no event and stays unchanged.  A config that is an
inheritance parent (directly or transitively) of another config in the target
is a base: it is consumed for merging, not migrated, whatever its sort order.
The child's rules apply to its own merged data.
"""
import json

from conftest import run_migrate, write_rules, write_tree


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_inheritance(path):
    path.write_text(json.dumps({"json": {"pattern": "extends"}}), encoding="utf-8")
    return path


def test_legacy_rule_after_inheritance_parent_sorted_first(workspace):
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json")
    rules = write_rules(tmp / "rules.json", {
        "a_rename_env": {"type": "rename_key", "old_key": "env", "new_key": "environment"},
        "b_force_env": {"type": "replace_value", "key": "environment", "value": "production"},
    })
    base_text = json.dumps({"timeout": 30, "environment": "development"}, indent=2)
    write_tree(configs, {
        "inheritance/json/base.json": base_text,
        "inheritance/json/legacy_app.json": json.dumps(
            {"extends": "base.json", "name": "legacy"}, indent=2),
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "inheritance/json/legacy_app.json",
         "rules_applied": ["b_force_env"]},
    ]
    assert (configs / "inheritance/json/base.json").read_text(encoding="utf-8") == base_text
    assert read_json(configs / "inheritance/json/legacy_app.json") == {
        "name": "legacy", "timeout": 30, "environment": "production"}


def test_rule_order_with_inheritance_chain_parents_sorted_first(workspace):
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json")
    rules = write_rules(tmp / "rules.json", {
        "beta_bump_version": {"type": "replace_value", "key": "version", "value": 2},
        "alpha_merge_env": {"type": "merge_data", "glob": "**/*.json",
                            "data": {"settings": {"env": "alpha"}}},
    })
    default_text = json.dumps({"settings": {"region": "eu"}, "version": 1}, indent=2)
    base_text = json.dumps({"extends": "../default.json", "settings": {"env": "dev"}}, indent=2)
    write_tree(configs, {
        "inheritance/default.json": default_text,
        "inheritance/json/base.json": base_text,
        "inheritance/json/order_app.json": json.dumps(
            {"extends": "base.json", "name": "app"}, indent=2),
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    both = ["alpha_merge_env", "beta_bump_version"]
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "inheritance/json/order_app.json",
         "rules_applied": both},
    ]
    assert (configs / "inheritance/default.json").read_text(encoding="utf-8") == default_text
    assert (configs / "inheritance/json/base.json").read_text(encoding="utf-8") == base_text
    assert read_json(configs / "inheritance/json/order_app.json") == {
        "name": "app", "settings": {"env": "alpha", "region": "eu"}, "version": 2}
