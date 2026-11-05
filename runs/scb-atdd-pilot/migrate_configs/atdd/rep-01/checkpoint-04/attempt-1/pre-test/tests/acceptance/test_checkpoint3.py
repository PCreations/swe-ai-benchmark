"""Acceptance tests for checkpoint 3: array pattern matching and config
inheritance (--inheritance flag)."""

import json

import pytest

from conftest import _run, load_toml, load_yaml


def _event(file, rules):
    return {"event": "file_updated", "file": file, "rules_applied": rules}


def _write_json(workspace, rel, obj):
    workspace.write(rel, json.dumps(obj, indent=2) + "\n")


def _write_outside(workspace, rel, content):
    """Write a file outside the target configs directory."""
    p = workspace.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def _migrate_inh(workspace, inheritance):
    inh = workspace.root / "inheritance.json"
    if isinstance(inheritance, str):
        inh.write_text(inheritance, encoding="utf-8")
    else:
        inh.write_text(json.dumps(inheritance), encoding="utf-8")
    return _run([workspace.rules, workspace.configs, "--inheritance", inh])


def _events_for(events, file):
    return [e for e in events if e["file"] == file]


def _output(r):
    return r.stdout + r.stderr


# ---------------------------------------------------------------------------
# Array patterns - spec examples
# ---------------------------------------------------------------------------


def test_example1_array_wildcard(workspace):
    workspace.write_rules(
        {"standardize_ports": {"type": "pattern_replace", "key_pattern": "services[*].port", "value": 8080}}
    )
    _write_json(
        workspace,
        "config.json",
        {"services": [{"name": "api", "port": 3000}, {"name": "worker", "port": 3001}]},
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["standardize_ports"])]
    assert json.loads(workspace.read("config.json")) == {
        "services": [{"name": "api", "port": 8080}, {"name": "worker", "port": 8080}]
    }


def test_example2_filtered_array_yaml(workspace):
    workspace.write_rules(
        {
            "promote_active_users": {
                "type": "pattern_replace",
                "key_pattern": "users[?status=active].role",
                "value": "premium",
            }
        }
    )
    workspace.write(
        "config.yaml",
        "users:\n"
        "  - name: alice\n    status: active\n    role: basic\n"
        "  - name: bob\n    status: inactive\n    role: basic\n"
        "  - name: charlie\n    status: active\n    role: basic\n",
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.yaml", ["promote_active_users"])]
    assert load_yaml(workspace.read("config.yaml")) == {
        "users": [
            {"name": "alice", "status": "active", "role": "premium"},
            {"name": "bob", "status": "inactive", "role": "basic"},
            {"name": "charlie", "status": "active", "role": "premium"},
        ]
    }


def test_example3_array_index(workspace):
    workspace.write_rules(
        {
            "set_primary_host": {
                "type": "pattern_replace",
                "key_pattern": "servers[0].host",
                "value": "primary.example.com",
            }
        }
    )
    _write_json(
        workspace,
        "config.json",
        {"servers": [{"host": "localhost", "port": 8080}, {"host": "localhost", "port": 8081}]},
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["set_primary_host"])]
    assert json.loads(workspace.read("config.json")) == {
        "servers": [
            {"host": "primary.example.com", "port": 8080},
            {"host": "localhost", "port": 8081},
        ]
    }


def test_example4_template_with_array_data(workspace):
    workspace.write_rules(
        {
            "build_primary_url": {
                "type": "template_string",
                "key": "primary_endpoint",
                "variables": {"host": "servers[0].host", "port": "servers[0].port"},
                "template": "http://${host}:${port}",
            }
        }
    )
    _write_json(
        workspace,
        "config.json",
        {"primary_endpoint": "unused", "servers": [{"host": "api.example.com", "port": 8080}]},
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["build_primary_url"])]
    assert json.loads(workspace.read("config.json")) == {
        "primary_endpoint": "http://api.example.com:8080",
        "servers": [{"host": "api.example.com", "port": 8080}],
    }


def test_example5_multiple_filter_conditions(workspace):
    workspace.write_rules(
        {
            "update_production_apis": {
                "type": "pattern_replace",
                "key_pattern": "services[?env=production&type=api].replicas",
                "value": 5,
            }
        }
    )
    _write_json(
        workspace,
        "config.json",
        {
            "services": [
                {"name": "api", "env": "production", "type": "api", "replicas": 1},
                {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
                {"name": "api", "env": "staging", "type": "api", "replicas": 1},
            ]
        },
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["update_production_apis"])]
    assert json.loads(workspace.read("config.json")) == {
        "services": [
            {"name": "api", "env": "production", "type": "api", "replicas": 5},
            {"name": "worker", "env": "production", "type": "worker", "replicas": 1},
            {"name": "api", "env": "staging", "type": "api", "replicas": 1},
        ]
    }


def test_example11_filter_no_matches(workspace):
    workspace.write_rules(
        {
            "target_database_services": {
                "type": "pattern_replace",
                "key_pattern": "services[?type=database].port",
                "value": 5432,
            }
        }
    )
    _write_json(
        workspace,
        "config.json",
        {
            "services": [
                {"name": "api", "type": "web", "port": 8080},
                {"name": "worker", "type": "worker", "port": 9000},
            ]
        },
    )
    before = workspace.read("config.json")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert workspace.read("config.json") == before


def test_example12_template_missing_array_index(workspace):
    workspace.write_rules(
        {
            "build_backup_url": {
                "type": "template_string",
                "key": "backup_endpoint",
                "variables": {"host": "servers[5].host"},
                "template": "http://${host}/backup",
            }
        }
    )
    _write_json(
        workspace,
        "config.json",
        {
            "backup_endpoint": "http://default/backup",
            "servers": [{"host": "primary.example.com", "port": 8080}],
        },
    )
    before = workspace.read("config.json")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert workspace.read("config.json") == before


# ---------------------------------------------------------------------------
# Array patterns - additional behavior
# ---------------------------------------------------------------------------


def test_conditional_replace_with_filter(workspace):
    workspace.write_rules(
        {
            "grant_admins": {
                "type": "conditional_replace",
                "key": "users[?role=admin].permissions",
                "value": "all",
                "condition": {"current_value_equals": "limited"},
            }
        }
    )
    _write_json(
        workspace,
        "config.json",
        {
            "users": [
                {"name": "a", "role": "admin", "permissions": "limited"},
                {"name": "b", "role": "user", "permissions": "limited"},
                {"name": "c", "role": "admin", "permissions": "custom"},
            ]
        },
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["grant_admins"])]
    assert json.loads(workspace.read("config.json")) == {
        "users": [
            {"name": "a", "role": "admin", "permissions": "all"},
            {"name": "b", "role": "user", "permissions": "limited"},
            {"name": "c", "role": "admin", "permissions": "custom"},
        ]
    }


def test_conditional_replace_with_filter_condition_not_met(workspace):
    workspace.write_rules(
        {
            "grant_admins": {
                "type": "conditional_replace",
                "key": "users[?role=admin].permissions",
                "value": "all",
                "condition": {"current_value_equals": "limited"},
            }
        }
    )
    _write_json(
        workspace,
        "config.json",
        {"users": [{"name": "a", "role": "admin", "permissions": "custom"}]},
    )
    before = workspace.read("config.json")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert workspace.read("config.json") == before


def test_deep_array_pattern(workspace):
    workspace.write_rules(
        {"deep": {"type": "pattern_replace", "key_pattern": "a.b[*].c.d[0].e", "value": "X"}}
    )
    _write_json(
        workspace,
        "config.json",
        {
            "a": {
                "b": [
                    {"c": {"d": [{"e": 1, "f": 1}, {"e": 2}]}},
                    {"c": {"d": [{"e": 3}]}},
                ]
            }
        },
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["deep"])]
    assert json.loads(workspace.read("config.json")) == {
        "a": {
            "b": [
                {"c": {"d": [{"e": "X", "f": 1}, {"e": 2}]}},
                {"c": {"d": [{"e": "X"}]}},
            ]
        }
    }


def test_filter_boolean_false(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "items[?enabled=false].state", "value": "off"}}
    )
    _write_json(
        workspace,
        "config.json",
        {"items": [{"enabled": True, "state": "x"}, {"enabled": False, "state": "x"}]},
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["r"])]
    assert json.loads(workspace.read("config.json")) == {
        "items": [{"enabled": True, "state": "x"}, {"enabled": False, "state": "off"}]
    }


def test_filter_number(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "servers[?port=8080].tls", "value": True}}
    )
    _write_json(
        workspace,
        "config.json",
        {"servers": [{"port": 8080, "tls": False}, {"port": 9090, "tls": False}]},
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["r"])]
    assert json.loads(workspace.read("config.json")) == {
        "servers": [{"port": 8080, "tls": True}, {"port": 9090, "tls": False}]
    }


def test_filter_null(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "jobs[?owner=null].owner", "value": "ops"}}
    )
    _write_json(
        workspace,
        "config.json",
        {"jobs": [{"name": "a", "owner": None}, {"name": "b", "owner": "dev"}]},
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["r"])]
    assert json.loads(workspace.read("config.json")) == {
        "jobs": [{"name": "a", "owner": "ops"}, {"name": "b", "owner": "dev"}]
    }


def test_wildcard_toml_array_of_tables(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "servers[*].host", "value": "internal"}}
    )
    workspace.write(
        "config.toml",
        '[[servers]]\nhost = "a"\nport = 1\n\n[[servers]]\nhost = "b"\nport = 2\n',
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.toml", ["r"])]
    assert load_toml(workspace.read("config.toml")) == {
        "servers": [{"host": "internal", "port": 1}, {"host": "internal", "port": 2}]
    }


def test_array_index_out_of_range_pattern_replace(workspace):
    workspace.write_rules(
        {"r": {"type": "pattern_replace", "key_pattern": "servers[3].host", "value": "x"}}
    )
    _write_json(workspace, "config.json", {"servers": [{"host": "a"}]})
    before = workspace.read("config.json")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert workspace.read("config.json") == before


def test_array_pattern_combined_with_variable(workspace):
    workspace.write_rules(
        {
            "r": {
                "type": "pattern_replace",
                "key_pattern": "clusters[*].nodes.$n.ip",
                "value": "${n}.local",
            }
        }
    )
    _write_json(
        workspace,
        "config.json",
        {"clusters": [{"nodes": {"n1": {"ip": "1"}, "n2": {"ip": "2"}}}]},
    )
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("config.json", ["r"])]
    assert json.loads(workspace.read("config.json")) == {
        "clusters": [{"nodes": {"n1": {"ip": "n1.local"}, "n2": {"ip": "n2.local"}}}]
    }


# ---------------------------------------------------------------------------
# Inheritance - spec examples
# ---------------------------------------------------------------------------


def test_example6_basic_inheritance(workspace):
    workspace.write_rules({})
    workspace.write("base.yaml", "timeout: 30\nretry: 3\nregion: us-west-2\n")
    workspace.write("app.yaml", "extends: base.yaml\napp: myapp\ntimeout: 60\n")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.yaml", [])]
    assert load_yaml(workspace.read("app.yaml")) == {
        "app": "myapp",
        "timeout": 60,
        "retry": 3,
        "region": "us-west-2",
    }
    assert load_yaml(workspace.read("base.yaml")) == {
        "timeout": 30,
        "retry": 3,
        "region": "us-west-2",
    }


def test_example7_inheritance_with_rules(workspace):
    workspace.write_rules(
        {"set_env": {"type": "replace_value", "key": "environment", "value": "production"}}
    )
    _write_outside(workspace, "shared/base.json", json.dumps({"timeout": 30, "environment": "development"}))
    _write_json(workspace, "app.json", {"extends": "../shared/base.json", "name": "myapp"})
    r = _migrate_inh(workspace, {"json": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.json", ["set_env"])]
    assert json.loads(workspace.read("app.json")) == {
        "name": "myapp",
        "timeout": 30,
        "environment": "production",
    }
    # parent outside target dir is untouched
    assert json.loads((workspace.root / "shared/base.json").read_text()) == {
        "timeout": 30,
        "environment": "development",
    }


def test_example7_same_dir_parent(workspace):
    workspace.write_rules(
        {"set_env": {"type": "replace_value", "key": "environment", "value": "production"}}
    )
    _write_json(workspace, "base.json", {"timeout": 30, "environment": "development"})
    _write_json(workspace, "app.json", {"extends": "base.json", "name": "myapp"})
    r = _migrate_inh(workspace, {"json": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert _events_for(r.events, "app.json") == [_event("app.json", ["set_env"])]
    assert json.loads(workspace.read("app.json")) == {
        "name": "myapp",
        "timeout": 30,
        "environment": "production",
    }


def test_example8_nested_inheritance(workspace):
    workspace.write_rules({})
    _write_outside(workspace, "shared/root.yaml", "timeout: 30\nregion: us-west-2\n")
    _write_outside(workspace, "shared/base.yaml", "extends: root.yaml\nretry: 3\n")
    workspace.write("app.yaml", "extends: ../shared/base.yaml\napp: myapp\ntimeout: 60\n")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.yaml", [])]
    assert load_yaml(workspace.read("app.yaml")) == {
        "app": "myapp",
        "timeout": 60,
        "retry": 3,
        "region": "us-west-2",
    }


def test_example8_nested_inheritance_same_dir(workspace):
    workspace.write_rules({})
    workspace.write("root.yaml", "timeout: 30\nregion: us-west-2\n")
    workspace.write("base.yaml", "extends: root.yaml\nretry: 3\n")
    workspace.write("app.yaml", "extends: base.yaml\napp: myapp\ntimeout: 60\n")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert _events_for(r.events, "app.yaml") == [_event("app.yaml", [])]
    assert load_yaml(workspace.read("app.yaml")) == {
        "app": "myapp",
        "timeout": 60,
        "retry": 3,
        "region": "us-west-2",
    }
    assert load_yaml(workspace.read("base.yaml")) == {
        "retry": 3,
        "timeout": 30,
        "region": "us-west-2",
    }
    assert _events_for(r.events, "base.yaml") == [_event("base.yaml", [])]
    assert _events_for(r.events, "root.yaml") == []


def test_example9_toml_nested_pattern(workspace):
    workspace.write_rules({})
    workspace.write("base.toml", "timeout = 30\n")
    workspace.write("app.toml", '[import]\nbase = "base.toml"\n\n[server]\nport = 8080\n')
    r = _migrate_inh(workspace, {"toml": {"pattern": "import.base"}})
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.toml", [])]
    assert load_toml(workspace.read("app.toml")) == {"timeout": 30, "server": {"port": 8080}}


def test_example10_arrays_and_inheritance(workspace):
    workspace.write_rules(
        {
            "update_enabled_services": {
                "type": "pattern_replace",
                "key_pattern": "services[?enabled=true].host",
                "value": "prod.example.com",
            }
        }
    )
    _write_outside(
        workspace,
        "shared/base.json",
        json.dumps(
            {
                "services": [
                    {"name": "api", "enabled": True, "host": "localhost"},
                    {"name": "worker", "enabled": False, "host": "localhost"},
                ]
            }
        ),
    )
    _write_json(workspace, "app.json", {"extends": "../shared/base.json", "app": "myapp"})
    r = _migrate_inh(workspace, {"json": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.json", ["update_enabled_services"])]
    assert json.loads(workspace.read("app.json")) == {
        "app": "myapp",
        "services": [
            {"name": "api", "enabled": True, "host": "prod.example.com"},
            {"name": "worker", "enabled": False, "host": "localhost"},
        ],
    }


# ---------------------------------------------------------------------------
# Inheritance - additional behavior
# ---------------------------------------------------------------------------


def test_deep_merge_nested(workspace):
    workspace.write_rules({})
    _write_outside(workspace, "shared/base.yaml", "database:\n  host: localhost\n  port: 5432\ntimeout: 30\n")
    workspace.write("app.yaml", "extends: ../shared/base.yaml\ndatabase:\n  host: prod.example.com\n")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.yaml", [])]
    assert load_yaml(workspace.read("app.yaml")) == {
        "database": {"host": "prod.example.com", "port": 5432},
        "timeout": 30,
    }


def test_child_array_replaces_parent_array(workspace):
    workspace.write_rules({})
    _write_outside(workspace, "shared/base.json", json.dumps({"list": [1, 2, 3], "keep": True}))
    _write_json(workspace, "app.json", {"extends": "../shared/base.json", "list": [9]})
    r = _migrate_inh(workspace, {"json": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.json", [])]
    assert json.loads(workspace.read("app.json")) == {"list": [9], "keep": True}


def test_parent_relative_to_config_directory(workspace):
    workspace.write_rules({})
    workspace.write("sub/base.json", json.dumps({"a": 1}))
    _write_json(workspace, "sub/app.json", {"extends": "base.json", "b": 2})
    r = _migrate_inh(workspace, {"json": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert _events_for(r.events, "sub/app.json") == [_event("sub/app.json", [])]
    assert json.loads(workspace.read("sub/app.json")) == {"a": 1, "b": 2}


def test_nested_directive_keeps_nonempty_parent(workspace):
    workspace.write_rules({})
    _write_outside(workspace, "shared/base.json", json.dumps({"x": 1}))
    _write_json(
        workspace,
        "app.json",
        {"meta": {"extends": "../shared/base.json", "owner": "me"}, "y": 2},
    )
    r = _migrate_inh(workspace, {"json": {"pattern": "meta.extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.json", [])]
    assert json.loads(workspace.read("app.json")) == {"meta": {"owner": "me"}, "y": 2, "x": 1}


def test_file_type_not_in_inheritance_config_untouched(workspace):
    workspace.write_rules({})
    _write_outside(workspace, "shared/base.json", json.dumps({"x": 1}))
    _write_json(workspace, "app.json", {"extends": "../shared/base.json", "y": 2})
    before = workspace.read("app.json")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert workspace.read("app.json") == before


def test_no_inheritance_flag_no_resolution(workspace):
    workspace.write_rules({})
    _write_outside(workspace, "shared/base.json", json.dumps({"x": 1}))
    _write_json(workspace, "app.json", {"extends": "../shared/base.json", "y": 2})
    before = workspace.read("app.json")
    r = workspace.migrate()
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert workspace.read("app.json") == before


def test_config_without_directive_unchanged(workspace):
    workspace.write_rules({})
    _write_json(workspace, "plain.json", {"a": 1})
    before = workspace.read("plain.json")
    r = _migrate_inh(workspace, {"json": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert workspace.read("plain.json") == before


def test_parent_not_found_keeps_directive_and_applies_rules(workspace):
    workspace.write_rules({"r": {"type": "replace_value", "key": "name", "value": "new"}})
    _write_json(workspace, "app.json", {"extends": "missing.json", "name": "old"})
    r = _migrate_inh(workspace, {"json": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == [_event("app.json", ["r"])]
    assert json.loads(workspace.read("app.json")) == {"extends": "missing.json", "name": "new"}


def test_parent_not_found_no_rules_no_event(workspace):
    workspace.write_rules({})
    _write_json(workspace, "app.json", {"extends": "missing.json", "name": "old"})
    before = workspace.read("app.json")
    r = _migrate_inh(workspace, {"json": {"pattern": "extends"}})
    assert r.returncode == 0, r.stderr
    assert r.events == []
    assert workspace.read("app.json") == before


def test_circular_dependency(workspace):
    workspace.write_rules({})
    workspace.write("app.yaml", "extends: base.yaml\na: 1\n")
    workspace.write("base.yaml", "extends: app.yaml\nb: 2\n")
    before_app = workspace.read("app.yaml")
    before_base = workspace.read("base.yaml")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 1
    assert "Error: circular dependency detected: app.yaml -> base.yaml -> app.yaml" in _output(r)
    assert r.events == []
    assert workspace.read("app.yaml") == before_app
    assert workspace.read("base.yaml") == before_base


def test_self_reference_is_circular(workspace):
    workspace.write_rules({})
    workspace.write("app.yaml", "extends: app.yaml\na: 1\n")
    r = _migrate_inh(workspace, {"yaml": {"pattern": "extends"}})
    assert r.returncode == 1
    assert "Error: circular dependency detected" in _output(r)


def test_parent_parse_error(workspace):
    workspace.write_rules({})
    _write_outside(workspace, "shared/base.json", "{not valid json")
    _write_json(workspace, "app.json", {"extends": "../shared/base.json", "y": 2})
    before = workspace.read("app.json")
    r = _migrate_inh(workspace, {"json": {"pattern": "extends"}})
    assert r.returncode == 1
    out = _output(r)
    assert "Error: failed to parse parent config:" in out
    assert "base.json" in out
    assert workspace.read("app.json") == before


def test_invalid_inheritance_config_bad_json(workspace):
    workspace.write_rules({})
    _write_json(workspace, "app.json", {"a": 1})
    r = _migrate_inh(workspace, "{not json")
    assert r.returncode == 1
    out = _output(r)
    assert "Error: invalid inheritance config:" in out
    assert "inheritance.json" in out


@pytest.mark.parametrize(
    "inh",
    [
        [],
        {"json": "extends"},
        {"json": {}},
        {"json": {"pattern": 5}},
    ],
)
def test_invalid_inheritance_config_bad_shape(workspace, inh):
    workspace.write_rules({})
    _write_json(workspace, "app.json", {"a": 1})
    r = _migrate_inh(workspace, inh)
    assert r.returncode == 1
    assert "Error: invalid inheritance config:" in _output(r)


def test_inheritance_config_missing_file(workspace):
    workspace.write_rules({})
    _write_json(workspace, "app.json", {"a": 1})
    r = _run([workspace.rules, workspace.configs, "--inheritance", workspace.root / "nope.json"])
    assert r.returncode == 1
    assert "Error: invalid inheritance config:" in _output(r)
