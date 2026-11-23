"""Acceptance tests reproducing QA round 1 failures."""
import json

from conftest import load_ini, load_yaml, run_migrate, write_rules, write_tree


# QA: deep_merge_yaml / deep_merge_nested -- merging list / nested-object values
# into an INI file. INI values are strings; QA expects the non-string merged
# value to be stored as its Python string form (e.g. "['console', 'file']"),
# not as JSON text ('["console", "file"]').

def test_deep_merge_list_into_ini_stored_as_python_str(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "add_logging_config": {
            "type": "merge_data",
            "glob": "**/*",
            "data": {"logging": {"level": "info", "handlers": ["console", "file"]},
                     "cache": {"enabled": "always"}},
        }
    })
    write_tree(configs, {
        "config.yaml": "app: myapp\nlogging:\n  level: debug\n  format: json\ncache:\n  ttl: 300\n",
        "settings.ini": "[logging]\nlevel = debug\nformat = json\n\n[cache]\nttl = 300\n",
    })

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_yaml(configs / "config.yaml") == {
        "app": "myapp",
        "logging": {"level": "info", "format": "json", "handlers": ["console", "file"]},
        "cache": {"ttl": 300, "enabled": "always"},
    }
    assert load_ini(configs / "settings.ini") == {
        "logging": {"level": "info", "format": "json", "handlers": "['console', 'file']"},
        "cache": {"ttl": "300", "enabled": "always"},
    }
    assert sorted(r.events, key=lambda e: e["file"]) == [
        {"event": "file_updated", "file": "config.yaml", "rules_applied": ["add_logging_config"]},
        {"event": "file_updated", "file": "settings.ini", "rules_applied": ["add_logging_config"]},
    ]


def test_deep_merge_nested_object_into_ini_stored_as_python_str(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "merge_features": {
            "type": "merge_data",
            "glob": "*.ini",
            "data": {"features": {"flags": {"rollout": 0.75, "experimental": True, "canary": True}}},
        }
    })
    write_tree(configs, {"app.ini": "[features]\nname = beta\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_ini(configs / "app.ini") == {
        "features": {
            "name": "beta",
            "flags": "{'rollout': 0.75, 'experimental': True, 'canary': True}",
        }
    }
    assert r.events == [{"event": "file_updated", "file": "app.ini", "rules_applied": ["merge_features"]}]


# QA: type_conversion_replace -- replace_value that changes only the type of a
# value (bool <-> number, int -> float) must be applied and reported, even
# though Python considers e.g. True == 1 and 2 == 2.0.

def test_type_conversion_replace_bool_and_number(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "convert_boolean_to_number": {"type": "replace_value", "key": "flag", "value": 1},
        "convert_boolean_to_string": {"type": "replace_value", "key": "enabled", "value": "true"},
        "convert_number_to_boolean": {"type": "replace_value", "key": "zero", "value": False},
        "convert_string_to_array": {"type": "replace_value", "key": "tags", "value": ["a", "b"]},
        "convert_string_to_number": {"type": "replace_value", "key": "port", "value": 8080},
        "convert_to_null": {"type": "replace_value", "key": "old", "value": None},
    })
    write_tree(configs, {"app.json": json.dumps({
        "flag": True,
        "enabled": True,
        "zero": 0,
        "tags": "a,b",
        "port": "8080",
        "old": "x",
    }, indent=2) + "\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [{"event": "file_updated", "file": "app.json", "rules_applied": [
        "convert_boolean_to_number",
        "convert_boolean_to_string",
        "convert_number_to_boolean",
        "convert_string_to_array",
        "convert_string_to_number",
        "convert_to_null",
    ]}]
    data = json.loads((configs / "app.json").read_text(encoding="utf-8"))
    assert data == {"flag": 1, "enabled": "true", "zero": False, "tags": ["a", "b"],
                    "port": 8080, "old": None}
    assert type(data["flag"]) is int
    assert type(data["zero"]) is bool


def test_type_only_change_is_written_and_reported(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "convert_to_boolean": {"type": "replace_value", "key": "debug", "value": True},
    })
    write_tree(configs, {"app.json": json.dumps({"debug": 1}) + "\n"})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.events == [{"event": "file_updated", "file": "app.json",
                         "rules_applied": ["convert_to_boolean"]}]
    data = json.loads((configs / "app.json").read_text(encoding="utf-8"))
    assert data["debug"] is True
