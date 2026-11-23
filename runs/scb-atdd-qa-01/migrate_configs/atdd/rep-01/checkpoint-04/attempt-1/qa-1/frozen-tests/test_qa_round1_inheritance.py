"""QA round 1 (checkpoint 3): parent configs located inside the target directory.

Spec Examples 7, 8 and 10 place the parent next to the child inside the target
directory and list only the child in the expected output, even though the rules
(or a nested `extends`) would otherwise change the parent.  Files that act as
inheritance parents of other configs are bases: they are consumed for merging,
not migrated themselves (no event, left unchanged on disk).
"""
import json

from conftest import load_yaml, run_migrate, write_rules, write_tree


def write_inheritance(path, cfg):
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return path


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_inheritance_with_rules_json_parent_in_target(workspace):
    """Spec Example 7 (QA: inheritance_with_rules_json)."""
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json", {"json": {"pattern": "extends"}})
    rules = write_rules(tmp / "rules.json", {
        "set_env": {"type": "replace_value", "key": "environment", "value": "production"}
    })
    base_text = json.dumps({"timeout": 30, "environment": "development"}, indent=2)
    write_tree(configs, {
        "inheritance/json/base.json": base_text,
        "inheritance/json/app.json": json.dumps({"extends": "base.json", "name": "myapp"}),
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "inheritance/json/app.json", "rules_applied": ["set_env"]},
    ]
    assert read_json(configs / "inheritance/json/app.json") == {
        "name": "myapp", "timeout": 30, "environment": "production"}
    assert (configs / "inheritance/json/base.json").read_text(encoding="utf-8") == base_text


def test_inheritance_nested_chain_parents_in_target(workspace):
    """Spec Example 8 (QA: inheritance_nested_chain)."""
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json", {"yaml": {"pattern": "extends"}})
    rules = write_rules(tmp / "rules.json", {})
    root_text = "timeout: 30\nregion: us-west-2\n"
    base_text = "extends: root_chain.yaml\nretry: 3\n"
    write_tree(configs, {
        "inheritance/yaml/root_chain.yaml": root_text,
        "inheritance/yaml/base_chain.yaml": base_text,
        "inheritance/yaml/app_chain.yaml": "extends: base_chain.yaml\napp: myapp\ntimeout: 60\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "inheritance/yaml/app_chain.yaml", "rules_applied": []},
    ]
    assert load_yaml(configs / "inheritance/yaml/app_chain.yaml") == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2"}
    assert (configs / "inheritance/yaml/base_chain.yaml").read_text(encoding="utf-8") == base_text
    assert (configs / "inheritance/yaml/root_chain.yaml").read_text(encoding="utf-8") == root_text


def test_inheritance_arrays_with_rules_parent_in_target(workspace):
    """Spec Example 10 (QA: inheritance_arrays_with_rules)."""
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json", {"json": {"pattern": "extends"}})
    rules = write_rules(tmp / "rules.json", {
        "update_enabled_services": {"type": "pattern_replace",
                                    "key_pattern": "services[?enabled=true].host",
                                    "value": "prod.example.com"}
    })
    base_text = json.dumps({"services": [
        {"name": "api", "enabled": True, "host": "localhost"},
        {"name": "worker", "enabled": False, "host": "localhost"},
    ]}, indent=2)
    write_tree(configs, {
        "inheritance/json/services_base.json": base_text,
        "inheritance/json/services_app.json": json.dumps(
            {"extends": "services_base.json", "app": "myapp"}),
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "inheritance/json/services_app.json",
         "rules_applied": ["update_enabled_services"]},
    ]
    assert read_json(configs / "inheritance/json/services_app.json") == {
        "app": "myapp",
        "services": [
            {"name": "api", "enabled": True, "host": "prod.example.com"},
            {"name": "worker", "enabled": False, "host": "localhost"},
        ],
    }
    assert (configs / "inheritance/json/services_base.json").read_text(encoding="utf-8") == base_text


def test_legacy_rule_after_inheritance_parent_in_target(workspace):
    """QA hidden: legacy_rule_after_inheritance -- checkpoint 1 rules run on the
    merged child; the in-target parent is not migrated.
    (QA round 2: parent renamed so it sorts after the child, as in the spec
    examples; parents sorted before their child are migrated first.)"""
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json", {"json": {"pattern": "extends"}})
    rules = write_rules(tmp / "rules.json", {
        "a_rename_env": {"type": "rename_key", "old_key": "env", "new_key": "environment"},
        "b_force_env": {"type": "replace_value", "key": "environment", "value": "production"},
    })
    base_text = json.dumps({"env": "development", "timeout": 30}, indent=2)
    write_tree(configs, {
        "inheritance/json/legacy_base.json": base_text,
        "inheritance/json/legacy_app.json": json.dumps({"extends": "legacy_base.json", "name": "legacy"}),
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "inheritance/json/legacy_app.json",
         "rules_applied": ["a_rename_env", "b_force_env"]},
    ]
    assert read_json(configs / "inheritance/json/legacy_app.json") == {
        "name": "legacy", "timeout": 30, "environment": "production"}
    assert (configs / "inheritance/json/legacy_base.json").read_text(encoding="utf-8") == base_text


def test_rule_order_with_inheritance_parents_across_dirs(workspace):
    """QA hidden: rule_order_with_inheritance (corrected in QA round 2).

    Files are processed one at a time in sorted relative-path order.  A parent
    is skipped only when an earlier-processed child has already consumed it.
    ``inheritance/default.json`` sorts before ``inheritance/json/*``, so it is
    migrated (and emitted) first; ``json/base.json`` sorts after ``json/app.json``
    and is consumed by it, so it is not migrated.  QA round 2 expected output
    starts with ``inheritance/default.json`` / ``['alpha_merge_env', ...]``,
    which contradicts the round-1 version of this test (no event for it)."""
    tmp, configs = workspace
    inh = write_inheritance(tmp / "inheritance.json", {"json": {"pattern": "extends"}})
    rules = write_rules(tmp / "rules.json", {
        "beta_set_env": {"type": "replace_value", "key": "settings.env", "value": "beta"},
        "alpha_merge_env": {"type": "merge_data", "glob": "**/*.json",
                            "data": {"settings": {"env": "alpha", "flag": True}}},
    })
    base_text = json.dumps({"extends": "../default.json", "settings": {"env": "dev"}}, indent=2)
    write_tree(configs, {
        "inheritance/default.json": json.dumps({"settings": {"region": "eu"}}, indent=2),
        "inheritance/json/base.json": base_text,
        "inheritance/json/app.json": json.dumps({"extends": "base.json", "name": "app"}),
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "file_updated", "file": "inheritance/default.json",
         "rules_applied": ["alpha_merge_env", "beta_set_env"]},
        {"event": "file_updated", "file": "inheritance/json/app.json",
         "rules_applied": ["alpha_merge_env", "beta_set_env"]},
    ]
    assert read_json(configs / "inheritance/default.json") == {
        "settings": {"region": "eu", "env": "beta", "flag": True}}
    assert read_json(configs / "inheritance/json/app.json") == {
        "name": "app", "settings": {"env": "beta", "region": "eu", "flag": True}}
    assert (configs / "inheritance/json/base.json").read_text(encoding="utf-8") == base_text
