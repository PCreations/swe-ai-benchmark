"""QA round 1 (checkpoint 5) acceptance tests.

inheritance_validation_pass / inheritance_validation_failure (and the
regressions ck3 rule_order_with_inheritance, ck4 multiphase_inheritance_move):
QA's actual output contains ``validation_failed`` events for
``file: inheritance.json``. QA puts the inheritance config file (the
``--inheritance`` argument) *inside* the target directory, and the program
treats it as a config file to validate, transform and report. The inheritance
config is an input to the tool, like rules.json, so it is not a config to migrate:
it is never validated, transformed, reported or rewritten.

validate_name_length_max: the length_max message mirrors the length_min one
from the spec ("... length N is less than min length: M"), i.e.
"value at key 'app.name' length 25 is greater than max length: 20".  QA rejected
"exceeds max length".

require_keys_missing_keys: a ``require_keys`` rule with no keys to check
(``keys: []``) is an invalid rule: exit 1, ``Error: ...`` on stderr, no events.

validation_rule_missing_scope: a validation rule type (``require_keys``,
``validate_type``, ``validate_value``, ``unique_array_values``) without
``scope: "validation"`` is invalid ("Validation rules must have
scope: \"validation\" field"): exit 1, no events, no changes.
"""
import json

import pytest

from conftest import load_yaml, run_migrate, write_rules, write_tree


def snapshot(base):
    return {p.relative_to(base).as_posix(): p.read_bytes()
            for p in sorted(base.rglob("*")) if p.is_file()}


def updated(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


# ----------------------------------------------------- inheritance config in target


def test_inheritance_validation_pass_with_config_in_target(workspace):
    """Spec Example 8 with inheritance.json placed in the target directory."""
    tmp, configs = workspace
    inh_text = json.dumps({"yaml": {"pattern": "extends"}})
    write_tree(configs, {
        "inheritance.json": inh_text,
        "base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\nenvironment: production\n",
    })
    rules = write_rules(tmp / "rules.json", {
        "require_timeout": {"type": "require_keys", "scope": "validation",
                            "keys": ["timeout"]},
    })

    r = run_migrate(rules, configs, "--inheritance", configs / "inheritance.json")

    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.events == [updated("app.yaml", [])]
    assert (configs / "inheritance.json").read_text(encoding="utf-8") == inh_text
    assert load_yaml(configs / "app.yaml") == {"environment": "production", "timeout": 30}


def test_inheritance_validation_failure_with_config_in_target(workspace):
    tmp, configs = workspace
    write_tree(configs, {
        "inheritance.json": json.dumps({"yaml": {"pattern": "extends"}}),
        "base.yaml": "region: eu\n",
        "app.yaml": "extends: base.yaml\nenvironment: production\n",
    })
    rules = write_rules(tmp / "rules.json", {
        "require_timeout": {"type": "require_keys", "scope": "validation",
                            "keys": ["timeout"]},
    })
    before = snapshot(configs)

    r = run_migrate(rules, configs, "--inheritance", configs / "inheritance.json")

    assert r.returncode == 1, (r.stdout, r.stderr)
    files = {e["file"] for e in r.events}
    assert "inheritance.json" not in files, r.events
    assert {"event": "validation_failed", "file": "app.yaml", "rule": "require_timeout",
            "error": "missing required key: timeout"} in r.events
    assert all(e["event"] == "validation_failed" for e in r.events)
    assert snapshot(configs) == before


def test_rule_order_with_inheritance_config_in_target(workspace):
    """ck3 regression: a merge_data glob matching *.json must not touch the
    inheritance config living in the target."""
    tmp, configs = workspace
    inh_text = json.dumps({"json": {"pattern": "extends"}})
    write_tree(configs, {
        "inheritance.json": inh_text,
        "inheritance/default.json": json.dumps({"settings": {"region": "eu"}}, indent=2),
        "inheritance/json/order_app.json": json.dumps(
            {"extends": "../default.json", "name": "app", "settings": {"env": "dev"}},
            indent=2),
    })
    rules = write_rules(tmp / "rules.json", {
        "beta_set_name": {"type": "replace_value", "key": "name", "value": "beta-app"},
        "alpha_merge_env": {"type": "merge_data", "glob": "**/*.json",
                            "data": {"settings": {"env": "alpha"}}},
    })

    r = run_migrate(rules, configs, "--inheritance", configs / "inheritance.json")

    assert r.returncode == 0, r.stderr
    assert "inheritance.json" not in {e["file"] for e in r.events}, r.events
    assert updated("inheritance/json/order_app.json",
                   ["alpha_merge_env", "beta_set_name"]) in r.events
    assert (configs / "inheritance.json").read_text(encoding="utf-8") == inh_text


def test_multiphase_inheritance_move_config_in_target(workspace):
    """ck4 regression: merge_data without a glob must not touch the
    inheritance config living in the target."""
    tmp, configs = workspace
    inh_text = json.dumps({"yaml": {"pattern": "extends"}})
    write_tree(configs, {
        "inheritance.json": inh_text,
        "base.yaml": "timeout: 30\n",
        "app.yaml": "extends: base.yaml\napp: myapp\n",
    })
    rules = write_rules(tmp / "rules.json", {
        "add_environment": {"type": "merge_data", "data": {"environment": "production"}},
        "move_to_deploy": {"type": "content_rename", "scope": "file",
                           "file_pattern": "*.yaml", "variables": {"env": "environment"},
                           "new_path": "deploy/${env}.yaml"},
    })

    r = run_migrate(rules, configs, "--inheritance", configs / "inheritance.json")

    assert r.returncode == 0, r.stderr
    assert r.events == [
        updated("app.yaml", ["add_environment"]),
        {"event": "file_relocated", "from": "app.yaml", "to": "deploy/production.yaml"},
        {"event": "file_updated", "file": "deploy/production.yaml", "rules_applied": [],
         "reason": "inheritance_reference_update"},
    ]
    assert (configs / "inheritance.json").read_text(encoding="utf-8") == inh_text


# ----------------------------------------------------- length_max message


def test_validate_name_length_max_message(workspace):
    tmp, configs = workspace
    write_tree(configs, {"app.yaml": "app:\n  name: " + "a" * 25 + "\n"})
    rules = write_rules(tmp / "rules.json", {
        "validate_name_length": {"type": "validate_value", "scope": "validation",
                                 "key": "app.name",
                                 "constraint": {"length_min": 3, "length_max": 20}},
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.events == [{
        "event": "validation_failed", "file": "app.yaml", "rule": "validate_name_length",
        "error": "value at key 'app.name' length 25 is greater than max length: 20"}]


# ----------------------------------------------------- invalid validation rules


def assert_rule_error(r, configs, before):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.stdout.strip() == ""
    assert r.stderr.startswith("Error:"), r.stderr
    assert snapshot(configs) == before


def test_require_keys_with_empty_keys_is_error(workspace):
    tmp, configs = workspace
    write_tree(configs, {"app.yaml": "timeout: 30\n"})
    before = snapshot(configs)
    rules = write_rules(tmp / "rules.json", {
        "req": {"type": "require_keys", "scope": "validation", "keys": []},
    })
    assert_rule_error(run_migrate(rules, configs), configs, before)


@pytest.mark.parametrize("rule", [
    {"type": "require_keys", "keys": ["timeout"]},
    {"type": "validate_type", "key": "timeout", "expected_type": "string"},
    {"type": "validate_value", "key": "timeout", "constraint": {"max": 10}},
    {"type": "unique_array_values", "array_path": "services", "field": "name"},
])
def test_validation_rule_missing_scope_is_error(workspace, rule):
    tmp, configs = workspace
    write_tree(configs, {"app.yaml": "timeout: 30\nservices:\n  - name: a\n  - name: a\n"})
    before = snapshot(configs)
    rules = write_rules(tmp / "rules.json", {"check": rule})
    assert_rule_error(run_migrate(rules, configs), configs, before)
