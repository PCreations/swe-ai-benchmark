"""Acceptance tests for checkpoint 3: array pattern matching and config inheritance."""
import json

import pytest

from conftest import load_ini, load_toml, load_yaml, run_migrate, write_rules, write_tree


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_inheritance(path, cfg):
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return path


def updated(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


# ================================================================ array patterns


def test_example1_array_wildcard(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "standardize_ports": {"type": "pattern_replace", "key_pattern": "services[*].port",
                              "value": 8080}
    })
    write_tree(configs, {"config.json": json.dumps({
        "services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}]
    }, indent=2)})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {
        "services": [{"name": "api", "port": 8080}, {"name": "worker", "port": 8080}]
    }
    assert r.events == [updated("config.json", ["standardize_ports"])]


def test_example2_filtered_array_yaml(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "promote_active_users": {"type": "pattern_replace",
                                 "key_pattern": "users[?status=active].role", "value": "premium"}
    })
    write_tree(configs, {"config.yaml": (
        "users:\n"
        "  - name: alice\n    status: active\n    role: basic\n"
        "  - name: bob\n    status: inactive\n    role: basic\n"
        "  - name: charlie\n    status: active\n    role: basic\n"
    )})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_yaml(configs / "config.yaml") == {"users": [
        {"name": "alice", "status": "active", "role": "premium"},
        {"name": "bob", "status": "inactive", "role": "basic"},
        {"name": "charlie", "status": "active", "role": "premium"},
    ]}
    assert r.events == [updated("config.yaml", ["promote_active_users"])]


def test_example3_array_index(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "set_primary_host": {"type": "pattern_replace", "key_pattern": "servers[0].host",
                             "value": "primary.example.com"}
    })
    write_tree(configs, {"config.json": json.dumps({
        "servers": [{"host": "localhost", "port": 8080}, {"host": "localhost", "port": 8081}]
    })})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {
        "servers": [{"host": "primary.example.com", "port": 8080},
                    {"host": "localhost", "port": 8081}]
    }
    assert r.events == [updated("config.json", ["set_primary_host"])]


def test_array_index_other_than_zero(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "servers[2].port", "value": 1}
    })
    write_tree(configs, {"config.json": json.dumps({
        "servers": [{"port": 10}, {"port": 11}, {"port": 12}]
    })})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {
        "servers": [{"port": 10}, {"port": 11}, {"port": 1}]
    }
    assert r.events == [updated("config.json", ["p"])]


def test_array_index_out_of_range_no_change(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "servers[5].host", "value": "x"}
    })
    original = json.dumps({"servers": [{"host": "a"}]}, indent=2)
    write_tree(configs, {"config.json": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "config.json").read_text(encoding="utf-8") == original


def test_example4_template_with_array_variables(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "build_primary_url": {
            "type": "template_string", "key": "primary_endpoint",
            "variables": {"host": "servers[0].host", "port": "servers[0].port"},
            "template": "http://${host}:${port}",
        }
    })
    write_tree(configs, {"config.json": json.dumps({
        "primary_endpoint": "unused",
        "servers": [{"host": "api.example.com", "port": 8080}],
    })})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {
        "primary_endpoint": "http://api.example.com:8080",
        "servers": [{"host": "api.example.com", "port": 8080}],
    }
    assert r.events == [updated("config.json", ["build_primary_url"])]


def test_template_target_key_inside_array(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "t": {"type": "template_string", "key": "servers[1].url",
              "variables": {"h": "servers[1].host"}, "template": "https://${h}"}
    })
    write_tree(configs, {"config.json": json.dumps({
        "servers": [{"host": "a", "url": "old"}, {"host": "b", "url": "old"}]
    })})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {
        "servers": [{"host": "a", "url": "old"}, {"host": "b", "url": "https://b"}]
    }
    assert r.events == [updated("config.json", ["t"])]


def test_example5_multiple_filter_conditions(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "update_production_apis": {
            "type": "pattern_replace",
            "key_pattern": "services[?env=production&type=api].replicas", "value": 5,
        }
    })
    write_tree(configs, {"config.json": json.dumps({"services": [
        {"name": "api", "env": "production", "type": "api", "replicas": 1},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1},
    ]})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {"services": [
        {"name": "api", "env": "production", "type": "api", "replicas": 5},
        {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
        {"name": "api", "env": "staging", "type": "api", "replicas": 1},
    ]}
    assert r.events == [updated("config.json", ["update_production_apis"])]


def test_filter_hyphenated_string_values(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace",
              "key_pattern": "nodes[?region=us-west&type=compute].ip", "value": "10.0.0.1"}
    })
    write_tree(configs, {"config.yaml": (
        "nodes:\n"
        "  - region: us-west\n    type: compute\n    ip: a\n"
        "  - region: us-east\n    type: compute\n    ip: b\n"
        "  - region: us-west\n    type: storage\n    ip: c\n"
    )})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_yaml(configs / "config.yaml") == {"nodes": [
        {"region": "us-west", "type": "compute", "ip": "10.0.0.1"},
        {"region": "us-east", "type": "compute", "ip": "b"},
        {"region": "us-west", "type": "storage", "ip": "c"},
    ]}
    assert r.events == [updated("config.yaml", ["p"])]


def test_filter_boolean_value(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "users[?active=true].email",
              "value": "redacted"}
    })
    write_tree(configs, {"config.json": json.dumps({"users": [
        {"active": True, "email": "a@x"},
        {"active": False, "email": "b@x"},
        {"active": True, "email": "c@x"},
    ]})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {"users": [
        {"active": True, "email": "redacted"},
        {"active": False, "email": "b@x"},
        {"active": True, "email": "redacted"},
    ]}
    assert r.events == [updated("config.json", ["p"])]


def test_filter_boolean_false_value(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "users[?active=false].email",
              "value": "gone"}
    })
    write_tree(configs, {"config.json": json.dumps({"users": [
        {"active": True, "email": "a@x"},
        {"active": False, "email": "b@x"},
    ]})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {"users": [
        {"active": True, "email": "a@x"},
        {"active": False, "email": "gone"},
    ]}


def test_filter_numeric_value(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "servers[?port=8080].host",
              "value": "web"}
    })
    write_tree(configs, {"config.json": json.dumps({"servers": [
        {"port": 8080, "host": "a"},
        {"port": 9090, "host": "b"},
    ]})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {"servers": [
        {"port": 8080, "host": "web"},
        {"port": 9090, "host": "b"},
    ]}
    assert r.events == [updated("config.json", ["p"])]


def test_filter_null_value(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "items[?owner=null].owner",
              "value": "nobody"}
    })
    write_tree(configs, {"config.json": json.dumps({"items": [
        {"id": 1, "owner": None},
        {"id": 2, "owner": "bob"},
    ]})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {"items": [
        {"id": 1, "owner": "nobody"},
        {"id": 2, "owner": "bob"},
    ]}
    assert r.events == [updated("config.json", ["p"])]


def test_example11_filter_no_matches(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "target_database_services": {"type": "pattern_replace",
                                     "key_pattern": "services[?type=database].port",
                                     "value": 5432}
    })
    original = json.dumps({"services": [
        {"name": "api", "type": "web", "port": 8080},
        {"name": "worker", "type": "worker", "port": 9000},
    ]}, indent=2)
    write_tree(configs, {"config.json": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "config.json").read_text(encoding="utf-8") == original


def test_example12_template_missing_array_variable(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "build_backup_url": {"type": "template_string", "key": "backup_endpoint",
                             "variables": {"host": "servers[5].host"},
                             "template": "http://${host}/backup"}
    })
    original = json.dumps({
        "backup_endpoint": "http://default/backup",
        "servers": [{"host": "primary.example.com", "port": 8080}],
    }, indent=2)
    write_tree(configs, {"config.json": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "config.json").read_text(encoding="utf-8") == original


def test_array_patterns_at_depth(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "a.b[*].c.d[0].e", "value": "X"}
    })
    write_tree(configs, {"config.json": json.dumps({"a": {"b": [
        {"c": {"d": [{"e": 1}, {"e": 2}]}},
        {"c": {"d": [{"e": 3}]}},
    ]}})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {"a": {"b": [
        {"c": {"d": [{"e": "X"}, {"e": 2}]}},
        {"c": {"d": [{"e": "X"}]}},
    ]}}
    assert r.events == [updated("config.json", ["p"])]


def test_wildcard_skips_elements_missing_key(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "services[*].host", "value": "h"}
    })
    write_tree(configs, {"config.json": json.dumps({"services": [
        {"host": "a"}, {"name": "nohost"},
    ]})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {"services": [
        {"host": "h"}, {"name": "nohost"},
    ]}


def test_conditional_replace_with_filter(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "c": {"type": "conditional_replace", "key": "users[?role=admin].permissions",
              "value": "all", "condition": {"current_value_equals": "limited"}}
    })
    write_tree(configs, {"config.json": json.dumps({"users": [
        {"role": "admin", "permissions": "limited"},
        {"role": "admin", "permissions": "custom"},
        {"role": "user", "permissions": "limited"},
    ]})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {"users": [
        {"role": "admin", "permissions": "all"},
        {"role": "admin", "permissions": "custom"},
        {"role": "user", "permissions": "limited"},
    ]}
    assert r.events == [updated("config.json", ["c"])]


def test_conditional_replace_with_index_condition_fails(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "c": {"type": "conditional_replace", "key": "servers[0].host",
              "value": "new", "condition": {"current_value_equals": "localhost"}}
    })
    original = json.dumps({"servers": [{"host": "remote"}, {"host": "localhost"}]}, indent=2)
    write_tree(configs, {"config.json": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "config.json").read_text(encoding="utf-8") == original


def test_replace_value_with_array_index(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "replace_value", "key": "servers[1].port", "value": 9999}
    })
    write_tree(configs, {"config.json": json.dumps({"servers": [{"port": 1}, {"port": 2}]})})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "config.json") == {"servers": [{"port": 1}, {"port": 9999}]}
    assert r.events == [updated("config.json", ["r"])]


def test_array_pattern_toml_array_of_tables(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "p": {"type": "pattern_replace", "key_pattern": "servers[?name=b].port", "value": 1}
    })
    write_tree(configs, {"config.toml": (
        "[[servers]]\nname = \"a\"\nport = 10\n\n[[servers]]\nname = \"b\"\nport = 20\n"
    )})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert load_toml(configs / "config.toml") == {
        "servers": [{"name": "a", "port": 10}, {"name": "b", "port": 1}]
    }
    assert r.events == [updated("config.toml", ["p"])]


# ================================================================ inheritance


def test_example6_basic_inheritance_yaml(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"yaml": {"pattern": "extends"}})
    write_tree(configs, {
        "base.yaml": "timeout: 30\nretry: 3\nregion: us-west-2\n",
        "app.yaml": "extends: base.yaml\napp: myapp\ntimeout: 60\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert load_yaml(configs / "app.yaml") == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2",
    }
    assert load_yaml(configs / "base.yaml") == {"timeout": 30, "retry": 3, "region": "us-west-2"}
    assert r.events == [updated("app.yaml", [])]


def test_example7_inheritance_with_rules(workspace):
    tmp, configs = workspace
    shared = tmp / "shared"
    rules = write_rules(tmp / "rules.json", {
        "set_env": {"type": "replace_value", "key": "environment", "value": "production"}
    })
    inh = write_inheritance(tmp / "inheritance.json", {"json": {"pattern": "extends"}})
    write_tree(shared, {"base.json": json.dumps({"timeout": 30, "environment": "development"})})
    write_tree(configs, {"app.json": json.dumps({"extends": "../shared/base.json",
                                                 "name": "myapp"})})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "app.json") == {
        "name": "myapp", "timeout": 30, "environment": "production",
    }
    # parent outside the target dir is not modified
    assert read_json(shared / "base.json") == {"timeout": 30, "environment": "development"}
    assert r.events == [updated("app.json", ["set_env"])]


def test_example8_nested_inheritance_relative_paths(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"yaml": {"pattern": "extends"}})
    # root.yaml path is relative to base.yaml's directory, not app.yaml's
    write_tree(tmp / "shared", {
        "base.yaml": "extends: roots/root.yaml\nretry: 3\n",
        "roots/root.yaml": "timeout: 30\nregion: us-west-2\n",
    })
    write_tree(configs, {"sub/app.yaml": "extends: ../../shared/base.yaml\napp: myapp\ntimeout: 60\n"})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert load_yaml(configs / "sub" / "app.yaml") == {
        "app": "myapp", "timeout": 60, "retry": 3, "region": "us-west-2",
    }
    assert r.events == [updated("sub/app.yaml", [])]


def test_example9_toml_nested_pattern_removes_empty_section(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"toml": {"pattern": "import.base"}})
    write_tree(configs, {
        "base.toml": "timeout = 30\n",
        "app.toml": "[import]\nbase = \"base.toml\"\n\n[server]\nport = 8080\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert load_toml(configs / "app.toml") == {"timeout": 30, "server": {"port": 8080}}
    assert r.events == [updated("app.toml", [])]


def test_nested_directive_keeps_non_empty_parent(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"json": {"pattern": "meta.inherit.from"}})
    write_tree(tmp / "shared", {"base.json": json.dumps({"a": 1})})
    write_tree(configs, {"app.json": json.dumps({
        "meta": {"inherit": {"from": "../shared/base.json"}, "owner": "team"},
        "b": 2,
    })})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "app.json") == {"meta": {"owner": "team"}, "a": 1, "b": 2}
    assert r.events == [updated("app.json", [])]


def test_deep_merge_nested_and_arrays_replaced(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"yaml": {"pattern": "extends"}})
    write_tree(tmp / "shared", {"base.yaml": (
        "database:\n  host: localhost\n  port: 5432\n  opts:\n    ssl: false\n    pool: 5\n"
        "tags:\n  - a\n  - b\n  - c\n"
        "timeout: 30\n"
    )})
    write_tree(configs, {"app.yaml": (
        "extends: ../shared/base.yaml\n"
        "database:\n  host: prod.example.com\n  opts:\n    ssl: true\n"
        "tags:\n  - z\n"
    )})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert load_yaml(configs / "app.yaml") == {
        "database": {"host": "prod.example.com", "port": 5432,
                     "opts": {"ssl": True, "pool": 5}},
        "tags": ["z"],
        "timeout": 30,
    }
    assert r.events == [updated("app.yaml", [])]


def test_example10_arrays_and_inheritance(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "update_enabled_services": {"type": "pattern_replace",
                                    "key_pattern": "services[?enabled=true].host",
                                    "value": "prod.example.com"}
    })
    inh = write_inheritance(tmp / "inheritance.json", {"json": {"pattern": "extends"}})
    write_tree(tmp / "shared", {"base.json": json.dumps({"services": [
        {"name": "api", "enabled": True, "host": "localhost"},
        {"name": "worker", "enabled": False, "host": "localhost"},
    ]})})
    write_tree(configs, {"app.json": json.dumps({"extends": "../shared/base.json",
                                                 "app": "myapp"})})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "app.json") == {"app": "myapp", "services": [
        {"name": "api", "enabled": True, "host": "prod.example.com"},
        {"name": "worker", "enabled": False, "host": "localhost"},
    ]}
    assert r.events == [updated("app.json", ["update_enabled_services"])]


def test_inheritance_ini(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"ini": {"pattern": "base.file"}})
    write_tree(tmp / "shared", {"parent.ini": "[db]\nhost = localhost\nport = 5432\n"})
    write_tree(configs, {"app.ini": "[base]\nfile = ../shared/parent.ini\n\n[db]\nhost = prod\n"})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert load_ini(configs / "app.ini") == {"db": {"host": "prod", "port": "5432"}}
    assert r.events == [updated("app.ini", [])]


def test_inheritance_only_for_listed_types(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"yaml": {"pattern": "extends"}})
    write_tree(tmp / "shared", {"base.json": json.dumps({"x": 1})})
    original = json.dumps({"extends": "../shared/base.json", "y": 2}, indent=2)
    write_tree(configs, {"app.json": original})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "app.json").read_text(encoding="utf-8") == original


def test_no_inheritance_flag_leaves_directive(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    original = "extends: base.yaml\napp: myapp\n"
    write_tree(configs, {"base.yaml": "timeout: 30\n", "app.yaml": original})

    r = run_migrate(rules, configs)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "app.yaml").read_text(encoding="utf-8") == original


def test_file_without_directive_unchanged(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"yaml": {"pattern": "extends"}})
    original = "app: myapp\ntimeout: 60\n"
    write_tree(configs, {"app.yaml": original})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert (configs / "app.yaml").read_text(encoding="utf-8") == original


def test_parent_not_found_keeps_directive_and_applies_rules(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {
        "r": {"type": "replace_value", "key": "name", "value": "new"}
    })
    inh = write_inheritance(tmp / "inheritance.json", {"json": {"pattern": "extends"}})
    write_tree(configs, {"app.json": json.dumps({"extends": "missing.json", "name": "old"})})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert read_json(configs / "app.json") == {"extends": "missing.json", "name": "new"}
    assert r.events == [updated("app.json", ["r"])]


def test_parent_not_found_without_rules_no_event(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"yaml": {"pattern": "extends"}})
    original = "extends: nowhere.yaml\napp: myapp\n"
    write_tree(configs, {"app.yaml": original})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert load_yaml(configs / "app.yaml") == {"extends": "nowhere.yaml", "app": "myapp"}


def test_circular_dependency_exits_1(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"yaml": {"pattern": "extends"}})
    write_tree(configs, {
        "app.yaml": "extends: base.yaml\napp: myapp\n",
        "base.yaml": "extends: app.yaml\ntimeout: 30\n",
    })

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 1
    assert ("Error: circular dependency detected: app.yaml -> base.yaml -> app.yaml"
            in r.stderr + r.stdout)
    assert '"event"' not in r.stdout


def test_circular_dependency_three_files_outside_target(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"json": {"pattern": "extends"}})
    write_tree(tmp / "shared", {
        "a.json": json.dumps({"extends": "b.json"}),
        "b.json": json.dumps({"extends": "a.json"}),
    })
    write_tree(configs, {"app.json": json.dumps({"extends": "../shared/a.json"})})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 1
    assert "Error: circular dependency detected:" in r.stderr + r.stdout


def test_parent_parse_error_exits_1(workspace):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = write_inheritance(tmp / "inheritance.json", {"json": {"pattern": "extends"}})
    write_tree(tmp / "shared", {"base.json": "{not valid json"})
    write_tree(configs, {"app.json": json.dumps({"extends": "../shared/base.json", "a": 1})})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 1
    out = r.stderr + r.stdout
    assert "Error: failed to parse parent config:" in out
    assert "base.json" in out


@pytest.mark.parametrize("content", [
    "{not json",
    "[1, 2]",
    json.dumps({"yaml": "extends"}),
    json.dumps({"yaml": {"nopattern": "extends"}}),
    json.dumps({"yaml": {"pattern": 5}}),
])
def test_invalid_inheritance_config_exits_1(workspace, content):
    tmp, configs = workspace
    rules = write_rules(tmp / "rules.json", {})
    inh = tmp / "inheritance.json"
    inh.write_text(content, encoding="utf-8")
    write_tree(configs, {"app.yaml": "app: myapp\n"})

    r = run_migrate(rules, configs, "--inheritance", inh)

    assert r.returncode == 1
    out = r.stderr + r.stdout
    assert "Error: invalid inheritance config:" in out
    assert "inheritance.json" in out
