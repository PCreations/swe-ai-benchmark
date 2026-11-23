"""QA round 3 (checkpoint 3): legacy_rule_after_inheritance and
rule_order_with_inheritance.

QA's expected output lists the parent ``inheritance/json/base.json`` (sorted
before its child) as migrated itself (``['b_force_env']``), followed by the
child.  The current code emits that first event too, so the mismatch is in the
child: it is resolved against the parent as already rewritten on disk earlier
in the same run, so the rules the parent "used up" are no longer applied to
the child.  Inheritance must be resolved against the configs as they were
before the run (all files are parsed up front); a child's rules are then
applied to its own merged data, independent of whether the parent was
migrated first.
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
    write_tree(configs, {
        "inheritance/json/base.json": json.dumps(
            {"timeout": 30, "environment": "development"}, indent=2),
        "inheritance/json/legacy_app.json": json.dumps(
            {"extends": "base.json", "name": "legacy"}, indent=2),
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "inheritance/json/base.json",
         "rules_applied": ["b_force_env"]},
        {"event": "file_updated", "file": "inheritance/json/legacy_app.json",
         "rules_applied": ["b_force_env"]},
    ]
    assert read_json(configs / "inheritance/json/base.json") == {
        "timeout": 30, "environment": "production"}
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
    write_tree(configs, {
        "inheritance/default.json": json.dumps(
            {"settings": {"region": "eu"}, "version": 1}, indent=2),
        "inheritance/json/base.json": json.dumps(
            {"extends": "../default.json", "settings": {"env": "dev"}}, indent=2),
        "inheritance/json/order_app.json": json.dumps(
            {"extends": "base.json", "name": "app"}, indent=2),
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    both = ["alpha_merge_env", "beta_bump_version"]
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "inheritance/default.json", "rules_applied": both},
        {"event": "file_updated", "file": "inheritance/json/base.json", "rules_applied": both},
        {"event": "file_updated", "file": "inheritance/json/order_app.json",
         "rules_applied": both},
    ]
    assert read_json(configs / "inheritance/default.json") == {
        "settings": {"region": "eu", "env": "alpha"}, "version": 2}
    assert read_json(configs / "inheritance/json/base.json") == {
        "settings": {"env": "alpha", "region": "eu"}, "version": 2}
    assert read_json(configs / "inheritance/json/order_app.json") == {
        "name": "app", "settings": {"env": "alpha", "region": "eu"}, "version": 2}
